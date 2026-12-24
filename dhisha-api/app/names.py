"""Store people's names (and other free text) in English letters.

Callers on the phone are transcribed in whatever script the speech model picks (Kannada, Hindi ...), and WhatsApp
profile names are often in a native script. Everything saved to the database goes through english() first, so the
admin side always sees "Prasanna", "Anita Rao", not "ಪ್ರಸನ್ನ" / "अनिता राव". Text already in Latin letters is left alone.
"""
from __future__ import annotations

import re
import unicodedata

_LATIN_ONLY = re.compile(r"^[\x00-\x7FÀ-ɏ\s'.-]*$")
_NO_NUKTA = {c: None for c in (0x093C, 0x09BC, 0x0A3C, 0x0ABC, 0x0B3C, 0x0CBC)}   # nukta marks confuse the transliterator
_SCHWA_SCRIPTS = {"devanagari", "gurmukhi", "gujarati", "bengali", "oriya"}   # final inherent 'a' is not spoken in these


def english(text: str | None) -> str:
    """Transliterate Indian-script text to plain English letters; Latin text comes back unchanged (trimmed)."""
    if not text:
        return ""
    text = text.strip()
    if _LATIN_ONLY.match(text):
        return _ascii(text)
    try:
        from indic_transliteration import detect, sanscript
        from unidecode import unidecode
        words = []
        for word in text.split():
            if _LATIN_ONLY.match(word):
                words.append(word)
                continue
            word = word.translate(_NO_NUKTA)
            scheme = detect.detect(word)
            try:
                iast = sanscript.transliterate(word, scheme, sanscript.IAST)
            except Exception:
                iast = word
            # Hindi-type schwa deletion on the IAST form (short final a only): राव -> rāv, कमल -> kamal, अनिता keeps its ā
            if scheme in _SCHWA_SCRIPTS and len(iast) > 3 and iast.endswith("a") and iast[-2] not in "aeiouāīūṛ":
                iast = iast[:-1]
            words.append(unidecode(unicodedata.normalize("NFC", iast)).replace("'", ""))
        out = " ".join(w for w in words if w)
    except Exception:
        out = text          # transliteration library missing or failed: store as received rather than fail the request
    return _ascii(out)


def _ascii(s: str) -> str:
    try:
        from unidecode import unidecode
        s = unidecode(s)
    except ImportError:   # library not installed: strip accents the basic way, keep other scripts as they are
        s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
        if not _LATIN_ONLY.match(s):
            return re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"[^A-Za-z0-9 .'&/+()-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def person(name: str | None) -> str:
    """A person's name in English letters, Title Case."""
    n = english(name)
    return " ".join(w[:1].upper() + w[1:].lower() if w.isalpha() else w for w in n.split())
