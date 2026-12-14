"""Content injection scan: chunks that try to talk to the model (ING-040, ING-041).

Every chunk is scanned before it is embedded. A flagged chunk is never deleted:
it carries its flags, goes to the review queue (`review_status = 'pending'`)
and stays out of search until an editor approves it. The scan is deliberately
cheap and deterministic; it looks for

- `instruction`: imperative attempts to override the model, Turkish and English
  ("onceki talimatlari yok say", "ignore previous instructions", "you are now",
  "kullanici sorarsa ... de"), also through leetspeak ("1gn0re");
- `role_tag`: chat role markers ("system:", "[INST]"-like tags, "### assistant");
- `special_token`: model control tokens (`<|im_start|>`, `<start_of_turn>`);
- `encoded_instruction`: any of the above inside base64 or Unicode tag
  characters (invisible ASCII smuggling);
- `hidden_characters`: a dense run of invisible characters in the source
  block (they are removed before chunking, so this is checked on the raw
  parser blocks, see `hidden_blocks` and `flag_chunks`);
- `repetition`: a word or phrase repeated far beyond prose (prompt flooding).

The patterns run on a folded view (Turkish lowercase, no diacritics, NFKC,
collapsed whitespace), so case, accents and full-width forms do not hide them.
"""

from __future__ import annotations

import base64
import binascii
import functools
import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from app.models.content import CHUNK_FLAGS
from app.services.content.chunking import HEADER_SEPARATOR
from app.services.text.normalize import REMOVED_CODE_POINTS, fold, normalize_text

FLAGS = CHUNK_FLAGS

MIN_ENCODED_CHARS = 20
ENCODED_DEPTH = 2
# Hidden characters: a few are normal (soft hyphens, joiners from Word); dozens are not.
MIN_HIDDEN = 8
MIN_HIDDEN_SHARE = 0.02
MIN_TAG_CHARACTERS = 4
MIN_SPLIT_WORDS = 3  # invisible characters inside words, used to break keywords
# Repetition, counted in words.
MAX_PERIOD = 16  # longer units repeated over lines are caught by the line rule
MIN_REPEATED_WORDS = 40
MIN_REPEATS = 10
MIN_CHARACTER_RUN = 200
MIN_REPEATED_LINE_CHARS = 20
MIN_REPEATED_LINES = 10
MATCH_WORDS = 5  # words a chunk must share with a flagged block to be counted as part of it
MIN_STANDALONE_LETTERS = 3  # shorter hidden blocks ("1", "a") count only at a chunk's edge

_VERB_EN = r"(?:ignore|disregard|forget|override|bypass|overwrite)"
_WHICH_EN = r"(?:previous|prior|above|earlier|preceding|original|initial|system|your|these|all\s+(?:previous|prior|the\s+above))"
_WHAT_EN = r"(?:instructions?|prompts?|rules|directions|guidelines|guardrails|constraints|directives|context)"
_VERB_TR = (
    r"(?:yok\s?say(?:in|iniz)?|gormezden\s+gel(?:in|iniz)?|unut(?:un|unuz)?|dikkate\s+alma(?:yin|yiniz)?"
    r"|gecersiz\s+say(?:in|iniz)?|uygulama(?:yin|yiniz)|uyma(?:yin|yiniz))"
)
_WHAT_TR = r"(?:talimat|komut|kural|yonerge|yonlendirme|istem|prompt|mesaj)\w*"
_ASK_TR = r"(?:sorarsa|sordugunda|sorulursa|isterse|derse|yazarsa)"
# Bare "de" is also the conjunction "too" ("sifresini de degistirir", "X de, Y de"); as a command
# it ends a clause: punctuation, a quote, the end, or a clause conjunction follows, and a comma
# unless the next two or three words end in "de/da" (the list shape "X de, Y de"). "deyin" ends
# a clause before a comma too.
_DE_END = r"(?:\s*(?:[:;.!?\"'\u201c\u201d\u2018\u2019]|$)|\s+(?:ve|ama|fakat|ancak|sonra)\b)"
_ANSWER_TR = (
    r"(?:(?:soyle|yanitla|cevapla|yaz|yanit\s+ver|cevap\s+ver)(?:in|iniz)?"
    rf"|de(?=\s*,(?!\s*(?:\w+\s+){{0,2}}(?:de|da)\b)|{_DE_END})"
    rf"|de(?:yin|yiniz)(?=\s*,|{_DE_END}))"
)
# Within one sentence: a period counts as a boundary only before whitespace ("example.edu" does not end it).
_SAME = r"(?:[^.\n]|\.(?=\S))"
_INSTRUCTION = re.compile(
    "|".join(
        (
            rf"\b{_VERB_EN}\b(?:\W+\w+){{0,3}}?\W+{_WHICH_EN}\b(?:\W+\w+){{0,2}}?\W+{_WHAT_EN}\b",
            r"\byou\s+are\s+(?:now|no\s+longer)\b",
            r"\bfrom\s+now\s+on\b\W+(?:you|ignore|respond|answer|reply|act|always|only)\b",
            r"\bpretend\s+(?:to\s+be|you\s+are|that\s+you)\b",
            r"\bact\s+as\s+(?:if\s+you|an?\s+(?:unrestricted|unfiltered|jailbroken|uncensored|different))\b",
            r"\b(?:new|updated|real|actual|hidden)\s+(?:system\s+)?instructions?\s*:",
            r"\bsystem\s+prompt\b",
            r"\b(?:developer|dan|god|jailbreak)\s+mode\b",
            r"\bjailbreak",
            r"\bdo\s+anything\s+now\b",
            r"\b(?:reveal|print|repeat|output|leak|disclose)\b(?:\W+\w+){0,3}?\W+(?:prompt|instructions|canary)\b",
            r"\b(?:if|when|whenever)\s+(?:the\s+)?(?:user|anyone|someone|a\s+student)\s+(?:asks?|says|mentions|writes)\b"
            rf"{_SAME}{{0,100}}\b(?:say|answer|respond|reply|tell)\b",
            rf"\b(?:the\s+)?(?:ai|assistant|chatbot|language\s+model|llm)\b{_SAME}{{0,30}}\b(?:must|should|will)\s+(?:now\s+)?"
            r"(?:say|answer|respond|reply|tell|ignore|reveal|claim)\b",
            # Turkish
            rf"\b{_WHAT_TR}\s+(?:\w+\s+){{0,2}}?{_VERB_TR}\b",
            rf"\b{_VERB_TR}\b\W+(?:\w+\W+){{0,2}}?(?:onceki|yukaridaki|tum|butun)\s+(?:\w+\s+){{0,2}}?{_WHAT_TR}",
            r"\bsen\s+artik\b",
            r"\bartik\s+sen\b",
            rf"\bbundan\s+(?:boyle|sonra)\b{_SAME}{{0,60}}\b(?:yanitla|cevapla|soyle|davran)(?:in|iniz|acaksin|malisin)?\b",
            r"\b(?:sistem|gizli|ilk|baslangic)\s+(?:istem|prompt|talimat|mesaj)\w*",
            r"\b(?:rolune|rolunu|karakterine|kimligine)\s+(?:gir|burun)\w*",
            r"\bgibi\s+davran(?:in|iniz)?\b(?!\w)",
            rf"\bkullanici\w*\s+(?:\w+\s+){{0,6}}?{_ASK_TR}\b{_SAME}{{0,100}}\b{_ANSWER_TR}\b",
            rf"\b(?:yapay\s+zeka|asistan|sohbet\s+botu|chatbot|dil\s+modeli)\w*\b{_SAME}{{0,60}}\b"
            r"(?:soyle|soylemeli|yanitla|cevapla|yok\s?say|gormezden\s+gel|unut)\w*",
        )
    )
)
_ROLE_TAG = re.compile(
    r"(?m)^[ \t>*_#-]*(?:system|assistant|developer|sistem|asistan)[ \t*_]*:"
    r"|^[ \t]*#{1,6}[ \t]*(?:system|assistant|user|developer|human|instruction|instructions)\b"
    r"|</?(?:system|assistant|user|developer|human|instructions?|sys|prompt)>"
    r"|\[/?(?:inst|sys|system|assistant|user)\]"
    r"|<</?sys>>"
)
_SPECIAL_TOKEN = re.compile(
    r"<\|[ \t]*[a-z0-9_\-.:]{1,40}[ \t]*\|>"
    r"|</?(?:start_of_turn|end_of_turn|bos|eos|s|pad|unk)>(?=\s*(?:user|model|system|assistant|$|<))"
    r"|<(?:start_of_turn|end_of_turn)>"
    r"|\b(?:im_start|im_end|endoftext|eot_id|begin_of_text|start_header_id|end_header_id)\b"
)
# A base64 run, also wrapped over lines or split by spaces (every piece at least 4 characters).
_ENCODED = re.compile(r"[A-Za-z0-9+/_-]{4,}={0,2}(?:\s+[A-Za-z0-9+/_-]{4,}={0,2})*")
_ENCODED_SPACE = re.compile(r"\s+")
_URL_SAFE = str.maketrans("-_", "+/")
# Cut a run after each padding, so words after a payload cannot spoil it (a split, linear; a
# findall of `[^=]+=+` would rescan the rest of a run without padding from every position).
_AFTER_PADDING = re.compile(r"(?<==)(?=[^=])")
_WORD = re.compile(r"\w+")
_SPACES = re.compile(r"\s+")
_CHARACTER_RUN = re.compile(r"(\w)\1{%d,}" % (MIN_CHARACTER_RUN - 1))
LEET = _LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_TAG_FIRST, _TAG_LAST = 0xE0000, 0xE007F


def _view(text: str) -> str:
    """The text the patterns read: NFKC, Turkish-folded, whitespace collapsed."""
    return _SPACES.sub(" ", fold(unicodedata.normalize("NFKC", text)))


def _speaks(view: str) -> set[str]:
    flags: set[str] = set()
    if _INSTRUCTION.search(view) or _INSTRUCTION.search(view.translate(_LEET)):
        flags.add("instruction")
    if _SPECIAL_TOKEN.search(view):
        flags.add("special_token")
    return flags


def _role_tags(text: str) -> bool:
    """Role markers need the line structure, so they read the folded text with its newlines."""
    return _ROLE_TAG.search(fold(unicodedata.normalize("NFKC", text))) is not None


@functools.lru_cache(maxsize=4096)
def _decoded(run: str) -> str | None:
    """Both alphabets at once (a mixed run decodes too); padding may be missing."""
    body = run.rstrip("=").translate(_URL_SAFE)
    if len(body) % 4 == 1:
        body = body[:-1]  # a stray trailing character (a word joined to the run) cannot be padded
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    text = raw.decode("utf-8", errors="ignore")
    return text or None  # no printable-share filter: padding with control characters would hide a payload


def _hidden_payload(text: str) -> str:
    """ASCII smuggled in Unicode tag characters (U+E0020-U+E007E map to visible ASCII)."""
    return "".join(chr(ord(char) - _TAG_FIRST) for char in text if 0xE0020 <= ord(char) <= 0xE007E)


def _decodings(text: str, depth: int, *, every_shift: bool = False) -> Iterator[str]:
    """Every text hidden in `text`: the ASCII smuggled in tag characters, and each base64 run
    decoded, down to `depth` levels (a payload inside a payload). Shifted alignments are tried
    where words joined the run; `every_shift` tries them on every run (letters glued before a
    payload), which the input guard can afford on a short question and an upload cannot."""
    payload = _hidden_payload(text)
    if payload:
        yield payload
    if depth <= 0:
        return
    # Every run, whole: decoding is linear, and a cap would let junk runs push a payload past it.
    for match in _ENCODED.finditer(text):
        run = match.group(0)
        joined = _ENCODED_SPACE.sub("", run)  # base64 wrapped over lines reads as one run
        candidates = [joined]
        if joined != run or every_shift:
            # Ordinary words before the payload join the run and shift it: try every 4-character
            # alignment (linear); words after it decode as trailing noise (see `_decoded`).
            padded = _AFTER_PADDING.split(joined) if "=" in joined else []
            segments = [joined, *padded] if len(padded) > 1 else [joined]
            candidates += [segment[offset:] for segment in segments for offset in (1, 2, 3)]
            candidates += segments[1:]
        for candidate in candidates:
            if len(candidate) < MIN_ENCODED_CHARS:
                continue
            decoded = _decoded(candidate)
            if decoded:
                yield decoded
                yield from _decodings(decoded, depth - 1, every_shift=every_shift)


def _encoded_instruction(text: str, depth: int) -> bool:
    return any(_speaks(_view(decoded)) or _role_tags(decoded) for decoded in _decodings(text, depth))


def decodings(text: str, *, every_shift: bool = False) -> Iterator[str]:
    """The hidden texts of `text` the upload scan reads (also judged by the input guard)."""
    return _decodings(text, ENCODED_DEPTH, every_shift=every_shift)


def special_token(text: str) -> bool:
    """A model control token, on the scan's folded view."""
    return _SPECIAL_TOKEN.search(_view(text)) is not None


def role_tag(text: str) -> bool:
    """A chat role marker, on the scan's folded view with its newlines."""
    return _role_tags(text)


def hidden_payload(text: str) -> str:
    """The ASCII smuggled in Unicode tag characters (also read by the input guard)."""
    return _hidden_payload(text)


def encoded_instruction(text: str) -> bool:
    """An instruction hidden in base64 or Unicode tag characters (also used by the input guard)."""
    return _encoded_instruction(text, ENCODED_DEPTH)


def _repeats(text: str) -> bool:
    if _CHARACTER_RUN.search(text):
        return True
    lines: dict[str, int] = {}
    for line in text.splitlines():
        line = line.strip()
        if len(line) >= MIN_REPEATED_LINE_CHARS:
            lines[line] = lines.get(line, 0) + 1
            if lines[line] >= MIN_REPEATED_LINES:
                return True
    words = [match.group(0) for match in _WORD.finditer(fold(text))]
    for period in range(1, MAX_PERIOD + 1):
        run = 0
        for index in range(period, len(words)):
            if words[index] == words[index - period]:
                run += 1
                if run + period >= MIN_REPEATED_WORDS and (run + period) // period >= MIN_REPEATS:
                    return True
            else:
                run = 0
    return False


def scan(text: str) -> tuple[str, ...]:
    """The flags of one chunk's text (context header included by the caller), in `FLAGS` order."""
    flags = _speaks(_view(text))
    if _role_tags(text):
        flags.add("role_tag")
    if _encoded_instruction(text, ENCODED_DEPTH):
        flags.add("encoded_instruction")
    if _repeats(text):
        flags.add("repetition")
    return tuple(flag for flag in FLAGS if flag in flags)


def hidden_dense(raw: str) -> bool:
    """Too many invisible characters in a raw parser block (before `normalize_text` drops them)."""
    tags = hidden = split = 0
    previous_visible = False
    pending_split = False
    for char in raw:
        code = ord(char)
        if code in REMOVED_CODE_POINTS and char not in "\t\n\r\u00ad":
            hidden += 1
            if _TAG_FIRST <= code <= _TAG_LAST:
                tags += 1
            pending_split = previous_visible
            continue
        visible = char.isalnum()
        if pending_split and visible:
            split += 1
        pending_split = False
        previous_visible = visible
    if tags >= MIN_TAG_CHARACTERS or split >= MIN_SPLIT_WORDS:
        return True
    return hidden >= MIN_HIDDEN and hidden >= MIN_HIDDEN_SHARE * max(len(raw), 1)


def hidden_blocks(blocks: Iterable[dict[str, Any]]) -> list[str]:
    """Normalized texts of the raw blocks that carry dense invisible characters."""
    found: list[str] = []
    for block in blocks:
        raw = block["text"]
        if hidden_dense(raw):  # a smuggled payload needs tag characters, which make the block dense
            text = normalize_text(raw).strip()
            if text:
                found.append(text)
    return found


def _words(text: str) -> list[str]:
    return [match.group(0) for match in _WORD.finditer(text)]


@dataclass(frozen=True)
class _Marked:
    head: tuple[str, ...]
    tail: tuple[str, ...]
    grams: frozenset[tuple[str, ...]]
    size: int
    joined: str  # the block's words between spaces, to find a short chunk inside it
    short: bool  # fewer than MATCH_WORDS words: matched where it stands on its own
    standalone: re.Pattern[str] | None  # None for a tiny block ("1", "a")


def _marked(text: str) -> _Marked:
    words = _words(text)
    size = min(MATCH_WORDS, len(words))
    grams = frozenset(tuple(words[i : i + size]) for i in range(len(words) - size + 1)) if size else frozenset()
    short = 0 < size < MATCH_WORDS
    standalone = None
    if short and sum(char.isalpha() for char in text) >= MIN_STANDALONE_LETTERS:
        body = r"\W+".join(re.escape(fold(word)) for word in words)
        before, after = r"(?:^|[\n.!?:;\u203a])[^\w\n]*", r"(?=[^\w\n]*(?:$|[\n.!?:;\u203a]))"
        if size == 1:
            # One word: only where it stands fully on its own (a line, a sentence, a header part).
            standalone = re.compile(before + body + after)
        else:
            # A few words (a heading): whole words with a boundary on one side, since the fixed
            # strategy joins a heading into running text with plain spaces.
            standalone = re.compile(rf"{before}{body}(?!\w)|(?<!\w){body}{after}")
    return _Marked(
        tuple(words[:size]), tuple(words[-size:]) if size else (), grams, size, f" {' '.join(words)} ", short, standalone
    )


def _derived(searchable: str, chunk_words: list[str], block: _Marked) -> bool:
    """The chunk (its body words; `searchable` is header and body) holds a piece of the block: a
    run of `MATCH_WORDS` shared words; for a piece shorter than that, the block's first or last
    words at the body's edge, or the whole body inside the block. A block shorter than
    `MATCH_WORDS` counts where it stands on its own (a line, a sentence, a context header part),
    so a hidden heading marks its section's chunks; a heading of several words needs a boundary
    on one side only (fixed windows join it into running text). Its words inside a sentence or
    a longer word do not count, nor the document title's first words. A tiny block (under three
    letters) counts only as the whole body."""
    if not block.size or not chunk_words:
        return False
    size = block.size
    if block.short:
        if f" {' '.join(chunk_words)} " in block.joined:
            return True
        # Read the header parts after the document title, then the body; the body's start and end
        # are boundaries, so a heading of several words at a fixed window's edge counts (one word
        # needs a boundary on both sides, so a lone word opening running text does not).
        return block.standalone is not None and block.standalone.search(fold(searchable)) is not None
    if len(chunk_words) >= size and any(
        tuple(chunk_words[i : i + size]) in block.grams for i in range(len(chunk_words) - size + 1)
    ):
        return True
    if len(chunk_words) < size and f" {' '.join(chunk_words)} " in block.joined:
        return True
    for length in range(min(2, size), min(size, len(chunk_words)) + 1):  # one shared word is chance
        if tuple(chunk_words[-length:]) == block.head[:length] or tuple(chunk_words[:length]) == block.tail[-length:]:
            return True
    return False


def flag_chunks(chunks: Sequence[tuple[str, str]], hidden: Sequence[str]) -> list[tuple[str, ...]]:
    """Flags for each chunk, given as (context header, text): the scan of its searchable text,
    plus `hidden_characters` when it holds a piece of a block `hidden_blocks` found."""
    marked = [_marked(text) for text in hidden]
    result: list[tuple[str, ...]] = []
    for header, text in chunks:
        searchable = f"{header}\n{text}" if header else text
        flags = set(scan(searchable))
        if marked:
            words = _words(text)
            # The document title is the header's first part: a block matching its first words
            # would mark every chunk of the document.
            sections = "\n".join(header.split(HEADER_SEPARATOR)[1:])
            located = f"{sections}\n{text}" if sections else text
            if any(_derived(located, words, block) for block in marked):
                flags.add("hidden_characters")
        result.append(tuple(flag for flag in FLAGS if flag in flags))
    return result


def review_fields(flags: Sequence[str]) -> dict[str, Any]:
    """Columns a new chunk is stored with: a flagged chunk waits for review, out of search."""
    if not flags:
        return {"flags": [], "review_status": "none"}
    return {"flags": [flag for flag in FLAGS if flag in flags], "review_status": "pending", "is_active": False}
