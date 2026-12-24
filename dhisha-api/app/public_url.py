"""The address the outside world uses for this API (needed for brochure links that WhatsApp downloads).

PUBLIC_BASE_URL in .env is used when set. Otherwise the public HTTPS host seen on incoming requests (the ngrok domain
while testing, disha.dhishaai.com behind Caddy) is remembered - in memory and in data/public_url.txt, so the voice
worker (a separate process that never receives web requests) can use it too when a caller asks for a brochure.
"""
from __future__ import annotations

from pathlib import Path

from .config import settings

_FILE = Path(__file__).resolve().parent.parent / "data" / "public_url.txt"
_seen = ""


def note_request(scheme: str, host: str) -> None:
    global _seen
    if not host or scheme != "https":
        return
    h = host.split(":")[0].lower()
    if h in ("localhost", "127.0.0.1", "0.0.0.0") or h.startswith("192.168.") or h.startswith("10."):
        return
    url = f"https://{host}"
    if url == _seen:
        return
    _seen = url              # a new ngrok address after a restart replaces the old one
    try:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        _FILE.write_text(url, encoding="utf-8")
    except OSError:
        pass


def _from_file() -> str:
    try:
        return _FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def base() -> str:
    return (settings.public_base_url or _seen or _from_file()).rstrip("/")


def absolute(path_or_url: str) -> str:
    if not path_or_url or path_or_url.startswith("http"):
        return path_or_url
    b = base()
    return f"{b}{path_or_url}" if b else path_or_url
