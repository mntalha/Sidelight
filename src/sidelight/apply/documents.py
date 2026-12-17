"""The text of the user's CV (and cover letter), for the model to draft answers from: a PDF (with pypdf), a Word
document (.docx, read from its XML), Markdown or plain text. Read once per file version (its path, size and time
of change), capped in size; secrets in it are hidden like everything else that goes to the model. The text is
never logged.
"""

from __future__ import annotations

import logging
import re
import threading
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from sidelight.redact import redact

log = logging.getLogger(__name__)

MAX_CHARS = 12000  # what the model gets of a document
MAX_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 20
TEXT_SUFFIXES = frozenset({".txt", ".md", ".markdown", ".text"})
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_cache: dict[tuple[str, int, int], str] = {}
_lock = threading.Lock()


def document_text(path: str | Path, limit: int = MAX_CHARS) -> str:
    """The text of the document at ``path`` (secrets hidden, at most ``limit`` characters), or "" when there's none
    to read (no such file, a format Sidelight can't read, a scanned PDF)."""
    if not str(path).strip():
        return ""
    file = Path(path)
    try:
        info = file.stat()
    except OSError:
        return ""
    if not file.is_file() or info.st_size > MAX_BYTES:
        return ""
    key = (str(file.resolve()), info.st_size, info.st_mtime_ns)
    with _lock:
        if key in _cache:
            return _cache[key][:limit]
    try:
        text = _read(file)
    except Exception as exc:  # noqa: BLE001 - a damaged or unusual file: drafts do without it
        log.info("Couldn't read the text of %s (%s)", file.suffix or "a file", exc.__class__.__name__)
        text = ""
    text = redact(_tidy(text))[:MAX_CHARS]
    with _lock:
        _cache[key] = text
    return text[:limit]


def _read(file: Path) -> str:
    suffix = file.suffix.casefold()
    if suffix == ".pdf":
        return _pdf(file)
    if suffix == ".docx":
        return _docx(file)
    if suffix in TEXT_SUFFIXES:
        return file.read_text(encoding="utf-8", errors="replace")
    return ""


def _pdf(file: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:  # a dependency of Sidelight; only missing in an install that predates it
        log.info("Can't read PDF files: pypdf isn't installed")
        return ""
    reader = PdfReader(str(file))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:  # noqa: BLE001 - a password-protected PDF
            return ""
    parts = []
    for page in reader.pages[:MAX_PDF_PAGES]:
        parts.append(page.extract_text() or "")
        if sum(len(part) for part in parts) > MAX_CHARS * 2:
            break
    return "\n".join(parts)


def _docx(file: Path) -> str:
    with zipfile.ZipFile(file) as archive:
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for paragraph in root.iter(f"{_WORD}p"):
        pieces = []
        for node in paragraph.iter():
            if node.tag == f"{_WORD}t" and node.text:
                pieces.append(node.text)
            elif node.tag == f"{_WORD}tab":
                pieces.append("\t")
            elif node.tag in (f"{_WORD}br", f"{_WORD}cr"):
                pieces.append("\n")
        paragraphs.append("".join(pieces))
    return "\n".join(paragraphs)


def _tidy(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
