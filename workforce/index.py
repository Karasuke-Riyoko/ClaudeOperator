"""Phase 4 pipeline: document caching, deduplication, FTS5 search, and optional Gemini Flash analysis."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from workforce.db import connect, utc_now_iso
from workforce.extractors import SUPPORTED_EXTENSIONS, compute_sha256, extract_document

DEFAULT_FLASH_MODEL = "gemini-3.8-flash"


class DocumentFindings(BaseModel):
    """Structured findings produced by Gemini Flash for low-token triage."""

    document_kind: str = Field(description="Concise document category, e.g. report, invoice, spec, log, table.")
    summary: str = Field(description="Compact 2-3 sentence summary of the document.")
    key_findings: list[str] = Field(description="Up to 7 concise key facts, numbers, or takeaways.")
    entities: list[str] = Field(description="Key organizations, systems, people, or topics mentioned.")
    needs_deep_reasoning: bool = Field(
        description="True only if complex synthesis, code review, or deep reasoning is warranted."
    )
    reasoning_reason: str = Field(description="Brief justification for why deep reasoning is or is not needed.")


SKIP_DIR_NAMES = frozenset({
    ".venv",
    "venv",
    ".git",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
})


def _iter_supported_files(target: Path, recursive: bool) -> list[Path]:
    if target.is_file():
        return [target] if target.suffix.lower() in SUPPORTED_EXTENSIONS else []
    if not recursive:
        return sorted(p for p in target.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS)

    collected: list[Path] = []
    for root, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith("."))
        root_path = Path(root)
        for name in sorted(filenames):
            candidate = root_path / name
            if candidate.suffix.lower() in SUPPORTED_EXTENSIONS:
                collected.append(candidate)
    return collected


def _resolve_doc_row(conn: sqlite3.Connection, doc_ref: int | str) -> sqlite3.Row | None:
    if isinstance(doc_ref, int) or (isinstance(doc_ref, str) and doc_ref.isdigit()):
        return conn.execute("SELECT * FROM documents WHERE id = ?", (int(doc_ref),)).fetchone()
    resolved = str(Path(doc_ref).expanduser().resolve())
    return conn.execute("SELECT * FROM documents WHERE source_path = ?", (resolved,)).fetchone()


def _canonical_row(conn: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row:
    if row["dedup_of_id"] is None:
        return row
    canonical = conn.execute("SELECT * FROM documents WHERE id = ?", (row["dedup_of_id"],)).fetchone()
    return canonical if canonical is not None else row


def ingest_path(
    path: str | Path,
    db_path: str | Path | None = None,
    recursive: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Ingest a file or folder into SQLite with SHA-256 caching and deduplication."""
    target = Path(path).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")

    files = _iter_supported_files(target, recursive=recursive)
    stats: dict[str, Any] = {
        "scanned": len(files),
        "indexed": 0,
        "updated": 0,
        "cached": 0,
        "deduplicated": 0,
        "errors": [],
        "document_ids": [],
    }

    with connect(db_path) as conn:
        for file_path in files:
            source_str = str(file_path.resolve())
            try:
                sha256 = compute_sha256(file_path)
                existing = conn.execute(
                    "SELECT id, sha256, dedup_of_id FROM documents WHERE source_path = ?",
                    (source_str,),
                ).fetchone()

                if existing is not None and existing["sha256"] == sha256 and not force:
                    stats["cached"] += 1
                    stats["document_ids"].append(existing["id"])
                    continue

                canonical = conn.execute(
                    "SELECT * FROM documents WHERE sha256 = ? AND dedup_of_id IS NULL AND source_path != ? LIMIT 1",
                    (sha256, source_str),
                ).fetchone()

                now = utc_now_iso()
                if canonical is not None and not force:
                    file_stat = file_path.stat()
                    doc_id = _upsert_dedup_alias(conn, file_path, file_stat, sha256, canonical, existing, now)
                    stats["deduplicated"] += 1
                    stats["document_ids"].append(doc_id)
                    continue

                extracted = extract_document(file_path)
                doc_id, is_update = _upsert_canonical_document(conn, extracted, existing, now)
                stats["updated" if is_update else "indexed"] += 1
                stats["document_ids"].append(doc_id)
            except Exception as exc:
                stats["errors"].append({"path": source_str, "error": str(exc)})
        conn.commit()
    return stats


def _upsert_dedup_alias(
    conn: sqlite3.Connection,
    file_path: Path,
    file_stat: os.stat_result,
    sha256: str,
    canonical: sqlite3.Row,
    existing: sqlite3.Row | None,
    now: str,
) -> int:
    source_str = str(file_path.resolve())
    if existing is None:
        cur = conn.execute(
            """
            INSERT INTO documents (
                source_path, file_name, doc_type, sha256, file_size, file_mtime,
                title, author, page_count, table_count, char_count,
                metadata_json, extracted_text, tables_json, summary_json, summary_model,
                dedup_of_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '[]', ?, ?, ?, ?, ?)
            """,
            (
                source_str,
                file_path.name,
                canonical["doc_type"],
                sha256,
                file_stat.st_size,
                file_stat.st_mtime,
                canonical["title"],
                canonical["author"],
                canonical["page_count"],
                canonical["table_count"],
                canonical["char_count"],
                canonical["metadata_json"],
                canonical["summary_json"],
                canonical["summary_model"],
                canonical["id"],
                now,
                now,
            ),
        )
        return int(cur.lastrowid)

    conn.execute(
        """
        UPDATE documents SET
            file_name = ?, doc_type = ?, sha256 = ?, file_size = ?, file_mtime = ?,
            title = ?, author = ?, page_count = ?, table_count = ?, char_count = ?,
            metadata_json = ?, extracted_text = '', tables_json = '[]',
            summary_json = ?, summary_model = ?, dedup_of_id = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            file_path.name,
            canonical["doc_type"],
            sha256,
            file_stat.st_size,
            file_stat.st_mtime,
            canonical["title"],
            canonical["author"],
            canonical["page_count"],
            canonical["table_count"],
            canonical["char_count"],
            canonical["metadata_json"],
            canonical["summary_json"],
            canonical["summary_model"],
            canonical["id"],
            now,
            existing["id"],
        ),
    )
    return int(existing["id"])


def _promote_alias_before_overwrite(conn: sqlite3.Connection, old_id: int, now: str) -> None:
    """Keep canonical text/tables intact on a duplicate path before overwriting old_id."""
    old_row = conn.execute("SELECT * FROM documents WHERE id = ?", (old_id,)).fetchone()
    if old_row is None or old_row["dedup_of_id"] is not None:
        return
    aliases = conn.execute(
        "SELECT id FROM documents WHERE dedup_of_id = ? ORDER BY id ASC",
        (old_id,),
    ).fetchall()
    if not aliases:
        return
    new_canonical_id = int(aliases[0]["id"])
    conn.execute(
        """
        UPDATE documents
        SET extracted_text = ?, tables_json = ?, dedup_of_id = NULL, updated_at = ?
        WHERE id = ?
        """,
        (old_row["extracted_text"], old_row["tables_json"], now, new_canonical_id),
    )
    if len(aliases) > 1:
        conn.execute(
            "UPDATE documents SET dedup_of_id = ?, updated_at = ? WHERE dedup_of_id = ? AND id != ?",
            (new_canonical_id, now, old_id, new_canonical_id),
        )


def _upsert_canonical_document(
    conn: sqlite3.Connection,
    doc: Any,
    existing: sqlite3.Row | None,
    now: str,
) -> tuple[int, bool]:
    metadata_json = json.dumps(doc.metadata, ensure_ascii=False)
    tables_json = json.dumps(doc.tables, ensure_ascii=False)
    char_count = len(doc.text)
    table_count = len(doc.tables)

    if existing is None:
        cur = conn.execute(
            """
            INSERT INTO documents (
                source_path, file_name, doc_type, sha256, file_size, file_mtime,
                title, author, page_count, table_count, char_count,
                metadata_json, extracted_text, tables_json, summary_json, summary_model,
                dedup_of_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', NULL, ?, ?)
            """,
            (
                doc.source_path,
                doc.file_name,
                doc.doc_type,
                doc.sha256,
                doc.file_size,
                doc.file_mtime,
                doc.title,
                doc.author,
                doc.page_count,
                table_count,
                char_count,
                metadata_json,
                doc.text,
                tables_json,
                now,
                now,
            ),
        )
        return int(cur.lastrowid), False

    content_changed = existing["sha256"] != doc.sha256
    if content_changed:
        _promote_alias_before_overwrite(conn, int(existing["id"]), now)
    conn.execute(
        """
        UPDATE documents SET
            file_name = ?, doc_type = ?, sha256 = ?, file_size = ?, file_mtime = ?,
            title = ?, author = ?, page_count = ?, table_count = ?, char_count = ?,
            metadata_json = ?, extracted_text = ?, tables_json = ?,
            summary_json = CASE WHEN ? THEN '' ELSE summary_json END,
            summary_model = CASE WHEN ? THEN '' ELSE summary_model END,
            dedup_of_id = NULL, updated_at = ?
        WHERE id = ?
        """,
        (
            doc.file_name,
            doc.doc_type,
            doc.sha256,
            doc.file_size,
            doc.file_mtime,
            doc.title,
            doc.author,
            doc.page_count,
            table_count,
            char_count,
            metadata_json,
            doc.text,
            tables_json,
            1 if content_changed else 0,
            1 if content_changed else 0,
            now,
            existing["id"],
        ),
    )
    return int(existing["id"]), True


def _quote_fts_tokens(query: str) -> str:
    tokens = [tok.replace('"', '""') for tok in query.strip().split() if tok.strip()]
    return " ".join(f'"{tok}"' for tok in tokens)


def search_documents(
    query: str,
    db_path: str | Path | None = None,
    limit: int = 10,
    doc_type: str | None = None,
) -> list[dict[str, Any]]:
    """Search indexed documents via SQLite FTS5 and return compact excerpts."""
    cleaned = query.strip()
    if not cleaned:
        return []

    sql = """
        SELECT
            d.id, d.file_name, d.source_path, d.doc_type, d.title, d.page_count,
            d.table_count, d.char_count, d.summary_model, d.summary_json,
            bm25(documents_fts, 4.0, 1.0, 2.0, 1.5, 3.0) AS rank,
            snippet(documents_fts, -1, '[', ']', '...', 24) AS snippet
        FROM documents_fts
        JOIN documents d ON d.id = documents_fts.rowid
        WHERE documents_fts MATCH ?
          AND d.dedup_of_id IS NULL
    """
    params: list[Any] = [cleaned]
    if doc_type:
        sql += " AND d.doc_type = ?"
        params.append(doc_type.lower())
    sql += " ORDER BY rank LIMIT ?"
    params.append(max(1, min(limit, 100)))

    with connect(db_path) as conn:
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            fallback = _quote_fts_tokens(cleaned)
            if not fallback:
                return []
            params[0] = fallback
            rows = conn.execute(sql, params).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = {
            "id": row["id"],
            "file_name": row["file_name"],
            "source_path": row["source_path"],
            "doc_type": row["doc_type"],
            "title": row["title"],
            "page_count": row["page_count"],
            "table_count": row["table_count"],
            "char_count": row["char_count"],
            "rank": round(float(row["rank"]), 4),
            "snippet": row["snippet"] or "",
            "has_flash_summary": bool(row["summary_json"]),
        }
        results.append(item)
    return results


def _slice_query_excerpt(text: str, query: str | None, max_chars: int, offset: int) -> tuple[str, int, bool]:
    if offset > 0 or not query or not query.strip() or len(text) <= max_chars:
        excerpt = text[offset : offset + max_chars]
        return excerpt, offset, (offset + max_chars) < len(text)

    lower = text.lower()
    terms = [t.lower() for t in re.findall(r"\w+", query) if len(t) >= 2]
    hit_pos = -1
    for term in terms:
        pos = lower.find(term)
        if pos != -1:
            hit_pos = pos
            break

    if hit_pos == -1:
        return text[:max_chars], 0, len(text) > max_chars

    start = max(0, hit_pos - max_chars // 4)
    end = min(len(text), start + max_chars)
    prefix = "...[excerpt]\n" if start > 0 else ""
    return f"{prefix}{text[start:end]}", start, end < len(text)


def get_document_excerpt(
    doc_ref: int | str,
    db_path: str | Path | None = None,
    query: str | None = None,
    max_chars: int = 2500,
    offset: int = 0,
    include_tables: bool = False,
) -> dict[str, Any]:
    """Retrieve a bounded excerpt, metadata, and optional tables/summary for one document."""
    with connect(db_path) as conn:
        row = _resolve_doc_row(conn, doc_ref)
        if row is None:
            raise KeyError(f"Document not found in index: {doc_ref}")
        canonical = _canonical_row(conn, row)

    text = canonical["extracted_text"] or ""
    safe_offset = max(0, offset)
    safe_limit = max(1, max_chars)
    excerpt, actual_offset, truncated = _slice_query_excerpt(text, query, safe_limit, safe_offset)

    payload: dict[str, Any] = {
        "id": row["id"],
        "canonical_id": canonical["id"],
        "source_path": row["source_path"],
        "file_name": row["file_name"],
        "doc_type": row["doc_type"],
        "title": row["title"],
        "author": row["author"],
        "sha256": row["sha256"],
        "page_count": row["page_count"],
        "table_count": row["table_count"],
        "total_chars": len(text),
        "offset": actual_offset,
        "truncated": truncated,
        "metadata": json.loads(canonical["metadata_json"] or "{}"),
        "excerpt": excerpt,
        "summary_model": canonical["summary_model"] or None,
        "summary": json.loads(canonical["summary_json"]) if canonical["summary_json"] else None,
    }
    if include_tables:
        tables = json.loads(canonical["tables_json"] or "[]")
        payload["tables_preview"] = [t[:15] for t in tables[:5]]
    return payload


def document_stats(db_path: str | Path | None = None) -> dict[str, Any]:
    """Return compact index counts by document type, deduplication, and summary status."""
    with connect(db_path) as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total_files,
                SUM(CASE WHEN dedup_of_id IS NULL THEN 1 ELSE 0 END) AS unique_documents,
                SUM(CASE WHEN dedup_of_id IS NOT NULL THEN 1 ELSE 0 END) AS deduplicated_aliases,
                SUM(CASE WHEN dedup_of_id IS NULL AND summary_json != '' THEN 1 ELSE 0 END) AS summarized_documents,
                COALESCE(SUM(CASE WHEN dedup_of_id IS NULL THEN char_count ELSE 0 END), 0) AS total_chars
            FROM documents
            """
        ).fetchone()
        by_type_rows = conn.execute(
            "SELECT doc_type, COUNT(*) AS count FROM documents GROUP BY doc_type ORDER BY count DESC"
        ).fetchall()

    return {
        "total_files": totals["total_files"] or 0,
        "unique_documents": totals["unique_documents"] or 0,
        "deduplicated_aliases": totals["deduplicated_aliases"] or 0,
        "summarized_documents": totals["summarized_documents"] or 0,
        "total_chars": totals["total_chars"] or 0,
        "by_type": {row["doc_type"]: row["count"] for row in by_type_rows},
    }


get_document_stats = document_stats


def _build_flash_prompt(canonical: sqlite3.Row, max_input_chars: int) -> str:
    text = (canonical["extracted_text"] or "")[:max_input_chars]
    tables = json.loads(canonical["tables_json"] or "[]")
    table_preview = json.dumps(tables[:3], ensure_ascii=False)[:2000] if tables else "[]"
    return (
        "Extract concise structured findings from this locally parsed document.\n"
        f"Title: {canonical['title']}\n"
        f"Type: {canonical['doc_type']}\n"
        f"Metadata: {canonical['metadata_json']}\n\n"
        f"Document Excerpt:\n{text}\n\n"
        f"Sample Tables (up to 3):\n{table_preview}"
    )


def analyze_document_flash(
    doc_ref: int | str,
    db_path: str | Path | None = None,
    model: str = DEFAULT_FLASH_MODEL,
    force: bool = False,
    max_input_chars: int = 24000,
) -> dict[str, Any]:
    """Run optional Gemini Flash structured extraction and cache findings in SQLite."""
    with connect(db_path) as conn:
        row = _resolve_doc_row(conn, doc_ref)
        if row is None:
            raise KeyError(f"Document not found in index: {doc_ref}")
        canonical = _canonical_row(conn, row)

        if canonical["summary_json"] and not force:
            return {
                "status": "cached",
                "doc_id": canonical["id"],
                "model": canonical["summary_model"],
                "findings": json.loads(canonical["summary_json"]),
            }

    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return {
            "status": "skipped",
            "doc_id": canonical["id"],
            "reason": "GEMINI_API_KEY is not set; local extraction and FTS5 search remain active.",
        }

    from google import genai

    client = genai.Client(api_key=api_key)
    prompt = _build_flash_prompt(canonical, max_input_chars=max_input_chars)
    interaction = client.interactions.create(
        model=model,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": DocumentFindings.model_json_schema(),
        },
        store=False,
    )
    findings = DocumentFindings.model_validate_json(interaction.output_text)
    findings_json = findings.model_dump_json()
    now = utc_now_iso()

    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE documents
            SET summary_json = ?, summary_model = ?, updated_at = ?
            WHERE id = ? OR dedup_of_id = ?
            """,
            (findings_json, model, now, canonical["id"], canonical["id"]),
        )
        conn.commit()

    return {
        "status": "analyzed",
        "doc_id": canonical["id"],
        "model": model,
        "findings": findings.model_dump(),
    }
