"""Pay rules: fixed, predictable pay passes; commission and open-ended pay don't.

Order of checks for every job:
1. Commission language anywhere in the title or description -> dropped.
   1099 / contractor wording -> borderline ("1099 contractor").
2. Work out the pay to judge: the listing's pay fields, checked against any pay
   written in the description. Board-made estimates count as "no pay listed".
3. Judge the shape of that pay (fixed / narrow hourly / wide / open-ended / range).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from indeed_sucks.verdict import BORDERLINE, DROPPED, KEEP, Finding

NO_PAY_TAG = "no pay listed"

_INTERVAL_SUFFIX = {"hourly": "/hr", "daily": "/day", "weekly": "/wk", "monthly": "/mo", "yearly": "/yr"}
_INTERVAL_WORDS = {
    "hour": "hourly", "hr": "hourly", "h": "hourly",
    "day": "daily",
    "week": "weekly", "wk": "weekly",
    "month": "monthly", "mo": "monthly",
    "year": "yearly", "yr": "yearly", "annum": "yearly",
}  # fmt: skip
_ADVERB_WORDS = {"hourly": "hourly", "daily": "daily", "weekly": "weekly",
                 "monthly": "monthly", "annually": "yearly", "yearly": "yearly", "annual": "yearly"}  # fmt: skip


@dataclass(frozen=True)
class Pay:
    min: float | None
    max: float | None
    interval: str | None
    source: str = "listing"  # listing / description

    def label(self) -> str:
        suffix = _INTERVAL_SUFFIX.get(self.interval or "", "")
        lo, hi = self.min, self.max
        if lo is not None and hi is not None:
            if _same(lo, hi):
                return f"{money(lo)}{suffix}"
            return f"{money(lo)} - {money(hi)}{suffix}"
        if lo is not None:
            return f"from {money(lo)}{suffix}"
        if hi is not None:
            return f"up to {money(hi)}{suffix}"
        return "?"

    def agrees_with(self, other: Pay) -> bool:
        if self.interval and other.interval and self.interval != other.interval:
            return False
        return any(
            a is not None and b is not None and _same(a, b)
            for a, b in ((self.min, other.min), (self.max, other.max))
        )


@dataclass
class PayResult:
    findings: list[Finding]
    display: str  # pay as listed, for `indeed-sucks list`
    tags: list[str]


def money(x: float) -> str:
    if x >= 1000:
        return f"${x:,.0f}"
    return f"${x:.0f}" if x == int(x) else f"${x:.2f}"


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.01, 0.005 * max(a, b))


# --------------------------------------------------------------- text cleanup


def clean_text(text: str | None) -> str:
    """Undo markdown escaping and odd dashes so the regexes see plain text."""
    if not text:
        return ""
    text = re.sub(r"\\([^\w\s])", r"\1", text)
    text = text.replace("**", " ").replace("__", " ")
    text = re.sub(r"[‒-―−]", "-", text)
    return re.sub(r"\s+", " ", text.replace(" ", " "))


# --------------------------------------------------------------- commission

_NEGATION = re.compile(r"(?:\bno|\bnon|\bnot(?:\s+an?)?|\bwithout|\bzero)[\s-]*$", re.I)


def phrase_pattern(phrase: str) -> re.Pattern[str]:
    parts = [re.escape(p) for p in re.split(r"[\s-]+", phrase.strip()) if p]
    return re.compile(r"(?<!\w)" + r"[\s-]+".join(parts) + r"(?:s|ed)?(?!\w)", re.I)


def find_commission_language(
    text: str, keywords: list[str], ignore_phrases: list[str] = ()
) -> list[str]:
    """Keywords found in the text, skipping negations ("no commission") and
    ignore phrases ("The Joint Commission"). Overlapping hits report the longest."""
    text = clean_text(text)
    for phrase in ignore_phrases:
        text = phrase_pattern(phrase).sub(lambda m: " " * len(m.group()), text)
    hits: list[tuple[int, int, str]] = []
    for kw in keywords:
        for m in phrase_pattern(kw).finditer(text):
            if _NEGATION.search(text[max(0, m.start() - 15) : m.start()]):
                continue
            hits.append((m.start(), m.end(), kw))
    found: list[str] = []
    for start, end, kw in hits:
        covered = any(
            s <= start and end <= e and (e - s) > (end - start) for s, e, _ in hits
        )
        if not covered and kw not in found:
            found.append(kw)
    return found


# --------------------------------------------------------------- description pay

_NUM = r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s*([kK](?![a-zA-Z]))?"
_AMOUNT_RANGE = re.compile(
    r"\$\s*" + _NUM + r"(\s*\+)?"
    r"(?:\s*(?:-|to)\s*(?:\$\s*)?" + r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s*([kK](?![a-zA-Z]))?"
    r"(?!\s*(?:hours|hrs)\b))?"
)
_AFTER_INTERVAL = re.compile(
    r"^\s*(?:usd\s*)?(?:/|per\b|an?\b|each\b)\s*(hour|hr|h|day|week|wk|month|mo|year|yr|annum)s?\b"
    r"|^\s*(?:usd\s*)?(hourly|daily|weekly|monthly|annually|yearly)\b",
    re.I,
)
_BEFORE_INTERVAL = re.compile(r"\b(hourly|annual|yearly|weekly|monthly|daily|salary)\b[^$]{0,25}$", re.I)
_PAY_CONTEXT = re.compile(r"\b(pay|salary|wage|wages|rate|compensation|earn|starting|from|up to)\b[^$]{0,25}$", re.I)
_OPEN_MIN_BEFORE = re.compile(r"\b(from|starting(?:\s+at)?|starts?\s+at|beginning\s+at|at\s+least|minimum(?:\s+of)?|min\.?)\s*$", re.I)
_OPEN_MAX_BEFORE = re.compile(r"\b(up\s+to|as\s+much\s+as|maximum(?:\s+of)?|max\.?(?:\s+of)?)\s*$", re.I)
_OPEN_MIN_AFTER = re.compile(r"^\s*(?:/\s*\w+\s*)?(?:or\s+more|and\s+up|or\s+higher)\b", re.I)
_NOT_BASE_PAY = re.compile(r"\b(bonus|sign[\s-]?on|differential|premium|referral|tuition|stipend|discount|allowance|reimburse\w*|per\s+mile|tips?)\b", re.I)


def _amount(whole: str, cents: str | None, k: str | None) -> float:
    value = float(whole.replace(",", "") + (f".{cents}" if cents else ""))
    return value * 1000 if k else value


def _plausible(value: float, interval: str) -> bool:
    limits = {"hourly": (7.25, 200), "daily": (50, 2000), "weekly": (200, 10000),
              "monthly": (800, 40000), "yearly": (10000, 500000)}  # fmt: skip
    lo, hi = limits[interval]
    return lo <= value <= hi


def parse_description_pay(text: str | None) -> list[Pay]:
    """Pay statements written in a description: '$18/hr', '$16 - $18 per hour',
    'From $18/hr', 'Up to $100,000/yr', '$44,000 - $58,000'. Bonuses, shift
    differentials and amounts with no sign of being pay are ignored."""
    text = clean_text(text)
    found: list[Pay] = []
    for m in _AMOUNT_RANGE.finditer(text):
        before = text[max(0, m.start() - 40) : m.start()]
        after = text[m.end() : m.end() + 40]
        if _NOT_BASE_PAY.search(after[:30]) or _NOT_BASE_PAY.search(before[-20:]):
            continue
        lo = _amount(m.group(1), m.group(2), m.group(3))
        hi = _amount(m.group(5), m.group(6), m.group(7)) if m.group(5) else None
        if hi is not None and m.group(7) is None and m.group(3) and hi < 1000:
            hi *= 1000  # "$40k - 50k" style; "$40k-50" is not a thing

        interval = None
        if am := _AFTER_INTERVAL.match(after):
            word = (am.group(1) or am.group(2)).lower()
            interval = _INTERVAL_WORDS.get(word) or _ADVERB_WORDS.get(word)
        elif bm := _BEFORE_INTERVAL.search(before):
            word = bm.group(1).lower()
            interval = "yearly" if word == "salary" else _ADVERB_WORDS.get(word)
        elif hi is not None and lo >= 10000:
            interval = "yearly"  # a "$44,000 - $58,000" range is a salary
        elif _PAY_CONTEXT.search(before):
            interval = "yearly" if lo >= 10000 else "hourly" if lo < 200 else None
        if interval is None:
            continue
        if interval == "yearly" and lo < 1000 and not m.group(3):
            continue  # "$52/yr" is not a salary; probably a fee
        if not _plausible(lo, interval) or (hi is not None and not _plausible(hi, interval)):
            continue

        if hi is not None:
            pay = Pay(min(lo, hi), max(lo, hi), interval, "description")
        elif m.group(4) or _OPEN_MIN_AFTER.match(after) or _OPEN_MIN_BEFORE.search(before):
            pay = Pay(lo, None, interval, "description")
        elif _OPEN_MAX_BEFORE.search(before):
            pay = Pay(None, lo, interval, "description")
        else:
            pay = Pay(lo, lo, interval, "description")
        if pay not in found:
            found.append(pay)
    return found


# --------------------------------------------------------------- judging pay


def infer_interval(amount: float) -> str | None:
    if amount < 200:
        return "hourly"
    if amount >= 10000:
        return "yearly"
    return None


def judge(pay: Pay, max_hourly_range_percent: float) -> Finding:
    """The shape rules. Returns keep or dropped (or borderline if unreadable)."""
    label = pay.label()
    lo, hi = pay.min, pay.max
    interval = pay.interval or infer_interval(lo if lo is not None else hi or 0)
    if interval is None:
        return Finding(BORDERLINE, f"unclear pay ({label})")
    if lo is None and hi is None:
        return Finding(KEEP, NO_PAY_TAG)
    if lo is None or hi is None:
        return Finding(DROPPED, f"open-ended pay ({label})")
    if _same(lo, hi):
        kind = {"hourly": "fixed hourly", "yearly": "fixed salary"}.get(interval, "fixed pay")
        return Finding(KEEP, f"{kind} ({label})")
    if interval == "hourly":
        if hi <= lo * (1 + max_hourly_range_percent / 100) + 1e-9:
            return Finding(KEEP, f"narrow hourly range ({label})")
        return Finding(DROPPED, f"wide hourly range ({label})")
    return Finding(DROPPED, f"pay range ({label})")


def listing_pay(
    pay_min: float | None, pay_max: float | None, interval: str | None, source: str | None
) -> Pay | None:
    if pay_min is None and pay_max is None:
        return None
    if pay_min is not None and pay_max is not None and pay_min > pay_max:
        pay_min, pay_max = pay_max, pay_min
    return Pay(pay_min, pay_max, interval, "description" if source == "description" else "listing")


def effective_pay(
    pay_min: float | None, pay_max: float | None, pay_interval: str | None, pay_source: str | None,
    description: str | None,
) -> Pay | None:
    """The one pay figure to quote for a job: the listing's pay (not a board
    estimate), else a single pay statement from the description, else None."""
    listed = None if pay_source == "estimated" else listing_pay(pay_min, pay_max, pay_interval, pay_source)
    written = parse_description_pay(description)
    if listed and not (listed.source == "description" and written):
        return listed
    return written[0] if len(written) == 1 else None


def check_pay(
    title: str,
    description: str | None,
    pay_min: float | None,
    pay_max: float | None,
    pay_interval: str | None,
    pay_source: str | None,
    *,
    commission_keywords: list[str],
    commission_ignore_phrases: list[str] = (),
    contractor_keywords: list[str] = ("1099",),
    max_hourly_range_percent: float = 30,
) -> PayResult:
    findings: list[Finding] = []
    tags: list[str] = []

    hits = find_commission_language(
        f"{title}\n{description or ''}", commission_keywords, commission_ignore_phrases
    )
    if hits:
        findings.append(Finding(DROPPED, "commission language (" + ", ".join(f"'{h}'" for h in hits) + ")"))
    if find_commission_language(f"{title}\n{description or ''}", contractor_keywords):
        # Usually an employment-type line ("W-2, 1099, C2C"), not commission.
        findings.append(Finding(BORDERLINE, "1099 contractor"))

    estimated = pay_source == "estimated"
    listed = None if estimated else listing_pay(pay_min, pay_max, pay_interval, pay_source)
    written = parse_description_pay(description)

    if listed and listed.source == "description" and written:
        listed = None  # JobSpy's guess from the description; our own reading replaces it

    if listed and written:
        matching = [p for p in written if p.agrees_with(listed)]
        if matching:
            # Both say roughly the same thing. Judge both and keep the worse:
            # the description can reveal a "starting at" the fields dropped,
            # and the fields can show a range the description left out.
            desc = matching[0]
            order = {KEEP: 0, BORDERLINE: 1, DROPPED: 2}
            worst = max(
                (judge(listed, max_hourly_range_percent), judge(desc, max_hourly_range_percent)),
                key=lambda f: order[f.status],
            )
            findings.append(worst)
            display = listed.label()
            if desc.label() != listed.label():
                display += f" (description: {desc.label()})"
            return PayResult(findings, display, tags)
        else:
            others = ", ".join(p.label() for p in written)
            findings.append(Finding(BORDERLINE, f"listing pay ({listed.label()}) doesn't match description ({others})"))
            return PayResult(findings, f"{listed.label()} (description: {others})", tags)
    elif listed:
        pays = [listed]
    else:
        pays = written

    if not pays:
        tags.append(NO_PAY_TAG)
        note = " (board estimate ignored)" if estimated else ""
        findings.append(Finding(KEEP, NO_PAY_TAG + note))
        return PayResult(findings, "-" + note, tags)

    display = ", ".join(p.label() for p in pays)
    if pays[0].source == "description":
        display += " (from description)"
    judged = [judge(p, max_hourly_range_percent) for p in pays]
    if len(judged) == 1:
        findings.append(judged[0])
    elif all(f.status == KEEP for f in judged):
        findings.append(Finding(KEEP, "; ".join(f.text for f in judged)))
    else:
        findings.append(Finding(BORDERLINE, f"description lists several pay rates ({display}); check pay"))
    return PayResult(findings, display, tags)
