"""Cross-process ownership and durable side-effect journal for the interactive desktop."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import threading
import time
from uuid import uuid4

from workforce.db import connect, resolve_db_path, utc_now_iso


class DesktopBusy(RuntimeError):
    pass


@dataclass(frozen=True)
class Owner:
    holder: str
    client_type: str
    task_id: int | None
    db_path: object


_owner = ContextVar("desktop_owner", default=None)


def current_lease(db_path=None):
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM desktop_lease WHERE expires_at>?", (time.time(),)).fetchone()
    return dict(row) if row else None


def force_release(holder, db_path=None):
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("DELETE FROM desktop_lease WHERE holder=?", (holder,)).rowcount != 1:
            raise ValueError("Lease changed or already released")
        conn.execute("INSERT INTO action_log(tool,detail,outcome,created_at) VALUES (?,?,?,?)",
                     ("desktop_lease", str(holder), "force_released_by_dashboard", utc_now_iso()))
    return {"released": True}


@contextmanager
def desktop_session(client_type, task_id=None, db_path=None, ttl=30):
    nested = _owner.get()
    if nested:
        yield nested
        return
    owner = Owner(uuid4().hex, client_type, task_id, resolve_db_path(db_path))
    now = time.time()
    with connect(owner.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM desktop_lease WHERE expires_at>?", (now,)).fetchone()
        if row:
            raise DesktopBusy(f"Desktop busy (held by {row['client_type']} / {row['holder']})")
        conn.execute("INSERT OR REPLACE INTO desktop_lease VALUES(1,?,?,?,?,?,?)",
                     (owner.holder, client_type, task_id, now, now, now + ttl))
    stop = threading.Event()
    def heartbeat():
        while not stop.wait(ttl / 3):
            now = time.time()
            with connect(owner.db_path) as conn:
                if not conn.execute("UPDATE desktop_lease SET heartbeat=?, expires_at=? WHERE holder=? AND expires_at>?",
                                    (now, now + ttl, owner.holder, now)).rowcount:
                    return
    thread = threading.Thread(target=heartbeat, daemon=True)
    token = _owner.set(owner)
    thread.start()
    try:
        yield owner
    finally:
        _owner.reset(token)
        stop.set()
        thread.join()
        with connect(owner.db_path) as conn:
            conn.execute("DELETE FROM desktop_lease WHERE holder=?", (owner.holder,))


def _check_owner(conn, owner):
    if not conn.execute("SELECT 1 FROM desktop_lease WHERE holder=? AND expires_at>?",
                        (owner.holder, time.time())).fetchone():
        raise DesktopBusy("Desktop lease was released or expired")


def dispatch(owner, action, target, check, effect):
    """Commit intent before OS input. Hold a writer fence during the bounded effect."""
    with connect(owner.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _check_owner(conn, owner)
        check()
        intent = conn.execute(
            "INSERT INTO desktop_intents(holder,task_id,action,target,state,created_at) VALUES(?,?,?,?,'planned',?)",
            (owner.holder, owner.task_id, action, str(target), utc_now_iso())).lastrowid
    with connect(owner.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _check_owner(conn, owner)
        check()
        result = effect()
        conn.execute("UPDATE desktop_intents SET state='done',finished_at=? WHERE id=?", (utc_now_iso(), intent))
    return result
