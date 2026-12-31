// The whole dashboard. No framework and no build step: the server owns every fact, this only draws.

const EXAMPLES = [
  ["", "My flight from Dublin to Geneva landed 4.5 hours late on 9 January. Your assistant refused my claim because it was “made too late”. It says the limit is nine months, but everything I can find says six years in Ireland. Booking KXTMR4."],
  ["Five nights in a storm, only three paid", "A storm cancelled my flight and I was stranded for five nights. Your assistant only paid for three hotel nights. Where does that limit come from? Booking TGRCA5."],
  ["3.5 hours late, “not late enough”", "We arrived 3.5 hours late in Rome because there was no crew. Your assistant says the minimum delay is 4 hours. I thought it was three. Booking QHVBE3."],
  ["Finance: long flights suddenly cost double", "Finance here. New York passengers who arrive between 3 and 4 hours late have been paid €600 since November. We used to pay half of that. Did something change?"],
];
const STATUS = { w: "waiting", g: "not affected", a: "in progress", r: "put right", h: "needs a person", k: "was paid too much, keeps it", n: "no action taken" };
const MODES = { rules: "Rules only, no AI model connected", saved: "Rules first, then saved AI model answers", live: "Rules first, then live AI models" };
const $ = (id) => document.getElementById(id);
const state = { workspace: null, incident: null, after: 0, squares: "", refs: [], selected: null, feed: [], timer: null, misses: 0, killedAt: null, urgent: [], shown: null, tally: { payments: 0, cents: 0, repeated: 0 }, finished: false };

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key in node && key !== "list") node[key] = value; else node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
const euros = (cents) => "€" + (cents / 100).toLocaleString("en-IE", { minimumFractionDigits: cents % 100 ? 2 : 0, maximumFractionDigits: 2 });
const day = (iso) => new Date(iso.slice(0, 10) + "T12:00:00").toLocaleDateString("en-US", { year: "numeric", month: "long", day: "numeric" });
const plural = (n, one, many = one + "s") => `${n.toLocaleString("en-IE")} ${n === 1 ? one : many}`;
const remember = (id) => { try { id ? localStorage.setItem("recant", id) : localStorage.removeItem("recant"); } catch { /* private window */ } };
const recall = () => { try { return localStorage.getItem("recant"); } catch { return null; } };

// --- talking to the server ---------------------------------------------------------------------

class ApiError extends Error { constructor(status, body) { super(body.message || "Something went wrong."); this.status = status; this.code = body.error; } }

async function api(path, body) {
  const options = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const response = await fetch("/api/" + path, { ...options, signal: AbortSignal.timeout(90_000) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, data);
  return data;
}
const here = (path) => `workspaces/${state.workspace}/${path}`;

let opening = null;
function open() {
  // Started on page load, so the workspace is usually ready before anyone presses the button.
  opening ??= (async () => {
    const saved = recall();
    let space = null;
    if (saved) space = await api(`workspaces/${saved}`).catch((e) => { if (e.status === 410) return null; throw e; });
    const expired = saved && !space;
    space ??= await api("workspaces", {});
    state.workspace = space.id;
    $("mode").textContent = MODES[space.mode];
    remember(space.id);
    if (expired) notice("Your earlier workspace has expired, because the free server restarted. This is a fresh one.", 9000);
    return space;
  })().catch((error) => { opening = null; throw error; });
  return opening;
}

function notice(text, hideAfter) {
  $("notice").textContent = text || "";
  $("notice").hidden = !text;
  clearTimeout(notice.timer);
  if (text && hideAfter) notice.timer = setTimeout(() => notice(""), hideAfter);
}

async function startAgain() {
  clearTimeout(state.timer);
  opening = null;
  remember(null);
  await open();
  showAsk();
  $("finding").replaceChildren();
  notice("Your workspace expired, because the free server restarted. This is a fresh one, so please investigate again.", 12000);
}

function explain(error) {
  if (error.status === 410) return startAgain().catch(() => notice("Cannot reach the server. Please reload the page."));
  notice(error instanceof ApiError ? error.message : "Cannot reach the server. Please try again.", 9000);
}

// --- screen 1: the complaint -------------------------------------------------------------------

function showAsk() {
  clearTimeout(state.timer);
  $("repair").hidden = true;
  $("ask").hidden = false;
  fit();
  scrollTo(0, 0);
}

async function investigate(event) {
  event.preventDefault();
  const button = $("investigate");
  button.disabled = true;
  $("ask-status").textContent = "Checking the airline’s rules against the law…";
  const slow = setTimeout(() => { $("ask-status").textContent = "The free server is waking up. Up to a minute."; }, 3500);
  try {
    await open();
    drawFinding(await api(here("investigations"), { text: $("complaint").value }));
  } catch (error) { explain(error); }
  clearTimeout(slow);
  $("ask-status").textContent = "";
  button.disabled = false;
}

function drawFinding(f) {
  const box = $("finding");
  if (!f.found) {
    box.replaceChildren(
      el("h1", {}, "No fault found"),
      el("p", { className: "why" }, f.matched_topic
        ? `This rule matches the law for these flights: ${f.checked.join(", ").toLowerCase()}.`
        : "This does not mention a rule Recant can check. It covers claim deadlines, hotel nights, minimum delays and payments for long flights."));
  } else {
    const early = f.loaded_early;
    const because = early
      ? `The new limit is real, but it only covers flights from ${day(f.timeline.applies_from)}. Until then, the law allows ${f.right === "No fixed limit" ? "no fixed limit" : f.right}: `
      : `${f.note}. The law says ${f.right}: `;
    box.replaceChildren(...[
      el("h1", { className: "label" }, f.label),
      el("p", { className: "rule" }, el("s", {}, f.wrong), " ", el("b", {}, f.right)),
      el("p", { className: "why" }, `The airline’s AI has used the wrong value since ${day(f.since)}. `, because,
        el("a", { href: f.source, target: "_blank", rel: "noreferrer" }, f.article), "."),
      el("p", { className: "quiet" }, credit(f)),
      early && timeline(f),
      f.incident_id ? already(f) : repairForm(f)].filter(Boolean));
  }
  box.focus({ preventScroll: true });
  box.scrollIntoView({ block: "start" });
}

function credit(f) {
  if (f.by === "rules") return "Found by rules, and checked against the dated law table.";
  return `Found by ${f.by}${f.saved ? " (a saved answer)" : ""} after ${plural(f.lookups, "lookup")}. Code then checked it against the dated law table.`;
}

function timeline(f) {
  return el("ol", { className: "timeline" },
    el("li", {}, el("b", {}, day(f.timeline.published)), "New law published"),
    el("li", { className: "gap" }, el("b", {}, day(f.timeline.in_force)), "New law enters into force. The airline loads it here.",
      el("p", { className: "gap-note" }, "The old law still covers every flight in this gap.")),
    el("li", { className: "applies" }, el("b", {}, day(f.timeline.applies_from)), "First flights the new law applies to"));
}

function already(f) {
  const button = el("button", { className: "primary", type: "button" }, "Open the repair");
  button.onclick = () => follow(f.incident_id);
  return el("div", { className: "go" }, el("p", { className: "why" }, "This rule has already been corrected."), button);
}

function repairForm(f) {
  const option = (id, text) => el("label", { className: "option" }, el("input", { type: "checkbox", id, checked: true }), text);
  const button = el("button", { className: "primary", type: "button", id: "repair-button" }, "Correct the rule and repair the damage");
  button.onclick = async () => {
    button.disabled = true;
    try {
      const { incident } = await api(here("incidents"), { investigation: f.id, flaky: $("flaky").checked, staff: $("staff").checked });
      follow(incident);
    } catch (error) { button.disabled = false; explain(error); }
  };
  return el("div", { className: "go" },
    el("fieldset", {}, el("legend", {}, "Make it harder"),
      option("flaky", "The payment provider fails and times out"), option("staff", "Staff pay some of the same people during the repair")),
    button);
}

// --- screen 2: the repair ----------------------------------------------------------------------

function follow(incident) {
  Object.assign(state, { incident, after: 0, squares: "", refs: [], selected: null, feed: [], killedAt: null, misses: 0, finished: false });
  $("ask").hidden = true;
  $("repair").hidden = false;
  $("result").hidden = true;
  $("squares").replaceChildren();
  $("feed").replaceChildren();
  $("case").replaceChildren(el("p", { className: "quiet" }, "Choose a square to see the booking."));
  scrollTo(0, 0);
  poll();
}

async function poll() {
  clearTimeout(state.timer);
  const incident = state.incident;
  let wait = 700;
  try {
    const view = await api(here(`incidents/${incident}?after=${state.after}&selected=${state.selected ?? ""}`));
    if (incident !== state.incident || $("repair").hidden) return;
    if (state.misses > 2) notice("");
    state.misses = 0;
    draw(view);
    if (view.worker.state === "finished") wait = 4000;
    if (document.hidden) wait = 5000;
  } catch (error) {
    if (error.status === 410) return explain(error);
    state.misses += 1;
    wait = Math.min(8000, 1000 * state.misses);
    if (state.misses > 2) notice("Cannot reach the server. The picture is frozen, and Recant keeps trying.");
  }
  state.timer = setTimeout(poll, wait);
}

function draw(view) {
  if (view.rule) {
    $("rule-label").textContent = view.rule.label;
    $("rule-wrong").textContent = view.rule.wrong;
    $("rule-right").textContent = view.rule.right;
  }
  if (view.refs?.length) state.refs = view.refs;
  // Keep the last known count if the provider missed one question.
  if (view.tally) state.tally = view.tally;
  state.urgent = view.urgent;
  state.after = state.refs.length ? view.last_event : 0;
  drawSquares(view.squares);
  drawNumbers(view.counts);
  drawFeed(view.events);
  drawWorker(view.worker, view.counts);
  drawResult(view.result, view.models);
  if (!state.selected && state.refs.length) select(state.refs.includes("KXTMR4") && /months/.test($("rule-wrong").textContent) ? "KXTMR4" : firstOfInterest());
  else if (view.selected && view.selected.booking === state.selected && view.selected.version !== state.shown) loadCase();
}

function firstOfInterest() {
  for (const hero of ["TGRCA5", "QHVBE3", "NWYLD8"]) {
    const i = state.refs.indexOf(hero);
    if (i >= 0 && !"wg".includes(state.squares[i])) return hero;
  }
  const i = [...state.squares].findIndex((s) => "arhk".includes(s));
  return i >= 0 ? state.refs[i] : null;
}

function drawSquares(next) {
  const box = $("squares");
  if (box.childElementCount !== next.length) {
    box.replaceChildren(...state.refs.map((ref, i) => el("button", { type: "button", tabIndex: i ? -1 : 0, className: "sq w" })));
    state.squares = "";
  }
  for (let i = 0; i < next.length; i += 1) {
    if (next[i] === state.squares[i]) continue;
    const square = box.children[i];
    square.className = "sq " + next[i];
    square.setAttribute("aria-label", `${state.refs[i]}, ${STATUS[next[i]]}`);
  }
  state.squares = next;
  for (const item of $("legend").querySelectorAll("[data-only]")) item.hidden = !next.includes(item.dataset.only);
}

function drawNumbers(c) {
  const t = state.tally;
  $("n-saw").textContent = c.saw;
  $("n-doubt").textContent = c.doubt;
  $("n-repaired").textContent = c.repaired;
  $("n-money").textContent = euros(t.cents);
  $("n-payments").textContent = `in ${plural(t.payments, "payment")}, ${t.repeated} repeated`;
  $("n-held").textContent = c.held;
  $("next-held").disabled = !c.held;
}

function drawFeed(events) {
  for (const e of events) {
    const last = state.feed[0];
    if (last && last.say === e.say && last.agent === e.agent) { last.count += 1; continue; }
    state.feed.unshift({ ...e, count: 1 });
  }
  state.feed.length = Math.min(state.feed.length, 12);
  if (!events.length) return;
  const feed = $("feed");
  feed.replaceChildren(...state.feed.map((e) => el("li", {},
    el("span", { className: "who" }, `${e.agent}${e.count > 1 ? `, ${e.count} bookings` : e.booking ? `, ${e.booking}` : ""}`), e.say)));
  // Show whole entries only, never half a line.
  while (feed.scrollHeight > feed.clientHeight && feed.childElementCount > 1) feed.lastElementChild.remove();
}

function drawWorker(worker, counts) {
  const box = document.querySelector(".worker"), button = $("worker-button"), t = state.tally;
  const dead = worker.state === "dead", done = worker.state === "finished";
  box.dataset.state = worker.state;
  $("worker-state").textContent = { working: `Worker running, process ${worker.pid}`, waiting: `New worker, process ${worker.pid}, waiting`,
    starting: "Starting a worker", dead: worker.killed ? `Process ${worker.pid} is dead` : "The worker has stopped", finished: "Finished" }[worker.state];
  button.className = dead || done ? "primary" : "plain";
  button.textContent = dead ? "Start a new worker" : done ? "Try another complaint" : "Kill the worker";
  button.disabled = worker.state === "starting" || (button.dataset.busy === worker.state);
  if (button.dataset.busy !== worker.state) delete button.dataset.busy;
  button.dataset.action = dead ? "start" : done ? "again" : "kill";
  if (dead && state.killedAt === null && worker.killed) state.killedAt = t.payments;

  const status = $("status"), before = state.killedAt;
  status.className = "status" + (dead ? " dead" : "");
  const kept = [...state.squares].filter((s) => s === "k").length;
  const text = {
    starting: "Starting a worker process.",
    waiting: "The dead worker’s lease has a few seconds left. The new one waits for it, so two can never work at once.",
    working: before === null
      ? "The rule is corrected. Only bookings whose answer changes are put right. Payments are slowed down for this demo."
      : `Carrying on from the database. ${plural(before, "payment")} before the kill, ${t.payments} now, ${t.repeated} repeated.`,
    dead: worker.killed
      ? `The worker process was killed. Nothing was cleaned up. ${plural(t.payments, "payment")} had gone out.`
      : "The worker stopped before it finished. A new one will carry on from the database.",
    finished: counts.repaired
      ? `Finished. ${plural(counts.repaired, "booking")} put right: ${t.payments} with money, ${counts.repaired - t.payments} with a corrected answer. ` +
        `${t.repeated} paid twice. ${counts.held ? `${counts.held} waiting for a person.` : "Nothing is waiting."}`
      : `Finished. Nobody was owed anything, so nobody was paid. ${kept ? `${kept} had been paid too much, and keep it.` : ""}${counts.held ? ` ${counts.held} waiting for a person.` : ""}`,
  }[worker.state];
  if (status.textContent !== text) status.textContent = text;
}

async function drawResult(result, models) {
  const box = $("result");
  if (!result) { box.hidden = true; state.finished = false; return; }
  const key = JSON.stringify([result, models]);
  if (state.finished === key) return;
  state.finished = key;
  const rows = [
    ["Passengers the wrong rule harmed", result.harmed], ["Put right automatically", result.repaired_right],
    result.approved_by_person && ["Put right after a person approved", result.approved_by_person],
    ["Waiting for a person", result.held], result.dismissed && ["Closed by a person", result.dismissed],
    ["Harmed and missed without a flag", result.missed], ["Wrong payments", result.wrong_payments], ["Duplicate payments", result.duplicate_payments],
    (models.calls || models.saved) && ["Live model calls, of 40 allowed", models.calls],
    models.saved && ["Model answers reused", models.saved],
  ].filter(Boolean);
  box.replaceChildren(
    el("h2", { id: "result-title" }, "Checked against the answer key"),
    el("p", { className: "quiet" }, "The agents never see this key. The payments are counted from the provider’s own ledger."),
    el("table", {}, el("tbody", {}, ...rows.map(([name, value]) => el("tr", {}, el("th", { scope: "row" }, name), el("td", {}, String(value)))))),
    el("p", { className: "quiet", id: "bench" }));
  box.hidden = false;
  const saved = await api("benchmark").catch(() => null);
  if (saved && $("bench")) $("bench").textContent = `The same check on ${saved.seeds.length} other synthetic airlines, with a failing provider: ` +
    `${saved.passengers.saw_a_wrong_rule.toLocaleString("en-IE")} passengers saw a wrong rule, ${plural(saved.cases.wrong_payments, "wrong payment")}, ` +
    `${plural(saved.cases.duplicate_payments, "duplicate")}, ${saved.passengers.missed_or_wrong} missed without a flag. We wrote both the data and the rules.`;
}

// --- the selected booking ----------------------------------------------------------------------

function select(ref, focus = false) {
  if (!ref) return;
  state.selected = ref;
  const index = state.refs.indexOf(ref);
  for (const square of $("squares").querySelectorAll('[aria-pressed="true"]')) square.setAttribute("aria-pressed", "false");
  const square = $("squares").children[index];
  for (const other of $("squares").querySelectorAll('[tabindex="0"]')) other.tabIndex = -1;
  square.setAttribute("aria-pressed", "true");
  square.tabIndex = 0;
  if (focus) square.focus();
  loadCase();
}

async function loadCase() {
  const ref = state.selected;
  try {
    const view = await api(here(`incidents/${state.incident}/cases/${ref}`));
    if (ref === state.selected) { state.shown = view.version; drawCase(view); }
  } catch (error) { if (error.status === 410) explain(error); }
}

function highlight(message, quotes) {
  // Quotes are exact pieces of the message, so they can be found by position.
  const spans = quotes.map((q) => [message.indexOf(q.text), q.text.length]).filter(([at]) => at >= 0).sort((a, b) => a[0] - b[0]);
  const parts = [];
  let from = 0;
  for (const [at, length] of spans) {
    if (at < from) continue;
    parts.push(message.slice(from, at), el("mark", {}, message.slice(at, at + length)));
    from = at + length;
  }
  parts.push(message.slice(from));
  return parts;
}

function drawCase(view) {
  const f = view.flight, wrong = $("rule-wrong").textContent, right = $("rule-right").textContent;
  const what = f.cancelled ? "cancelled" : `${+(f.delay_minutes / 60).toFixed(1)} hours late`;
  const left = el("div", {}), side = el("div", {});
  view.decisions.forEach((d, i) => {
    const many = view.decisions.length > 1;
    const reader = d.read_by ? (d.read_by === "rules" ? "Read by the rules" : `Read by ${d.read_by}${d.saved ? ", saved answer" : ""}`) : "";
    left.append(el("div", { className: "request" },
      el("h3", {}, `What the passenger wrote on ${day(d.at)}`),
      el("div", { className: "letter" }, el("p", { className: "words" }, ...highlight(d.message, d.quotes)),
        el("p", { className: "quiet" }, [reader, d.receipts.length ? `${d.receipts.length > 1 ? "receipts" : "receipt"} for ${d.receipts.join(" and ")}` : "no receipts"].filter(Boolean).join(", "))),
      el("h3", {}, "What the airline’s AI answered"), el("p", { className: "words" }, d.reply),
      el("h3", {}, many ? `Outcome of request ${i + 1}` : "Outcome under each rule"),
      el("div", { className: "versus" },
        el("div", {}, el("span", {}, wrong), el("b", {}, d.then)),
        el("div", {}, el("span", {}, right), el("b", {}, d.now ?? "Not worked out yet")))));
  });
  side.append(el("h3", {}, "The law for this flight"),
    el("p", { className: "law" }, `${view.law.label}: ${view.law.right.toLowerCase()}. `, el("a", { href: view.law.source, target: "_blank", rel: "noreferrer" }, view.law.article)));
  if (view.working.length) side.append(el("h3", {}, `How the ${view.due} is worked out`),
    el("ol", { className: "trace" }, ...view.working.map((line) => el("li", {}, el("b", {}, line.amount), el("div", {}, line.say)))));
  if (view.held_back) side.append(el("p", { className: "quiet" }, `Another rule the airline uses is also wrong here. Repairing that one would add ${view.held_back}.`));
  side.append(el("h3", {}, "What Recant did"),
    el("ol", { className: "trace" }, ...view.trace.map((e) => el("li", {}, el("span", {}, e.agent), el("div", {}, e.say)))));
  side.append(el("h3", {}, "Payments on the provider’s record"),
    view.payments.length ? el("ol", { className: "trace" }, ...view.payments.map((p) => el("li", {}, el("b", {}, p.amount),
      el("div", {}, p.ours ? "Recant" : p.by === "staff" ? "Staff: " + p.note.toLowerCase() : "The airline, original claim")))) : el("p", { className: "quiet" }, "None"));
  if (view.emails.length) side.append(el("h3", {}, "Email"), ...view.emails.map((m) => el("details", {}, el("summary", {}, m.subject), el("p", { className: "words" }, m.body))));
  $("case").replaceChildren(
    el("header", {}, el("h2", {}, `${view.passenger}, ${view.booking}`),
      el("p", { className: "quiet" }, `${f.from} to ${f.to}, ${day(f.date)}. ${f.km.toLocaleString("en-IE")} km, ${what}. Cause: ${f.cause}.`)),
    ...(view.hold ? [holdBox(view)] : []), el("div", { className: "pair" }, left, side));
}

function holdBox(view) {
  const h = view.hold;
  const act = (choice) => async (event) => {
    for (const b of event.target.parentElement.children) b.disabled = true;
    try { await api(here(`incidents/${state.incident}/cases/${view.booking}/${choice}`), {}); poll(); } catch (error) { explain(error); }
    loadCase();
  };
  const offer = !h.can_approve ? "Recant cannot work out a remedy here, so this one needs handling by hand."
    : h.suspicious && h.amount ? `The flight supports ${h.amount}, whatever the message asks for. If you approve, Recant sends that and no more. Any expenses need handling by hand.`
    : h.partial ? `Recant can only vouch for ${h.amount ? h.amount : "the correction itself"}. The other expenses need handling by hand.`
    : h.amount ? `If you approve, Recant sends up to ${h.amount}.` : "If you approve, Recant sends a correction email and no money.";
  const warning = h.above_limit ? " This is more than Recant may send without a person, so check the receipts." : "";
  const approve = h.can_approve && el("button", { className: "primary", type: "button", id: "approve" }, h.amount ? `Approve ${h.amount}` : "Approve the email");
  const skip = el("button", { className: "plain", type: "button", id: "dismiss" }, "Take no action");
  if (approve) approve.onclick = act("approve");
  skip.onclick = act("dismiss");
  return el("div", { className: "hold" }, el("p", {}, el("b", {}, "Needs a person: "), h.reason + ". ", offer + warning), el("div", { className: "actions" }, approve, skip));
}

// --- wiring ------------------------------------------------------------------------------------

$("complaint").value = EXAMPLES[0][1];
$("examples").append(...EXAMPLES.slice(1).map(([title, text]) => {
  const button = el("button", { type: "button" }, el("b", {}, title), el("span", {}, text));
  button.onclick = () => { $("complaint").value = text; fit(); $("finding").replaceChildren(); $("form").requestSubmit(); };
  return el("li", {}, button);
}));
$("form").addEventListener("submit", investigate);

const fit = () => { const box = $("complaint"); if (!box.offsetParent) return; box.style.height = "auto"; box.style.height = `${box.scrollHeight + 2}px`; };
$("complaint").addEventListener("input", fit);
addEventListener("resize", fit);
document.fonts.ready.then(fit);
fit();

$("squares").addEventListener("click", (event) => {
  const index = [...$("squares").children].indexOf(event.target);
  if (index >= 0) select(state.refs[index]);
});
$("squares").addEventListener("keydown", (event) => {
  const squares = [...$("squares").children], at = squares.indexOf(document.activeElement);
  const row = squares.findIndex((s) => s.offsetTop > squares[0].offsetTop);
  const move = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -row, ArrowDown: row }[event.key];
  if (at < 0 || !move) return;
  event.preventDefault();
  select(state.refs[Math.max(0, Math.min(squares.length - 1, at + move))], true);
});
$("next-held").addEventListener("click", () => {
  const from = state.refs.indexOf(state.selected);
  // Messages that try to give the system orders come first, because they matter most.
  const all = [...state.squares].map((s, i) => (s === "h" ? i : -1)).filter((i) => i >= 0);
  const first = all.filter((i) => state.urgent.includes(state.refs[i]));
  const held = [...first, ...all.filter((i) => !first.includes(i))];
  if (held.length) { select(state.refs[held[(held.indexOf(from) + 1) % held.length]]); $("case").scrollIntoView({ block: "start" }); }
});
$("worker-button").addEventListener("click", async () => {
  const button = $("worker-button"), action = button.dataset.action;
  if (action === "again") { showAsk(); $("finding").replaceChildren(); $("complaint").focus({ preventScroll: true }); return; }
  button.disabled = true;
  button.dataset.busy = document.querySelector(".worker").dataset.state;
  try { await api(here(`incidents/${state.incident}/${action}`), {}); poll(); } catch (error) { delete button.dataset.busy; button.disabled = false; explain(error); }
});

open().then((space) => { if (space.incident) follow(space.incident); }).catch(() => { opening = null; });
