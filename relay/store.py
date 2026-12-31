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
            CREATE TABLE IF NOT EXISTS links (
                state_hash TEXT PRIMARY KEY, app_id TEXT NOT NULL, expires REAL NOT NULL, computer TEXT);
            CREATE TABLE IF NOT EXISTS servers (
                guild_id INTEGER PRIMARY KEY, app_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL, channel_id INTEGER,
                computer TEXT);
            CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL, user_id INTEGER NOT NULL, text TEXT NOT NULL, created REAL NOT NULL);
            """
        )
        for table in ("links", "servers"):  # a relay.db from before computers had names
            if "computer" not in {column["name"] for column in self.db.execute(f"PRAGMA table_info({table})")}:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN computer TEXT")

    # --- apps -------------------------------------------------------------------------------
    def register_app(self) -> str:
        """Create an app and return its secret token. Only the token's hash is stored."""
        token = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT INTO apps (id, token_hash, created) VALUES (?, ?, ?)",
                            (secrets.token_hex(8), _hash(token), time.time()))
        return token

    def app_for_token(self, token: str) -> str | None:
        row = self.db.execute("SELECT id FROM apps WHERE token_hash = ?", (_hash(token),)).fetchone()
        return row["id"] if row else None

    def has_app(self, app_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM apps WHERE id = ?", (app_id,)).fetchone() is not None

    def apps(self) -> list[sqlite3.Row]:
        """Every app with its server, if it has one. Connected apps come first."""
        return self.db.execute(
            "SELECT apps.id, apps.created, servers.name AS server, servers.computer FROM apps "
            "LEFT JOIN servers ON servers.app_id = apps.id ORDER BY servers.name IS NULL, apps.created").fetchall()

    def remove_app(self, app_id: str) -> bool:
        """Cancel one app's key and forget its server. False means there is no such app."""
        with self.db:
            self.db.execute("DELETE FROM links WHERE app_id = ?", (app_id,))
            self.db.execute(
                "DELETE FROM questions WHERE guild_id IN (SELECT guild_id FROM servers WHERE app_id = ?)", (app_id,))
            self.db.execute("DELETE FROM servers WHERE app_id = ?", (app_id,))
            return self.db.execute("DELETE FROM apps WHERE id = ?", (app_id,)).rowcount > 0

    # --- linking ----------------------------------------------------------------------------
    def start_link(self, app_id: str, computer: str | None = None) -> str:
        state = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("DELETE FROM links WHERE expires < ? OR app_id = ?", (time.time(), app_id))
            self.db.execute("INSERT INTO links (state_hash, app_id, expires, computer) VALUES (?, ?, ?, ?)",
                            (_hash(state), app_id, time.time() + LINK_SECONDS, computer))
        return state

    def finish_link(self, state: str) -> sqlite3.Row | None:
        """Return the app_id and computer that started this link. Each link works once."""
        with self.db:
            row = self.db.execute(
                "DELETE FROM links WHERE state_hash = ? RETURNING app_id, computer, expires", (_hash(state),)
            ).fetchone()
        return row if row and row["expires"] > time.time() else None

    # --- servers ----------------------------------------------------------------------------
    def link_server(self, guild_id: int, app_id: str, name: str, computer: str | None = None) -> str | None:
        """Connect a server to an app. Returns the app that had the server before, if different."""
        before = self.server(guild_id)
        if before and before["app_id"] == app_id:
            with self.db:
                self.db.execute("UPDATE servers SET name = ?, computer = ? WHERE guild_id = ?",
                                (name, computer, guild_id))
            return None
        with self.db:
            for old in self.db.execute("SELECT guild_id FROM servers WHERE app_id = ?", (app_id,)).fetchall():
                self.db.execute("DELETE FROM questions WHERE guild_id = ?", (old["guild_id"],))
            # This server is moving from another app, so its questions were asked of that app.
            self.db.execute("DELETE FROM questions WHERE guild_id = ?", (guild_id,))
            self.db.execute("DELETE FROM servers WHERE guild_id = ? OR app_id = ?", (guild_id, app_id))
            self.db.execute("INSERT INTO servers (guild_id, app_id, name, computer) VALUES (?, ?, ?, ?)",
                            (guild_id, app_id, name, computer))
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
    def servers(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM servers").fetchall()
    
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
