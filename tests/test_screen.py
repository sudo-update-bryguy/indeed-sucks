from indeed_sucks.screen import check_job_type, screen_job
from indeed_sucks.verdict import Finding, combine


def job_row(**kw):
    base = dict(title="Store Associate", description="Help customers.", city=None, state=None,
                is_remote=True, pay_min=18.0, pay_max=18.0, pay_interval="hourly", pay_source="listing")  # fmt: skip
    base.update(kw)
    return base


def test_combine_lists_every_rule_that_hit():
    status, reason = combine([
        Finding("dropped", "drive time 1h12m > 55m"),
        Finding("borderline", "check the job type"),
        Finding("dropped", "open-ended pay (up to $100,000/yr)"),
    ])  # fmt: skip
    assert status == "dropped"
    assert reason == "dropped: drive time 1h12m > 55m; open-ended pay (up to $100,000/yr); check the job type"


def test_keep_reason_lists_what_passed(settings):
    v = screen_job(job_row(), settings, commute=None)
    assert (v.status, v.reason) == ("keep", "keep: remote; fixed hourly ($18/hr)")


def test_insurance_and_outside_sales_dropped_regardless_of_pay(settings):
    assert screen_job(job_row(title="Insurance Agent"), settings, None).status == "dropped"
    assert screen_job(job_row(title="Outside Sales Representative"), settings, None).status == "dropped"


def test_fixed_pay_sales_engineer_allowed(settings):
    v = screen_job(job_row(title="Sales Engineer", description="Salaried, $60,000/yr.", pay_min=None, pay_max=None), settings, None)
    assert v.status == "keep"


def test_retail_job_mentioning_sales_goals_kept(settings):
    v = screen_job(job_row(title="Assistant Store Manager", description="Drive store sales goals."), settings, None)
    assert v.status == "keep"


def test_health_insurance_benefit_does_not_drop(settings):
    v = screen_job(job_row(description="Benefits include health insurance and 401k."), settings, None)
    assert v.status == "keep"


def test_description_only_door_to_door_is_borderline(settings):
    findings = check_job_type("Brand Ambassador", "You'll go door-to-door in the area.", settings)
    assert [f.status for f in findings] == ["borderline"]


def test_location_missing_goes_borderline(settings):
    v = screen_job(job_row(is_remote=False, city=None, state="GA"), settings, commute=None)
    assert v.status == "borderline"
    assert "check location" in v.reason


def test_missing_description_goes_borderline(settings):
    v = screen_job(job_row(description=None), settings, None)
    assert v.status == "borderline"
    assert "no description to check" in v.reason
