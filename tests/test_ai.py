import json

import pytest

from indeed_sucks import ai, db
from indeed_sucks.ai import AIError, OllamaClient, interpret, keyword_precheck, quote_found
from indeed_sucks.config import load_facts
from indeed_sucks.evaluate import judge_posting, load_postings, run_eval
from indeed_sucks.screen import ai_screen, screen_unscreened
from tests.conftest import FakeResponse

FAKE_RESUME = "Made-up resume. Cashier at a grocery store for two years. Windows, Excel, POS registers."


def answer(**kw):
    base = dict(
        degree="none", degree_quote="", enrollment_required=False, enrollment_quote="",
        category="retail_store", category_quote="", hidden_commission=False, commission_quote="",
        missing_requirements=[],
    )  # fmt: skip
    base.update(kw)
    return base


def statuses(findings):
    return [f.status for f in findings]


def texts(findings):
    return " | ".join(f.text for f in findings)


# ---------------------------------------------------------------- evidence check

DESC = """**Requirements**
- Bachelor\\'s degree in Information Technology is required.
- Must be currently enrolled in a college program.
Pay is performance-based, so your earnings are up to you."""


@pytest.mark.parametrize(
    "quote, found",
    [
        ("Bachelor's degree in Information Technology is required.", True),
        ("bachelor's   DEGREE in information technology", True),  # case and spacing
        ("Bachelor’s degree in Information Technology", True),  # curly apostrophe
        ("Bachelor's degree ... is required", True),  # ellipsis skips text, in order
        ("is required ... Bachelor's degree", False),  # out of order
        ("Bachelor's degree in Computer Science is required", False),  # made up
        ("degree", False),  # too short to be evidence
        ("", False),
    ],
)
def test_quote_found(quote, found):
    assert quote_found(quote, DESC) is found


# ---------------------------------------------------------------- rules on the answer


def test_degree_required_with_real_quote_is_dropped():
    f, _ = interpret(answer(degree="required", degree_quote="Bachelor's degree in Information Technology is required"), "IT", DESC)
    assert "dropped" in statuses(f)
    assert 'degree required ("Bachelor\'s degree in Information Technology is required")' in texts(f)


def test_made_up_quote_makes_ai_unsure_not_dropped():
    f, _ = interpret(answer(degree="required", degree_quote="Bachelor's degree in Computer Science required"), "IT", DESC)
    assert "dropped" not in statuses(f)
    assert "AI unsure: degree" in texts(f)


def test_degree_required_but_quote_says_or_experience_is_unsure():
    desc = "Associate's degree or equivalent experience required."
    f, _ = interpret(answer(degree="required", degree_quote="Associate's degree or equivalent experience required."), "x", desc)
    assert statuses(f) == ["borderline"] and "AI unsure: degree" in texts(f)


def test_preferred_degree_passes():
    desc = "Bachelor's degree preferred but not required."
    f, _ = interpret(answer(degree="preferred", degree_quote="Bachelor's degree preferred"), "x", desc)
    assert statuses(f) == ["keep"]


def test_keyword_and_model_disagree_on_degree():
    f, _ = interpret(answer(degree="none"), "IT", DESC)
    assert "AI and keyword check disagree: degree" in texts(f)


def test_enrollment():
    good = answer(enrollment_required=True, enrollment_quote="Must be currently enrolled in a college program")
    assert "degree required: must be currently enrolled" in texts(interpret(good, "x", DESC)[0])
    bad = answer(enrollment_required=True, enrollment_quote="must be a full-time student")
    assert "AI unsure: enrollment_required" in texts(interpret(bad, "x", DESC)[0])
    missed = answer(enrollment_required=False, degree="required", degree_quote="Bachelor's degree in Information Technology is required")
    assert "disagree: enrollment" in texts(interpret(missed, "x", DESC)[0])


@pytest.mark.parametrize("category", ["door_to_door", "b2b_outside_sales", "insurance"])
def test_drop_categories_need_real_quotes(category):
    desc = "You will knock on doors and sell life insurance policies to local businesses in the field."
    good = answer(category=category, category_quote="knock on doors and sell life insurance policies")
    f, _ = interpret(good, "Advisor", desc)
    assert "dropped" in statuses(f) and f"category {category}" in texts(f)
    bad = answer(category=category, category_quote="door-to-door sales of insurance")
    f, _ = interpret(bad, "Advisor", desc)
    assert "dropped" not in statuses(f) and "AI unsure: category" in texts(f)


def test_keyword_and_model_disagree_on_door_to_door_and_insurance():
    desc = "Go door-to-door to sell life insurance."
    f, _ = interpret(answer(category="sales_primary"), "Rep", desc)
    assert "disagree: insurance" in texts(f) and "disagree: door-to-door" in texts(f)


def test_hidden_commission_is_borderline_with_quote():
    f, _ = interpret(answer(hidden_commission=True, commission_quote="Pay is performance-based, so your earnings are up to you"), "x", DESC)
    assert "borderline" in statuses(f) and "dropped" not in statuses(f)
    assert 'possible commission ("Pay is performance-based' in texts(f)
    f, _ = interpret(answer(hidden_commission=True, commission_quote="paid per sale"), "x", DESC)
    assert "AI unsure: hidden_commission" in texts(f)


def test_missing_requirements():
    desc = "CompTIA A+ certification required. A forklift license is a plus."
    f, summary = interpret(answer(category="tech_support_it", missing_requirements=[
        {"requirement": "CompTIA A+ certification", "quote": "CompTIA A+ certification required."},
        {"requirement": "Forklift license", "quote": "A forklift license is a plus."},  # preferred: ignored
        {"requirement": "Cisco CCNA certification", "quote": "CCNA certification required"},  # not in posting
    ]), "Help Desk", desc)  # fmt: skip
    assert 'requires CompTIA A+ certification ("CompTIA A+ certification required.")' in texts(f)
    assert "Forklift" not in texts(f)
    assert "AI unsure: missing_requirements (Cisco CCNA certification)" in texts(f)
    assert "missing: CompTIA A+ certification" in summary


def test_sales_primary_with_fixed_pay_is_kept():
    f, _ = interpret(answer(category="sales_primary"), "Sales Engineer", "Salaried at $60,000/yr. Demo our software.")
    assert statuses(f) == ["keep"]


def test_retail_store_with_sales_targets_is_kept():
    f, _ = interpret(answer(category="retail_store"), "Store Manager", "Lead the team to hit monthly sales targets.")
    assert statuses(f) == ["keep"]


def test_bad_values_are_unsure():
    f, _ = interpret({"degree": "maybe", "category": "astronaut"}, "x", "text")
    assert "AI unsure: degree" in texts(f) and "AI unsure: category" in texts(f)


@pytest.mark.parametrize(
    "text, field",
    [
        ("Provides 360-degree support to the store", None),
        ("A high degree of accuracy", None),
        ("Enroll in benefits on day one", None),
        ("Health insurance, dental and vision", None),
        ("Bachelor's degree required", "degree"),
        ("Associate degree preferred", "degree"),
        ("must be currently enrolled", "enrolled"),
        ("licensed insurance agent", "insurance"),
        ("knocking on doors", "door_to_door"),
    ],
)
def test_keyword_precheck(text, field):
    hits = keyword_precheck("Job", text)
    found = {k for k in ("degree", "enrolled", "insurance", "door_to_door") if getattr(hits, k)}
    assert found == ({field} if field else set())


# ---------------------------------------------------------------- fixtures with perfect answers

PERFECT = {
    "bachelors_required": answer(category="tech_support_it", degree="required",
        degree_quote="Bachelor's degree in Information Technology or a related field is required."),
    "bachelors_preferred": answer(category="customer_service", degree="preferred",
        degree_quote="Bachelor's degree preferred but not required."),
    "associates_or_equivalent": answer(category="tech_support_it", degree="preferred",
        degree_quote="Associate's degree or equivalent experience."),
    "must_be_enrolled": answer(category="tech_support_it", enrollment_required=True,
        enrollment_quote="Must be currently enrolled in an accredited college or university program."),
    "insurance_agent": answer(category="insurance", category_quote="choose the right life and health insurance policies"),
    "door_to_door": answer(category="door_to_door", category_quote="go door-to-door in residential neighborhoods"),
    "performance_based_no_pay": answer(category="sales_primary", hidden_commission=True,
        commission_quote="Pay is performance-based, so your earnings are up to you."),
    "store_manager_sales_targets": answer(category="retail_store"),
    "help_desk_comptia": answer(category="tech_support_it", missing_requirements=[
        {"requirement": "CompTIA A+ certification", "quote": "CompTIA A+ certification required."}]),
    "plain_cashier": answer(category="retail_store"),
    # The model lists the general computer lines anyway; the code guard must ignore them.
    "general_computer_experience": answer(category="retail_store", missing_requirements=[
        {"requirement": "6 months experience using a computer",
         "quote": "6 Months Experience using a computer, including inputting, accessing, modifying, or outputting information"},
        {"requirement": "6 months experience using common retail technology",
         "quote": "6 Months Experience using common retail technology, such as smart phones and tablets"}]),
}  # fmt: skip


def test_every_fixture_has_a_perfect_answer():
    assert {p["id"] for p in load_postings()} == set(PERFECT)


@pytest.mark.parametrize("posting", load_postings(), ids=lambda p: p["id"])
def test_rules_give_expected_status_for_perfect_answers(posting, settings):
    status, reason, checks = judge_posting(posting, PERFECT[posting["id"]], settings)
    assert all(passed for _, passed, _ in checks), (reason, checks)


class FakeOllama:
    def __init__(self, answers=None, fail=False):
        self.answers, self.fail, self.prompts = answers or {}, fail, []

    def screen(self, prompt):
        self.prompts.append(prompt)
        if self.fail:
            raise AIError("boom")
        for title, ans in self.answers.items():
            if f"Title: {title}\n" in prompt:
                return ans, 0.01
        return answer(), 0.01


def test_eval_scores_a_perfect_model(settings):
    by_title = {p["title"]: PERFECT[p["id"]] for p in load_postings()}
    report = run_eval(settings, FakeOllama(by_title), FAKE_RESUME, {}, progress=lambda line: None)
    assert report.passed_checks == report.total_checks and report.passed_postings == len(PERFECT)


def test_eval_reports_wrong_answers(settings):
    lines = []
    report = run_eval(settings, FakeOllama(), FAKE_RESUME, {}, progress=lines.append)  # says "none" to everything
    assert report.passed_postings < len(PERFECT)
    assert any("wrong degree" in line for line in lines)


# ---------------------------------------------------------------- Ollama client


class PostSession:
    def __init__(self, reply):
        self.reply, self.bodies, self.headers = reply, [], {}

    def post(self, url, json=None, timeout=None):
        self.bodies.append(json)
        return self.reply

    def get(self, url, timeout=None):
        return FakeResponse({"models": [{"name": "qwen2.5:7b"}]})


def test_client_asks_for_json_at_temperature_zero():
    reply = FakeResponse({"message": {"content": json.dumps(answer())}})
    session = PostSession(reply)
    client = OllamaClient("http://localhost:11434/", "qwen2.5:7b", num_ctx=8192, session=session)
    client.check()
    got, _ = client.screen("POSTING ...")
    body = session.bodies[0]
    assert got["category"] == "retail_store"
    assert body["format"] == ai.SCHEMA and body["stream"] is False
    assert body["options"]["temperature"] == 0 and body["options"]["num_ctx"] == 8192


def test_client_errors():
    bad_json = OllamaClient("http://x", "m", session=PostSession(FakeResponse({"message": {"content": "not json"}})))
    with pytest.raises(AIError, match="valid JSON"):
        bad_json.screen("p")
    missing_model = OllamaClient("http://x", "llama9:70b", session=PostSession(None))
    with pytest.raises(AIError, match="isn't installed"):
        missing_model.check()


# ---------------------------------------------------------------- caching in the database


def _store_job(conn, settings, title="Cashier", description="Ring up customers. Pay: $15/hr."):
    from indeed_sucks.normalize import Job

    job = Job(site="indeed", title=title, company="Acme", city=None, state=None, is_remote=True,
              pay_min=15, pay_max=15, pay_interval="hourly", pay_source="listing", posted_date="2026-11-27",
              url=f"https://e.com/{title}", description=description, site_job_id=f"in-{title}")  # fmt: skip
    db.add_job(conn, job)
    screen_unscreened(conn, settings, commute=None)


def test_answers_cached_and_never_asked_twice(tmp_path, settings):
    conn = db.connect(tmp_path / "jobs.db")
    _store_job(conn, settings)
    model = FakeOllama()
    first = ai_screen(conn, settings, model, FAKE_RESUME, {})
    assert (first.asked, first.from_cache) == (1, 0)
    assert ai_screen(conn, settings, model, FAKE_RESUME, {}).asked == 0  # nothing to do
    # Rules re-run (screen --again): the cached answer is re-used, no model call.
    conn.execute("UPDATE jobs SET screened_at = NULL")
    screen_unscreened(conn, settings, commute=None)
    again = ai_screen(conn, settings, model, FAKE_RESUME, {})
    assert (again.asked, again.from_cache) == (0, 1)
    assert len(model.prompts) == 1
    # A changed resume means the model is asked again.
    assert ai_screen(conn, settings, model, FAKE_RESUME + " New job.", {}).asked == 1
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["status"] == "keep" and row["ai_status"] == "done" and "retail_store" in row["ai_summary"]


def test_jobs_dropped_by_rules_skip_the_ai(tmp_path, settings):
    conn = db.connect(tmp_path / "jobs.db")
    _store_job(conn, settings, title="Insurance Agent")
    model = FakeOllama()
    assert ai_screen(conn, settings, model, FAKE_RESUME, {}).asked == 0
    assert conn.execute("SELECT ai_status FROM jobs").fetchone()[0] == "skipped"


def test_ai_findings_join_rule_findings(tmp_path, settings):
    conn = db.connect(tmp_path / "jobs.db")
    _store_job(conn, settings, title="IT Tech", description="Bachelor's degree required. Pay: $15/hr.")
    model = FakeOllama({"IT Tech": answer(degree="required", degree_quote="Bachelor's degree required")})
    ai_screen(conn, settings, model, FAKE_RESUME, {})
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["status"] == "dropped"
    assert row["reason"] == 'dropped: degree required ("Bachelor\'s degree required")'


def test_failures_go_borderline_and_are_retried(tmp_path, settings):
    conn = db.connect(tmp_path / "jobs.db")
    _store_job(conn, settings)
    run = ai_screen(conn, settings, FakeOllama(fail=True), FAKE_RESUME, {})
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert run.failed == 1 and row["status"] == "borderline" and row["ai_status"] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM ai_screens").fetchone()[0] == 0  # failures aren't cached
    assert ai_screen(conn, settings, FakeOllama(), FAKE_RESUME, {}).asked == 1


def test_prompt_contains_resume_and_only_filled_facts(tmp_path):
    path = tmp_path / "facts.toml"
    path.write_text('has_valid_drivers_license = true\navailable_nights = ""\n')
    facts = load_facts(path)
    assert facts == {"has_valid_drivers_license": True}
    prompt = ai.build_prompt("Cashier", "Acme", "desc", FAKE_RESUME, facts)
    assert FAKE_RESUME in prompt and "has valid drivers license: True" in prompt
    assert "available nights" not in prompt


@pytest.mark.parametrize(
    "requirement, counts",
    [
        ("CompTIA A+ certification", True),
        ("Georgia Life and Health insurance license", True),
        ("Valid driver's license", True),
        ("Forklift certification", True),
        ("CDL Class A", True),
        ("3+ years of retail management experience", True),
        ("2 years of help desk experience", True),
        ("Two years as a pharmacy technician", True),
        ("6 months experience using a computer, including inputting, accessing, modifying, or outputting information", False),
        ("6 months experience using common retail technology, such as smart phones and tablets", False),
        ("2 years of customer service experience", False),
        ("1 year of work experience", False),
        ("Able to lift 50 pounds", False),
        ("Clear communication and patience", False),
        ("Comfortable using Windows", False),
        ("Salesforce", False),  # software without a certification doesn't count
        ("door-to-door sales experience", False),  # no number of years
        ("Bachelor's degree in IT", False),  # degrees belong to the degree field
    ],
)
def test_requirement_counts(requirement, counts):
    from indeed_sucks.ai import requirement_counts

    assert requirement_counts(requirement) is counts


def test_soft_skill_missing_requirement_ignored():
    desc = "Clear communication and patience. Comfortable using Windows."
    f, summary = interpret(answer(missing_requirements=[
        {"requirement": "Clear communication and patience", "quote": "Clear communication and patience"},
        {"requirement": "Comfortable using Windows", "quote": "Comfortable using Windows"},
    ]), "Tech", desc)  # fmt: skip
    assert statuses(f) == ["keep"] and "missing: none" in summary


def test_keyword_and_model_disagree_on_commission():
    desc = "Pay is performance-based, so your earnings are up to you."
    f, _ = interpret(answer(hidden_commission=False), "Specialist", desc)
    assert "AI and keyword check disagree: commission" in texts(f)


def test_lowes_computer_lines_are_not_flagged():
    posting = next(p for p in load_postings() if p["id"] == "general_computer_experience")
    f, summary = interpret(PERFECT["general_computer_experience"], posting["title"], posting["description"])
    assert statuses(f) == ["keep"] and "missing: none" in summary
