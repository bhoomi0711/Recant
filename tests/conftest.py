from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from recant.demo.generate import build
from tests.helpers import Airline


@pytest.fixture(scope="session")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("template") / "airline"
    build(root, seed=11)
    return root


@pytest.fixture
def airline(template: Path, tmp_path: Path) -> Airline:
    """A fresh copy of the synthetic airline. Seed 11 is used by tests and never by the benchmark."""
    root = tmp_path / "airline0001"
    shutil.copytree(template, root)
    return Airline(root)
