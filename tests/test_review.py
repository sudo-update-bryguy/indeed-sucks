import json
import threading
from datetime import date

import pytest
import requests

from indeed_sucks import answers, db, rank, realcases, tracker
from indeed_sucks.ai import AIError
from indeed_sucks.answers import ASK, AnswerBank, classify, draft_answers, fact_answer, pay_answer
from indeed_sucks.normalize import Job
from indeed_sucks.review import App, ReviewServer
from indeed_sucks.stories import load_stories

FAKE_RESUME = "Made-up resume. Cashier at Hilltop Grocery for two years. Trained 3 new cashiers. POS registers."
TODAY = date(2026, 11, 28)
BANNED = ["passionate", "thrilled", "leverage", "dynamic", "fast-paced environment", "I believe I would be a great fit"]


class FakeChat:
    """Stands in for OllamaClient.chat_json. `replies` is a list of dicts (or
    exceptions) handed out in order."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def chat_json(self, system, prompt, schema, num_predict=700):
        self.calls.append((system, prompt))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply, 0.01


def job_row(**kw):
    base = dict(id=1, title="Cashier", company="Hilltop Grocery", description="Ring up customers. Pay: $15/hr.",
                pay_min=15.0, pay_max=15.0, pay_interval="hourly", pay_source="listing")  # fmt: skip
    base.update(kw)
    return base


# ---------------------------------------------------------------- stories


def test_stories_skip_empty_sections_and_comments(tmp_path):
    path = tmp_path / "stories.md"
    path.write_text("# My stories\nIntro text.\n\n## Teamwork\n<!-- hint -->\n\n## Handling an upset customer\nA customer at the register was upset.\n")
    assert load_stories(path) == {"Handling an upset customer": "A customer at the register was upset."}


def test_stories_template_is_blank():
    from indeed_sucks.config import EXAMPLE_STORIES_PATH

    assert load_stories(EXAMPLE_STORIES_PATH) == {}
    headings = [line for line in EXAMPLE_STORIES_PATH.read_text().splitlines() if line.startswith("## ")]
    assert len(headings) == 6


# ---------------------------------------------------------------- facts and pay


@pytest.mark.parametrize(
    "question, kind",
    [
        ("Do you have reliable transportation?", "fact"),
        ("Are you able to lift 50 lbs?", "fact"),
        ("Can you work weekends?", "fact"),
        ("Are you willing to submit to a background check?", "fact"),
        ("Will you take a drug test?", "fact"),
        ("When can you start?", "fact"),
        ("Are you legally authorized to work in the United States?", "fact"),
        ("Will you now or in the future require sponsorship?", "fact"),
        ("What is your desired pay?", "pay"),
        ("What are your salary expectations?", "pay"),
        ("Tell us about a time you helped an upset customer.", "written"),
        ("Why do you want to work here?", "written"),
    ],
)
def test_classify(question, kind):
    assert classify(question)[0] == kind


def test_facts_answered_without_ai():
    facts = {"has_reliable_transportation": True, "available_weekends": False, "earliest_start_date": "two weeks after an offer"}
    assert fact_answer("Reliable transportation?", "has_reliable_transportation", "x", facts).answer == "Yes"
    assert fact_answer("Weekends?", "available_weekends", "x", facts).answer == "No"
    assert fact_answer("Start?", "earliest_start_date", "x", facts).answer == "two weeks after an offer"


def test_blank_or_missing_fact_asks_bryan():
    blank = fact_answer("Do you have a valid driver's license?", "has_valid_drivers_license", "valid driver's license", {})
    assert blank.kind == "ask" and blank.answer.startswith(ASK) and "has_valid_drivers_license" in blank.answer
    age = draft_answers("Are you at least 18 years old?", job_row(), facts={}, resume="", stories={},
                        bank=AnswerBank(_tmp_bank()), client=FakeChat(), banned=[], max_hourly_range_percent=30, limit=1000)  # fmt: skip
    assert age[0]["answer"].startswith(ASK)


def test_lifting_more_than_the_facts_cover_asks():
    facts = {"can_lift_50_lbs": True}
    assert fact_answer("Can you lift 25 lbs?", "can_lift_50_lbs", "lifting", facts).answer == "Yes"
    assert fact_answer("Can you lift 75 pounds?", "can_lift_50_lbs", "lifting", facts).kind == "ask"


def test_two_facts_in_one_question():
    out = answers.facts_answer("Nights and weekends?", classify("Can you work nights and weekends?")[1],
                               {"available_weekends": True, "available_nights": False})  # fmt: skip
    assert out.answer == "Weekend availability: Yes. Night availability: No."


@pytest.mark.parametrize(
    "pay, facts, expected",
    [
        (dict(pay_min=18.0, pay_max=18.0, pay_interval="hourly", pay_source="listing"), {}, "$18/hr"),  # fixed rate
        (dict(pay_min=16.0, pay_max=18.0, pay_interval="hourly", pay_source="listing"), {}, "$18/hr"),  # top of narrow range
        (dict(pay_min=52000.0, pay_max=52000.0, pay_interval="yearly", pay_source="listing"), {}, "$52,000/yr"),
        (dict(pay_min=None, pay_max=None, pay_interval=None, pay_source=None), {"desired_pay": "$17/hour"}, "$17/hour"),
        (dict(pay_min=14.0, pay_max=22.0, pay_interval="hourly", pay_source="listing"), {"desired_pay": "$17/hour"}, "$17/hour"),
        (dict(pay_min=14.0, pay_max=20.0, pay_interval="hourly", pay_source="estimated"), {"desired_pay": "$17/hour"}, "$17/hour"),
    ],
)
def test_pay_answers(pay, facts, expected):
    job = job_row(description="Friendly store.", **pay)
    assert pay_answer("What is your desired pay?", job, facts, 30).answer == expected


def test_pay_from_description_when_fields_empty():
    job = job_row(description="Starting wage: $16.50 per hour", pay_min=None, pay_max=None, pay_interval=None, pay_source=None)
    assert pay_answer("Desired pay?", job, {}, 30).answer == "$16.50/hr"


def test_no_pay_and_no_desired_pay_asks():
    job = job_row(description="Friendly store.", pay_min=None, pay_max=None, pay_interval=None, pay_source=None)
    assert pay_answer("Desired pay?", job, {}, 30).answer.startswith(ASK)


# ---------------------------------------------------------------- written drafts


def _tmp_bank():
    import tempfile
    from pathlib import Path

    return Path(tempfile.mkdtemp()) / "bank.json"


def draft(question, client, bank=None, stories=None):
    return draft_answers(question, job_row(), facts={}, resume=FAKE_RESUME, stories=stories or {},
                         bank=bank or AnswerBank(_tmp_bank()), client=client, banned=BANNED,
                         max_hourly_range_percent=30, limit=1000)[0]  # fmt: skip


def test_written_draft_uses_resume_and_has_no_warnings():
    client = FakeChat({"answer": "I worked the register at Hilltop Grocery for two years. I trained 3 new cashiers.", "ask_bryan": ""})
    a = draft("Tell us about your experience.", client)
    assert a["kind"] == "draft" and a["warnings"] == []
    system, prompt = client.calls[0]
    assert FAKE_RESUME in prompt and "Tell us about your experience." in prompt
    assert "Never invent" in system and "thrilled" in system


def test_banned_phrase_gets_one_retry():
    client = FakeChat(
        {"answer": "I am passionate about retail. I ran the register.", "ask_bryan": ""},
        {"answer": "I ran the register at Hilltop Grocery. Customers came back to my line.", "ask_bryan": ""},
    )
    a = draft("Why retail?", client)
    assert len(client.calls) == 2 and "passionate" not in a["answer"] and a["warnings"] == []


def test_banned_phrase_that_survives_is_flagged():
    reply = {"answer": "I thrive in a fast-paced environment. I ran the register.", "ask_bryan": ""}
    a = draft("Why retail?", FakeChat(reply, reply))
    assert any("banned phrase" in w for w in a["warnings"])


def test_em_dashes_removed():
    a = draft("Experience?", FakeChat({"answer": "I ran the register — and stocked shelves. It went well.", "ask_bryan": ""}))
    assert "—" not in a["answer"] and a["answer"].startswith("I ran the register, and stocked shelves.")


def test_made_up_numbers_flagged():
    a = draft("Experience?", FakeChat({"answer": "I helped 500 customers a day. I trained 3 new cashiers.", "ask_bryan": ""}))
    assert any("500" in w for w in a["warnings"]) and not any("number 3 " in w for w in a["warnings"])


def test_missing_info_becomes_ask_bryan():
    a = draft("What experience do you have managing a budget?", FakeChat({"answer": "", "ask_bryan": "no budget experience in your files"}))
    assert a["kind"] == "ask" and a["answer"] == f"{ASK}no budget experience in your files"


def test_ai_failure_becomes_ask_bryan():
    a = draft("Why us?", FakeChat(AIError("Ollama down")))
    assert a["answer"].startswith(ASK) and "Ollama down" in a["answer"]


def test_saved_answer_offered_before_a_new_draft(tmp_path):
    bank = AnswerBank(tmp_path / "bank.json")
    bank.save("Tell us about a time you helped an upset customer.", "My saved answer.", "Cashier", "Acme")
    client = FakeChat()  # no replies: the model must not be called
    a = draft("Describe a time you helped an upset customer", client, bank=AnswerBank(tmp_path / "bank.json"))
    assert a["kind"] == "saved" and a["answer"] == "My saved answer." and client.calls == []
    other = FakeChat({"answer": "I like the store. It is close to home.", "ask_bryan": ""})
    assert draft("What is your favorite color?", other, bank=AnswerBank(tmp_path / "bank.json"))["kind"] == "draft"


def test_saving_the_same_question_replaces_it(tmp_path):
    bank = AnswerBank(tmp_path / "bank.json")
    bank.save("Why do you want this job?", "first")
    bank.save("why do you want this job", "second")
    assert [e["answer"] for e in AnswerBank(tmp_path / "bank.json").entries] == ["second"]


# ---------------------------------------------------------------- ranking


@pytest.mark.parametrize("fit", [0, 11, "8", None, True, 7.5])
def test_bad_fit_scores_rejected(fit):
    with pytest.raises(AIError):
        rank.parse_fit({"fit": fit, "reason": "x"})


def test_fit_reason_is_one_sentence():
    assert rank.parse_fit({"fit": 8.0, "reason": "Two years on a register. Also more."}) == (8, "Two years on a register.")


def _db(tmp_path, settings, jobs):
    conn = db.connect(tmp_path / "jobs.db")
    for n, (title, status, minutes, extra) in enumerate(jobs, 1):
        conn.execute(
            """INSERT INTO jobs (site, title, company, city, state, is_remote, pay_min, pay_max, pay_interval,
                   pay_source, posted_date, url, description, norm_company, loc_key, first_seen, screened_at,
                   status, reason, drive_minutes, pay_display, ai_status, ai_summary)
               VALUES ('indeed', ?, ?, 'Ellijay', 'GA', 0, 15, 15, 'hourly', 'listing', '2026-11-27', ?, ?, ?,
                   'ellijay|ga', '2026-11-28T10:00:00', '2026-11-28T10:00:00', ?, ?, ?, '$15/hr', 'done',
                   'retail_store; degree none; enrollment no; hidden commission no; missing: none')""",
            (title, extra.get("company", f"Co {n}"), f"https://www.indeed.com/viewjob?jk={n}", "Ring up customers.",
             extra.get("company", f"co {n}").lower(), status, f"{status}: drive time {minutes}m", minutes),
        )  # fmt: skip
    conn.commit()
    return conn


def test_rank_kept_caches_and_skips_failures(tmp_path, settings):
    conn = _db(tmp_path, settings, [("A", "keep", 20, {}), ("B", "keep", 30, {}), ("C", "dropped", 10, {})])
    client = FakeChat({"fit": 7, "reason": "Cashier work."}, AIError("boom"))
    assert len(rank.rank_kept(conn, settings, client, FAKE_RESUME)) == 1
    assert rank.fits(conn, settings, FAKE_RESUME) == {1: (7, "Cashier work.")}
    retry = FakeChat({"fit": 5, "reason": "Some overlap."})
    rank.rank_kept(conn, settings, retry, FAKE_RESUME)  # only job 2 is asked again
    assert len(retry.calls) == 1 and rank.fits(conn, settings, FAKE_RESUME)[2] == (5, "Some overlap.")


# ---------------------------------------------------------------- tracker, page data


def app_for(tmp_path, settings, conn_jobs, client=None):
    _db(tmp_path, settings, conn_jobs)
    return App(settings, tmp_path / "jobs.db", resume=FAKE_RESUME, facts={}, client=client or FakeChat(),
               stories_path=tmp_path / "stories.md", bank_path=tmp_path / "bank.json",
               cases_path=tmp_path / "cases.json", today=TODAY)  # fmt: skip


def test_page_sorts_by_fit_then_drive(tmp_path, settings):
    app = app_for(tmp_path, settings, [("Far", "keep", 50, {}), ("Near", "keep", 20, {}), ("Best", "keep", 60, {}),
                                       ("Check", "borderline", 5, {}), ("No", "dropped", 1, {})])  # fmt: skip
    conn = db.connect(tmp_path / "jobs.db")
    key = rank.fit_key(settings.ai_model, FAKE_RESUME)
    for job_id, fit in [(1, 6), (2, 6), (3, 9)]:
        conn.execute("INSERT INTO ai_fits VALUES (?, ?, ?, 'r', 1, 'now')", (job_id, key, fit))
    conn.commit()
    titles = [j["title"] for j in app.jobs()["jobs"]]
    assert titles == ["Best", "Near", "Far", "Check", "No"]


def test_decided_jobs_and_reposts_are_hidden(tmp_path, settings):
    app = app_for(tmp_path, settings, [("Cashier", "keep", 20, {"company": "Hilltop"}), ("Stocker", "keep", 20, {})])
    decision = app.decide(1, "applied")["decision_id"]
    assert [j["title"] for j in app.jobs()["jobs"]] == ["Stocker"]
    # A repost of the same job (same company, similar title, same town) found by a later
    # fetch is merged into the original by the duplicate check, so it stays hidden.
    conn = db.connect(tmp_path / "jobs.db")
    repost = Job(site="indeed", title="Cashier - Part Time", company="Hilltop, Inc.", city="Ellijay", state="GA",
                 is_remote=False, pay_min=None, pay_max=None, pay_interval=None, pay_source=None,
                 posted_date="2026-11-28", url="https://www.indeed.com/viewjob?jk=new", description="x",
                 site_job_id="in-new")  # fmt: skip
    assert db.add_job(conn, repost) == "duplicate"
    # Even if one got in as its own row, the page hides it (second line of defense).
    conn.execute(
        """INSERT INTO jobs (site, title, company, city, state, is_remote, url, norm_company, loc_key,
               first_seen, screened_at, status, reason, ai_status)
           VALUES ('indeed', 'Cashier (Part Time)', 'Hilltop LLC', 'Ellijay', 'GA', 0, 'https://x/3', 'other',
               'other', '2026-11-28T11:00:00', '2026-11-28T11:00:00', 'keep', 'keep: x', 'done')"""
    )
    conn.commit()
    data = app.jobs()
    assert [j["title"] for j in data["jobs"]] == ["Stocker"] and data["hidden"] == 2
    app.undo(decision)
    assert len(app.jobs()["jobs"]) == 3
    with pytest.raises(ValueError):
        app.decide(2, "delete everything")


def test_applied_list(tmp_path, settings):
    app = app_for(tmp_path, settings, [("Cashier", "keep", 20, {}), ("Stocker", "keep", 20, {})])
    app.decide(1, "applied")
    app.decide(2, "skip")
    rows = tracker.applied(db.connect(tmp_path / "jobs.db"))
    assert [r["title"] for r in rows] == ["Cashier"] and rows[0]["decided_at"]


def test_save_answer_refuses_ask_bryan_text(tmp_path, settings):
    app = app_for(tmp_path, settings, [("Cashier", "keep", 20, {})])
    with pytest.raises(ValueError):
        app.save_answer(1, "Why us?", f"{ASK}something")
    app.save_answer(1, "Why us?", "It's close to home.")
    assert json.loads((tmp_path / "bank.json").read_text())[0]["answer"] == "It's close to home."


# ---------------------------------------------------------------- real cases


def test_wrong_report_saves_a_case_with_what_the_ai_said(tmp_path, settings):
    app = app_for(tmp_path, settings, [("Cashier", "keep", 20, {})])
    conn = db.connect(tmp_path / "jobs.db")
    conn.execute("INSERT INTO ai_screens VALUES (1, 'k', 'm', ?, 1, 'now')", (json.dumps({"degree": "required"}),))
    conn.commit()
    app.report_wrong(1, "degree", "none", "It says diploma, not degree")
    case = json.loads((tmp_path / "cases.json").read_text())[0]
    assert (case["part"], case["ai_said"], case["correct"], case["title"]) == ("degree", "required", "none", "Cashier")
    with pytest.raises(ValueError):
        app.report_wrong(1, "degree", "maybe")
    with pytest.raises(ValueError):
        app.report_wrong(1, "fit", 42)


def test_eval_real_scores_cases(settings):
    cases = [
        {"id": 1, "part": "degree", "correct": "none", "title": "Cashier", "company": "A", "description": "High school diploma."},
        {"id": 2, "part": "fit", "correct": 8, "title": "Cashier", "company": "A", "description": "Ring up customers."},
        {"id": 3, "part": "missing_requirement", "correct": {"kind": "should_not_flag", "text": "computer"},
         "title": "Associate", "company": "A", "description": "6 Months Experience using a computer"},
    ]  # fmt: skip

    class Model(FakeChat):
        def screen(self, prompt):
            return {"degree": "required", "missing_requirements": []}, 0.01

    report = realcases.run_real(settings, Model({"fit": 7, "reason": "Close."}), FAKE_RESUME, {}, progress=lambda line: None, cases=cases)
    assert (report.right, report.total) == (2, 3)  # degree wrong; fit within 1; nothing flagged
    assert report.by_part == {"degree": [0, 1], "fit": [1, 1], "missing_requirement": [1, 1]}


# ---------------------------------------------------------------- the HTTP server (127.0.0.1 only)


@pytest.fixture
def server(tmp_path, settings):
    app = app_for(tmp_path, settings, [("Cashier", "keep", 20, {})])
    srv = ReviewServer(app, 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_server_binds_to_localhost_only(server):
    assert server.server_address[0] == "127.0.0.1"


def test_page_and_api_need_the_token_and_right_host(server):
    page = requests.get(server.url, timeout=5)
    assert page.status_code == 200 and server.token in page.text
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]
    assert requests.get(server.url + "api/jobs", timeout=5).status_code == 403  # no token
    headers = {"X-Review-Token": server.token}
    assert requests.get(server.url + "api/jobs", headers=headers, timeout=5).json()["jobs"][0]["title"] == "Cashier"
    evil = {**headers, "Host": "evil.example:80"}
    assert requests.get(server.url + "api/jobs", headers=evil, timeout=5).status_code == 403  # DNS rebinding
    no_token = requests.post(server.url + "api/decide", json={"job_id": 1, "action": "applied"}, timeout=5)
    assert no_token.status_code == 403


def test_post_actions(server):
    headers = {"X-Review-Token": server.token}
    r = requests.post(server.url + "api/decide", json={"job_id": 1, "action": "applied"}, headers=headers, timeout=5)
    assert r.status_code == 200 and r.json()["decision_id"]
    bad = requests.post(server.url + "api/decide", json={"job_id": 1, "action": "nope"}, headers=headers, timeout=5)
    assert bad.status_code == 400 and "unknown action" in bad.json()["error"]


@pytest.mark.parametrize(
    "question, topic",
    [
        ("Tell us about a time you helped an upset customer.", "Handling an upset customer"),
        ("Describe a time you went above and beyond for a customer.", "Going above and beyond for a customer"),
        ("Have you ever trained a new employee?", "Leadership or training others"),
        ("Give an example of working on a team.", "Teamwork"),
        ("Tell me about a time you had to learn something quickly.", "A time I learned something fast"),
        ("Why do you want to work at our store?", "Why I want this kind of job"),
        ("Tell us about a time you solved a problem.", "a story that fits this question"),
        ("What experience do you have with inventory?", None),
    ],
)
def test_story_topics(question, topic):
    assert answers.story_for(question, {})[0] == topic


def test_story_question_without_a_story_never_calls_the_model():
    client = FakeChat()  # no replies: calling the model would fail the test
    a = draft("Tell us about a time you helped an upset customer.", client)
    assert a["kind"] == "ask" and 'write your "Handling an upset customer" story' in a["answer"] and client.calls == []
    why = draft("Why do you want to work at Lowe's?", client)
    assert why["kind"] == "ask" and client.calls == []


def test_story_question_uses_bryans_story():
    story = "A customer at the pickup counter was missing an item. I called the store and found it."
    client = FakeChat({"answer": "A customer at pickup was missing an item. I called the store and found it.", "ask_bryan": ""})
    a = draft("Tell us about a time you helped an upset customer.", client, stories={"Handling an upset customer": story})
    assert a["kind"] == "draft"
    system, prompt = client.calls[0]
    assert "BASE THE ANSWER ON THIS STORY" in prompt and story in prompt
    assert "Never describe a specific event" in system


def test_plain_question_can_use_the_resume():
    client = FakeChat({"answer": "I tracked inventory in the store's ERP system at Hilltop Grocery. I also stocked shelves.", "ask_bryan": ""})
    assert draft("What experience do you have with inventory?", client)["kind"] == "draft"
