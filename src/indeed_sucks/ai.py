"""AI screening with a local Ollama model, and the guards around it.

The model reads one posting plus Bryan's resume and answers in fixed JSON:
degree, enrollment, category, hidden commission, missing requirements, each
with a quote copied from the posting. Nothing it says is trusted blindly:

- Every quote that would trigger a filter must really appear in the posting.
  If it doesn't, that field is "AI unsure" (borderline), never dropped.
- A cheap keyword check runs on the same posting. When it and the model
  disagree, the job goes to borderline.

Turning the model's answer into findings (interpret) is separate from asking
(OllamaClient.screen), so cached answers can be re-judged when rules change
without calling the model again.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass

import requests

from indeed_sucks.pay import clean_text
from indeed_sucks.verdict import BORDERLINE, DROPPED, KEEP, Finding

# Bump when the prompt or schema changes, so cached answers are redone.
PROMPT_VERSION = 2

CATEGORIES = [
    "retail_store",
    "customer_service",
    "tech_support_it",
    "warehouse_logistics",
    "sales_primary",
    "door_to_door",
    "b2b_outside_sales",
    "insurance",
    "other",
]
DROP_CATEGORIES = {
    "door_to_door": "door-to-door sales",
    "b2b_outside_sales": "B2B / outside sales",
    "insurance": "insurance",
}

SCHEMA = {
    "type": "object",
    "properties": {
        "degree": {"type": "string", "enum": ["required", "preferred", "none"]},
        "degree_quote": {"type": "string"},
        "enrollment_required": {"type": "boolean"},
        "enrollment_quote": {"type": "string"},
        "category": {"type": "string", "enum": CATEGORIES},
        "category_quote": {"type": "string"},
        "hidden_commission": {"type": "boolean"},
        "commission_quote": {"type": "string"},
        "missing_requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"requirement": {"type": "string"}, "quote": {"type": "string"}},
                "required": ["requirement", "quote"],
            },
        },
    },
    "required": [
        "degree", "degree_quote", "enrollment_required", "enrollment_quote", "category",
        "category_quote", "hidden_commission", "commission_quote", "missing_requirements",
    ],
}  # fmt: skip

SYSTEM_PROMPT = """You screen job postings for one job seeker. You get the POSTING and the seeker's RESUME.
Answer ONLY from those two texts. Never guess, never assume, never invent qualifications.

Fields:

degree:
- "required": a college degree (associate's, bachelor's or higher) is a hard requirement with NO alternative.
- "preferred": a degree is preferred, "a plus", "nice to have", OR it can be replaced by experience.
  "Degree or equivalent experience" and "degree or N years of experience" are ALWAYS "preferred", never "required".
- "none": no college degree is mentioned. A high school diploma or GED is NOT a degree.
degree_quote: the exact sentence about the degree. "" if degree is "none".

enrollment_required: true ONLY if the applicant must currently be enrolled in a school, college or degree program
(for example a student internship). Tuition help or "enroll in benefits" is NOT this. Otherwise false.
enrollment_quote: the exact words. "" if false.

category: the job's main purpose. One of:
- retail_store: working in a store (associate, cashier, stocker, supervisor, assistant manager, store manager).
  Store jobs that mention sales goals or targets are still retail_store.
- customer_service: helping customers by phone, chat or email.
- tech_support_it: help desk, IT support, computer repair, technical support.
- warehouse_logistics: warehouse, shipping and receiving, order picking, inventory, fulfillment.
- sales_primary: the job is mainly selling (inside sales, phone sales, sales engineer, account executive).
- door_to_door: selling by going door to door or knocking on doors at homes.
- b2b_outside_sales: outside sales or selling to businesses in the field.
- insurance: selling insurance or working as an insurance agent or producer.
- other: anything else.
category_quote: the exact words that show the category. Required for door_to_door, b2b_outside_sales, insurance.

hidden_commission: true if the pay depends on sales performance in ANY wording. These all mean true:
"performance-based pay", "pay is performance-based", "bonus structure tied to sales", "your earnings are up to you",
"the more you sell the more you make", "top performers make the most", pay per sale or per appointment.
A plain hourly wage or salary is false. Being asked to meet sales goals while paid a fixed wage is false.
commission_quote: the exact words about pay. "" if false.

missing_requirements: REQUIRED qualifications in the posting that the RESUME does not show. ONLY these kinds count:
a license, a certification, a specific number of years of experience, or a specific named software or system.
- NEVER list skills or traits (communication, patience, attitude, motivation, teamwork, people skills).
- Skip anything described as preferred, "a plus", "nice to have", "bonus", or "or equivalent".
- Skip degrees and school enrollment (the degree fields cover them).
- Skip physical requirements, schedules, age, background checks and drug tests.
- Skip a high school diploma or GED (the seeker has one).
- Skip anything the CONFIRMED FACTS section answers.
- If the resume shows it, it is not missing.
- Only list what THIS posting asks for. Most postings have none: then answer [].
Each item: requirement (a short name) and quote (the exact posting words).

QUOTES: copy them character for character from the POSTING, never from the resume, 3 to 30 words.
Do not paraphrase, fix typos, or join separate sentences. Use "" when a field doesn't need a quote."""


class AIError(Exception):
    """Ollama couldn't be reached or gave an unusable answer. Not cached."""


def text_for_model(description: str | None, limit: int) -> str:
    """The description with markdown escapes removed, line breaks kept."""
    text = re.sub(r"\\([^\w\s])", r"\1", description or "")
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:limit]


def build_prompt(title: str, company: str | None, description: str, resume: str, facts: dict) -> str:
    facts_text = "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in facts.items()) or "(none)"
    return (
        f"POSTING\nTitle: {title}\nCompany: {company or '?'}\n\n{description}\n\n"
        f"RESUME\n{resume}\n\n"
        f"CONFIRMED FACTS (answers the seeker has given)\n{facts_text}\n"
    )


def cache_key(model: str, resume: str, facts: dict) -> str:
    """Answers are cached per job under this key; a new model, prompt, resume or
    facts file means the job is asked again."""
    blob = json.dumps([model, PROMPT_VERSION, SYSTEM_PROMPT, resume, facts], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


class OllamaClient:
    def __init__(
        self,
        url: str,
        model: str,
        *,
        num_ctx: int = 8192,
        timeout: float = 300,
        session: requests.Session | None = None,
    ) -> None:
        self.url, self.model, self.num_ctx, self.timeout = url.rstrip("/"), model, num_ctx, timeout
        self.session = session or requests.Session()

    def check(self) -> None:
        try:
            resp = self.session.get(f"{self.url}/api/tags", timeout=10)
            resp.raise_for_status()
        except requests.RequestException as e:
            raise AIError(f"Ollama isn't reachable at {self.url} ({e}). Is it running?") from e
        names = {m.get("name") for m in resp.json().get("models", [])}
        if self.model not in names and f"{self.model}:latest" not in names:
            raise AIError(f"model '{self.model}' isn't installed (ollama list shows: {', '.join(sorted(names)) or 'nothing'})")

    def screen(self, prompt: str) -> tuple[dict, float]:
        """Ask the model about one posting. Returns (answer, seconds)."""
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
            "format": SCHEMA,
            "stream": False,
            "keep_alive": "10m",
            "options": {"temperature": 0, "seed": 0, "num_ctx": self.num_ctx, "num_predict": 700},
        }
        start = time.monotonic()
        try:
            resp = self.session.post(f"{self.url}/api/chat", json=body, timeout=self.timeout)
        except requests.RequestException as e:
            raise AIError(f"Ollama request failed: {e}") from e
        seconds = time.monotonic() - start
        if resp.status_code != 200:
            raise AIError(f"Ollama answered HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            content = resp.json()["message"]["content"]
            answer = json.loads(content)
        except (ValueError, KeyError, TypeError) as e:
            raise AIError(f"model didn't return valid JSON: {e}") from e
        if not isinstance(answer, dict):
            raise AIError("model's JSON wasn't an object")
        return answer, seconds


# --------------------------------------------------------------- evidence check


def _norm(text: str) -> str:
    text = clean_text(text).lower()
    text = text.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "•": " "}))
    text = re.sub(r"[*_`#>|]", " ", text)
    return " ".join(text.split())


def quote_found(quote: str | None, description: str | None) -> bool:
    """True if the quote really appears in the posting (ignoring case, spacing,
    markdown and curly quotes). '...' in a quote may skip text, but each piece
    must appear, in order. Very short quotes don't count as evidence."""
    if not quote or not description:
        return False
    pieces = [_norm(p).strip(" .,;:\"'") for p in re.split(r"\.\.\.|…", quote)]
    pieces = [p for p in pieces if p]
    if not pieces or sum(len(p.split()) for p in pieces) < 2 or sum(len(p) for p in pieces) < 8:
        return False
    haystack = _norm(description)
    pos = 0
    for piece in pieces:
        found = haystack.find(piece, pos)
        if found < 0:
            return False
        pos = found + len(piece)
    return True


# --------------------------------------------------------------- keyword pre-check

_DEGREE = re.compile(
    r"\b(bachelor'?s?|master'?s?\s+degree|associate'?s?\s+degree|college\s+degree|university\s+degree"
    r"|(?<!360[\s-])degree(?!\s+of\b))",
    re.I,
)
_ENROLLED = re.compile(
    r"\b(currently\s+enrolled|must\s+be\s+enrolled|enrolled\s+(?:full[\s-]time\s+|part[\s-]time\s+)?in\s+(?:an?\s+)?"
    r"(?:accredited\s+)?(?:college|university|school|program|degree)|current(?:ly)?\s+(?:a\s+)?student)\b",
    re.I,
)
_INSURANCE = re.compile(
    r"\b(insurance\s+(?:agent|sales|producer|policies)|sell(?:ing)?\s+(?:life\s+|health\s+)?insurance"
    r"|licensed\s+(?:insurance\s+)?agent|life\s+(?:and|&)\s+health\s+licen[cs]e|property\s+(?:and|&)\s+casualty)\b",
    re.I,
)
_DOOR = re.compile(r"\b(door[\s-]to[\s-]door|knock(?:ing)?\s+on\s+doors)\b", re.I)
_PERFORMANCE_PAY = re.compile(
    r"\b(performance[\s-]based(?:\s+pay)?|pay\s+is\s+performance|earnings\s+are\s+up\s+to\s+you"
    r"|the\s+more\s+you\s+(?:sell|close|book)|top\s+performers\s+(?:make|earn)|paid\s+per\s+(?:sale|appointment)"
    r"|bonus(?:es)?\s+(?:tied\s+to|based\s+on)\s+(?:your\s+)?sales)\b",
    re.I,
)


@dataclass(frozen=True)
class KeywordHits:
    degree: str | None
    enrolled: str | None
    insurance: str | None
    door_to_door: str | None
    performance_pay: str | None = None


def keyword_precheck(title: str, description: str | None) -> KeywordHits:
    text = clean_text(f"{title}\n{description or ''}")

    def first(pattern: re.Pattern[str]) -> str | None:
        m = pattern.search(text)
        return m.group(0) if m else None

    return KeywordHits(first(_DEGREE), first(_ENROLLED), first(_INSURANCE), first(_DOOR), first(_PERFORMANCE_PAY))


# --------------------------------------------------------------- judging the answer

_SOFTENERS = re.compile(r"\b(prefer\w*|a plus|nice to have|or equivalent|equivalent experience|or \d+\+? years?|in lieu)\b", re.I)


def _q(quote: str) -> str:
    quote = " ".join(str(quote).split())
    return f'"{quote[:140]}{"..." if len(quote) > 140 else ""}"'


_HARD_REQUIREMENT = re.compile(
    r"licen[cs]e|certif|clearance|\bCDL\b|\d+\+?\s*(?:years?|yrs|months?)|\b(?:one|two|three|four|five|six)\s+years?", re.I
)
_GENERIC = {
    "experience", "years", "year", "certification", "certified", "certificate", "license", "licensed", "skills",
    "knowledge", "proficiency", "proficient", "using", "comfortable", "ability", "strong", "with", "and", "the",
    "required", "requirement", "must", "have", "basic", "working",
}  # fmt: skip


def _names_something(requirement: str) -> list[str]:
    """Capitalized words or product-like tokens after the first word ("CompTIA",
    "A+", "Salesforce"). Empty for plain phrases like "clear communication"."""
    words = re.findall(r"[A-Za-z][\w+#./-]*\+?", requirement)
    first_counts = words and (
        re.search(r"[A-Z].*[A-Z]|[\d+#]", words[0]) or (len(words) == 1 and words[0][0].isupper())
    )
    rest = [w for w in words[1:] if (w[0].isupper() or re.search(r"[\d+#]", w)) and w.lower() not in _GENERIC]
    return ([words[0]] if first_counts and words[0].lower() not in _GENERIC else []) + rest


def requirement_counts(requirement: str, resume: str | None) -> bool:
    """Code-side guard on the model's missing_requirements. Only real
    qualifications count (a license, certification, years of experience, or a
    named product), degrees are left to the degree field, and anything whose
    named parts all appear in the resume isn't missing."""
    if _DEGREE.search(requirement) or _ENROLLED.search(requirement):
        return False
    named = _names_something(requirement)
    if not (_HARD_REQUIREMENT.search(requirement) or named):
        return False
    if resume and named and not _HARD_REQUIREMENT.search(requirement):
        have = resume.lower()
        if all(re.search(r"(?<!\w)" + re.escape(n.lower()) + r"(?!\w)", have) for n in named):
            return False
    return True


def interpret(
    answer: dict, title: str, description: str | None, resume: str | None = None,
    hard_drop_degree: bool = True,
) -> tuple[list[Finding], str]:
    """Turn the model's answer into findings, checking every quote that would
    trigger a filter. Returns (findings, one-line summary for `list`)."""
    findings: list[Finding] = []
    unsure: list[str] = []
    hits = keyword_precheck(title, description)

    def get(field, allowed=None, kind=str):
        value = answer.get(field)
        if not isinstance(value, kind) or (allowed is not None and value not in allowed):
            unsure.append(field)
            return None
        return value

    degree = get("degree", {"required", "preferred", "none"})
    enrollment = get("enrollment_required", kind=bool)
    category = get("category", set(CATEGORIES))
    commission = get("hidden_commission", kind=bool)
    missing = answer.get("missing_requirements")
    if not isinstance(missing, list):
        unsure.append("missing_requirements")
        missing = []

    # Degree
    if degree == "required":
        quote = str(answer.get("degree_quote") or "")
        if not quote_found(quote, description):
            unsure.append("degree")
        elif _SOFTENERS.search(quote):
            unsure.append("degree")  # its own quote says preferred / or experience
        else:
            findings.append(Finding(DROPPED if hard_drop_degree else BORDERLINE, f"degree required ({_q(quote)})"))
    elif degree == "none" and hits.degree:
        findings.append(Finding(BORDERLINE, f"AI and keyword check disagree: degree (posting mentions '{hits.degree}')"))

    # Enrollment
    if enrollment:
        quote = str(answer.get("enrollment_quote") or "")
        if quote_found(quote, description):
            findings.append(Finding(
                DROPPED if hard_drop_degree else BORDERLINE,
                f"degree required: must be currently enrolled ({_q(quote)})",
            ))
        else:
            unsure.append("enrollment_required")
    elif enrollment is False and hits.enrolled:
        findings.append(Finding(BORDERLINE, f"AI and keyword check disagree: enrollment (posting says '{hits.enrolled}')"))

    # Category
    if category in DROP_CATEGORIES:
        quote = str(answer.get("category_quote") or "")
        if quote_found(quote, description):
            findings.append(Finding(DROPPED, f"{DROP_CATEGORIES[category]} job (category {category}: {_q(quote)})"))
        else:
            unsure.append("category")
    if category is not None:
        if hits.insurance and category != "insurance":
            findings.append(Finding(BORDERLINE, f"AI and keyword check disagree: insurance (posting says '{hits.insurance}')"))
        if hits.door_to_door and category != "door_to_door":
            findings.append(Finding(BORDERLINE, f"AI and keyword check disagree: door-to-door (posting says '{hits.door_to_door}')"))

    # Hidden commission
    if commission:
        quote = str(answer.get("commission_quote") or "")
        if quote_found(quote, description):
            findings.append(Finding(BORDERLINE, f"possible commission ({_q(quote)})"))
        else:
            unsure.append("hidden_commission")
    elif commission is False and hits.performance_pay:
        findings.append(Finding(BORDERLINE, f"AI and keyword check disagree: commission (posting says '{hits.performance_pay}')"))

    # Missing requirements
    shown_missing = []
    for item in missing:
        if not isinstance(item, dict):
            unsure.append("missing_requirements")
            continue
        req, quote = str(item.get("requirement") or "").strip(), str(item.get("quote") or "")
        if not req:
            continue
        if not requirement_counts(req, resume):
            continue
        if not quote_found(quote, description):
            unsure.append(f"missing_requirements ({req})")
            continue
        if _SOFTENERS.search(quote) or not requirement_counts(req, resume):
            continue  # preferred, not a real qualification, or on the resume
        shown_missing.append(req)
        findings.append(Finding(BORDERLINE, f"requires {req} ({_q(quote)})"))

    for field in dict.fromkeys(unsure):
        findings.append(Finding(BORDERLINE, f"AI unsure: {field}"))

    if not any(f.status != KEEP for f in findings):
        findings.append(Finding(KEEP, f"AI: {category or '?'}, degree {degree or '?'}"))

    summary = (
        f"{category or '?'}; degree {degree or '?'}; enrollment {'yes' if enrollment else 'no'}; "
        f"hidden commission {'yes' if commission else 'no'}; "
        f"missing: {', '.join(shown_missing) if shown_missing else 'none'}"
    )
    return findings, summary
