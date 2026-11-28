"""Drafting answers to an employer's screener questions.

Bryan pastes the questions; he copies the answers into the application himself.
Nothing here ever touches a job site.

- Fact questions (license, transportation, lifting, schedule, checks, start date,
  work authorization, sponsorship) come straight from private/facts.toml. No AI.
- Pay questions come from the job's listed pay or desired_pay. No AI.
- Written questions: a saved answer from the answer bank if a similar question
  was answered before; otherwise the local model drafts one from the resume,
  stories and posting only, then code checks the draft.
- Anything that needs a fact Bryan hasn't given: "ASK BRYAN: <what's missing>".
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from indeed_sucks import ai
from indeed_sucks.ai import AIError
from indeed_sucks.config import ANSWER_BANK_PATH
from indeed_sucks.pay import effective_pay, judge, money
from indeed_sucks.stories import stories_text

ASK = "ASK BRYAN: "


@dataclass
class Answer:
    question: str
    kind: str  # fact / pay / saved / draft / ask
    answer: str
    source: str  # plain words for the page: where the answer came from
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------- sorting questions

# (pattern, facts.toml key or None, label). None = a fact the facts file doesn't
# cover: never guessed, always asked.
FACT_QUESTIONS = [
    (r"driver'?s?\s+licen[cs]e|valid\s+licen[cs]e", "has_valid_drivers_license", "valid driver's license"),
    (r"transportation|reliable\s+(?:car|vehicle)|way\s+to\s+(?:get\s+to\s+)?work", "has_reliable_transportation", "reliable transportation"),
    (r"\blift\b|\blifting\b", "can_lift_50_lbs", "lifting"),
    (r"weekend|saturday|sunday", "available_weekends", "weekend availability"),
    (r"\bnights?\b|overnight|third\s+shift|3rd\s+shift|graveyard", "available_nights", "night availability"),
    (r"background\s+(?:check|screen)", "open_to_background_check", "background check"),
    (r"drug\s+(?:test|screen)", "open_to_drug_test", "drug test"),
    (r"start\s+date|when\s+(?:can|could|would)\s+you\s+start|available\s+to\s+start|earliest.*start", "earliest_start_date", "earliest start date"),
    (r"sponsor|visa", "needs_visa_sponsorship", "visa sponsorship"),
    (r"authori[sz]ed\s+to\s+work|legally\s+(?:eligible|authori[sz]ed|able)|eligible\s+to\s+work|work\s+authori[sz]ation", "authorized_to_work_in_us", "work authorization"),
    (r"\b18\b|eighteen|years\s+of\s+age|how\s+old", None, "age"),
    (r"felony|convicted|criminal", None, "criminal history"),
    (r"evening|second\s+shift|2nd\s+shift", None, "evening availability"),
]  # fmt: skip
PAY_QUESTION = re.compile(r"\b(pay|salary|wage|compensation|hourly\s+rate|rate\s+of\s+pay|expected\s+(?:pay|rate)|desired\s+(?:pay|rate))\b", re.I)


def classify(question: str) -> tuple[str, list[tuple[str | None, str]]]:
    """('pay', []), ('fact', [(key_or_None, label), ...]) or ('written', [])."""
    if PAY_QUESTION.search(question):
        return "pay", []
    hits = [(key, label) for pattern, key, label in FACT_QUESTIONS if re.search(pattern, question, re.I)]
    return ("fact", hits) if hits else ("written", [])


def split_questions(text: str) -> list[str]:
    return [q for line in text.splitlines() if (q := line.strip().lstrip("-*0123456789.) ").strip())]


# --------------------------------------------------------------- facts and pay


def facts_answer(question: str, hits: list[tuple[str | None, str]], facts: dict) -> Answer:
    """One fact, or several in one question ("nights and weekends")."""
    parts = [fact_answer(question, key, label, facts) for key, label in hits]
    if len(parts) == 1:
        return parts[0]
    asks = [p.answer.removeprefix(ASK) for p in parts if p.kind == "ask"]
    if asks:
        return Answer(question, "ask", ASK + " ".join(asks), "facts.toml")
    joined = ". ".join(f"{label[0].upper()}{label[1:]}: {p.answer}" for (_, label), p in zip(hits, parts)) + "."
    return Answer(question, "fact", joined, "facts.toml: " + ", ".join(k for k, _ in hits if k))


def fact_answer(question: str, key: str | None, label: str, facts: dict) -> Answer:
    if key is None:
        return Answer(question, "ask", f"{ASK}{label} isn't in your facts file; answer this one yourself.", "not in your files")
    value = facts.get(key)
    if value is None or value == "":
        return Answer(question, "ask", f"{ASK}{label} ({key}) is blank in private/facts.toml.", "facts.toml (blank)")
    if key == "can_lift_50_lbs":
        asked = re.search(r"(\d+)\s*(?:lbs?|pounds)", question, re.I)
        pounds = int(asked.group(1)) if asked else 50
        if pounds > 50 or (value is False and pounds < 50):
            return Answer(question, "ask", f"{ASK}this asks about {pounds} lbs; your facts file only covers 50 lbs.", "facts.toml")
    if isinstance(value, bool):
        return Answer(question, "fact", "Yes" if value else "No", f"facts.toml: {key}")
    return Answer(question, "fact", str(value), f"facts.toml: {key}")


def pay_answer(question: str, job, facts: dict, max_hourly_range_percent: float) -> Answer:
    pay = effective_pay(job["pay_min"], job["pay_max"], job["pay_interval"], job["pay_source"], job["description"])
    if pay is not None:
        verdict = judge(pay, max_hourly_range_percent).text
        suffix = {"hourly": "/hr", "yearly": "/yr", "weekly": "/wk", "monthly": "/mo", "daily": "/day"}.get(pay.interval or "", "")
        if verdict.startswith(("fixed", "narrow")):
            top = pay.max if pay.max is not None else pay.min
            how = "the listed rate" if verdict.startswith("fixed") else "the top of the listed range"
            return Answer(question, "pay", f"{money(top)}{suffix}", f"{how} ({pay.label()})")
    desired = facts.get("desired_pay")
    if desired:
        return Answer(question, "pay", str(desired), "facts.toml: desired_pay (no fixed or narrow pay listed)")
    return Answer(question, "ask", f"{ASK}no fixed pay is listed and desired_pay is blank in private/facts.toml.", "facts.toml (blank)")


# --------------------------------------------------------------- written answers

# Story questions need Bryan's own story. With none written, the answer is
# ASK BRYAN and the model isn't called: it would make one up.
STORY_TOPICS = [
    ("Handling an upset customer", r"upset|angry|difficult\s+customer|irate|frustrated|unhappy|complain"),
    ("Going above and beyond for a customer", r"above\s+and\s+beyond|extra\s+mile|exceed\w*|out\s+of\s+your\s+way|exceptional\s+service"),
    ("Leadership or training others", r"\blead\w*|train(?:ed|ing)?\s+(?:a\s+|new\s+|other|someone|employee|coworker)|mentor|supervis"),
    ("Teamwork", r"\bteam\w*|co-?workers?|colleague"),
    ("A time I learned something fast", r"learn\w*\s+(?:something|a\s+new|quickly|fast)|new\s+skill|quick\s+learner|adapt\w*"),
    ("Why I want this kind of job", r"\bwhy\b.*\b(?:want|interest\w*|apply\w*|work\s+(?:here|at|for|with))|what\s+(?:interests|attracts)\s+you|why\s+(?:this|our)"),
]
BEHAVIORAL = re.compile(
    r"tell\s+(?:me|us)\s+about\s+a\s+time|describe\s+a\s+(?:time|situation)|give\s+(?:me\s+|us\s+)?an\s+example"
    r"|share\s+an\s+example|a\s+time\s+(?:when|you)|have\s+you\s+ever",
    re.I,
)


def story_for(question: str, stories: dict) -> tuple[str | None, str | None]:
    """(topic heading, Bryan's story or None) for a story question; (None, None)
    if the question doesn't need one."""
    for heading, pattern in STORY_TOPICS:
        if re.search(pattern, question, re.I):
            for written, body in stories.items():
                if written.strip().lower() == heading.lower():
                    return heading, body
            return heading, None
    if BEHAVIORAL.search(question):
        return "a story that fits this question", None
    return None, None

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}, "ask_bryan": {"type": "string"}},
    "required": ["answer", "ask_bryan"],
}


def draft_system(banned: list[str]) -> str:
    return f"""You draft one answer to a job application question for a job seeker named Bryan, in his own voice.

Use ONLY facts found in his RESUME, his STORIES and the POSTING. Never invent experience, employers, numbers,
dates, results, certifications or skills. If the answer needs something those texts don't say, leave
"answer" empty and put a short note in "ask_bryan" saying what's missing. Otherwise "ask_bryan" is "".

Never describe a specific event, conversation, customer or result unless it is in STORIES. Without a story,
only state plain facts from the RESUME (which jobs he had, what the duties were, which tools he used).
Never say what Bryan feels, enjoys or wants unless STORIES says it.

How Bryan writes:
- First person. Plain and direct. Short sentences.
- 2 to 5 sentences.
- Specific details from his real jobs and stories (the store, the task, what happened), not general claims.
- No greeting, no sign-off, don't repeat the question.
- Never use dashes between clauses. Use periods or commas.
- Never use these words or phrases: {"; ".join(banned)}."""


def draft_prompt(question: str, job, resume: str, stories: dict, limit: int, story: str | None = None) -> str:
    description = ai.text_for_model(job["description"], limit)
    base = f"BASE THE ANSWER ON THIS STORY (Bryan's own words; keep his facts, don't add any)\n{story}\n\n" if story else ""
    return (
        f"QUESTION\n{question}\n\n{base}"
        f"POSTING\nTitle: {job['title']}\nCompany: {job['company'] or '?'}\n\n{description}\n\n"
        f"RESUME\n{resume}\n\nSTORIES (Bryan's own words)\n{stories_text(stories)}\n"
    )


def _fix_dashes(text: str) -> str:
    text = re.sub(r"\s*[—―]\s*", ", ", text)
    text = re.sub(r"\s+[–-]\s+", ", ", text)
    return re.sub(r",\s*,", ",", text).strip()


def check_draft(text: str, banned: list[str], sources: str) -> list[str]:
    warnings = []
    lower = text.lower()
    hits = [b for b in banned if b.lower() in lower]
    if hits:
        warnings.append(f"uses a banned phrase ({', '.join(hits)}); reword before using")
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    if not 2 <= len(sentences) <= 5:
        warnings.append(f"{len(sentences)} sentence(s); aim for 2 to 5")
    have = sources.replace(",", "")
    for number in dict.fromkeys(re.findall(r"\d[\d,]*(?:\.\d+)?\+?", text)):
        if number.replace(",", "").rstrip("+") not in have:
            warnings.append(f"the number {number} isn't in your resume, stories or the posting; check it")
    return warnings


def draft_written(question: str, job, resume: str, stories: dict, banned: list[str], client, limit: int) -> Answer:
    topic, story = story_for(question, stories)
    if topic and not story:
        if topic.startswith("a story"):
            what = "this asks for a specific example; add one to private/stories.md in your own words"
        else:
            what = f'write your "{topic}" story in private/stories.md, in your own words, then draft again'
        return Answer(question, "ask", f"{ASK}{what}.", "needs your own story (the AI won't make one up)")
    prompt = draft_prompt(question, job, resume, stories, limit, story)
    system = draft_system(banned)
    sources = f"{resume}\n{stories_text(stories)}\n{job['description'] or ''}\n{question}"
    text, ask_note = "", ""
    for attempt in range(2):
        answer, _ = client.chat_json(system, prompt, DRAFT_SCHEMA, 400)
        ask_note = " ".join(str(answer.get("ask_bryan") or "").split())
        text = _fix_dashes(" ".join(str(answer.get("answer") or "").split()))
        if ask_note or not text:
            return Answer(question, "ask", f"{ASK}{ask_note or 'the model had nothing to go on'}", "local AI couldn't answer from your files")
        if attempt == 0 and any(b.lower() in text.lower() for b in banned):
            system += "\nYour last draft used a banned phrase. Write it again without any of them."
            continue
        break
    return Answer(question, "draft", text, "AI draft from your resume, stories and the posting", check_draft(text, banned, sources))


# --------------------------------------------------------------- answer bank

_STOP = set("a an the you your yours to of in on for with and or is are was were be do does did have has i me my we our this that it at as about how what why when tell us describe please".split())


def _norm_question(q: str) -> str:
    words = re.findall(r"[a-z0-9']+", q.lower())
    return " ".join(w for w in words if w not in _STOP)


def similarity(a: str, b: str) -> float:
    na, nb = _norm_question(a), _norm_question(b)
    if not na or not nb:
        return 0.0
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / len(ta | tb)
    return max(jaccard, SequenceMatcher(None, na, nb).ratio())


SIMILAR = 0.75


class AnswerBank:
    """Answers Bryan edited and saved, in private/answer_bank.json."""

    def __init__(self, path: Path = ANSWER_BANK_PATH) -> None:
        self.path = path
        self.entries: list[dict] = json.loads(path.read_text()) if path.exists() else []

    def find(self, question: str) -> dict | None:
        scored = [(similarity(question, e["question"]), e) for e in self.entries]
        scored = [(s, e) for s, e in scored if s >= SIMILAR]
        return max(scored, key=lambda se: (se[0], se[1]["saved_at"]))[1] if scored else None

    def save(self, question: str, answer: str, job_title: str = "", company: str = "") -> dict:
        entry = {
            "question": question.strip(),
            "answer": answer.strip(),
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "job_title": job_title,
            "company": company,
        }
        same = _norm_question(question)
        self.entries = [e for e in self.entries if _norm_question(e["question"]) != same]
        self.entries.append(entry)
        self.path.write_text(json.dumps(self.entries, indent=2) + "\n")
        return entry


# --------------------------------------------------------------- all together


def draft_answers(
    questions_text: str, job, *, facts: dict, resume: str, stories: dict, bank: AnswerBank,
    client, banned: list[str], max_hourly_range_percent: float, limit: int,
) -> list[dict]:  # fmt: skip
    out = []
    for question in split_questions(questions_text):
        kind, hits = classify(question)
        if kind == "pay":
            ans = pay_answer(question, job, facts, max_hourly_range_percent)
        elif kind == "fact":
            ans = facts_answer(question, hits, facts)
        elif saved := bank.find(question):
            ans = Answer(question, "saved", saved["answer"], f"your saved answer from {saved['saved_at'][:10]} (to: {saved['question']})")
        else:
            try:
                ans = draft_written(question, job, resume, stories, banned, client, limit)
            except AIError as e:
                ans = Answer(question, "ask", f"{ASK}the local AI failed ({e}); write this one yourself.", "error")
        out.append(asdict(ans))
    return out
