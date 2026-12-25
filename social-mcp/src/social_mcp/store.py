"""SQLite storage for accounts (with tokens) and publishing jobs."""

import json
import os
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Callable

from . import config
from .errors import SocialError

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (key TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, payload TEXT NOT NULL, run_at REAL NOT NULL,
  status TEXT NOT NULL, result TEXT, updated_at REAL NOT NULL);
"""


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    path = config.home() / "social.db"
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=120, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
        yield db
    finally:
        db.close()


# --- accounts ---------------------------------------------------------------

def save_account(account: dict[str, Any]) -> None:
    with _db() as db:
        db.execute("INSERT OR REPLACE INTO accounts VALUES (?, ?)", (account["key"], json.dumps(account)))


def accounts() -> list[dict[str, Any]]:
    with _db() as db:
        return [json.loads(row["data"]) for row in db.execute("SELECT data FROM accounts ORDER BY key")]


def get_account(name: str) -> dict[str, Any]:
    """Find by full key ("youtube:@name"), or by platform or username when that is unique."""
    every = accounts()
    for account in every:
        if account["key"] == name:
            return account
    wanted = name.lower().lstrip("@")
    found = [a for a in every if wanted in (a["platform"], a["username"].lower().lstrip("@"), a["key"].lower())]
    if len(found) == 1:
        return found[0]
    known = ", ".join(a["key"] for a in every) or "none; run: social-mcp connect <platform>"
    raise SocialError(f"{'Ambiguous' if found else 'Unknown'} account '{name}'. Connected accounts: {known}")


def delete_account(key: str) -> None:
    with _db() as db:
        db.execute("DELETE FROM accounts WHERE key = ?", (key,))


def refresh_account(key: str, due: Callable[[dict], bool], refresh: Callable[[dict], dict]) -> dict[str, Any]:
    """Refresh a token under a write lock.

    Several networks use single-use refresh tokens, so two processes must never refresh at once.
    """
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT data FROM accounts WHERE key = ?", (key,)).fetchone()
            if row is None:
                raise SocialError(f"Account {key} is no longer connected.")
            account = json.loads(row["data"])
            if due(account):
                account["token"] = {**account["token"], **refresh(account)}
                db.execute("UPDATE accounts SET data = ? WHERE key = ?", (json.dumps(account), key))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return account


# --- jobs -------------------------------------------------------------------

def _job(row: sqlite3.Row) -> dict[str, Any]:
    job = dict(row)
    job["payload"] = json.loads(job["payload"])
    job["result"] = json.loads(job["result"]) if job["result"] else None
    return job


def add_job(account: str, payload: dict[str, Any], run_at: float) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _db() as db:
        db.execute(
            "INSERT INTO jobs VALUES (?, ?, ?, ?, 'pending', NULL, ?)",
            (job_id, account, json.dumps(payload), run_at, time.time()),
        )
    return job_id


def get_job(job_id: str) -> dict[str, Any]:
    with _db() as db:
        row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise SocialError(f"Unknown job '{job_id}'.")
    return _job(row)


def list_jobs(status: str | None = None) -> list[dict[str, Any]]:
    query, args = "SELECT * FROM jobs", ()
    if status:
        query, args = query + " WHERE status = ?", (status,)
    with _db() as db:
        return [_job(row) for row in db.execute(query + " ORDER BY run_at", args)]


def move_job(job_id: str, old: str, new: str, result: Any = None) -> bool:
    """Change a job's status only if it still has the old one, so only one worker can claim it."""
    with _db() as db:
        cursor = db.execute(
            "UPDATE jobs SET status = ?, result = ?, updated_at = ? WHERE id = ? AND status = ?",
            (new, json.dumps(result) if result is not None else None, time.time(), job_id, old),
        )
        return cursor.rowcount == 1
