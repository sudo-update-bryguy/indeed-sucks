"""`indeed-sucks review`: the daily review page, served on 127.0.0.1 only.

Safety:
- Binds to 127.0.0.1, so nothing else on the network can reach it.
- Only answers requests whose Host is 127.0.0.1/localhost on our port (blocks
  DNS-rebinding), and every API call needs a random per-run token that only
  our page knows (blocks other websites in the browser from using it).
- Job text comes from the internet, so the page only ever inserts it as text,
  never as HTML, and a strict Content-Security-Policy is sent.
- It never contacts a job site. Bryan copies answers and applies himself.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import webbrowser
from datetime import date, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from indeed_sucks import answers, db, rank, realcases, tracker
from indeed_sucks.ai import CATEGORIES
from indeed_sucks.commute import format_minutes
from indeed_sucks.config import ANSWER_BANK_PATH, REAL_CASES_PATH, Settings
from indeed_sucks.stories import load_stories
from indeed_sucks.tracker import ACTIONS

MAX_BODY = 200_000


class App:
    """Everything the page can do, as plain methods (the HTTP layer is thin)."""

    def __init__(
        self, settings: Settings, db_path: Path, *, resume: str, facts: dict, client,
        stories_path: Path | None = None, bank_path: Path = ANSWER_BANK_PATH,
        cases_path: Path = REAL_CASES_PATH, today: date | None = None,
    ) -> None:  # fmt: skip
        self.settings, self.db_path, self.resume, self.facts, self.client = settings, db_path, resume, facts, client
        self.stories_path, self.bank_path, self.cases_path = stories_path, bank_path, cases_path
        self.today = today
        self.ai_lock = threading.Lock()  # one model call at a time

    def _conn(self):
        return db.connect(self.db_path)

    def _stories(self) -> dict:
        return load_stories(self.stories_path) if self.stories_path else load_stories()

    # ------------------------------------------------------------ reading

    def jobs(self) -> dict:
        conn = self._conn()
        today = self.today or date.today()
        since = (today - timedelta(days=self.settings.review_days)).isoformat()
        rows = conn.execute("SELECT * FROM jobs WHERE substr(first_seen, 1, 10) >= ? ORDER BY id", (since,)).fetchall()
        past = tracker.decisions(conn)
        fits = rank.fits(conn, self.settings, self.resume)
        cards, hidden = [], 0
        for r in rows:
            if tracker.decided(conn, r, past):
                hidden += 1
                continue
            cards.append(self._card(conn, r, fits.get(r["id"]), today))
        order = {"keep": 0, "borderline": 1, "dropped": 2}
        cards.sort(key=lambda c: (
            order.get(c["status"], 3),
            -(c["fit"] or 0) if c["status"] == "keep" else 0,
            c["drive_minutes"] if c["drive_minutes"] is not None else 999,
        ))  # fmt: skip
        stories = self._stories()
        return {
            "jobs": cards,
            "hidden": hidden,
            "since": since,
            "today": today.isoformat(),
            "facts_filled": len(self.facts),
            "stories_written": len(stories),
            "categories": CATEGORIES,
            "parts": realcases.PARTS,
            "actions": ACTIONS,
        }

    def _card(self, conn, r, fit, today: date) -> dict:
        status = r["status"] or "unscreened"
        if r["is_remote"]:
            drive = "remote"
        elif r["drive_minutes"] is not None:
            drive = format_minutes(r["drive_minutes"])
        else:
            drive = "?"
        reasons = [x for x in (r["reason"] or "").removeprefix(f"{status}: ").split("; ") if x]
        summary = r["ai_summary"] if r["ai_status"] == "done" else None
        url = r["url"] if str(r["url"]).startswith(("https://", "http://")) else None
        return {
            "id": r["id"],
            "status": status,
            "title": r["title"],
            "company": r["company"] or "?",
            "place": ", ".join(p for p in (r["city"], r["state"]) if p) or ("Remote" if r["is_remote"] else "?"),
            "drive": drive,
            "drive_minutes": r["drive_minutes"],
            "pay": r["pay_display"] or "-",
            "reasons": reasons,
            "ai_status": r["ai_status"],
            "category": summary.split(";")[0] if summary else None,
            "ai_summary": summary,
            "fit": fit[0] if fit else None,
            "fit_reason": fit[1] if fit else None,
            "url": url,
            "posted": r["posted_date"],
            "new_today": str(r["first_seen"]).startswith(today.isoformat()),
        }

    # ------------------------------------------------------------ actions

    def _job(self, conn, job_id: int):
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
        if row is None:
            raise ValueError(f"no job {job_id}")
        return row

    def draft(self, job_id: int, questions: str) -> list[dict]:
        if not answers.split_questions(questions):
            raise ValueError("paste at least one question, one per line")
        conn = self._conn()
        job = self._job(conn, job_id)
        with self.ai_lock:
            return answers.draft_answers(
                questions, job, facts=self.facts, resume=self.resume, stories=self._stories(),
                bank=answers.AnswerBank(self.bank_path), client=self.client,
                banned=self.settings.banned_phrases,
                max_hourly_range_percent=self.settings.max_hourly_range_percent,
                limit=self.settings.ai_max_description_chars,
            )  # fmt: skip

    def save_answer(self, job_id: int, question: str, answer: str) -> dict:
        if not question.strip() or not answer.strip():
            raise ValueError("question and answer can't be empty")
        if answer.strip().startswith(answers.ASK):
            raise ValueError("replace the ASK BRYAN note with your real answer before saving")
        job = self._job(self._conn(), job_id)
        return answers.AnswerBank(self.bank_path).save(question, answer, job["title"], job["company"] or "")

    def decide(self, job_id: int, action: str) -> dict:
        conn = self._conn()
        decision_id = tracker.decide(conn, int(job_id), action)
        return {"decision_id": decision_id}

    def undo(self, decision_id: int) -> dict:
        tracker.undo(self._conn(), int(decision_id))
        return {}

    def report_wrong(self, job_id: int, part: str, correct, note: str = "") -> dict:
        conn = self._conn()
        job = self._job(conn, job_id)
        case = realcases.save_case(job, part, correct, self._ai_said(conn, job, part), note, self.cases_path)
        return {"case_id": case["id"]}

    def _ai_said(self, conn, job, part: str):
        if part == "fit":
            fit = rank.fits(conn, self.settings, self.resume).get(job["id"])
            return fit[0] if fit else None
        if part == "missing_requirement":
            return (job["ai_summary"] or "").split("missing: ")[-1] if job["ai_summary"] else None
        row = conn.execute(
            "SELECT answer FROM ai_screens WHERE job_id = ? ORDER BY created_at DESC LIMIT 1", (job["id"],)
        ).fetchone()
        if row is None:
            return None
        said = json.loads(row["answer"])
        return said.get({"degree": "degree", "category": "category", "commission": "hidden_commission"}[part])


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    server: ReviewServer

    def log_message(self, format, *args):  # quiet unless something breaks
        pass

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.server.allowed_hosts

    def _token_ok(self) -> bool:
        return hmac.compare_digest(self.headers.get("X-Review-Token", ""), self.server.token)

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def do_GET(self):
        if not self._host_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "wrong host"})
        if self.path == "/":
            nonce = secrets.token_urlsafe(16)
            html = PAGE.replace("__TOKEN__", self.server.token).replace("__NONCE__", nonce)
            csp = (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            )
            return self._send(HTTPStatus.OK, html.encode(), "text/html; charset=utf-8", {"Content-Security-Policy": csp})
        if self.path == "/api/jobs":
            if not self._token_ok():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "bad token"})
            return self._json(HTTPStatus.OK, self.server.app.jobs())
        return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or not self._token_ok():
            return self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "send JSON"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too big"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad JSON"})
        app = self.server.app
        routes = {
            "/api/draft": lambda: {"answers": app.draft(body["job_id"], body.get("questions", ""))},
            "/api/answer": lambda: app.save_answer(body["job_id"], body.get("question", ""), body.get("answer", "")),
            "/api/decide": lambda: app.decide(body["job_id"], body.get("action", "")),
            "/api/undo": lambda: app.undo(body["decision_id"]),
            "/api/wrong": lambda: app.report_wrong(body["job_id"], body.get("part", ""), body.get("correct"), body.get("note", "")),
        }
        route = routes.get(self.path)
        if route is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        try:
            return self._json(HTTPStatus.OK, route())
        except (ValueError, KeyError, TypeError) as e:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        except Exception as e:  # shown on the page instead of killing the server
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(e).__name__}: {e}"})


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: App, port: int) -> None:
        try:
            super().__init__(("127.0.0.1", port), Handler)
        except OSError:
            super().__init__(("127.0.0.1", 0), Handler)  # port busy: any free port
        self.app = app
        self.token = secrets.token_urlsafe(24)
        actual = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{actual}", f"localhost:{actual}"}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/"


def serve(app: App, port: int, open_browser: bool = True) -> None:
    server = ReviewServer(app, port)
    print(f"Review page: {server.url}  (only this computer can reach it; Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    finally:
        server.server_close()


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>indeed-sucks review</title>
<style nonce="__NONCE__">
:root { color-scheme: light dark; --bg:#f6f6f4; --card:#fff; --ink:#1d1d1b; --muted:#66655f; --line:#dedcd5;
  --keep:#1f7a45; --border:#9a6400; --drop:#8f2f2f; --accent:#2457a6; --chip:#efeee9; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --card:#20201e; --ink:#ecebe6; --muted:#a3a29b;
  --line:#3a3936; --keep:#5cc489; --border:#e0a84a; --drop:#e48686; --accent:#8db4f2; --chip:#2b2b28; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.45 system-ui, sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 24px 16px 80px; }
h1 { font-size: 22px; margin: 0 0 4px; }
h2 { font-size: 17px; margin: 28px 0 10px; }
.sub { color: var(--muted); margin: 0 0 12px; }
.notice { background: var(--chip); border-left: 3px solid var(--border); padding: 8px 12px; margin: 8px 0; border-radius: 4px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 14px 16px; margin: 10px 0; }
.card.keep { border-left: 4px solid var(--keep); } .card.borderline { border-left: 4px solid var(--border); }
.card.dropped { border-left: 4px solid var(--drop); }
.top { display: flex; gap: 12px; align-items: baseline; justify-content: space-between; }
.title { font-weight: 650; font-size: 16px; }
.fit { font-weight: 700; white-space: nowrap; }
.meta { color: var(--muted); margin: 2px 0 6px; }
.badge { display:inline-block; font-size: 12px; padding: 1px 7px; border-radius: 10px; background: var(--chip); margin-right: 4px; }
ul.reasons { margin: 6px 0; padding-left: 20px; } ul.reasons li { margin: 2px 0; }
.row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
button, a.btn { font: inherit; font-size: 14px; padding: 5px 11px; border-radius: 6px; border: 1px solid var(--line);
  background: var(--chip); color: var(--ink); cursor: pointer; text-decoration: none; }
button:hover, a.btn:hover { border-color: var(--accent); }
button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
button:disabled { opacity: .6; cursor: wait; }
textarea, select, input { font: inherit; width: 100%; padding: 6px 8px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--bg); color: var(--ink); }
textarea { min-height: 70px; resize: vertical; }
details > summary { cursor: pointer; color: var(--accent); margin-top: 10px; }
.panel { margin-top: 8px; padding: 10px; border: 1px dashed var(--line); border-radius: 6px; }
.answer { margin: 10px 0; } .answer .q { font-weight: 600; } .answer .src { font-size: 12px; color: var(--muted); }
.warn { color: var(--border); font-size: 13px; margin: 2px 0; }
.err { color: var(--drop); }
#toast { position: fixed; bottom: 18px; left: 50%; transform: translateX(-50%); background: var(--ink); color: var(--bg);
  padding: 8px 14px; border-radius: 8px; display: none; gap: 10px; align-items: center; }
#toast button { background: transparent; color: var(--bg); border-color: var(--bg); }
label { font-size: 13px; color: var(--muted); display: block; margin: 6px 0 2px; }
</style>
</head>
<body>
<main>
  <h1>Job review</h1>
  <p class="sub" id="sub">Loading...</p>
  <div id="notices"></div>
  <h2 id="h-keep">Kept</h2><div id="keep"></div>
  <h2 id="h-borderline">Borderline: check these</h2><div id="borderline"></div>
  <details id="dropped-box"><summary id="h-dropped">Dropped</summary><div id="dropped"></div></details>
</main>
<div id="toast"><span id="toast-text"></span><button id="toast-undo">Undo</button></div>
<script nonce="__NONCE__">
const TOKEN = "__TOKEN__";
let META = {};

async function api(path, body) {
  const opts = body === undefined ? { headers: { "X-Review-Token": TOKEN } }
    : { method: "POST", headers: { "X-Review-Token": TOKEN, "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const resp = await fetch(path, opts);
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || resp.statusText);
  return data;
}

// Every piece of job text goes in with textContent: postings are untrusted.
function el(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "text") node.textContent = v; else if (k === "cls") node.className = v; else node.setAttribute(k, v);
  }
  for (const kid of kids) if (kid) node.append(kid);
  return node;
}

let undoId = null, toastTimer = null;
function toast(text, decisionId) {
  document.getElementById("toast-text").textContent = text;
  undoId = decisionId || null;
  document.getElementById("toast-undo").style.display = undoId ? "" : "none";
  const t = document.getElementById("toast"); t.style.display = "flex";
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.style.display = "none", 8000);
}
document.getElementById("toast-undo").addEventListener("click", async () => {
  if (!undoId) return;
  await api("/api/undo", { decision_id: undoId });
  document.getElementById("toast").style.display = "none";
  load();
});

async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); }
  catch { const t = el("textarea"); t.value = text; document.body.append(t); t.select(); document.execCommand("copy"); t.remove(); }
  const old = btn.textContent; btn.textContent = "Copied"; setTimeout(() => btn.textContent = old, 1200);
}

function answerBlock(job, a) {
  const box = el("div", { cls: "answer" });
  box.append(el("div", { cls: "q", text: a.question }));
  box.append(el("div", { cls: "src", text: a.source }));
  const area = el("textarea"); area.value = a.answer; box.append(area);
  for (const w of a.warnings) box.append(el("div", { cls: "warn", text: "Check: " + w }));
  const row = el("div", { cls: "row" });
  const copy = el("button", { text: "Copy" }); copy.addEventListener("click", () => copyText(area.value, copy));
  row.append(copy);
  if (a.kind !== "fact" && a.kind !== "pay") {
    const save = el("button", { text: "Save to my answers" });
    save.addEventListener("click", async () => {
      try { await api("/api/answer", { job_id: job.id, question: a.question, answer: area.value });
        toast("Saved. A similar question will get this answer first next time."); }
      catch (e) { toast("Not saved: " + e.message); }
    });
    row.append(save);
  } else {
    row.append(el("span", { cls: "src", text: a.kind === "fact" ? "Change this in private/facts.toml" : "From the job's pay or your desired_pay" }));
  }
  box.append(row);
  return box;
}

function draftPanel(job) {
  const d = el("details"); d.append(el("summary", { text: "Draft answers to screener questions" }));
  const p = el("div", { cls: "panel" });
  p.append(el("label", { text: "Paste the employer's questions, one per line" }));
  const qs = el("textarea", { placeholder: "Do you have reliable transportation?\nWhat is your desired pay?\nTell us about a time you helped an upset customer." });
  const out = el("div");
  const btn = el("button", { cls: "primary", text: "Draft answers" });
  btn.addEventListener("click", async () => {
    btn.disabled = true; btn.textContent = "Drafting... (written answers take about 10s each)"; out.textContent = "";
    try { const r = await api("/api/draft", { job_id: job.id, questions: qs.value }); for (const a of r.answers) out.append(answerBlock(job, a)); }
    catch (e) { out.append(el("div", { cls: "err", text: e.message })); }
    btn.disabled = false; btn.textContent = "Draft answers";
  });
  p.append(qs, el("div", { cls: "row" }, btn), out); d.append(p);
  return d;
}

function wrongPanel(job) {
  const d = el("details"); d.append(el("summary", { text: "AI got this wrong" }));
  const p = el("div", { cls: "panel" });
  const part = el("select"); for (const [k, v] of Object.entries(META.parts)) part.append(el("option", { value: k, text: v }));
  const valueBox = el("div");
  const note = el("textarea", { placeholder: "Optional: what the posting really says" });
  function renderValue() {
    valueBox.textContent = "";
    const k = part.value;
    let input;
    if (k === "degree") { input = el("select"); for (const v of ["required", "preferred", "none"]) input.append(el("option", { value: v, text: v })); }
    else if (k === "category") { input = el("select"); for (const v of META.categories) input.append(el("option", { value: v, text: v })); }
    else if (k === "commission") { input = el("select"); input.append(el("option", { value: "yes", text: "yes, pay depends on sales" }), el("option", { value: "no", text: "no, fixed pay" })); }
    else if (k === "fit") { input = el("input", { type: "number", min: "1", max: "10", value: "5" }); }
    else {
      const kind = el("select"); kind.append(el("option", { value: "should_not_flag", text: "it flagged something that isn't really required (or that I have)" }),
                                           el("option", { value: "should_flag", text: "it missed a requirement" }));
      const text = el("input", { placeholder: "which requirement, e.g. the words it flagged" });
      valueBox.append(el("label", { text: "What went wrong" }), kind, el("label", { text: "Requirement" }), text);
      valueBox.read = () => ({ kind: kind.value, text: text.value });
      return;
    }
    valueBox.append(el("label", { text: "The right answer" }), input);
    valueBox.read = () => k === "fit" ? Number(input.value) : input.value;
  }
  part.addEventListener("change", renderValue); renderValue();
  const save = el("button", { cls: "primary", text: "Save as a real test case" });
  save.addEventListener("click", async () => {
    try { const r = await api("/api/wrong", { job_id: job.id, part: part.value, correct: valueBox.read(), note: note.value });
      toast("Saved as real case #" + r.case_id + ". Run: indeed-sucks eval --real"); d.open = false; }
    catch (e) { toast("Not saved: " + e.message); }
  });
  p.append(el("label", { text: "Which part was wrong" }), part, valueBox, el("label", { text: "Note" }), note, el("div", { cls: "row" }, save));
  d.append(p);
  return d;
}

function card(job) {
  const c = el("div", { cls: "card " + job.status });
  const top = el("div", { cls: "top" });
  top.append(el("div", { cls: "title", text: job.title }));
  if (job.fit !== null) top.append(el("div", { cls: "fit", text: "fit " + job.fit + "/10" }));
  c.append(top);
  c.append(el("div", { cls: "meta", text: [job.company, job.place, "drive " + job.drive, "pay " + job.pay].join(" · ") }));
  const badges = el("div");
  if (job.new_today) badges.append(el("span", { cls: "badge", text: "new today" }));
  if (job.category) badges.append(el("span", { cls: "badge", text: "AI: " + job.category }));
  if (job.ai_status === "pending") badges.append(el("span", { cls: "badge", text: "AI check not run yet" }));
  if (job.posted) badges.append(el("span", { cls: "badge", text: "posted " + job.posted }));
  c.append(badges);
  if (job.fit_reason) c.append(el("div", { cls: "meta", text: "Fit: " + job.fit_reason }));
  const ul = el("ul", { cls: "reasons" }); for (const r of job.reasons) ul.append(el("li", { text: r })); c.append(ul);
  const row = el("div", { cls: "row" });
  if (job.url) row.append(el("a", { cls: "btn", href: job.url, target: "_blank", rel: "noopener noreferrer", text: "Open posting" }));
  for (const [action, label] of Object.entries(META.actions)) {
    const b = el("button", { text: label });
    b.addEventListener("click", async () => {
      try { const r = await api("/api/decide", { job_id: job.id, action }); c.remove(); toast(label + ": " + job.title, r.decision_id); counts(); }
      catch (e) { toast("Didn't save: " + e.message); }
    });
    row.append(b);
  }
  c.append(row);
  if (job.status !== "dropped") c.append(draftPanel(job));
  c.append(wrongPanel(job));
  return c;
}

function counts() {
  for (const s of ["keep", "borderline", "dropped"]) {
    const n = document.getElementById(s).children.length;
    const label = { keep: "Kept", borderline: "Borderline: check these", dropped: "Dropped" }[s];
    document.getElementById("h-" + s).textContent = label + " (" + n + ")";
  }
}

async function load() {
  try { META = await api("/api/jobs"); } catch (e) { document.getElementById("sub").textContent = "Couldn't load jobs: " + e.message; return; }
  for (const s of ["keep", "borderline", "dropped"]) document.getElementById(s).textContent = "";
  for (const job of META.jobs) (document.getElementById(job.status) || document.getElementById("borderline")).append(card(job));
  counts();
  document.getElementById("sub").textContent = "Jobs first seen since " + META.since + ". " + META.hidden +
    " hidden because you already applied, skipped or passed on them (or a repost of one). The tool never applies for you.";
  const n = document.getElementById("notices"); n.textContent = "";
  if (!META.facts_filled) n.append(el("div", { cls: "notice", text: "private/facts.toml is blank, so fact and pay questions will say ASK BRYAN until you fill it in." }));
  if (!META.stories_written) n.append(el("div", { cls: "notice", text: "private/stories.md is empty, so written answers can only use your resume. Write your stories there in your own words." }));
}
load();
</script>
</body>
</html>
"""
