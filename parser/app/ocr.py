"""OCR of one page image with Tesseract `tur+eng` (ING-021).

Tesseract runs as a child of the parse process: same session (killed with it on a
timeout), same rlimits, same empty environment and private temp directory. A
missing engine fails the job (`ocr_failed`): scanned pages are never skipped
silently because of a broken image. An engine that fails on one page (an error
exit, a kill by an rlimit, the time budget) only loses that page: `None`. Its
TSV output gives the words with a confidence each; the page confidence is the
mean word confidence weighted by word length.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from app.errors import ParseError

TESSERACT = "tesseract"
LANGUAGES = "tur+eng"
PAGE_SEGMENTATION = "3"  # fully automatic page segmentation, no orientation detection
TSV_COLUMNS = 12
WORD_LEVEL = "5"


@dataclass(frozen=True)
class OcrPage:
    lines: list[str]  # "" between paragraphs, like a text layer with blank lines
    confidence: float | None  # 0-100; None when no word was found


def ocr_image(path: str, dpi: int, timeout: float | None = None) -> OcrPage | None:
    command = [TESSERACT, path, "stdout", "-l", LANGUAGES, "--psm", PAGE_SEGMENTATION, "--dpi", str(dpi), "tsv"]
    try:
        result = subprocess.run(command, capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None  # subprocess.run has killed it
    except OSError:
        raise ParseError("ocr_failed") from None  # no Tesseract: never silently skip the scanned pages
    if result.returncode != 0:
        return None
    return parse_tsv(result.stdout.decode("utf-8", "replace"))


def parse_tsv(tsv: str) -> OcrPage:
    lines: list[str] = []
    words: list[str] = []
    weighted = 0.0
    letters = 0
    current_line: tuple[str, str, str] | None = None
    current_paragraph: tuple[str, str] | None = None
    for row in tsv.splitlines()[1:]:
        fields = row.split("\t")
        if len(fields) != TSV_COLUMNS or fields[0] != WORD_LEVEL:
            continue
        text = fields[11].strip()
        try:
            confidence = float(fields[10])
        except ValueError:
            continue
        if not text or confidence < 0:
            continue
        block, paragraph, line = fields[2], fields[3], fields[4]
        if (block, paragraph, line) != current_line:
            if words:
                lines.append(" ".join(words))
                words = []
            if current_paragraph is not None and (block, paragraph) != current_paragraph:
                lines.append("")
            current_line, current_paragraph = (block, paragraph, line), (block, paragraph)
        words.append(text)
        weighted += min(max(confidence, 0.0), 100.0) * len(text)
        letters += len(text)
    if words:
        lines.append(" ".join(words))
    return OcrPage(lines=lines, confidence=weighted / letters if letters else None)
