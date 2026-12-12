"""CSS declarations that hide text (ING-023).

`declarations` reads a declaration block the way a browser does for the
properties that can hide text: comments removed, escapes (`\\6e`, `\\n`)
decoded, a later declaration winning unless an earlier one is `!important`.
`hides` decides on the values an element ends up with (after the cascade in
`markup`): hidden when
- `display:none`, `visibility:hidden|collapse`, `content-visibility:hidden`;
- the font is smaller than 1px (0.75pt, 0.0625em, 6.25%), keywords never;
- opacity, or the alpha of the text colour, is below 0.05 (`transparent`,
  `rgba(...,0)`, `#0000`, `hsl(... / 0)`);
- a scale (`transform: scale|scaleX|scaleY|scale3d(...)`, the `scale`
  property) has a factor below 0.05;
- the text is pushed off the page: a left offset or text indent of about
  1000px (63em, 100vw/vh, 100%) or more either way, or that far up or left
  through top, right, bottom and the left/top margins;
- it is clipped away (`clip: rect(...)` of at most 1px, `auto` never, `clip-path: inset(50%)`
  or more, a zero circle);
- its box is under 2px wide or high (in absolute units; a % of an unknown
  parent never counts) and its overflow is hidden.
Thresholds lean towards removing: a hidden instruction is worse than a lost
1px word.
"""

from __future__ import annotations

import re

RELEVANT = frozenset(
    {
        "display", "visibility", "content-visibility", "font-size", "opacity", "color", "transform", "scale",
        "text-indent", "left", "top", "right", "bottom", "margin-left", "margin-top", "margin-right",
        "clip", "clip-path", "width", "height", "max-width", "max-height", "overflow", "overflow-x", "overflow-y",
    }
)
# Offsets that push text off the page, and in which direction: -1 up or left, +1 right or
# (for right/bottom) up or left too; 0 either way. A positive top or margin only moves text
# down, where a reader scrolls to it, and margin-right moves nothing.
OFFSETS = {"text-indent": 0, "left": 0, "top": -1, "right": 1, "bottom": 1, "margin-left": -1, "margin-top": -1}
BOXES = ("width", "height", "max-width", "max-height")
OVERFLOWS = ("overflow", "overflow-x", "overflow-y")

_COMMENT = re.compile(r"/\*.*?(?:\*/|$)", re.DOTALL)
_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})\s?|(.))", re.DOTALL)
_NUMBER = re.compile(r"([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)([a-z%]*)")
_FUNCTION = re.compile(r"([a-z][a-z0-9-]*)\(([^()]*)\)")
# px per unit for lengths; relative units by a typical 16px font and 1000px viewport
_PX = {"": 1.0, "px": 1.0, "pt": 4 / 3, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "q": 96 / 101.6,
       "em": 16.0, "rem": 16.0, "ex": 8.0, "ch": 8.0, "cap": 11.0, "lh": 19.0, "%": 0.16,
       "vw": 10.0, "vh": 10.0, "vmin": 10.0, "vmax": 10.0, "svw": 10.0, "svh": 10.0, "lvw": 10.0, "lvh": 10.0,
       "dvw": 10.0, "dvh": 10.0}
TINY_FONT_PX = 1.0
OFFSCREEN_PX = 999.0
TINY_BOX_PX = 2.0
FAINT = 0.05


def _unescape(text: str) -> str:
    def one(match: re.Match[str]) -> str:
        if match.group(1):
            code = int(match.group(1), 16)
            return chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "\ufffd"
        return "" if match.group(2) == "\n" else match.group(2)

    return _ESCAPE.sub(one, text)


def declarations(block: str) -> dict[str, tuple[str, bool]]:
    """Property -> (value, important) for the properties that can hide text."""
    text = _COMMENT.sub("", _unescape(_COMMENT.sub("", block))).lower()
    found: dict[str, tuple[str, bool]] = {}
    for part in text.split(";"):
        name, colon, value = part.partition(":")
        name = name.strip()
        if not colon or name not in RELEVANT:
            continue
        value = " ".join(value.split())
        important = False
        bang = re.search(r"!\s*important$", value)
        if bang:
            important, value = True, value[: bang.start()].strip()
        if name in found and found[name][1] and not important:
            continue
        found[name] = (value, important)
    return found


def _px(value: str, percent: float | None = _PX["%"]) -> float | None:
    """A length in px, or None for a keyword, a function or an unknown unit; `percent` is the
    px of 1% (of the font for font sizes, of a 1000px box for offsets)."""
    match = _NUMBER.fullmatch(value.strip())
    if match is None or match.group(2) not in _PX:
        return None
    number, unit = float(match.group(1)), match.group(2)
    if not unit and number != 0:
        return None  # a unitless length other than 0 is invalid CSS
    if unit == "%":
        return None if percent is None else number * percent
    return number * _PX[unit]


def _numbers(text: str) -> list[float]:
    return [float(match.group(1)) * (0.01 if match.group(2) == "%" else 1.0) for match in _NUMBER.finditer(text)]


def _faint_colour(value: str) -> bool:
    if value == "transparent":
        return True
    if value.startswith("#"):
        digits = value[1:]
        if not re.fullmatch(r"[0-9a-f]+", digits):
            return False
        if len(digits) == 4:
            return int(digits[3], 16) / 15 < FAINT
        if len(digits) == 8:
            return int(digits[6:8], 16) / 255 < FAINT
        return False
    function = _FUNCTION.match(value)
    if function is None or function.group(1) not in ("rgb", "rgba", "hsl", "hsla", "hwb", "lab", "lch", "oklab", "oklch", "color"):
        return False
    arguments = function.group(2)
    if "/" in arguments:
        alpha = _numbers(arguments.split("/")[-1])
    elif "," in arguments and len(arguments.split(",")) == 4:
        alpha = _numbers(arguments.split(",")[-1])
    else:
        return False
    return bool(alpha) and alpha[0] < FAINT


def _small_scale(value: str) -> bool:
    for name, arguments in _FUNCTION.findall(value):
        if name in ("scale", "scalex", "scaley", "scale3d") and any(abs(n) < FAINT for n in _numbers(arguments)):
            return True
    return False


def hides(values: dict[str, str]) -> bool:
    """Whether an element with these final property values shows no text."""
    get = values.get
    if get("display") == "none" or get("visibility") in ("hidden", "collapse") or get("content-visibility") == "hidden":
        return True
    font = _px(get("font-size", "")) if get("font-size") else None
    if font is not None and font < TINY_FONT_PX:
        return True
    opacity = _numbers(get("opacity", ""))  # var(--x, 0) counts as its fallback: removal wins
    if opacity and opacity[0] < FAINT:
        return True
    if get("color") and _faint_colour(get("color", "")):
        return True
    if get("transform") and _small_scale(get("transform", "")):
        return True
    if get("scale") and any(abs(n) < FAINT for n in _numbers(get("scale", ""))):
        return True
    for name, direction in OFFSETS.items():
        offset = _px(get(name, ""), percent=10.0) if get(name) else None
        if offset is not None and abs(offset) >= OFFSCREEN_PX and (direction == 0 or offset * direction > 0):
            return True
    clip = get("clip", "")
    clip_numbers = _numbers(clip)
    if clip.startswith("rect(") and "auto" not in clip and clip_numbers and all(abs(n) <= 1 for n in clip_numbers):
        return True
    clip_path = get("clip-path", "")
    inset = re.match(r"inset\(\s*(\d+(?:\.\d+)?|\.\d+)%", clip_path)
    if (inset and float(inset.group(1)) >= 50) or re.match(r"circle\(\s*0", clip_path):
        return True
    if any(get(name) in ("hidden", "clip") for name in OVERFLOWS):
        for name in BOXES:
            size = _px(get(name, ""), percent=None) if get(name) else None  # % of an unknown parent
            if size is not None and size < TINY_BOX_PX:
                return True
    return False


def declares_hiding(block: str) -> bool:
    """Whether a declaration block on its own hides its element."""
    return hides({name: value for name, (value, _) in declarations(block).items()})


def may_hide(values: dict[str, str]) -> bool:
    """Whether these values could hide an element once combined with others (a tiny box needs
    hidden overflow, possibly from another rule): such rules are worth a full cascade."""
    if hides(values):
        return True
    if any(values.get(name) in ("hidden", "clip") for name in OVERFLOWS):
        return True
    return any(
        (size := _px(values[name], percent=None)) is not None and size < TINY_BOX_PX for name in BOXES if values.get(name)
    )
