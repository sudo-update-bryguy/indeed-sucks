"""Bryan's own stories (private/stories.md), in his words, for drafting answers."""

from __future__ import annotations

import re
from pathlib import Path

from indeed_sucks.config import STORIES_PATH


def load_stories(path: Path = STORIES_PATH) -> dict[str, str]:
    """{heading: text} for every "## " section that has been written.
    Empty sections and HTML comments are left out."""
    if not path.exists():
        return {}
    text = re.sub(r"<!--.*?-->", "", path.read_text(), flags=re.S)
    stories: dict[str, str] = {}
    heading = None
    lines: list[str] = []
    for line in [*text.splitlines(), "## "]:
        if line.startswith("## "):
            body = "\n".join(lines).strip()
            if heading and body:
                stories[heading] = body
            heading, lines = line[3:].strip(), []
        elif heading is not None:
            lines.append(line)
    return stories


def stories_text(stories: dict[str, str]) -> str:
    return "\n\n".join(f"{h}:\n{b}" for h, b in stories.items()) or "(none written yet)"
