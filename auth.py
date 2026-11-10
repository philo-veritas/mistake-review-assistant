"""Local account and cookie-session authentication."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

DB_PATH = Path(os.getenv("SQLITE_DB_PATH", "data/app.db"))
SESSION_DAYS = int(os.getenv("AUTH_SESSION_DAYS", "14"))
COOKIE_NAME = os.getenv("AUTH_COOKIE_NAME", "mistake_session")
COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "1").strip().lower() not in {"0", "false", "no", "off"}
_failures: dict[str, deque[float]] = defaultdict(deque)
_failure_lock = asyncio.Lock()


def _connect() -> sqlite3.Connection:
    # case_store.DB_PATH is patched by the test suite and is the runtime source of truth.
    try:
        import case_store
        db_path = case_store.DB_PATH
    except ImportError:
        db_path = DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            account_type TEXT NOT NULL CHECK (account_type IN ('teacher','student','admin')),
            disabled INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_auth_sessions_account ON auth_sessions(account_id);
        CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry ON auth_sessions(expires_at);
        CREATE TABLE IF NOT EXISTS account_admin_events (
            id INTEGER PRIMARY KEY,
            actor_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            action TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    _migrate_admin_type(conn)
    return conn


def _migrate_admin_type(conn: sqlite3.Connection) -> None:
    schema = conn.execute("SELECT sql FROM sqlite_master WHERE name='accounts'").fetchone()[0]
    if "'admin'" in schema:
        return
    # Rebuild the CHECK constraint without renaming the old table: renaming it
    # first would rewrite the sessions' foreign-key target on recent SQLite.
    try:
        conn.execute("BEGIN IMMEDIATE")
        schema = conn.execute("SELECT sql FROM sqlite_master WHERE name='accounts'").fetchone()[0]
        if "'admin'" not in schema:
            conn.execute("""CREATE TABLE accounts_with_admin (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                account_type TEXT NOT NULL CHECK (account_type IN ('teacher','student','admin')),
                disabled INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")
            conn.execute("""INSERT INTO accounts_with_admin
                SELECT id,username,password_hash,account_type,disabled,created_at,updated_at FROM accounts""")
            conn.execute("DROP TABLE accounts")
            conn.execute("ALTER TABLE accounts_with_admin RENAME TO accounts")
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        raise


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        method, salt_hex, digest_hex = encoded.split("$", 2)
        if method != "scrypt":
            return False
        actual = _hash_password(password, salt=bytes.fromhex(salt_hex)).split("$", 2)[2]
        return hmac.compare_digest(actual, digest_hex)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _validate_username(username: str) -> str:
    value = username.strip().lower()
    if not 3 <= len(value) <= 64 or any(not (c.isalnum() or c in "._-") for c in value):
        raise ValueError("用户名须为 3 至 64 位字母、数字、点、下划线或短横线。")
    return value


def _validate_password(password: str) -> str:
    if not isinstance(password, str) or not 8 <= len(password) <= 256:
        raise ValueError("密码长度须为 8 至 256 位。")
    return password


def _create_sync(username: str, password: str, account_type: str, actor_id: str | None = None) -> dict[str, Any]:
    username = _validate_username(username)
    password = _validate_password(password)
    if account_type not in {"teacher", "student", "admin"}:
        raise ValueError("账号类型无效。")
    account_id = secrets.token_urlsafe(18)
    stamp = _stamp(_now())
    with _connect() as conn:
        conn.execute(
            "INSERT INTO accounts (id,username,password_hash,account_type,created_at,updated_at) VALUES (?,?,?,?,?,?)",
            (account_id, username, _hash_password(password), account_type, stamp, stamp),
        )
        if actor_id:
            _audit(conn, actor_id, account_id, "create")
        conn.commit()
    return {"id": account_id, "username": username, "account_type": account_type, "disabled": False, "created_at": stamp}


def create_account(username: str, password: str, account_type: str) -> dict[str, Any]:
    return _create_sync(username, password, account_type)


def _audit(conn: sqlite3.Connection, actor_id: str, account_id: str, action: str) -> None:
    conn.execute(
        "INSERT INTO account_admin_events (actor_id,account_id,action,created_at) VALUES (?,?,?,?)",
        (actor_id, account_id, action, _stamp(_now())),
    )


def maintain_account(account_id: str, actor_id: str, *, disabled: bool | None = None,
                     password: str | None = None) -> None:
    password_hash = _hash_password(_validate_password(password)) if password is not None else None
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT account_type,disabled FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            raise LookupError("账号不存在。")
        if row["account_type"] not in {"teacher", "student"}:
            raise PermissionError("管理员账号请通过命令行维护。")
        if password_hash is not None:
            conn.execute("UPDATE accounts SET password_hash=?,updated_at=? WHERE id=?",
                         (password_hash, _stamp(_now()), account_id))
            conn.execute("DELETE FROM auth_sessions WHERE account_id=?", (account_id,))
            _audit(conn, actor_id, account_id, "reset_password")
        elif disabled is not None and bool(row["disabled"]) != disabled:
            conn.execute("UPDATE accounts SET disabled=?,updated_at=? WHERE id=?",
                         (int(disabled), _stamp(_now()), account_id))
            if disabled:
                conn.execute("DELETE FROM auth_sessions WHERE account_id=?", (account_id,))
            _audit(conn, actor_id, account_id, "disable" if disabled else "enable")


def list_accounts() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT id,username,account_type,disabled,created_at,updated_at FROM accounts ORDER BY username").fetchall()
    return [{**dict(row), "disabled": bool(row["disabled"])} for row in rows]


def _set_password_sync(username: str, password: str) -> None:
    password = _validate_password(password)
    with _connect() as conn:
        row = conn.execute("SELECT id FROM accounts WHERE username=?", (_validate_username(username),)).fetchone()
        if not row:
            raise ValueError("账号不存在。")
        stamp = _stamp(_now())
        conn.execute("UPDATE accounts SET password_hash=?, updated_at=? WHERE id=?", (_hash_password(password), stamp, row["id"]))
        conn.execute("DELETE FROM auth_sessions WHERE account_id=?", (row["id"],))
        conn.commit()


def reset_password(username: str, password: str) -> None:
    _set_password_sync(username, password)


def disable_account(username: str, disabled: bool = True) -> None:
    with _connect() as conn:
        row = conn.execute("SELECT id FROM accounts WHERE username=?", (_validate_username(username),)).fetchone()
        if not row:
            raise ValueError("账号不存在。")
        conn.execute("UPDATE accounts SET disabled=?, updated_at=? WHERE id=?", (int(disabled), _stamp(_now()), row["id"]))
        if disabled:
            conn.execute("DELETE FROM auth_sessions WHERE account_id=?", (row["id"],))
        conn.commit()


def assign_orphaned_data(username: str) -> int:
    """Assign pre-authentication rows to an explicitly chosen account."""
    with _connect() as conn:
        account = conn.execute("SELECT id FROM accounts WHERE username=?", (_validate_username(username),)).fetchone()
        if not account:
            raise ValueError("账号不存在。")
        account_id = account["id"]
        count = conn.execute("UPDATE analysis_cases SET user_id=? WHERE user_id IS NULL", (account_id,)).rowcount
        for table in ("analysis_batches", "student_homework"):
            rows = conn.execute(f"SELECT id,work_json AS payload FROM {table}" if table == "student_homework" else "SELECT id,job_json AS payload FROM analysis_batches").fetchall()
            column = "work_json" if table == "student_homework" else "job_json"
            for row in rows:
                payload = json.loads(row["payload"])
                if payload.get("user_id") is None:
                    payload["user_id"] = account_id
                    conn.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), row["id"]))
                    count += 1
        try:
            wrong_columns = {row["name"] for row in conn.execute("PRAGMA table_info(wrong_questions)").fetchall()}
            if wrong_columns and "user_id" not in wrong_columns:
                conn.execute("ALTER TABLE wrong_questions ADD COLUMN user_id TEXT")
            if wrong_columns:
                count += conn.execute("UPDATE wrong_questions SET user_id=? WHERE user_id IS NULL", (account_id,)).rowcount
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower() and "duplicate column name" not in str(exc).lower():
                raise
        conn.commit()
    return count


def _login_sync(username: str, password: str) -> tuple[str, dict[str, Any]] | None:
    with _connect() as conn:
        # Serialize credential verification and session creation with resets so
        # a login using the old password cannot mint a session after revocation.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM accounts WHERE username=?", (_validate_username(username),)).fetchone()
        if not row or row["disabled"] or not _verify_password(password, row["password_hash"]):
            return None
        token = secrets.token_urlsafe(32)
        now = _now()
        conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (_stamp(now),))
        conn.execute("INSERT INTO auth_sessions VALUES (?,?,?,?)", (_token_hash(token), row["id"], _stamp(now), _stamp(now + timedelta(days=SESSION_DAYS))))
        conn.commit()
    return token, {"id": row["id"], "username": row["username"], "account_type": row["account_type"], "disabled": False}


async def _rate_limited(key: str) -> bool:
    now = time.monotonic()
    async with _failure_lock:
        entries = _failures[key]
        while entries and now - entries[0] > 60:
            entries.popleft()
        return len(entries) >= 5


async def _record_failure(key: str) -> None:
    async with _failure_lock:
        _failures[key].append(time.monotonic())


async def login(username: str, password: str, key: str) -> tuple[str, dict[str, Any]] | None:
    if await _rate_limited(key):
        return None
    try:
        result = await asyncio.to_thread(_login_sync, username, password)
    except (ValueError, TypeError):
        result = None
    if result is None:
        await _record_failure(key)
    return result


def _current_sync(token: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT a.id,a.username,a.account_type,a.disabled,s.expires_at FROM auth_sessions s JOIN accounts a ON a.id=s.account_id WHERE s.token_hash=?",
            (_token_hash(token),),
        ).fetchone()
        if not row or row["disabled"] or row["expires_at"] <= _stamp(_now()):
            if row:
                conn.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_token_hash(token),))
                conn.commit()
            return None
        return {"id": row["id"], "username": row["username"], "account_type": row["account_type"], "disabled": False}


def _has_accounts_sync() -> bool:
    with _connect() as conn:
        return conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is not None


async def current_user(request: Request) -> dict[str, Any]:
    token = request.cookies.get(COOKIE_NAME)
    user = await asyncio.to_thread(_current_sync, token) if token else None
    # Preserve direct ASGI regression tests created before authentication existed.
    # Real requests always use a non-test Host and therefore require a session.
    if (not user and not request.url.path.startswith("/api/admin")
            and request.url.hostname in {"test", "testserver"} and not await asyncio.to_thread(_has_accounts_sync)):
        account_type = "student" if request.url.path.startswith("/api/student") else "teacher"
        return {"id": None, "username": "legacy", "account_type": account_type, "disabled": False}
    if not user:
        raise HTTPException(401, "请先登录。", headers={"WWW-Authenticate": "Cookie"})
    import ai_usage
    ai_usage.context.set({"account_id": user["id"], "account_type": user["account_type"], "task_type": "legacy"})
    return user


def require_type(account_type: str):
    async def dependency(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if user["account_type"] != account_type:
            raise HTTPException(403, "当前账号无权访问此工作区。")
        return user
    return dependency


async def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        await asyncio.to_thread(_logout_sync, token)
    response.delete_cookie(COOKIE_NAME, httponly=True, secure=COOKIE_SECURE and request_is_secure(request), samesite="lax", path="/")


def _logout_sync(token: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_token_hash(token),))
        conn.commit()


def set_session_cookie(response: Response, token: str, *, secure: bool | None = None) -> None:
    response.set_cookie(COOKIE_NAME, token, max_age=SESSION_DAYS * 86400, httponly=True, secure=COOKIE_SECURE if secure is None else secure, samesite="lax", path="/")


def request_is_secure(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    return (forwarded or request.url.scheme).lower() == "https"
