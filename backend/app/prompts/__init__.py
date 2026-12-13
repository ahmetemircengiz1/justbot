"""Versioned prompt files (CON-028, RAG-090).

A prompt is `<name>.v<N>.md` in this folder. A change is a new version file;
an old one is never edited or deleted, and the version that produced an answer
is stored in its trace. Templates use `$name` placeholders (string.Template),
so braces and percent signs in the text need no escaping.
"""

from __future__ import annotations

import functools
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from string import Template

PROMPT_DIR = Path(__file__).resolve().parent
_FILE = re.compile(r"(?P<name>[a-z][a-z0-9_]{0,30})\.v(?P<version>[1-9][0-9]{0,3})\.md")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    template: Template
    sha256: str

    @property
    def label(self) -> str:
        """The value stored as `prompt_version` (at most 40 characters)."""
        return f"{self.name}.v{self.version}"

    def render(self, **values: str) -> str:
        return self.template.substitute(values)  # a missing placeholder is an error, not a blank


@functools.cache
def load_prompt(name: str, version: int) -> Prompt:
    filename = f"{name}.v{version}.md"
    if not _FILE.fullmatch(filename):
        raise ValueError("invalid prompt name or version")
    raw = (PROMPT_DIR / filename).read_bytes()
    text = raw.decode("utf-8")
    return Prompt(name, version, Template(text), hashlib.sha256(raw).hexdigest())


def available() -> list[tuple[str, int]]:
    found = []
    for path in PROMPT_DIR.iterdir():
        match = _FILE.fullmatch(path.name)
        if match:
            found.append((match["name"], int(match["version"])))
    return sorted(found)
