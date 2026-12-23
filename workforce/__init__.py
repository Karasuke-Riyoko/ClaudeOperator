"""Local Windows AI workforce: document intelligence (Phase 4) and task queue (Phase 5)."""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path.home() / "ClaudeOperator"
DEFAULT_WORKSPACE_DIR = ROOT_DIR / "workspace"
DEFAULT_DATA_DIR = ROOT_DIR / "data"


def get_default_db_path() -> Path:
    """Return the default SQLite database path, honoring WORKFORCE_DB_PATH."""
    override = os.environ.get("WORKFORCE_DB_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_DATA_DIR / "workforce.db"


def allowed_ingest_roots() -> list[Path]:
    """Only expose the two folders the user approved for AI file access."""
    home = Path.home()
    return [(home / "Desktop").resolve(), (home / "Downloads").resolve()]


def list_ingest_entries(root_key: str, relative: str = "") -> dict:
    """List supported documents and folders beneath Desktop or Downloads."""
    roots = {"desktop": allowed_ingest_roots()[0], "downloads": allowed_ingest_roots()[1]}
    if root_key not in roots:
        raise ValueError("Choose Desktop or Downloads.")
    root = roots[root_key]
    current = (root / relative).resolve()
    if current != root and root not in current.parents:
        raise ValueError("That folder is outside the permitted areas.")
    if not current.is_dir():
        raise ValueError("Folder not found.")

    from workforce.extractors import SUPPORTED_EXTENSIONS

    entries = []
    try:
        children = sorted(current.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold()))
    except OSError as exc:
        raise ValueError("This folder cannot be read.") from exc
    for child in children:
        if child.name.startswith("."):
            continue
        resolved = child.resolve()
        if resolved != root and root not in resolved.parents:
            continue
        if child.is_dir():
            entries.append({"name": child.name, "kind": "folder", "relative": child.relative_to(root).as_posix()})
        elif child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
            try:
                size = child.stat().st_size
            except OSError:
                size = 0
            entries.append({"name": child.name, "kind": "file", "relative": child.relative_to(root).as_posix(), "size": size})
        if len(entries) >= 500:
            break
    return {"root": root_key, "root_path": str(root), "relative": current.relative_to(root).as_posix() if current != root else "", "entries": entries}


def resolve_ingest_path(root_key: str, relative: str) -> Path:
    """Resolve a relative file-browser path and keep it under the selected root."""
    if root_key not in {"desktop", "downloads"}:
        raise ValueError("Choose Desktop or Downloads.")
    root = allowed_ingest_roots()[0 if root_key == "desktop" else 1]
    part = Path(relative)
    if part.is_absolute():
        raise ValueError("Choose a path relative to the selected folder.")
    target = (root / part).resolve()
    if target != root and root not in target.parents:
        raise ValueError("That path is outside the selected permitted folder.")
    return target


def validate_ingest_path(path: str | Path) -> Path:
    """Resolve a path and require it to sit inside an allowed ingest root."""
    resolved = Path(path).expanduser().resolve()
    for root in allowed_ingest_roots():
        if resolved == root or root in resolved.parents:
            return resolved
    allowed = ", ".join(str(r) for r in allowed_ingest_roots())
    raise ValueError(f"Path is outside the allowed ingest folders ({allowed}): {resolved}")
