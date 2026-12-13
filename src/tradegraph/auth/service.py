"""SQLite-backed authentication, session management, and RBAC service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Literal


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

DEMO_CUSTOMER_EMAIL = "importir@nusantara.co.id"
DEMO_CUSTOMER_PASSWORD = "UserDemo2026!"
DEMO_ADMIN_EMAIL = "admin@tradegraph.id"
DEMO_ADMIN_PASSWORD = "AdminDemo2026!"


class AuthError(ValueError):
    """Raised when credentials or session tokens are invalid."""


class AuthForbiddenError(PermissionError):
    """Raised when an authenticated user lacks required role privileges."""


@dataclass(frozen=True, slots=True)
class UserProfile:
    user_id: str
    email: str
    name: str
    company: str
    role: Literal["user", "admin"]
    created_at: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.user_id,
            "user_id": self.user_id,
            "email": self.email,
            "name": self.name,
            "company": self.company,
            "role": self.role,
            "created_at": self.created_at,
        }


def _hash_password(password: str, *, salt: bytes | None = None) -> str:
    raw_salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=raw_salt,
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${raw_salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored_hash: str) -> bool:
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
    except ValueError:
        return False
    candidate = _hash_password(password, salt=salt)
    return hmac.compare_digest(candidate, stored_hash)


class AuthService:
    """Manages users, roles (user vs admin), and session tokens in SQLite."""

    def __init__(self, database_path: Path | None = None, *, allow_demo: bool = True):
        self.allow_demo = allow_demo
        self.database_path = database_path
        self._memory_conn: sqlite3.Connection | None = None
        if self.database_path is not None:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._memory_conn.row_factory = sqlite3.Row
        self._init_schema()
        if allow_demo:
            self._seed_demo_accounts()

    def _connect(self) -> sqlite3.Connection:
        if self._memory_conn is not None:
            return self._memory_conn
        assert self.database_path is not None
        conn = sqlite3.connect(self.database_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _close_if_file(self, conn: sqlite3.Connection) -> None:
        if self._memory_conn is None:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tg_users (
                        user_id TEXT PRIMARY KEY,
                        email TEXT UNIQUE NOT NULL,
                        name TEXT NOT NULL,
                        company TEXT NOT NULL,
                        role TEXT NOT NULL CHECK (role IN ('user', 'admin')),
                        password_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tg_sessions (
                        token TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        FOREIGN KEY (user_id) REFERENCES tg_users(user_id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tg_user_records (
                        record_id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        task_mode TEXT NOT NULL,
                        title TEXT NOT NULL,
                        hs_code TEXT NOT NULL DEFAULT '',
                        partner_country TEXT NOT NULL DEFAULT '',
                        direction TEXT NOT NULL DEFAULT '',
                        summary TEXT NOT NULL DEFAULT '',
                        verdict_tone TEXT NOT NULL DEFAULT 'info',
                        verdict_label TEXT NOT NULL DEFAULT '',
                        payload_json TEXT NOT NULL,
                        result_json TEXT NOT NULL DEFAULT '{}',
                        saved INTEGER NOT NULL DEFAULT 0 CHECK (saved IN (0, 1)),
                        note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY (user_id) REFERENCES tg_users(user_id) ON DELETE CASCADE
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_tg_user_records_owner_updated
                    ON tg_user_records (user_id, updated_at DESC)
                    """
                )
        finally:
            self._close_if_file(conn)

    def _seed_demo_accounts(self) -> None:
        now = datetime.now(UTC).isoformat()
        defaults = (
            (
                "usr-demo-customer",
                DEMO_CUSTOMER_EMAIL,
                "Budi Santoso",
                "PT Nusantara Logistik & Niaga",
                "user",
                DEMO_CUSTOMER_PASSWORD,
            ),
            (
                "usr-demo-admin",
                DEMO_ADMIN_EMAIL,
                "Rina Kusuma",
                "TradeGraph Regulatory & Customs Ops",
                "admin",
                DEMO_ADMIN_PASSWORD,
            ),
        )
        conn = self._connect()
        try:
            with conn:
                for uid, email, name, company, role, pwd in defaults:
                    exists = conn.execute(
                        "SELECT 1 FROM tg_users WHERE email = ?",
                        (email.lower(),),
                    ).fetchone()
                    if not exists:
                        conn.execute(
                            """
                            INSERT INTO tg_users (user_id, email, name, company, role, password_hash, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (uid, email.lower(), name, company, role, _hash_password(pwd), now),
                        )
        finally:
            self._close_if_file(conn)

    def _row_to_profile(self, row: sqlite3.Row) -> UserProfile:
        role_val: Literal["user", "admin"] = "admin" if row["role"] == "admin" else "user"
        return UserProfile(
            user_id=str(row["user_id"]),
            email=str(row["email"]),
            name=str(row["name"]),
            company=str(row["company"]),
            role=role_val,
            created_at=str(row["created_at"]),
        )

    def _issue_session(self, conn: sqlite3.Connection, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        expires = now + timedelta(days=7)
        conn.execute(
            """
            INSERT INTO tg_sessions (token, user_id, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (token, user_id, now.isoformat(), expires.isoformat()),
        )
        return token

    def register(
        self,
        *,
        name: str,
        email: str,
        password: str,
        company: str = "",
    ) -> dict[str, object]:
        clean_name = name.strip()
        clean_email = email.strip().lower()
        clean_company = company.strip() or "Perusahaan Ekspor-Impor"
        if len(clean_name) < 2:
            raise ValueError("Nama lengkap minimal 2 karakter.")
        if not _EMAIL_RE.match(clean_email):
            raise ValueError("Format alamat email tidak valid.")
        if len(password) < 6:
            raise ValueError("Kata sandi minimal 6 karakter.")

        user_id = f"usr-{secrets.token_hex(6)}"
        now = datetime.now(UTC).isoformat()
        pwd_hash = _hash_password(password)

        conn = self._connect()
        try:
            with conn:
                existing = conn.execute(
                    "SELECT 1 FROM tg_users WHERE email = ?",
                    (clean_email,),
                ).fetchone()
                if existing:
                    raise ValueError(f"Email {clean_email} sudah terdaftar. Silakan masuk (Login).")
                conn.execute(
                    """
                    INSERT INTO tg_users (user_id, email, name, company, role, password_hash, created_at)
                    VALUES (?, ?, ?, ?, 'user', ?, ?)
                    """,
                    (user_id, clean_email, clean_name, clean_company, pwd_hash, now),
                )
                token = self._issue_session(conn, user_id)
                row = conn.execute(
                    "SELECT * FROM tg_users WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                assert row is not None
                profile = self._row_to_profile(row)
        finally:
            self._close_if_file(conn)

        return {"token": token, "user": profile.to_dict()}

    def login(self, *, email: str, password: str) -> dict[str, object]:
        clean_email = email.strip().lower()
        conn = self._connect()
        try:
            with conn:
                row = conn.execute(
                    "SELECT * FROM tg_users WHERE email = ?",
                    (clean_email,),
                ).fetchone()
                if (row is None or (not self.allow_demo and row["user_id"].startswith("usr-demo-"))
                        or not _verify_password(password, str(row["password_hash"]))):
                    raise AuthError("Email atau kata sandi tidak sesuai.")
                profile = self._row_to_profile(row)
                token = self._issue_session(conn, profile.user_id)
        finally:
            self._close_if_file(conn)

        return {"token": token, "user": profile.to_dict()}

    def logout(self, token: str | None) -> None:
        if not token:
            return
        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM tg_sessions WHERE token = ?", (token.strip(),))
        finally:
            self._close_if_file(conn)

    def get_user_by_token(self, token: str | None) -> UserProfile | None:
        if not token or not token.strip():
            return None
        now_iso = datetime.now(UTC).isoformat()
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT u.*
                FROM tg_sessions s
                JOIN tg_users u ON u.user_id = s.user_id
                WHERE s.token = ? AND s.expires_at > ?
                """,
                (token.strip(), now_iso),
            ).fetchone()
            if row is None or (not self.allow_demo and row["user_id"].startswith("usr-demo-")):
                return None
            return self._row_to_profile(row)
        finally:
            self._close_if_file(conn)

    def list_users(self) -> list[dict[str, str]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM tg_users ORDER BY role ASC, created_at ASC"
            ).fetchall()
            return [self._row_to_profile(r).to_dict() for r in rows]
        finally:
            self._close_if_file(conn)

    def set_user_role(self, user_id: str, role: Literal["user", "admin"]) -> UserProfile:
        if role not in {"user", "admin"}:
            raise ValueError("Role harus 'user' atau 'admin'.")
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "UPDATE tg_users SET role = ? WHERE user_id = ?",
                    (role, user_id.strip()),
                )
                if cur.rowcount == 0:
                    raise KeyError(f"User {user_id} tidak ditemukan.")
                row = conn.execute(
                    "SELECT * FROM tg_users WHERE user_id = ?",
                    (user_id.strip(),),
                ).fetchone()
                assert row is not None
                return self._row_to_profile(row)
        finally:
            self._close_if_file(conn)

    @staticmethod
    def _row_to_record(row: sqlite3.Row, *, include_result: bool = False) -> dict[str, object]:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except json.JSONDecodeError:
            payload = {}
        item: dict[str, object] = {
            "id": str(row["record_id"]),
            "record_id": str(row["record_id"]),
            "task_mode": str(row["task_mode"]),
            "title": str(row["title"]),
            "hs_code": str(row["hs_code"]),
            "partner_country": str(row["partner_country"]),
            "direction": str(row["direction"]),
            "summary": str(row["summary"]),
            "verdict_tone": str(row["verdict_tone"]),
            "verdict_label": str(row["verdict_label"]),
            "payload": payload,
            "saved": bool(row["saved"]),
            "note": str(row["note"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }
        if include_result:
            try:
                item["result"] = json.loads(str(row["result_json"] or "{}"))
            except json.JSONDecodeError:
                item["result"] = {}
        return item

    def create_user_record(
        self,
        user_id: str,
        *,
        task_mode: str,
        title: str,
        hs_code: str = "",
        partner_country: str = "",
        direction: str = "",
        summary: str = "",
        verdict_tone: str = "info",
        verdict_label: str = "",
        payload: dict[str, object] | None = None,
        result: dict[str, object] | None = None,
        saved: bool = False,
        note: str = "",
    ) -> dict[str, object]:
        clean_mode = task_mode.strip()[:40]
        clean_title = title.strip()[:180] or clean_mode
        if not clean_mode:
            raise ValueError("task_mode wajib diisi.")
        tone = verdict_tone if verdict_tone in {"ok", "warn", "prohibited", "info"} else "info"
        payload_text = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
        result_text = json.dumps(result or {}, ensure_ascii=False, separators=(",", ":"))
        if len(payload_text) > 131072 or len(result_text) > 262144:
            raise ValueError("Ukuran data riwayat melebihi batas penyimpanan.")

        now = datetime.now(UTC).isoformat()
        record_id = f"rec-{secrets.token_hex(8)}"
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO tg_user_records (
                        record_id, user_id, task_mode, title, hs_code, partner_country,
                        direction, summary, verdict_tone, verdict_label,
                        payload_json, result_json, saved, note, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record_id,
                        user_id,
                        clean_mode,
                        clean_title,
                        hs_code.strip()[:24],
                        partner_country.strip().upper()[:16],
                        direction.strip()[:24],
                        summary.strip()[:360],
                        tone,
                        verdict_label.strip()[:90],
                        payload_text,
                        result_text,
                        1 if saved else 0,
                        note.strip()[:400],
                        now,
                        now,
                    ),
                )
                # Keep unsaved automatic history tidy (max 50 unsaved records per user)
                conn.execute(
                    """
                    DELETE FROM tg_user_records
                    WHERE user_id = ? AND saved = 0 AND record_id NOT IN (
                        SELECT record_id FROM tg_user_records
                        WHERE user_id = ? AND saved = 0
                        ORDER BY updated_at DESC
                        LIMIT 50
                    )
                    """,
                    (user_id, user_id),
                )
                row = conn.execute(
                    "SELECT * FROM tg_user_records WHERE record_id = ? AND user_id = ?",
                    (record_id, user_id),
                ).fetchone()
                assert row is not None
                return self._row_to_record(row, include_result=False)
        finally:
            self._close_if_file(conn)

    def list_user_records(
        self,
        user_id: str,
        *,
        saved_only: bool = False,
        task_mode: str = "",
        query: str = "",
        limit: int = 60,
    ) -> dict[str, object]:
        clauses = ["user_id = ?"]
        params: list[object] = [user_id]
        if saved_only:
            clauses.append("saved = 1")
        if task_mode.strip():
            clauses.append("task_mode = ?")
            params.append(task_mode.strip())
        q = query.strip().lower()
        if q:
            like = f"%{q}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(hs_code) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(note) LIKE ? OR LOWER(partner_country) LIKE ?)"
            )
            params.extend([like, like, like, like, like])
        safe_limit = max(1, min(100, int(limit)))
        params.append(safe_limit)

        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT * FROM tg_user_records
                WHERE {' AND '.join(clauses)}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            counts_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_count,
                    COALESCE(SUM(CASE WHEN saved = 1 THEN 1 ELSE 0 END), 0) AS saved_count
                FROM tg_user_records
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            total_count = int(counts_row["total_count"]) if counts_row else 0
            saved_count = int(counts_row["saved_count"]) if counts_row else 0
            return {
                "records": [self._row_to_record(r, include_result=False) for r in rows],
                "counts": {
                    "total": total_count,
                    "saved": saved_count,
                    "history": max(0, total_count - saved_count),
                },
            }
        finally:
            self._close_if_file(conn)

    def get_user_record(self, user_id: str, record_id: str) -> dict[str, object]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM tg_user_records WHERE record_id = ? AND user_id = ?",
                (record_id.strip(), user_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Riwayat {record_id} tidak ditemukan.")
            return self._row_to_record(row, include_result=True)
        finally:
            self._close_if_file(conn)

    def update_user_record(
        self,
        user_id: str,
        record_id: str,
        *,
        title: str | None = None,
        saved: bool | None = None,
        note: str | None = None,
    ) -> dict[str, object]:
        updates: list[str] = []
        params: list[object] = []
        if title is not None:
            clean_title = title.strip()[:180]
            if not clean_title:
                raise ValueError("Judul tidak boleh kosong.")
            updates.append("title = ?")
            params.append(clean_title)
        if saved is not None:
            updates.append("saved = ?")
            params.append(1 if saved else 0)
        if note is not None:
            updates.append("note = ?")
            params.append(note.strip()[:400])
        if not updates:
            return self.get_user_record(user_id, record_id)
        now = datetime.now(UTC).isoformat()
        updates.append("updated_at = ?")
        params.append(now)
        params.extend([record_id.strip(), user_id])

        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    f"UPDATE tg_user_records SET {', '.join(updates)} WHERE record_id = ? AND user_id = ?",
                    params,
                )
                if cur.rowcount == 0:
                    raise KeyError(f"Riwayat {record_id} tidak ditemukan.")
                row = conn.execute(
                    "SELECT * FROM tg_user_records WHERE record_id = ? AND user_id = ?",
                    (record_id.strip(), user_id),
                ).fetchone()
                assert row is not None
                return self._row_to_record(row, include_result=False)
        finally:
            self._close_if_file(conn)

    def delete_user_record(self, user_id: str, record_id: str) -> None:
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "DELETE FROM tg_user_records WHERE record_id = ? AND user_id = ?",
                    (record_id.strip(), user_id),
                )
                if cur.rowcount == 0:
                    raise KeyError(f"Riwayat {record_id} tidak ditemukan.")
        finally:
            self._close_if_file(conn)

    def clear_user_history(self, user_id: str, *, include_saved: bool = False) -> int:
        conn = self._connect()
        try:
            with conn:
                if include_saved:
                    cur = conn.execute("DELETE FROM tg_user_records WHERE user_id = ?", (user_id,))
                else:
                    cur = conn.execute("DELETE FROM tg_user_records WHERE user_id = ? AND saved = 0", (user_id,))
                return int(cur.rowcount)
        finally:
            self._close_if_file(conn)
