"""Every visitor gets their own copy of the airline, and their own worker process."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from recant.demo.generate import build
from recant.llm.setup import KEYS
from recant.provider.client import ProviderClient
from recant.settings import DEMO_PACE, Pace
from recant.store import Store

_ID = re.compile(r"[a-f0-9]{16}")
IDLE_SECONDS = 2 * 60 * 60
QUIET_SECONDS = 5 * 60  # reading the page sends nothing, so do not mistake a reader for someone who left


class Expired(LookupError):
    """The workspace is gone. The free host loses its files whenever it restarts."""


class Busy(RuntimeError):
    """Too many visitors are using the demo at once."""


@dataclass(slots=True)
class Worker:
    process: subprocess.Popen[bytes]
    incident_id: int
    killed: bool = False

    @property
    def alive(self) -> bool:
        return self.process.poll() is None


@dataclass(slots=True)
class Workspace:
    id: str
    root: Path
    last_seen: float
    visitor: str = ""
    worker: Worker | None = None
    provider: ProviderClient | None = None  # kept open, because building a client per request is slow
    lock: threading.Lock = field(default_factory=threading.Lock)  # one start or kill at a time

    def store(self) -> Store:
        return Store(self.root / "recant.db")


class Workspaces:
    def __init__(self, root: Path, template: Path | None = None, *, limit: int = 60, per_visitor: int = 6, worker_limit: int = 4,
                 pace: Pace = DEMO_PACE) -> None:
        self.root, self.limit, self.per_visitor, self.worker_limit, self.pace = root / "workspaces", limit, per_visitor, worker_limit, pace
        self.root.mkdir(parents=True, exist_ok=True)
        for left in self.root.iterdir():  # nobody can reach a workspace from before a restart
            if left.is_dir() and _ID.fullmatch(left.name):
                shutil.rmtree(left, ignore_errors=True)
        self.models = root / "models.db"
        self.template = template or root / "template"
        if not (self.template / "answer_key.json").exists():
            build(self.template)
        self._open: dict[str, Workspace] = {}
        self._lock = threading.Lock()
        self._starting = threading.Lock()  # counting the workers and adding one must be a single step
        self._secret = secrets.token_hex(24)  # made fresh each start, never leaves this machine
        self._port = _free_port()
        self._provider: subprocess.Popen[bytes] | None = None
        self._stopping = threading.Event()

    # --- the provider process ------------------------------------------------------------------

    def start(self) -> None:
        self._start_provider()
        threading.Thread(target=self._watch, daemon=True).start()

    def _start_provider(self) -> None:
        self._provider = subprocess.Popen(
            [sys.executable, "-m", "recant.provider.server", "--root", str(self.root), "--port", str(self._port)],
            env={name: value for name, value in self._env().items() if name not in KEYS})  # it has no use for them

    def _watch(self) -> None:
        while not self._stopping.wait(2.0):
            if self._provider and self._provider.poll() is not None:
                self._start_provider()
            self._sweep()

    def stop(self) -> None:
        self._stopping.set()
        for workspace in list(self._open.values()):
            if workspace.worker and workspace.worker.alive:
                workspace.worker.process.kill()
        if self._provider:
            self._provider.kill()

    def _env(self) -> dict[str, str]:
        return {**os.environ, "RECANT_PROVIDER_SECRET": self._secret}

    def provider(self, workspace: Workspace) -> ProviderClient:
        if workspace.provider is None:
            workspace.provider = ProviderClient(f"http://127.0.0.1:{self._port}/{workspace.id}/", self._secret)
        return workspace.provider

    # --- workspaces ----------------------------------------------------------------------------

    def create(self, visitor: str = "") -> Workspace:
        with self._lock:
            # One visitor cannot crowd out the others: past a few workspaces, theirs replace their own.
            theirs = [w for w in self._open.values() if w.visitor == visitor]
            if visitor and len(theirs) >= self.per_visitor:
                self._delete(min(theirs, key=lambda w: w.last_seen))
            if len(self._open) >= self.limit and not self._drop_oldest():
                raise Busy
            workspace = Workspace(secrets.token_hex(8), self.root, time.monotonic(), visitor)
            workspace.root = self.root / workspace.id
            workspace.root.mkdir()
            for name in ("recant.db", "provider.db"):  # the answer key stays behind, out of a worker's reach
                shutil.copyfile(self.template / name, workspace.root / name)
            self._open[workspace.id] = workspace
            return workspace

    def get(self, workspace_id: str) -> Workspace:
        workspace = self._open.get(workspace_id) if _ID.fullmatch(workspace_id) else None
        if workspace is None or not workspace.root.exists():
            raise Expired(workspace_id)
        workspace.last_seen = time.monotonic()
        return workspace

    def _drop_oldest(self) -> bool:
        idle = [w for w in self._open.values() if not (w.worker and w.worker.alive) and time.monotonic() - w.last_seen > QUIET_SECONDS]
        if not idle:
            return False
        self._delete(min(idle, key=lambda w: w.last_seen))
        return True

    def _sweep(self) -> None:
        with self._lock:
            for workspace in [w for w in self._open.values() if time.monotonic() - w.last_seen > IDLE_SECONDS]:
                self._delete(workspace)

    def _delete(self, workspace: Workspace) -> None:
        if workspace.worker and workspace.worker.alive:
            workspace.worker.process.kill()
            workspace.worker.process.wait()
        self._open.pop(workspace.id, None)
        if workspace.provider:
            workspace.provider.close()
        shutil.rmtree(workspace.root, ignore_errors=True)

    # --- workers -------------------------------------------------------------------------------

    def check_room(self, workspace: Workspace) -> None:
        others = [w for w in list(self._open.values()) if w is not workspace]
        if sum(bool(w.worker and w.worker.alive) for w in others) >= self.worker_limit:
            raise Busy

    def start_worker(self, workspace: Workspace, incident_id: int, after_finish: bool = False) -> None:
        with workspace.lock:
            if workspace.worker and workspace.worker.alive:
                if not after_finish:
                    return  # it will find the new work itself
                workspace.worker.process.wait(10)  # it has finished and is shutting down, so it will not
            with self._starting:
                self.check_room(workspace)
                process = subprocess.Popen(
                    [sys.executable, "-m", "recant.worker", "--db", str(workspace.root / "recant.db"), "--workspace", workspace.id,
                     "--incident", str(incident_id), "--provider", f"http://127.0.0.1:{self._port}",
                     "--models", str(self.models), "--pace", str(self.pace.payment_seconds), "--screening-pace", str(self.pace.screening_seconds)], env=self._env())
                workspace.worker = Worker(process, incident_id)

    def kill_worker(self, workspace: Workspace) -> int | None:
        """SIGKILL, so the worker gets no chance to tidy up. Returns the dead process's id."""
        with workspace.lock:
            worker = workspace.worker
            if not worker or not worker.alive:
                return None
            os.kill(worker.process.pid, signal.SIGKILL)
            worker.process.wait()
            worker.killed = True
            return worker.process.pid


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
