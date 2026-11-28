"""Findings from each rule, and combining them into one status + reason."""

from __future__ import annotations

from dataclasses import dataclass

KEEP, BORDERLINE, DROPPED = "keep", "borderline", "dropped"
_RANK = {KEEP: 0, BORDERLINE: 1, DROPPED: 2}


@dataclass(frozen=True)
class Finding:
    status: str
    text: str


def combine(findings: list[Finding]) -> tuple[str, str]:
    """Worst status wins. The reason lists every rule that hit, worst first.

    >>> combine([Finding("keep", "drive time 34m"), Finding("dropped", "wide hourly range")])
    ('dropped', 'dropped: wide hourly range')
    """
    if not findings:
        return KEEP, "keep"
    status = max((f.status for f in findings), key=_RANK.__getitem__)
    if status == KEEP:
        shown = findings
    else:
        shown = sorted(
            (f for f in findings if f.status != KEEP),
            key=lambda f: -_RANK[f.status],
        )
    return status, f"{status}: " + "; ".join(f.text for f in shown)
