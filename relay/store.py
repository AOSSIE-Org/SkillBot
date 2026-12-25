"""Relay storage: linked apps, linked Discord servers and questions waiting for an answer."""

import hashlib
import secrets
import sqlite3
import time

LINK_SECONDS = 15 * 60
KEEP_QUESTION_SECONDS = 7 * 24 * 3600


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS apps (id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS links (state_hash TEXT PRIMARY KEY, app_id TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS servers (
                guild_id INTEGER PRIMARY KEY, app_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL, channel_id INTEGER);
            CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL, user_id INTEGER NOT NULL, text TEXT NOT NULL, created REAL NOT NULL);
            """
        )

    # --- apps -------------------------------------------------------------------------------
    def register_app(self) -> str:
        """Create an app and return its secret token. Only the token's hash is stored."""
        token = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT INTO apps VALUES (?, ?, ?)", (secrets.token_hex(8), _hash(token), time.time()))
        return token

    def app_for_token(self, token: str) -> str | None:
        row = self.db.execute("SELECT id FROM apps WHERE token_hash = ?", (_hash(token),)).fetchone()
        return row["id"] if row else None

    # --- linking ----------------------------------------------------------------------------
    def start_link(self, app_id: str) -> str:
        state = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("DELETE FROM links WHERE expires < ? OR app_id = ?", (time.time(), app_id))
            self.db.execute("INSERT INTO links VALUES (?, ?, ?)", (_hash(state), app_id, time.time() + LINK_SECONDS))
        return state

    def finish_link(self, state: str) -> str | None:
        """Return the app that started this link. Each link works once."""
        with self.db:
            row = self.db.execute(
                "DELETE FROM links WHERE state_hash = ? RETURNING app_id, expires", (_hash(state),)
            ).fetchone()
        return row["app_id"] if row and row["expires"] > time.time() else None

    # --- servers ----------------------------------------------------------------------------
    def link_server(self, guild_id: int, app_id: str, name: str) -> str | None:
        """Connect a server to an app. Returns the app that had the server before, if different."""
        before = self.server(guild_id)
        if before and before["app_id"] == app_id:
            return None
        with self.db:
            for old in self.db.execute("SELECT guild_id FROM servers WHERE app_id = ?", (app_id,)).fetchall():
                self.db.execute("DELETE FROM questions WHERE guild_id = ?", (old["guild_id"],))
            self.db.execute("DELETE FROM servers WHERE guild_id = ? OR app_id = ?", (guild_id, app_id))
            self.db.execute("INSERT INTO servers VALUES (?, ?, ?, NULL)", (guild_id, app_id, name))
        return before["app_id"] if before else None

    def unlink_server(self, guild_id: int) -> str | None:
        """Forget a server and everything it asked. Returns the app it was connected to."""
        row = self.server(guild_id)
        with self.db:
            self.db.execute("DELETE FROM questions WHERE guild_id = ?", (guild_id,))
            self.db.execute("DELETE FROM servers WHERE guild_id = ?", (guild_id,))
        return row["app_id"] if row else None

    def server(self, guild_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM servers WHERE guild_id = ?", (guild_id,)).fetchone()

    def server_for_app(self, app_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM servers WHERE app_id = ?", (app_id,)).fetchone()

    def set_channel(self, guild_id: int, channel_id: int | None) -> None:
        with self.db:
            self.db.execute("UPDATE servers SET channel_id = ? WHERE guild_id = ?", (channel_id, guild_id))

    # --- questions --------------------------------------------------------------------------
    def add_question(self, guild_id: int, channel_id: int, message_id: int, user_id: int, text: str) -> sqlite3.Row:
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO questions (guild_id, channel_id, message_id, user_id, text, created) VALUES (?,?,?,?,?,?)",
                (guild_id, channel_id, message_id, user_id, text, time.time()),
            )
        return self.question(cursor.lastrowid)

    def question(self, question_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()

    def waiting(self, guild_id: int) -> list[sqlite3.Row]:
        with self.db:
            self.db.execute("DELETE FROM questions WHERE created < ?", (time.time() - KEEP_QUESTION_SECONDS,))
        return self.db.execute("SELECT * FROM questions WHERE guild_id = ? ORDER BY id", (guild_id,)).fetchall()

    def delete_question(self, question_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM questions WHERE id = ?", (question_id,))
