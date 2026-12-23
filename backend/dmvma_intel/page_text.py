"""Stored page text: cleaning, the evidence text and content hashes. Pure functions only, so
the web API can check evidence without loading any research or model client."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(https?://|www\.)\S+")
_HTML = re.compile(r"<[^>]+>")
_MARKUP = re.compile(r"[#>*_`|~]+|^\s*[-+]\s+|^\s*\d+\.\s+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\d$])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
_MARKER = re.compile(r"<<<|>>>")


def clean_lines(markdown: str) -> list[str]:
    """Markdown → plain-text lines (images and URLs dropped, link text kept)."""
    text = unicodedata.normalize("NFKC", markdown)
    text = _IMAGE.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = _HTML.sub(" ", text)
    text = _URL.sub(" ", text)
    lines = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", _MARKUP.sub(" ", raw)).strip()
        if line:
            lines.append(line)
    return lines


def evidence_text(markdown: str) -> str:
    """The exact text shown to the model AND used for excerpt matching (deterministic from
    the stored snapshot, so offsets are reproducible). Personal-data minimisation: a line
    that carried an email address or phone number is a contact line (often naming staff) and
    is dropped; any remaining contact detail is redacted."""
    lines = [line for line in clean_lines(markdown)
             if not (_EMAIL.search(line) or _PHONE.search(line))]
    text = "\n".join(lines)
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return _MARKER.sub(" ", text)  # page text can never forge our delimiters


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(markdown: str) -> str:
    """Hash of normalized content: Unicode NFC, LF newlines, no trailing whitespace."""
    text = unicodedata.normalize("NFC", markdown).replace("\r\n", "\n").replace("\r", "\n")
    return sha256_text("\n".join(line.rstrip() for line in text.split("\n")).strip())
