"""The relay's web side: links apps to Discord servers and passes questions and answers along.

It runs no AI. The Discord side is passed in as `discord_side` (see discord_bot.py), so this file
can be tested without Discord.
"""

import html
import logging
import time
from urllib.parse import urlencode

import aiohttp
from aiohttp import WSMsgType, web

from .store import Store

logger = logging.getLogger("relay")

MAX_ANSWER = 1500
# New apps per hour, so nobody can fill the relay with them. An app registers once.
NEW_APPS_PER_ADDRESS, NEW_APPS_IN_TOTAL = 10, 500
# View Channels + Send Messages + Read Message History + Send Messages in Threads. Never Administrator.
PERMISSIONS = (1 << 10) | (1 << 11) | (1 << 16) | (1 << 38)

PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>SkillBot</title><style>:root{{color-scheme:light dark}}body{{font:16px/1.5 system-ui;display:grid;
place-content:center;min-height:90vh;text-align:center;padding:0 24px}}h1{{font-size:22px;margin:0 0 8px}}
p{{margin:0;opacity:.7}}</style><h1>{title}</h1><p>{text}</p>"""


def page(title: str, text: str, status: int = 200) -> web.Response:
    body = PAGE.format(title=html.escape(title), text=html.escape(text))
    return web.Response(text=body, content_type="text/html", status=status)


class Relay:
    def __init__(self, store: Store, client_id: str, client_secret: str, url: str,
                 discord_side, discord_url: str = "https://discord.com"):
        self.store = store
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = url.rstrip("/") + "/callback"
        self.discord = discord_side
        self.discord_url = discord_url
        self.sockets: dict[str, web.WebSocketResponse] = {}
        self.registered: list[tuple[float, str]] = []  # when and from which address, for the last hour

    def web_app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024)
        app.add_routes([
            web.get("/", self.front_page),
            web.post("/api/register", self.register),
            web.post("/api/link", self.start_link),
            web.get("/api/connect", self.connect),
            web.get("/callback", self.callback),
        ])
        return app

    # --- called by the app ------------------------------------------------------------------
    def _app_id(self, request: web.Request) -> str:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        app_id = self.store.app_for_token(token) if scheme == "Bearer" and token else None
        if not app_id:
            raise web.HTTPUnauthorized()
        return app_id

    async def front_page(self, _) -> web.Response:
        return page("SkillBot's relay is running", "It passes questions between Discord and the SkillBot app.")

    async def register(self, request: web.Request) -> web.Response:
        # A host puts the visitor's own address in X-Real-IP. Should someone fake it, the total still holds.
        address = request.headers.get("X-Real-IP") or request.remote or ""
        self.registered = [r for r in self.registered if r[0] > time.time() - 3600]
        if (len(self.registered) >= NEW_APPS_IN_TOTAL
                or sum(a == address for _, a in self.registered) >= NEW_APPS_PER_ADDRESS):
            raise web.HTTPTooManyRequests()
        self.registered.append((time.time(), address))
        return web.json_response({"token": self.store.register_app()})

    async def start_link(self, request: web.Request) -> web.Response:
        state = self.store.start_link(self._app_id(request))
        # "identify" makes Discord use the full code flow, whose reply names the approved server.
        query = urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": "identify bot applications.commands", "permissions": PERMISSIONS,
            "integration_type": 0, "state": state,
        })
        return web.json_response({"url": f"{self.discord_url}/oauth2/authorize?{query}"})

    async def connect(self, request: web.Request) -> web.WebSocketResponse:
        app_id = self._app_id(request)
        socket = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024)
        await socket.prepare(request)
        old = self.sockets.get(app_id)
        self.sockets[app_id] = socket
        if old:
            await old.close()
        try:
            await self.send_server(app_id)
            await self.send_waiting(app_id)
            async for message in socket:
                if message.type == WSMsgType.TEXT:
                    try:
                        data = message.json()
                        await self.handle(app_id, data)
                    except (ValueError, TypeError, KeyError, AttributeError) as e:
                        logger.warning("Ignored a bad message from app %s: %r", app_id, e)
        finally:
            if self.sockets.get(app_id) is socket:
                del self.sockets[app_id]
        return socket

    async def handle(self, app_id: str, data: dict) -> None:
        server = self.store.server_for_app(app_id)
        if not server:
            return
        if data["type"] == "answer":
            question = self.store.question(int(data["id"]))
            if question and question["guild_id"] != server["guild_id"]:
                return  # an app may only answer its own server's questions
            if question:
                text = str(data["text"])[:MAX_ANSWER]
                try:
                    posted = await self.discord.deliver(question, text)
                except Exception:
                    logger.exception("Posting the answer to question %s failed", question["id"])
                    posted = False
                if not posted:
                    return  # stays saved; sent to the app again on its next connection
                self.store.delete_question(question["id"])
            await self.send(app_id, {"type": "delivered", "id": int(data["id"])})
        elif data["type"] == "set_channel":
            channel_id = int(data["channel_id"]) if data.get("channel_id") else None
            allowed = {int(c["id"]) for c in self.discord.channels(server["guild_id"])}
            if channel_id is None or channel_id in allowed:
                self.store.set_channel(server["guild_id"], channel_id)
            await self.send_server(app_id)

    # --- sent to the app --------------------------------------------------------------------
    def online(self, app_id: str) -> bool:
        return app_id in self.sockets

    async def send(self, app_id: str, data: dict) -> None:
        socket = self.sockets.get(app_id)
        if socket and not socket.closed:
            try:
                await socket.send_json(data)
            except ConnectionError:
                pass  # the app reconnects and gets everything still waiting

    async def send_server(self, app_id: str) -> None:
        row = self.store.server_for_app(app_id)
        server = row and {
            "name": row["name"],
            "channel_id": str(row["channel_id"]) if row["channel_id"] else None,
            "channels": self.discord.channels(row["guild_id"]),
        }
        await self.send(app_id, {"type": "server", "server": server})

    async def send_question(self, app_id: str, question) -> None:
        await self.send(app_id, {"type": "question", "id": question["id"], "text": question["text"]})

    async def send_waiting(self, app_id: str) -> None:
        server = self.store.server_for_app(app_id)
        for question in self.store.waiting(server["guild_id"]) if server else []:
            await self.send_question(app_id, question)

    # --- called by the browser after the person approves on Discord ---------------------------
    async def callback(self, request: web.Request) -> web.Response:
        app_id = self.store.finish_link(request.query.get("state", ""))
        if not app_id:
            return page("This link has expired", "Go back to SkillBot and click Add to Discord again.", 400)
        if "code" not in request.query:
            return page("SkillBot was not added", "Go back to SkillBot to try again.")
        guild = await self.approved_server(request.query["code"])
        if not guild:
            return page("Discord could not confirm this", "Go back to SkillBot and click Add to Discord again.", 502)

        previous_app = self.store.link_server(int(guild["id"]), app_id, guild["name"])
        if previous_app:
            await self.send_server(previous_app)
        await self.send_server(app_id)
        await self.send_waiting(app_id)
        return page(f"Connected to {guild['name']}", "You can close this tab and go back to SkillBot.")

    async def approved_server(self, code: str) -> dict | None:
        """Ask Discord which server was approved. The guild_id in the browser's address can be
        edited by anyone, so it is never used."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.post(
                    f"{self.discord_url}/api/v10/oauth2/token",
                    data={"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                          "client_id": self.client_id, "client_secret": self.client_secret},
                ) as response:
                    if response.status != 200:
                        logger.error("Discord refused the approval code: HTTP %s", response.status)
                        return None
                    return (await response.json()).get("guild")
        except (aiohttp.ClientError, TimeoutError) as e:
            logger.error("Could not reach Discord to confirm an approval: %r", e)
            return None
