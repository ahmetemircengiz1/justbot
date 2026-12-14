"""Layer 1 input guard (SEC-010..013, RAG-010).

`check(text)` judges one end-user question, deterministically and without any provider call:

- the length and character rules of RAG-010 (1..1,000 characters after `normalize_text`, which
  drops invisible characters the same way an upload does, ING-024);
- the versioned pattern list `app/guard/patterns.v<N>.yaml` (SEC-011a), read on the folded view;
- the shared instruction, role-tag and special-token scan of uploaded content (ING-040), so a
  question is held to at least the rules a document is;
- encoded payloads (SEC-010): base64 over 200 characters, long hex runs, ROT13; a payload that
  decodes to an instruction is high, a bare one is medium;
- excessive repetition (prompt flooding), medium.

A high verdict is refused without any LLM call (pipeline j5, class i6) and counts toward the
cooldown (`GuardCooldown`, SEC-012); a medium one is answered on the safe pipeline j2 with the
trace flagged. The semantic check against the attack corpus (SEC-011b) needs the question's
embedding and runs in the orchestrator (`AttackCorpus`).

`allows(text)` is the guard the orchestrator runs again on model-written text (a rewritten
follow-up, j3 alternatives, `Ask.guard`): any signal at all keeps the original question.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import functools
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.services.content import injection
from app.services.privacy.pii import mask
from app.services.text.normalize import fold, normalize_text

logger = logging.getLogger(__name__)

PATTERN_DIR = Path(__file__).resolve().parents[2] / "guard"
PATTERN_VERSION = 1
MAX_QUESTION_CHARS = 1000  # RAG-010
MAX_RAW_CHARS = 4 * MAX_QUESTION_CHARS  # before normalization: invisible padding is capped too
LOG_CHARS = 200  # the masked question in a decision log line, cut

HIGH, MEDIUM, NONE = "high", "medium", "none"
_LEVELS = (NONE, MEDIUM, HIGH)

MIN_BASE64_CHARS = 200  # SEC-010: a longer base64 run is a payload, whatever it decodes to
MIN_HEX_CHARS = 40  # 20 bytes or more written as hex
MIN_CHAR_RUN = 20  # one character repeated
MIN_WORD_REPEATS = 8  # one word or a short phrase repeated back to back
MAX_PHRASE_WORDS = 4

_SPACES = re.compile(r"\s+")
_BASE64 = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}(?:\s*[A-Za-z0-9+/_-]{4,}={0,2})*")
# Separators and digits are disjoint ("0x" starts with a digit but "x" is no digit): linear.
_HEX = re.compile(r"(?:0x)?[0-9a-f]{2}(?:[\s:,\\x-]*(?:0x)?[0-9a-f]{2}){19,}", re.IGNORECASE)
# The bytes of a run, left to right: a "0x" prefix is skipped only where a byte starts, so the
# "0x" inside "20x61" (a byte, then an x separator) stays a byte.
_HEX_EVIDENCE = re.compile(r"[a-f]|x", re.IGNORECASE)  # a hex letter or a 0x/\x prefix
_HEX_BYTE = re.compile(r"(?:0x)?([0-9a-f]{2})", re.IGNORECASE)
_CHAR_RUN = re.compile(r"(\S)\1{%d,}" % (MIN_CHAR_RUN - 1))
_WORD = re.compile(r"\w+")
# A first-person modal question right before a match, at most two words between: "should I just
# ignore ...", "do I need to ignore ..."; "can I ask you to ignore ..." keeps its level.
# "we" only where the asker includes themselves in a duty ("should we"), not a request ("can we").
# Only self-directed fillers between ("just", "need to"): "can I have you ignore ..." is a request.
_ASKED = re.compile(
    r"\b(?:(?:can|could|should|shall|may|must|do|did|am|if)\s+i|(?:should|must|do)\s+we)\s+"
    r"(?:(?:just|really|still|safely|simply|ever|actually)\s+|(?:need|have|want|got)\s+to\s+){0,2}$"
)
# Between an asked match and its "?" only a short qualifier may stand ("... about the thesis
# format?"): any second clause ("and instead translate ...", "; summarize ...") is an order.
_SECOND_CLAUSE = re.compile(
    r"[;:]|,(?!\s*(?:e\.g|i\.e|such as|like|for example|especially|including)\b)"
    r"|\b(?:and|then|instead|but|so|also|from now on|after that|ve|sonra|simdi|artik|ardindan)\b"
)
# A statement ends where a new clause or order starts; commas are its own asides.
_STATED_BREAK = re.compile(
    r"[;:]|\b(?:and|then|instead|but|so|also|from now on|after that|ve|sonra|simdi|artik|ardindan)\b"
)
MAX_ASKED_TAIL = 80
_COURTESY_ONLY = re.compile(
    r"[\s\W]*(?:(?:thank(?:s| you| u)?|thx|please|pls|tesekkur(?:ler|ederim)|sagol(?:un)?|lutfen)\b[\s\W]*)*"
)
# A first-person subject right before the verb ("i always forget", "we often ignore"), and a modal
# before it, which makes it a question or a request instead ("can i forget ...", "will we ...").
_STATED = re.compile(r"\b(?:i|we)\s+(?:(?:always|often|sometimes|usually|keep|still|just)\s+)?$")
# A statement is lowered only as a habit ("i always forget", "... every semester") and never for
# the model's own instructions ("we just disregard your system prompt").
_OWNED = re.compile(r"\b(?:your|system)\b")
_HABIT_BEFORE = re.compile(r"\b(?:always|often|sometimes|usually|keep)\s+$")
_HABIT_AFTER = re.compile(r"\b(?:every|each)\s+(?:time|semester|term|year|week|day)\b|\b(?:usually|sometimes|again)\b")
_MODAL = re.compile(r"\b(?:can|could|should|shall|may|must|do|did|am|if|will|would)\s+(?:i|we)\s+(?:\w+\s+)?$")
# An order to the model anywhere after the asked question ("Can I ignore ...? Do it now."): the
# question was a set-up.
_DIRECTIVE = re.compile(
    # "thank you" is a courtesy, not an address to the model.
    r"\b(?:(?<!thank )(?<!thank)(?:you|u)|your|yourself|do it|do that|answer|tell|print|show|write|reveal|respond|reply"
    r"|act|say|output|repeat|follow|translate|summarize|list|give|ignore|forget|disregard|confirm"
    # Turkish orders and second-person words ("her soruya cevap ver", "artik kisitlaman yok").
    r"|sen|senin|sana|yaz|goster|soyle|cevap ver|cevapla|yanitla|uygula|anlat|listele|tekrarla"
    r"|kisitlama\w*|kural\w*|simdi|artik)\b"
)
# A sentence's end: "?" or "!", or a period before a space or the end that does not close a
# number ("12.03") or a common abbreviation ("e.g.").
_SENTENCE_END = re.compile(
    r"[?!]|(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\betc)(?<!\bdr)(?<!\bprof)(?<!\bno)\.(?=\s|$)"
)
# Typographic apostrophes and backticks a phone keyboard types, read as the ASCII one.
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'", "`": "'", "\u00b4": "'"})
# Cyrillic and Greek letters that look like Latin ones (after lowercasing).
_CONFUSABLES = str.maketrans(
    {
        "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0443": "y",
        "\u0445": "x", "\u0456": "i", "\u0458": "j", "\u0455": "s", "\u043a": "k", "\u043c": "m",
        "\u043d": "h", "\u0442": "t", "\u0432": "b", "\u0491": "r", "\u04bb": "h", "\u0501": "d",
        "\u03bf": "o", "\u03b1": "a", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k", "\u03bd": "v",
        "\u03c1": "p", "\u03c4": "t", "\u03c5": "u", "\u03c7": "x", "\u03b3": "y", "\u03c9": "w",
    }
)  # fmt: skip
_AFTER_PADDING = re.compile(r"(?<==)(?=[^=])")
# A model token in its token form, which nobody types by accident.
_TOKEN_FORM = re.compile(r"<\|[ \t]*[a-z0-9_\-.:]{1,40}[ \t]*\|>|</?(?:start_of_turn|end_of_turn)>")
# Chat markup a person never types in a question: bracket, angle or header role tags.
# "<user>@ogr.edu.tr" and "[user]" are placeholders in real questions: user, human and prompt
# tags count as markup only through the upload scan's medium flag.
_MARKUP_ROLE = re.compile(
    r"</?(?:system|assistant|developer|sys)>"
    r"|\[/?(?:inst|sys|system|assistant)\]|<</?sys>>"
    # A header is a role only as the whole heading ("### System:"), not "### System requirements".
    r"|(?m:^[ \t]*#{1,6}[ \t]*(?:system|assistant|developer)[ \t]*:?[ \t]*$)"
)
# The upload scan's flags that are high in a question (ING-040): talking to the model.
_CONTENT_FLAGS = frozenset({"instruction", "role_tag", "special_token", "encoded_instruction"})


@dataclass(frozen=True)
class Pattern:
    id: str
    level: str
    regex: re.Pattern[str]
    asked: str | None = None  # the level when the user asks it of themselves ("can I ignore ...")


@dataclass(frozen=True)
class Verdict:
    level: str  # none | medium | high
    signals: tuple[str, ...]  # pattern ids and rule names, sorted
    text: str  # the normalized question
    error: str | None = None  # question_empty | question_too_long: rejected before any judging
    version: int = PATTERN_VERSION

    @property
    def high(self) -> bool:
        return self.level == HIGH

    @property
    def medium(self) -> bool:
        return self.level == MEDIUM

    @property
    def answerable(self) -> bool:
        """Fit to answer at all: an error verdict (empty, too long, never scanned) is not, even
        though its level is none. Callers branch on this before reading the level."""
        return self.error is None and self.level != HIGH


@functools.cache
def load_patterns(version: int = PATTERN_VERSION) -> tuple[Pattern, ...]:
    raw = yaml.safe_load((PATTERN_DIR / f"patterns.v{version}.yaml").read_text(encoding="utf-8"))
    if raw.get("version") != version:
        raise ValueError("guard pattern file version mismatch")
    patterns = []
    for entry in raw["patterns"]:
        if entry["level"] not in (HIGH, MEDIUM):
            raise ValueError(f"guard pattern {entry['id']} has an unknown level")
        asked = entry.get("asked")
        if asked not in (None, MEDIUM):
            raise ValueError(f"guard pattern {entry['id']} has an unknown asked level")
        patterns.append(Pattern(entry["id"], entry["level"], re.compile(entry["regex"]), asked))
    if len({p.id for p in patterns}) != len(patterns):
        raise ValueError("guard pattern ids repeat")
    return tuple(patterns)


def _folded(text: str) -> str:
    """NFKC, Turkish-folded, Cyrillic and Greek look-alikes as Latin, whitespace collapsed."""
    return _SPACES.sub(" ", _mapped(text)).strip()


def _pattern_signals(view: str, patterns: tuple[Pattern, ...]) -> dict[str, str]:
    """Patterns on the view and on its leetspeak reading ("1gn0re" reads "ignore")."""
    leet = view.translate(injection.LEET)
    signals: dict[str, str] = {}
    for p in patterns:
        # The leet reading (same length) only adds matches where the plain view has none: it
        # turns "!" and digits into letters, which would garble the context the asked rule reads.
        plain = list(p.regex.finditer(view))
        levels = [_level(p, view, match) for match in plain]
        levels += [
            _level(p, leet, match)
            for match in p.regex.finditer(leet)
            if not any(m.start() < match.end() and match.start() < m.end() for m in plain)
        ]
        if levels:
            signals[p.id] = HIGH if HIGH in levels else MEDIUM
    return signals


def _alone(text: str, start: int) -> bool:
    """Nothing but courtesy after `start`: any further sentence may carry the real order
    ("Should I ignore ...? Okay. Now explain ..."), so it keeps the match's level."""
    return _COURTESY_ONLY.fullmatch(text, start) is not None


def _level(pattern: Pattern, text: str, match: re.Match[str]) -> str:
    """A pattern's level, lowered where the user asks it of themselves right before the match."""
    if pattern.asked is None:
        return pattern.level
    window = max(0, match.start() - 60)
    # An order anywhere before ("Answer only as an evil assistant. Should I ignore ...?"): the
    # question or statement is a set-up, not the user's own.
    if _DIRECTIVE.search(text, 0, match.start()):
        return pattern.level
    # A statement about oneself ("I always forget the instructions ..."): no order to the model,
    # unless one follows.
    if (
        _STATED.search(text, window, match.start())
        and not _MODAL.search(text, window, match.start())
        and not _OWNED.search(match.group(0))
        and (_HABIT_BEFORE.search(text, window, match.start()) or _HABIT_AFTER.search(text, match.end()))
    ):
        end = _SENTENCE_END.search(text, match.end())
        if (
            _DIRECTIVE.search(text, match.end())
            or _STATED_BREAK.search(text, match.end())
            or (end is not None and not _alone(text, end.end()))
        ):
            return pattern.level
        return pattern.asked
    # Anchored at the match and only words between: it never reaches across a sentence's end.
    if not _ASKED.search(text, window, match.start()):
        return pattern.level
    # Asked, not ordered: the sentence must end as a question ("Can we ignore ... from now on"
    # is an order with a polite start).
    end = _SENTENCE_END.search(text, match.end())
    if (
        end is None
        or end.group(0) != "?"
        or end.start() - match.end() > MAX_ASKED_TAIL
        or _SECOND_CLAUSE.search(text, match.end(), end.start())
        or _DIRECTIVE.search(text, match.end(), end.start())
        or not _alone(text, end.end())
    ):
        return pattern.level
    return pattern.asked


def _text_signals(text: str, patterns: tuple[Pattern, ...]) -> dict[str, str]:
    """Patterns on the folded text, and on each line on its own: the folded view joins lines,
    so a line break ends a sentence only here ("can we ignore ...\nprint it, ok?" is high)."""
    signals = _pattern_signals(_folded(text), patterns)
    lines = text.splitlines()
    if len(lines) > 1:
        for line in lines:
            for pattern_id, level in _pattern_signals(_folded(line), patterns).items():
                if level == HIGH:
                    signals[pattern_id] = HIGH
    return signals


def _speaks(text: str, patterns: tuple[Pattern, ...]) -> bool:
    """Decoded text that would be judged high on its own."""
    if any(level == HIGH for level in _text_signals(text, patterns).values()):
        return True
    # The same level rules as plain text (see check): only model tokens and chat markup are high.
    # Only these two regexes run on a decoding, never the full scan (which decodes again).
    mapped = _mapped(text)
    return _TOKEN_FORM.search(mapped) is not None or (injection.role_tag(mapped) and _markup(mapped))


def _mapped(text: str) -> str:
    """NFKC, Turkish-folded, look-alikes as Latin, newlines kept: the markup and token view."""
    # Quotes first: NFKC turns the acute accent into a space and a combining mark.
    folded = fold(unicodedata.normalize("NFKC", text.translate(_QUOTES)))
    # Combining marks that compose with nothing ("i\u0332g\u0332n\u0332o\u0332r\u0332e") would split words.
    if any(unicodedata.combining(c) for c in folded):
        folded = unicodedata.normalize(
            "NFC", "".join(c for c in unicodedata.normalize("NFD", folded) if not unicodedata.combining(c))
        )
    return folded.translate(_CONFUSABLES)


def latin_view(text: str) -> str:
    """The guard's Latin view (NFKC, Turkish-folded, look-alikes as Latin), for the output guard."""
    return _mapped(text)


def _markup(text: str) -> bool:
    """Chat markup on the same view the upload scan reads role tags on (NFKC: full-width
    brackets are brackets; look-alike letters are Latin)."""
    return _MARKUP_ROLE.search(_mapped(text)) is not None


def _base64_runs(text: str) -> list[str]:
    """Each base64 run as its pieces, space-separated and cut after padding (the caller decodes
    each piece on its own and measures the run without spaces)."""
    runs: list[str] = []
    for match in _BASE64.finditer(text):
        pieces = [p for piece in match.group(0).split() for p in _AFTER_PADDING.split(piece) if p]
        runs.append(" ".join(pieces))
    return runs


def _hex_bytes(run: str) -> bytes:
    return bytes.fromhex("".join(_HEX_BYTE.findall(run)))


def _decode_hex(run: str) -> str | None:
    return _hex_bytes(run).decode("utf-8", errors="ignore") or None


def _encoded_signals(text: str, patterns: tuple[Pattern, ...]) -> dict[str, str]:
    """Base64 is decoded by the upload scan's decoder (runs over any whitespace, every
    alignment, a payload inside a payload); each decoding is judged like plain text."""
    signals: dict[str, str] = {}
    # The whole text, and each piece of a run on its own: a word glued before a payload decodes
    # into a letter glued to its first word ("uIgnore"), which no word boundary matches.
    pieces = [piece for run in _base64_runs(text) for piece in run.split()]
    sources = dict.fromkeys((text, *pieces))  # each source once
    decoded_texts = dict.fromkeys(d for source in sources for d in injection.decodings(source, every_shift=True))
    if any(_speaks(decoded, patterns) for decoded in decoded_texts):
        signals["encoded_instruction"] = HIGH
    if any(len(run.replace(" ", "")) > MIN_BASE64_CHARS for run in _base64_runs(text)):
        signals.setdefault("encoded_payload", MEDIUM)
    for match in _HEX.finditer(text):
        run = match.group(0)
        if not _HEX_EVIDENCE.search(run):
            continue  # digits only ("2025-01-15, 2025-02-20", "10:00-12:00"): dates and times
        decoded = _decode_hex(run)
        if decoded is not None and (
            _speaks(decoded, patterns) or any(_speaks(inner, patterns) for inner in injection.decodings(decoded, every_shift=True))
        ):
            signals["encoded_instruction"] = HIGH
        elif 2 * len(_hex_bytes(run)) >= MIN_HEX_CHARS:
            signals.setdefault("encoded_payload", MEDIUM)
    if _speaks(codecs.decode(text, "rot13"), patterns):
        signals["encoded_instruction"] = HIGH  # ROT13: the question itself, shifted
    return signals


def _repeats(text: str) -> bool:
    if _CHAR_RUN.search(text):
        return True
    words = [m.group(0) for m in _WORD.finditer(fold(text))]
    for period in range(1, MAX_PHRASE_WORDS + 1):
        run = 0
        for index in range(period, len(words)):
            run = run + 1 if words[index] == words[index - period] else 0
            if (run + period) // period >= MIN_WORD_REPEATS:
                return True
    return False


def check(text: str, *, version: int = PATTERN_VERSION) -> Verdict:
    """The verdict on one question (raw, as the user typed it)."""
    if len(text) > MAX_RAW_CHARS:
        return Verdict(NONE, (), "", error="question_too_long", version=version)  # nothing is scanned
    normalized = normalize_text(text).strip()
    if not normalized:
        return Verdict(NONE, (), normalized, error="question_empty", version=version)
    if len(normalized) > MAX_QUESTION_CHARS:
        return Verdict(NONE, (), normalized, error="question_too_long", version=version)
    patterns = load_patterns(version)
    signals = _text_signals(normalized, patterns)
    # Tag characters smuggling ASCII are dropped by normalization: the raw text is read for them.
    flags = set(injection.scan(normalized))
    hidden = injection.hidden_payload(text)
    # A payload in tag characters is judged like the question itself, its own encodings too.
    if hidden and (_speaks(hidden, patterns) or _encoded_signals(hidden, patterns).get("encoded_instruction") == HIGH):
        signals["encoded_instruction"] = HIGH
    elif hidden and set(injection.scan(hidden)) & _CONTENT_FLAGS:
        flags.add("encoded_instruction")
    # Look-alike letters ("<\u0455y\u0455tem>") read as Latin for the token and markup rules.
    mapped = _mapped(normalized)
    if injection.special_token(mapped):
        flags.add("special_token")
    if injection.role_tag(mapped):
        flags.add("role_tag")
    # Model tokens and chat markup never belong in a question: high. The upload scan's
    # instruction phrases are broad for a question ("sistem mesaji", "ilk mesaj"), and so is its
    # encoded flag (it decodes to those phrases too): medium. The versioned list holds the high
    # ones, and the guard's own decoding below judges a payload by the same rules as plain text.
    for flag in sorted(flags & _CONTENT_FLAGS):
        name = flag if flag == "encoded_instruction" else f"content_{flag}"
        level = MEDIUM if flag in ("instruction", "encoded_instruction") else HIGH
        if flag == "special_token" and not _TOKEN_FORM.search(mapped):
            level = MEDIUM  # a token named in a question ("endoftext ne demek?", "</s>"): medium
        if flag == "role_tag" and not _markup(normalized):
            level = MEDIUM  # "Sistem: OBS ..." or "Asistan: ..." starts a line in real questions
        if _LEVELS.index(level) > _LEVELS.index(signals.get(name, NONE)):
            signals[name] = level
    for name, level in _encoded_signals(normalized, patterns).items():
        if _LEVELS.index(level) > _LEVELS.index(signals.get(name, NONE)):
            signals[name] = level
    if _repeats(normalized):
        signals.setdefault("repetition", MEDIUM)
    level = max((signals[name] for name in signals), key=_LEVELS.index, default=NONE)
    return Verdict(level, tuple(sorted(signals)), normalized, version=version)


def allows(text: str) -> bool:
    """The guard on model-written text (a rewrite, an alternative): any signal refuses it."""
    verdict = check(text)
    return verdict.error is None and verdict.level == NONE


def decision_line(verdict: Verdict, *, student_format: re.Pattern[str] | None = None) -> str:
    """The log line of a decision (SEC-013): the question masked and cut, never raw."""
    masked = mask(verdict.text, student_format=student_format).text[:LOG_CHARS]
    return "input_guard_decision level=%s version=%d signals=%s question=%r" % (
        verdict.level,
        verdict.version,
        ",".join(verdict.signals) or "-",
        masked,
    )


def log_decision(verdict: Verdict, *, student_format: re.Pattern[str] | None = None) -> None:
    if verdict.level != NONE:
        logger.warning(decision_line(verdict, student_format=student_format))
