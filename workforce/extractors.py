"""Deterministic local extractors for PDF, DOCX, TXT, HTML, and CSV files."""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

EXTENSION_TO_DOC_TYPE: dict[str, str] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "txt",
    ".md": "txt",
    ".log": "txt",
    ".html": "html",
    ".htm": "html",
    ".csv": "csv",
    ".tsv": "csv",
}

SUPPORTED_EXTENSIONS = frozenset(EXTENSION_TO_DOC_TYPE.keys())


@dataclass(slots=True)
class ExtractedDocument:
    """Normalized representation returned by all local document extractors."""

    source_path: str
    file_name: str
    doc_type: str
    sha256: str
    file_size: int
    file_mtime: float
    title: str = ""
    author: str = ""
    page_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    tables: list[list[list[str]]] = field(default_factory=list)


def compute_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest using bounded chunk reads."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_text_with_fallback(path: Path) -> str:
    """Decode a text file trying UTF-8 (with BOM) then common Windows encodings."""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _clean_rows(rows: list[list[Any]]) -> list[list[str]]:
    cleaned: list[list[str]] = []
    for row in rows:
        normalized = ["" if cell is None else str(cell).strip() for cell in row]
        if any(normalized):
            cleaned.append(normalized)
    return cleaned


def _extract_pdf(path: Path) -> dict[str, Any]:
    import pymupdf

    pages_text: list[str] = []
    tables: list[list[list[str]]] = []
    with pymupdf.open(path) as doc:
        raw_meta = doc.metadata or {}
        page_count = doc.page_count
        for index, page in enumerate(doc, start=1):
            page_text = (page.get_text("text") or "").strip()
            if page_text:
                pages_text.append(f"[Page {index}]\n{page_text}" if page_count > 1 else page_text)
            if hasattr(page, "find_tables"):
                try:
                    found = page.find_tables()
                    for table in getattr(found, "tables", []):
                        cleaned = _clean_rows(table.extract() or [])
                        if cleaned:
                            tables.append(cleaned)
                except Exception:
                    # Table detection can fail on complex vector layouts; keep extracted text.
                    pass

    title = (raw_meta.get("title") or "").strip() or path.stem
    author = (raw_meta.get("author") or "").strip()
    metadata = {k: v for k, v in raw_meta.items() if isinstance(v, (str, int, float, bool)) and v}
    return {
        "title": title,
        "author": author,
        "page_count": page_count,
        "metadata": metadata,
        "text": "\n\n".join(pages_text),
        "tables": tables,
    }


def _extract_docx(path: Path) -> dict[str, Any]:
    from docx import Document

    doc = Document(str(path))
    lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    tables: list[list[list[str]]] = []
    for table in doc.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        cleaned = _clean_rows(rows)
        if cleaned:
            tables.append(cleaned)

    props = doc.core_properties
    title = (props.title or "").strip() or path.stem
    author = (props.author or "").strip()
    metadata = {
        key: val
        for key, val in {
            "subject": (props.subject or "").strip(),
            "category": (props.category or "").strip(),
            "created": props.created.isoformat() if props.created else "",
            "modified": props.modified.isoformat() if props.modified else "",
        }.items()
        if val
    }
    return {
        "title": title,
        "author": author,
        "page_count": 0,
        "metadata": metadata,
        "text": "\n".join(lines),
        "tables": tables,
    }


def _extract_txt(path: Path) -> dict[str, Any]:
    text = read_text_with_fallback(path).strip()
    title = path.stem
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip() or title
            break
    return {
        "title": title,
        "author": "",
        "page_count": 0,
        "metadata": {"line_count": len(text.splitlines()) if text else 0},
        "text": text,
        "tables": [],
    }


class _HTMLContentParser(HTMLParser):
    """Lightweight stdlib HTML parser extracting visible text, metadata, and tables."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg"})
    _BLOCK_TAGS = frozenset({"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._in_cell = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self.tables: list[list[list[str]]] = []
        self._current_table: list[list[str]] | None = None
        self._current_row: list[str] | None = None
        self._current_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            key = attr_map.get("name") or attr_map.get("property") or ""
            content = attr_map.get("content", "").strip()
            if key and content:
                self.meta[key] = content
        elif tag == "table":
            self._current_table = []
        elif tag == "tr" and self._current_table is not None:
            self._current_row = []
        elif tag in ("td", "th") and self._current_row is not None:
            self._in_cell = True
            self._current_cell = []
        elif tag in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if tag == "title":
            self._in_title = False
        elif tag in ("td", "th") and self._in_cell and self._current_row is not None:
            self._current_row.append(" ".join("".join(self._current_cell).split()))
            self._in_cell = False
            self._current_cell = []
        elif tag == "tr" and self._current_row is not None and self._current_table is not None:
            if any(self._current_row):
                self._current_table.append(self._current_row)
            self._current_row = None
        elif tag == "table" and self._current_table is not None:
            if self._current_table:
                self.tables.append(self._current_table)
            self._current_table = None
        elif tag in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._in_cell:
            self._current_cell.append(data)
        stripped = " ".join(data.split())
        if stripped:
            self.text_parts.append(stripped + " ")


def _extract_html(path: Path) -> dict[str, Any]:
    raw_html = read_text_with_fallback(path)
    parser = _HTMLContentParser()
    parser.feed(raw_html)
    parser.close()

    lines = [line.strip() for line in "".join(parser.text_parts).splitlines() if line.strip()]
    title = " ".join("".join(parser.title_parts).split()) or path.stem
    author = parser.meta.get("author", "")
    return {
        "title": title,
        "author": author,
        "page_count": 0,
        "metadata": parser.meta,
        "text": "\n".join(lines),
        "tables": parser.tables,
    }


def _extract_csv(path: Path) -> dict[str, Any]:
    raw = read_text_with_fallback(path)
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    if path.suffix.lower() != ".tsv" and raw.strip():
        try:
            dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t|")
            delimiter = dialect.delimiter
        except csv.Error:
            pass

    rows = _clean_rows(list(csv.reader(raw.splitlines(), delimiter=delimiter)))
    headers = rows[0] if rows else []
    text_lines = [" | ".join(row) for row in rows]
    return {
        "title": path.stem,
        "author": "",
        "page_count": 0,
        "metadata": {
            "delimiter": delimiter,
            "row_count": len(rows),
            "columns": headers,
        },
        "text": "\n".join(text_lines),
        "tables": [rows] if rows else [],
    }


_EXTRACTORS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "pdf": _extract_pdf,
    "docx": _extract_docx,
    "txt": _extract_txt,
    "html": _extract_html,
    "csv": _extract_csv,
}


def extract_document(path: str | Path) -> ExtractedDocument:
    """Extract text, metadata, and tables from a supported document file."""
    file_path = Path(path).expanduser().resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"Document not found: {file_path}")

    ext = file_path.suffix.lower()
    doc_type = EXTENSION_TO_DOC_TYPE.get(ext)
    if doc_type is None:
        raise ValueError(f"Unsupported extension '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")

    stat = file_path.stat()
    sha256 = compute_sha256(file_path)
    extracted = _EXTRACTORS[doc_type](file_path)
    return ExtractedDocument(
        source_path=str(file_path),
        file_name=file_path.name,
        doc_type=doc_type,
        sha256=sha256,
        file_size=stat.st_size,
        file_mtime=stat.st_mtime,
        title=extracted["title"],
        author=extracted["author"],
        page_count=extracted["page_count"],
        metadata=extracted["metadata"],
        text=extracted["text"],
        tables=extracted["tables"],
    )
