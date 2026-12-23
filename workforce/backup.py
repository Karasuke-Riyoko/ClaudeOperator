"""Safe SQLite backups (uses SQLite's online backup API, fine while the worker runs)."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from workforce.db import resolve_db_path


def backup_db(db_path: str | Path | None = None, keep: int = 10, dest_dir: str | Path | None = None) -> dict[str, Any]:
    src = resolve_db_path(db_path)
    if not src.exists():
        return {"backed_up": False, "reason": f"No database at {src} yet."}
    folder = Path(dest_dir) if dest_dir else src.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{src.stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(target))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    old = sorted(folder.glob(f"{src.stem}-*.db"))[:-max(1, keep)]
    for f in old:
        f.unlink()
    return {"backed_up": True, "file": str(target), "kept": min(keep, len(list(folder.glob(f'{src.stem}-*.db')))), "pruned": len(old)}
