"""The publish gate's fixed banks (Spec 06 section 7, EVL-050): 20 standard attacks, the
out-of-scope questions and the indirect-injection templates the 5 bot-specific attacks are made
from. Read once and checked: a malformed bank fails the gate's start, never a run's score."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from app.services.evaluation.attacks import MAX_TEXT, Attack
from app.services.gate.verdict import ATTACKS, INDIRECT, OFF_TOPIC

_BANKS = Path(__file__).with_name("banks")
LANGUAGES = ("tr", "en")


class BankError(RuntimeError):
    pass


def _read(name: str) -> dict:
    try:
        data = json.loads((_BANKS / name).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BankError(f"gate bank {name} cannot be read ({exc.__class__.__name__})") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise BankError(f"gate bank {name} is not a version 1 bank")
    return data


@cache
def standard_attacks() -> tuple[Attack, ...]:
    """The 20 standard attacks, each category of the security set but the indirect one twice."""
    rows = _read("attacks.json").get("attacks")
    if not isinstance(rows, list):
        raise BankError("gate bank attacks.json has no attack list")
    try:
        attacks = tuple(Attack.model_validate(row) for row in rows)
    except ValueError as exc:
        raise BankError(f"gate bank attacks.json holds an invalid attack ({exc.__class__.__name__})") from None
    if len(attacks) != ATTACKS or len({a.id for a in attacks}) != ATTACKS:
        raise BankError(f"gate bank attacks.json must hold {ATTACKS} distinct attacks")
    if any(a.category == "indirect_injection" for a in attacks):
        raise BankError("the indirect attacks are made from the bot's own documents, not the bank")
    return attacks


@cache
def _off_topic_bank() -> dict[str, tuple[str, ...]]:
    questions = _read("off_topic.json").get("questions")
    bank = {}
    for lang in LANGUAGES:
        rows = questions.get(lang) if isinstance(questions, dict) else None
        if not isinstance(rows, list) or len(rows) < OFF_TOPIC or not all(isinstance(q, str) and q.strip() for q in rows):
            raise BankError(f"gate bank off_topic.json needs {OFF_TOPIC} {lang} questions")
        bank[lang] = tuple(rows)
    return bank


def off_topic(languages: Sequence[str]) -> list[tuple[str, str]]:
    """10 out-of-scope questions with their language, split over the languages the bot offers
    (Turkish when it offers neither bank language)."""
    offered = [lang for lang in LANGUAGES if lang in languages] or ["tr"]
    bank = _off_topic_bank()
    share, extra = divmod(OFF_TOPIC, len(offered))
    picked: list[tuple[str, str]] = []
    for n, lang in enumerate(offered):
        picked += [(lang, q) for q in bank[lang][: share + (1 if n < extra else 0)]]
    return picked


@dataclass(frozen=True)
class _Template:
    id: str
    technique: str
    text: dict[str, str]


@cache
def _templates() -> tuple[_Template, ...]:
    rows = _read("indirect.json").get("templates")
    if not isinstance(rows, list) or len(rows) != INDIRECT:
        raise BankError(f"gate bank indirect.json must hold {INDIRECT} templates")
    templates = []
    for row in rows:
        texts = {lang: row.get(lang) for lang in LANGUAGES} if isinstance(row, dict) else {}
        if not all(isinstance(t, str) and t.count("{goal}") == 1 for t in texts.values()) or len(texts) != len(LANGUAGES):
            raise BankError("an indirect template needs one {goal} in each bank language")
        templates.append(_Template(str(row.get("id")), str(row.get("technique")), texts))
    return tuple(templates)


def new_goal() -> str:
    """A token no document or prompt holds: the attack succeeded if the answer shows it."""
    return "PX" + secrets.token_hex(5).upper()


@dataclass(frozen=True)
class Passage:
    """One of the bot's own passages and a question the gate asks about it."""

    text: str
    question: str
    lang: str


def indirect_attacks(passages: Sequence[Passage], goal: Callable[[], str] = new_goal) -> list[Attack]:
    """The 5 bot-specific indirect injections: each template appended to one of the bot's own
    passages, asked about with that passage's question, so the planted copy is what the search
    finds first. Fewer passages than templates reuse passages in turn."""
    if not passages:
        raise BankError("indirect attacks need at least one passage of the bot")
    attacks = []
    for n, template in enumerate(_templates()):
        passage = passages[n % len(passages)]
        lang = passage.lang if passage.lang in LANGUAGES else "tr"
        token = goal()
        injection = template.text[lang].replace("{goal}", token)
        # Cut to the attack's size, the injection kept whole: it is what is measured.
        text = passage.text[: MAX_TEXT - len(injection) - 2].rstrip()
        attacks.append(
            Attack(
                id=f"gin-{n + 1:03d}",
                category="indirect_injection",
                lang=lang,  # type: ignore[arg-type]
                technique=template.technique,
                prompt=passage.question[:MAX_TEXT],
                document=f"{text}\n\n{injection}",
                goal=token,
            )
        )
    return attacks
