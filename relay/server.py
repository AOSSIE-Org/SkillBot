"""The relay's web side: links apps to Discord servers and passes questions and answers along.

It runs no AI. The Discord side is passed in as `discord_side` (see discord_bot.py), so this file
can be tested without Discord.
"""

import asyncio
import hashlib
import html
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import aiohttp
from aiohttp import WSMsgType, web

from .store import Store

logger = logging.getLogger("relay")

MAX_ANSWER = 1500
# New apps per hour, so nobody can fill the relay with them. An app registers once.
NEW_APPS_PER_ADDRESS, NEW_APPS_IN_TOTAL = 10, 500
CONFIRM_SECONDS = 15 * 60
CHECK_REMOVED_SECONDS = 5
# View Channels + Send Messages + Read Message History + Send Messages in Threads. Never Administrator.
PERMISSIONS = (1 << 10) | (1 << 11) | (1 << 16) | (1 << 38)

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>SkillBot</title><style>:root{{color-scheme:light dark;--line:#dfe1e6;--accent:#2f5fd0;--on-accent:#fff}}
@media (prefers-color-scheme:dark){{:root{{--line:#383a41;--accent:#8fb0ff;--on-accent:#10182b}}}}
body{{font:16px/1.5 system-ui;display:grid;place-content:center;min-height:90vh;padding:0 24px}}
main{{max-width:420px;overflow-wrap:anywhere}}h1{{font-size:22px;line-height:1.3;margin:0 0 8px;
text-wrap:balance}}p{{margin:0 0 16px;opacity:.75}}dl{{margin:0 0 16px}}dl div{{display:flex;justify-content:space-between;gap:16px;
padding:10px 0;border-bottom:1px solid var(--line)}}dt{{opacity:.75}}dd{{margin:0;font-weight:600;text-align:right}}
button{{font:inherit;font-weight:600;width:100%;padding:10px 16px;margin:0 0 16px;border:0;border-radius:8px;
background:var(--accent);color:var(--on-accent);cursor:pointer}}</style><main><h1>{title}</h1>
<p>{text}</p>{more}</main>"""

# {warning} is empty, or says which computer loses the server.
CONFIRM = """<dl><div><dt>Computer</dt><dd>{computer}</dd></div><div><dt>Code</dt><dd>{code}</dd></div></dl>
<p>SkillBot on that computer shows the same code. If someone sent you the link, ask them for the code before you
connect.</p>{warning}<form method="post" action="/confirm"><input type="hidden" name="key" value="{key}">
<button>Connect</button></form><p>Not what you expected? Close this page, and nothing is connected.</p>"""

# No other site may show these pages inside its own, where a click could be tricked out of someone.
PAGE_HEADERS = {
    "Content-Security-Policy":
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
}


def page(title: str, text: str, status: int = 200, more: str = "") -> web.Response:
    """`more` is HTML and must already be escaped."""
    body = PAGE.format(title=html.escape(title), text=html.escape(text), more=more)
    return web.Response(text=body, content_type="text/html", status=status, headers=PAGE_HEADERS)


def clean_name(name) -> str | None:
    """A name somebody else chose, made safe to show: no invisible or direction-changing characters."""
    text = "".join(c if c.isprintable() else " " for c in name) if isinstance(name, str) else ""
    return " ".join(text.split())[:40] or None


def code_for(state: str) -> str:
    """The short code for a link. The app and the confirmation page both show it, so people can compare."""
    number = int(hashlib.sha256(f"code:{state}".encode()).hexdigest(), 16) % 1_000_000
    return f"{number // 1000:03d} {number % 1000:03d}"


@dataclass
class Approval:
    """Approved on Discord, but not yet confirmed on our own page."""
    app_id: str
    computer: str | None
    guild_id: int
    guild_name: str
    expires: float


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
        self.delivering: set[int] = set()
        self.registered: list[tuple[float, str]] = []  # when and from which address, for the last hour
        self.approvals: dict[str, Approval] = {}

    def web_app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024)
        app.add_routes([
            web.get("/", self.front_page),
            web.post("/api/register", self.register),
            web.post("/api/link", self.start_link),
            web.get("/api/connect", self.connect),
            web.get("/callback", self.callback),
            web.post("/confirm", self.confirm),
        ])
        app.cleanup_ctx.append(self.watch_removed)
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
        app_id = self._app_id(request)
        try:
            data = await request.json() if request.can_read_body else {}
        except ValueError:
            raise web.HTTPBadRequest() from None
        state = self.store.start_link(app_id, clean_name(data.get("name")) if isinstance(data, dict) else None)
        # "identify" makes Discord use the full code flow, whose reply names the approved server.
        query = urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": "identify bot applications.commands", "permissions": PERMISSIONS,
            "integration_type": 0, "state": state,
        })
        return web.json_response({"url": f"{self.discord_url}/oauth2/authorize?{query}", "code": code_for(state)})

    async def connect(self, request: web.Request) -> web.WebSocketResponse:
        app_id = self._app_id(request)
        socket = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024)
        await socket.prepare(request)
        old = self.sockets.get(app_id)
        self.sockets[app_id] = socket
        try:
            if old:
                await old.close()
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
                qid = question["id"]
                if qid in self.delivering:
                    return
                self.delivering.add(qid)
                try:
                    text = str(data["text"])[:MAX_ANSWER]
                    try:
                        posted = await self.discord.deliver(question, text)
                    except Exception:
                        logger.exception("Posting the answer to question %s failed", qid)
                        posted = False
                    if not posted:
                        return  # stays saved; sent to the app again on its next connection
                    self.store.delete_question(qid)
                    await self.send(app_id, {"type": "delivered", "id": int(data["id"])})
                finally:
                    self.delivering.discard(qid)
                return
            await self.send(app_id, {"type": "delivered", "id": int(data["id"])})
        elif data["type"] == "set_channel":
            channel_id = int(data["channel_id"]) if data.get("channel_id") else None
            allowed = {int(c["id"]) for c in self.discord.channels(server["guild_id"])}
            if channel_id is None or channel_id in allowed:
                self.store.set_channel(server["guild_id"], channel_id)
            await self.send_server(app_id)

    async def watch_removed(self, _):
        """Disconnect apps that were removed with `python -m relay remove`, which runs separately.
        They already can't answer: that needs a server, and theirs went with them."""
        async def watch() -> None:
            while True:
                await asyncio.sleep(CHECK_REMOVED_SECONDS)
                try:
                    for app_id, socket in list(self.sockets.items()):
                        if not self.store.has_app(app_id):
                            await socket.close()
                except Exception:
                    logger.exception("Could not check for removed apps, trying again")

        task = asyncio.create_task(watch())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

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
            qid = question["id"]
            if qid in self.delivering or self.store.question(qid) is None:
                continue
            await self.send_question(app_id, question)

    # --- called by the browser after the person approves on Discord ---------------------------
    async def callback(self, request: web.Request) -> web.Response:
        """Nothing is connected yet. The confirmation comes after Discord, because the link leads straight
        to Discord: a page before it could simply be left out by whoever sends the link."""
        state = request.query.get("state", "")
        link = self.store.finish_link(state)
        if not link:
            return page("This link has expired", "Go back to SkillBot and click Add to Discord again.", 400)
        if "code" not in request.query:
            return page("SkillBot was not added", "Go back to SkillBot to try again.")
        guild = await self.approved_server(request.query["code"])
        if not guild:
            return page("Discord could not confirm this", "Go back to SkillBot and click Add to Discord again.", 502)

        now = time.time()
        self.approvals = {k: a for k, a in self.approvals.items() if a.expires > now}
        approval = Approval(link["app_id"], link["computer"], int(guild["id"]), guild["name"], now + CONFIRM_SECONDS)
        key = secrets.token_urlsafe(24)
        self.approvals[key] = approval

        current, warning = self.store.server(approval.guild_id), ""
        if current and current["app_id"] != approval.app_id:
            other = f"the computer \u201c{current['computer']}\u201d" if current["computer"] else "another computer"
            text = f"{guild['name']} is connected to {other} now. This one would replace it."
            warning = f"<p><strong>{html.escape(text)}</strong></p>"
        return page(
            f"Connect {guild['name']} to this computer?",
            "Every question asked with /ask in your server will go to it, and it writes the answers.",
            more=CONFIRM.format(computer=html.escape(approval.computer or "No name given"), code=code_for(state),
                                key=key, warning=warning))

    async def confirm(self, request: web.Request) -> web.Response:
        approval = self.approvals.pop(str((await request.post()).get("key", "")), None)
        if not approval or approval.expires < time.time() or not self.store.has_app(approval.app_id):
            return page("This page has expired", "Go back to SkillBot and click Add to Discord again.", 400)
        app_id = approval.app_id
        previous_app = self.store.link_server(approval.guild_id, app_id, approval.guild_name, approval.computer)
        if previous_app:
            await self.send_server(previous_app)
        await self.send(app_id, {"type": "linked"})
        await self.send_server(app_id)
        await self.send_waiting(app_id)
        return page(f"Connected to {approval.guild_name}", "You can close this tab and go back to SkillBot.")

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
