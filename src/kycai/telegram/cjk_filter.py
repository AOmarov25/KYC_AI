"""Strip / translate stray CJK characters that leak from multilingual
LLMs into Russian or English replies.

The abliterated Qwen 3.6 / 3-Coder models we run have substantial
Chinese training data and will sometimes emit Chinese particles
mid-sentence in a Russian reply — usually ``前者`` ("the former"),
``后者`` ("the latter"), ``因此`` ("therefore"), ``但是`` ("however"),
etc. The user sees gibberish; the rest of the sentence reads fine.

Detection:
* When the surrounding prose is overwhelmingly Cyrillic or Latin,
  and a CJK run appears, we treat it as leakage.
* When the *whole* message is CJK (a legitimate Chinese question /
  answer), we leave it untouched — same when a code block contains
  Chinese identifiers.

Repair:
* Common particles are translated via a small lookup table tuned to
  what we actually see in production logs.
* Anything else gets stripped — better a small ellipsis than a glyph
  the user can't read.

The filter runs inside ``markdown_to_telegram_html``, *after*
fence/inline-code extraction (so CJK strings inside code blocks are
preserved), and before LaTeX → Unicode and html.escape.
"""

from __future__ import annotations

import re
from typing import Final

import structlog

log = structlog.get_logger(__name__)

# Unicode ranges that count as CJK for the purposes of this filter:
#   * CJK Unified Ideographs              U+4E00..U+9FFF
#   * Hiragana                            U+3040..U+309F
#   * Katakana                            U+30A0..U+30FF
#   * CJK Extension A                     U+3400..U+4DBF
#   * CJK Compatibility Ideographs        U+F900..U+FAFF
#   * Halfwidth/Fullwidth forms (Hangul)  U+AC00..U+D7AF
_CJK_RE: Final[re.Pattern[str]] = re.compile(
    r"[一-鿿぀-ゟ゠-ヿ"
    r"㐀-䶿豈-﫿가-힯]+"
)

_CYRILLIC_RE: Final[re.Pattern[str]] = re.compile(r"[Ѐ-ӿ]")
_LATIN_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z]")

# Common Chinese particles / connectives the abliterated Qwen models
# leak. Longer keys go first via length-sort in the substitution loop.
# Maps cover both simplified (CN) and traditional (TW/HK) variants.
_REPLACEMENTS_RU: Final[dict[str, str]] = {
    "前者": "первый",
    "後者": "второй",
    "后者": "второй",
    "然後": "затем",
    "然后": "затем",
    "因此": "поэтому",
    "所以": "поэтому",
    "但是": "однако",
    "如果": "если",
    "因为": "потому что",
    "因為": "потому что",
    "应该": "следует",
    "應該": "следует",
    "需要": "нужно",
    "通过": "через",
    "通過": "через",
    "其中": "при этом",
    "对于": "для",
    "對於": "для",
    "关于": "относительно",
    "關於": "относительно",
    "可以": "можно",
    "或者": "или",
    "另外": "кроме того",
    "例如": "например",
    "比如": "например",
    "其实": "на самом деле",
    "其實": "на самом деле",
    "这样": "так",
    "這樣": "так",
    "也就是": "то есть",
    "和": "и",
    "或": "или",
    "但": "но",
    "也": "также",
}

_REPLACEMENTS_EN: Final[dict[str, str]] = {
    "前者": "the former",
    "後者": "the latter",
    "后者": "the latter",
    "然後": "then",
    "然后": "then",
    "因此": "therefore",
    "所以": "so",
    "但是": "however",
    "如果": "if",
    "因为": "because",
    "因為": "because",
    "应该": "should",
    "應該": "should",
    "需要": "need to",
    "通过": "via",
    "通過": "via",
    "其中": "among them",
    "对于": "for",
    "對於": "for",
    "关于": "about",
    "關於": "about",
    "可以": "can",
    "或者": "or",
    "另外": "also",
    "例如": "for example",
    "比如": "for example",
    "其实": "actually",
    "其實": "actually",
    "这样": "thus",
    "這樣": "thus",
    "也就是": "that is",
    "和": "and",
    "或": "or",
    "但": "but",
    "也": "also",
}

_REPLACEMENTS_RU_SORTED: Final[list[tuple[str, str]]] = sorted(
    _REPLACEMENTS_RU.items(), key=lambda kv: -len(kv[0])
)
_REPLACEMENTS_EN_SORTED: Final[list[tuple[str, str]]] = sorted(
    _REPLACEMENTS_EN.items(), key=lambda kv: -len(kv[0])
)


def _detect_target_language(text: str) -> str | None:
    """Return ``"ru"`` / ``"en"`` if the surrounding prose is clearly
    Cyrillic or Latin, else ``None`` (mixed or genuinely CJK content
    — we leave it alone)."""
    cyr = len(_CYRILLIC_RE.findall(text))
    lat = len(_LATIN_RE.findall(text))
    cjk = sum(len(m) for m in _CJK_RE.findall(text))
    # Need a meaningful non-CJK base — bail on tiny inputs.
    if cyr + lat < 20:
        return None
    # If CJK dominates, the user is genuinely in CJK mode; leave as-is.
    if cjk > (cyr + lat):
        return None
    if cyr >= lat:
        return "ru"
    return "en"


def filter_cjk_leakage(text: str) -> str:
    """Translate or strip stray CJK characters when the prose
    language is clearly RU or EN.

    Idempotent. Returns *text* unchanged when no CJK is present, when
    the input is too short to safely classify, or when CJK dominates
    (a legitimate Chinese reply).
    """
    if not text or not _CJK_RE.search(text):
        return text

    target = _detect_target_language(text)
    if target is None:
        return text

    table = (
        _REPLACEMENTS_RU_SORTED
        if target == "ru"
        else _REPLACEMENTS_EN_SORTED
    )

    out = text
    for token, replacement in table:
        if token in out:
            out = out.replace(token, replacement)

    # Anything still CJK after translation is unmapped — strip the run.
    # We've seen production cases where the model emits a single
    # untranslated character like ``、`` or ``。`` between Russian
    # words. Replacing with a single space keeps surrounding tokens
    # legible.
    if _CJK_RE.search(out):
        stripped = _CJK_RE.sub(" ", out)
        # Collapse the spaces we just introduced so we don't leave
        # ``Russian   word`` artefacts.
        stripped = re.sub(r"[ \t]{2,}", " ", stripped)
        # Tidy up "word , word" spacing left after CJK adjacent to a
        # punctuation mark.
        stripped = re.sub(r" ([,.;:!?])", r"\1", stripped)
        log.info(
            "cjk_filter.stripped_unmapped",
            target=target,
            chars=len(text) - len(stripped),
        )
        out = stripped

    if out != text:
        log.info(
            "cjk_filter.repaired",
            target=target,
            before_len=len(text),
            after_len=len(out),
        )
    return out


__all__ = ["filter_cjk_leakage"]
