"""Bryan's resume, as plain text, extracted locally from private/resume.pdf.

The text is cached at private/resume.txt and re-extracted whenever the PDF is
newer. It only ever goes to the local Ollama model."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from indeed_sucks.config import PRIVATE_DIR

RESUME_PDF = PRIVATE_DIR / "resume.pdf"
RESUME_TXT = PRIVATE_DIR / "resume.txt"


class ResumeError(Exception):
    pass


def load_resume(pdf: Path = RESUME_PDF, txt: Path = RESUME_TXT) -> str:
    if txt.exists() and (not pdf.exists() or txt.stat().st_mtime >= pdf.stat().st_mtime):
        text = txt.read_text()
    elif pdf.exists():
        if not shutil.which("pdftotext"):
            raise ResumeError("pdftotext isn't installed (it comes with poppler / poppler-utils)")
        result = subprocess.run(
            ["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise ResumeError(f"pdftotext couldn't read {pdf}: {result.stderr.strip()}")
        text = result.stdout
        txt.write_text(text)
    else:
        raise ResumeError(f"No resume found. Put it at {pdf}.")
    text = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    if len(text.split()) < 50:
        raise ResumeError(f"{txt} has almost no text; is the PDF a scanned image?")
    return text
