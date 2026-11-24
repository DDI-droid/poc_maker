"""Login and collaboration: users, sessions and personal agent tokens (SQLite at <data_dir>/auth.db).

- Users sign up / log in with email + password (scrypt, stdlib). A session is an HttpOnly cookie.
- A POC has an owner and members; members see the same chat and can ask the POC's agent for changes.
- "Add my agent": a user creates a personal agent token; their own agent (e.g. a Claude Code session) uses it as a
  Bearer token to read the POC's thread and post into it as "<name>'s agent". Tokens are stored hashed and shown once.

POCMAKER_AUTH_REQUIRED=false (the default for local runs and tests) keeps the single-user behaviour: every request acts
as the local user and sees every project.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets as pysecrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

SESSION_COOKIE = "pm_session"
SESSION_TTL_S = 14 * 24 * 3600
AGENT_TOKEN_PREFIX = "pmat_"
LOCAL_USER = "local"


@dataclass(frozen=True)
class Actor:
    """Who is making a request: a logged-in user, or a user's agent (via its token)."""

    user_id: str
    name: str
    email: str = ""
    kind: str = "user"  # user | agent
    agent: str = ""  # the agent token's name, for kind == "agent"

    @property
    def display(self) -> str:
        return f"{self.name}'s agent" + (f" ({self.agent})" if self.agent else "") if self.kind == "agent" else self.name

    def author(self) -> dict[str, str]:
        return {"id": self.user_id, "name": self.display, "kind": self.kind}


LOCAL = Actor(user_id=LOCAL_USER, name="You")


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or pysecrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def _check_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(_hash_password(password, bytes.fromhex(salt_hex)), stored)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AuthError(Exception):
    pass


class AuthStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                    pw_hash TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS agent_tokens (token_hash TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                    user_id TEXT NOT NULL, name TEXT NOT NULL, created REAL NOT NULL);
            """)
            self._db.commit()

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur.fetchall()

    # ---------- users ----------

    def create_user(self, email: str, name: str, password: str) -> Actor:
        email = email.strip().lower()
        name = name.strip() or email.split("@")[0]
        if "@" not in email or len(email) > 200:
            raise AuthError("enter a valid email address")
        if len(password) < 8:
            raise AuthError("the password needs at least 8 characters")
        if self._q("SELECT 1 FROM users WHERE email = ?", (email,)):
            raise AuthError("an account with this email already exists")
        uid = "u_" + pysecrets.token_hex(6)
        try:
            self._q("INSERT INTO users VALUES (?, ?, ?, ?, ?)", (uid, email, name[:80], _hash_password(password), time.time()))
        except sqlite3.IntegrityError:  # the same email signed up twice at once
            raise AuthError("an account with this email already exists")
        return Actor(user_id=uid, name=name[:80], email=email)

    def authenticate(self, email: str, password: str) -> Actor:
        rows = self._q("SELECT * FROM users WHERE email = ?", (email.strip().lower(),))
        if not rows or not _check_password(password, rows[0]["pw_hash"]):
            raise AuthError("wrong email or password")
        r = rows[0]
        return Actor(user_id=r["id"], name=r["name"], email=r["email"])

    def user(self, user_id: str) -> Actor | None:
        rows = self._q("SELECT * FROM users WHERE id = ?", (user_id,))
        return Actor(user_id=rows[0]["id"], name=rows[0]["name"], email=rows[0]["email"]) if rows else None

    def user_by_email(self, email: str) -> Actor | None:
        rows = self._q("SELECT id FROM users WHERE email = ?", (email.strip().lower(),))
        return self.user(rows[0]["id"]) if rows else None

    # ---------- sessions ----------

    def create_session(self, user_id: str) -> str:
        token = pysecrets.token_urlsafe(32)
        self._q("INSERT INTO sessions VALUES (?, ?, ?)", (_token_hash(token), user_id, time.time() + SESSION_TTL_S))
        return token

    def session_user(self, token: str | None) -> Actor | None:
        if not token:
            return None
        rows = self._q("SELECT user_id, expires FROM sessions WHERE token_hash = ?", (_token_hash(token),))
        if not rows or rows[0]["expires"] < time.time():
            return None
        return self.user(rows[0]["user_id"])

    def end_session(self, token: str | None) -> None:
        if token:
            self._q("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    # ---------- personal agent tokens ----------

    def create_agent_token(self, user_id: str, name: str) -> tuple[str, dict]:
        token = AGENT_TOKEN_PREFIX + pysecrets.token_urlsafe(32)
        tid = "at_" + pysecrets.token_hex(5)
        row = {"id": tid, "name": (name.strip() or "my agent")[:60], "created": time.time()}
        self._q("INSERT INTO agent_tokens VALUES (?, ?, ?, ?, ?)",
                (_token_hash(token), tid, user_id, row["name"], row["created"]))
        return token, row

    def agent_tokens(self, user_id: str) -> list[dict]:
        return [{"id": r["id"], "name": r["name"], "created": r["created"]}
                for r in self._q("SELECT id, name, created FROM agent_tokens WHERE user_id = ? ORDER BY created", (user_id,))]

    def revoke_agent_token(self, user_id: str, token_id: str) -> bool:
        before = len(self.agent_tokens(user_id))
        self._q("DELETE FROM agent_tokens WHERE id = ? AND user_id = ?", (token_id, user_id))
        return len(self.agent_tokens(user_id)) < before

    def agent_actor(self, token: str | None) -> Actor | None:
        if not token or not token.startswith(AGENT_TOKEN_PREFIX):
            return None
        rows = self._q("SELECT user_id, name FROM agent_tokens WHERE token_hash = ?", (_token_hash(token),))
        if not rows:
            return None
        owner = self.user(rows[0]["user_id"])
        return Actor(user_id=owner.user_id, name=owner.name, email=owner.email, kind="agent",
                     agent=rows[0]["name"]) if owner else None
