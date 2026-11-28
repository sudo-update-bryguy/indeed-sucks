import pytest

from indeed_sucks.pay import (
    NO_PAY_TAG,
    check_pay,
    find_commission_language,
    parse_description_pay,
)

KEYWORDS = [
    "commission", "commission-only", "OTE", "on-target earnings", "uncapped",
    "unlimited earning potential", "earn up to", "base plus commission",
]  # fmt: skip


def run(description=None, pay_min=None, pay_max=None, interval=None, source=None, title="Store Associate"):
    return check_pay(
        title, description, pay_min, pay_max, interval, source,
        commission_keywords=KEYWORDS,
        commission_ignore_phrases=["joint commission"],
        max_hourly_range_percent=30,
    )  # fmt: skip


def status(result):
    order = {"keep": 0, "borderline": 1, "dropped": 2}
    return max((f.status for f in result.findings), key=order.__getitem__)


def text(result):
    return " | ".join(f.text for f in result.findings)


# The exact cases from the spec, written in the description (how Google and
# most LinkedIn listings carry pay).
@pytest.mark.parametrize(
    "description, expected, reason",
    [
        ("From $18/hr", "dropped", "open-ended pay (from $18/hr)"),
        ("Up to $100,000/yr", "dropped", "open-ended pay (up to $100,000/yr)"),
        ("$44,000 - $58,000", "dropped", "pay range ($44,000 - $58,000/yr)"),
        ("$18/hr", "keep", "fixed hourly ($18/hr)"),
        ("$52,000/yr", "keep", "fixed salary ($52,000/yr)"),
        ("$16 - $18/hr", "keep", "narrow hourly range ($16 - $18/hr)"),
        ("$18 - $40/hr", "dropped", "wide hourly range ($18 - $40/hr)"),
    ],
)
def test_spec_cases_in_description(description, expected, reason):
    result = run(f"Great team. Pay: {description}. Apply today.")
    assert status(result) == expected
    assert reason in text(result)


# The same cases arriving as structured pay fields from the job board.
@pytest.mark.parametrize(
    "pay_min, pay_max, interval, expected, reason",
    [
        (18, None, "hourly", "dropped", "open-ended pay (from $18/hr)"),
        (None, 100000, "yearly", "dropped", "open-ended pay (up to $100,000/yr)"),
        (44000, 58000, "yearly", "dropped", "pay range ($44,000 - $58,000/yr)"),
        (18, 18, "hourly", "keep", "fixed hourly ($18/hr)"),
        (52000, 52000, "yearly", "keep", "fixed salary ($52,000/yr)"),
        (16, 18, "hourly", "keep", "narrow hourly range ($16 - $18/hr)"),
        (18, 40, "hourly", "dropped", "wide hourly range ($18 - $40/hr)"),
    ],
)
def test_spec_cases_in_listing_fields(pay_min, pay_max, interval, expected, reason):
    result = run("No pay mentioned here.", pay_min, pay_max, interval, "listing")
    assert status(result) == expected
    assert reason in text(result)


def test_no_pay_listed_passes_with_tag():
    result = run("Friendly store, flexible hours.")
    assert status(result) == "keep"
    assert result.tags == [NO_PAY_TAG]
    assert result.display == "-"


def test_fixed_pay_plus_uncapped_commission_is_dropped():
    result = run("Earn $18/hr plus uncapped commission!", 18, 18, "hourly", "listing")
    assert status(result) == "dropped"
    assert "commission language" in text(result)
    assert "'uncapped'" in text(result)


def test_commission_language_wins_over_good_pay_field():
    result = run("Base plus commission structure.", 52000, 52000, "yearly", "listing")
    assert status(result) == "dropped"
    assert "commission language ('base plus commission')" in text(result)


def test_commission_in_title_counts():
    result = run("Fixed $18/hr", title="Commission-Only Sales Rep")
    assert status(result) == "dropped"


def test_hourly_range_limit_is_inclusive_and_configurable():
    # $20 -> $26 is exactly 30% above the min: passes.
    assert status(run(None, 20, 26, "hourly", "listing")) == "keep"
    assert status(run(None, 20, 26.5, "hourly", "listing")) == "dropped"
    strict = check_pay("x", None, 16, 18, "hourly", "listing", commission_keywords=[], max_hourly_range_percent=10)
    assert strict.findings[-1].text.startswith("wide hourly range")


@pytest.mark.parametrize(
    "phrase, found",
    [
        ("OTE $60k", ["OTE"]),
        ("on-target earnings of $70,000", ["on-target earnings"]),
        ("on target earnings", ["on-target earnings"]),
        ("Unlimited earning potential!", ["unlimited earning potential"]),
        ("you could earn up to $900 a week", ["earn up to"]),
        ("commissions paid monthly", ["commission"]),
        ("commission-only role", ["commission-only"]),
        # Not commission language:
        ("This is a non-commissioned position. No commission.", []),
        ("Accredited by The Joint Commission", []),
        ("Remote role; note the hours", []),  # 'ote' inside words doesn't count
    ],
)
def test_commission_language(phrase, found):
    assert find_commission_language(phrase, KEYWORDS, ["joint commission"]) == found


# ---- board estimates and checking the fields against the description


def test_estimated_pay_counts_as_no_pay_listed():
    result = run("Nothing about pay.", 14, 22, "hourly", "estimated")
    assert status(result) == "keep"
    assert result.tags == [NO_PAY_TAG]
    assert "estimate ignored" in result.display


def test_estimated_pay_ignored_but_real_description_pay_used():
    result = run("We pay $17/hr.", 30, 60, "hourly", "estimated")
    assert status(result) == "keep"
    assert "fixed hourly ($17/hr)" in text(result)


def test_description_reveals_open_ended_pay_behind_fixed_field():
    # Field says exactly $18, the employer's own text says "starting at".
    result = run("Starting at $18 per hour.", 18, 18, "hourly", "listing")
    assert status(result) == "dropped"
    assert "open-ended pay (from $18/hr)" in text(result)


def test_field_and_description_disagree_goes_borderline():
    result = run("Pay is $20/hr.", 18, 40, "hourly", "listing")
    assert status(result) == "borderline"
    assert "doesn't match description" in text(result)


def test_jobspy_description_guess_replaced_by_our_reading():
    # LinkedIn's fallback grabs the first "$X - $Y" it sees; our parser reads qualifiers too.
    result = run("Up to $25/hr depending on experience.", 25, 25, "hourly", "description")
    assert status(result) == "dropped"
    assert "open-ended" in text(result)


@pytest.mark.parametrize(
    "description, labels",
    [
        (r"Pay: \$16.50 \- \$18.00 per hour", ["$16.50 - $18/hr"]),  # JobSpy markdown escapes
        ("$18+ per hour", ["from $18/hr"]),
        ("Starting at $17 an hour", ["from $17/hr"]),
        ("$45k-$55k", ["$45,000 - $55,000/yr"]),
        ("Salary: $52,000", ["$52,000/yr"]),
        ("Hourly Rate: $16.00 - $19.00", ["$16 - $19/hr"]),
        ("$18/hr, 32 - 40 hours per week", ["$18/hr"]),
        ("$2/hr shift differential", []),
        ("$1,000 sign-on bonus", []),
        ("Manage $2,000,000 in annual sales", []),
    ],
)
def test_description_pay_parsing(description, labels):
    assert [p.label() for p in parse_description_pay(description)] == labels


def test_several_rates_with_one_bad_goes_borderline():
    result = run("Cashier $15/hr. Shift lead up to $25/hr.")
    assert status(result) == "borderline"
    assert "several pay rates" in text(result)


def test_wide_listing_range_not_hidden_by_fixed_description_rate():
    # Listing says $15 - $30/hr; description only mentions the $15 starting rate.
    result = run("Pay: $15/hr to start.", 15, 30, "hourly", "listing")
    assert status(result) == "dropped"
    assert "wide hourly range ($15 - $30/hr)" in text(result)
    assert result.display == "$15 - $30/hr (description: $15/hr)"


def test_agreeing_listing_and_description_both_fine():
    # ALDI-style: listing $17.50 - $19.50 (narrow), description "Starting Wage: $17.50 per hour".
    result = run("Starting Wage: $17.50 per hour", 17.5, 19.5, "hourly", "listing")
    assert status(result) == "keep"


def test_1099_is_borderline_contractor_not_commission():
    result = run("Employment Type: W-2, 1099, C2C. Bill Rate: $77/hour", 77, 77, "hourly", "listing")
    assert status(result) == "borderline"
    assert "1099 contractor" in text(result)
    assert "commission language" not in text(result)


@pytest.mark.parametrize("phrase", ["W-2 employee, not 1099", "Call 1-800-555-1099x", "No pay info."])
def test_no_1099_flag(phrase):
    assert "1099 contractor" not in text(run(phrase))


def test_1099_and_commission_both_listed():
    result = run("1099 role with uncapped commission.")
    assert status(result) == "dropped"
    assert "commission language ('commission', 'uncapped')" in text(result)
    assert "1099 contractor" in text(result)
