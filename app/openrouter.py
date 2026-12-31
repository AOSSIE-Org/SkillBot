"""OpenRouter: one account for Gemini, GPT, Claude and other AIs.

The person approves SkillBot on OpenRouter's website and never sees a key. The key goes straight
from OpenRouter to this computer. It does not pass through the relay.
"""

import asyncio
import base64
import contextlib
import hashlib
import html
import secrets
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from .ai import AIProblem
from .docs import FriendlyError

URL = "https://openrouter.ai"
APPROVE_SECONDS = 10 * 60
SPENDING_LIMIT = 10  # US dollars; filled in on OpenRouter's page, where the person can change it
MAKERS = ("~google/", "~openai/", "~anthropic/")  # "~" names always point to the newest version

PAGE = """<!doctype html><meta charset="utf-8"><title>SkillBot</title><style>:root{{color-scheme:light dark}}
body{{font:16px/1.5 system-ui;display:grid;place-content:center;min-height:90vh;text-align:center;padding:0 24px}}
h1{{font-size:22px;margin:0 0 8px}}p{{margin:0;opacity:.7}}</style><h1>{}</h1><p>{}</p>"""


async def connect(session: aiohttp.ClientSession, open_browser, url: str = URL) -> str:
    """Open OpenRouter's approval page and return the key it creates (OAuth with PKCE)."""
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    finished = asyncio.get_running_loop().create_future()
    exchanging = False

    def page(title: str, text: str) -> web.Response:
        return web.Response(text=PAGE.format(html.escape(title), html.escape(text)), content_type="text/html")

    def status_page() -> web.Response:
        if finished.done() and not finished.cancelled() and finished.exception() is None:
            return page("OpenRouter is already connected", "You can close this tab.")
        return page("OpenRouter was not connected", "Go back to SkillBot to try again.")

    async def callback(request: web.Request) -> web.Response:
        nonlocal exchanging
        code = request.query.get("code")
        if not code or finished.done() or not secrets.compare_digest(request.query.get("state", ""), state):
            return page("OpenRouter was not connected", "Go back to SkillBot to try again.")
        if exchanging:
            with contextlib.suppress(FriendlyError, asyncio.CancelledError):
                await asyncio.shield(finished)
            return status_page()
        exchanging = True
        try:
            async with session.post(f"{url}/api/v1/auth/keys", json={
                    "code": code, "code_verifier": verifier, "code_challenge_method": "S256"}) as response:
                key = (await response.json())["key"] if response.status == 200 else None
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
            key = None
        if finished.done():
            return status_page()
        if not key:
            finished.set_exception(FriendlyError("OpenRouter didn't confirm the connection. Please try again."))
            return page("OpenRouter was not connected", "Go back to SkillBot to try again.")
        finished.set_result(key)
        return page("OpenRouter is connected", "You can close this tab and go back to SkillBot.")

    server = web.Application()
    server.add_routes([web.get("/callback", callback)])
    runner = web.AppRunner(server, access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)  # any free port, reachable only from this computer
        await site.start()
        port = runner.addresses[0][1]
        open_browser(f"{url}/auth?" + urlencode({
            "callback_url": f"http://localhost:{port}/callback", "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state, "key_label": "SkillBot", "limit": SPENDING_LIMIT}))
        return await asyncio.wait_for(finished, APPROVE_SECONDS)
    finally:
        await runner.cleanup()


async def list_models(session: aiohttp.ClientSession, url: str = URL) -> list[dict]:
    """The newest models from the best-known makers, cheapest first, with a rough price."""
    async with session.get(f"{url}/api/v1/models") as response:
        response.raise_for_status()
        models = (await response.json())["data"]
    found = []
    for model in models:
        if model["id"].startswith(MAKERS):
            # A question is about 4500 tokens of rules and docs, and 700 tokens of answer.
            price = 100 * (4500 * float(model["pricing"]["prompt"]) + 700 * float(model["pricing"]["completion"]))
            name = model["name"].split(": ", 1)[-1].removesuffix(" Latest")
            found.append({"id": model["id"], "name": name, "price": round(price, 2)})
    return sorted(found, key=lambda m: (m["price"], m["name"]))


class OpenRouter:
    max_chars = 16_000  # these models read more of the docs than a small local one can

    def __init__(self, session: aiohttp.ClientSession, key: str, model: str, url: str = URL):
        self.session, self.key, self.model, self.url = session, key, model, url

    async def chat(self, system: str, user: str, max_tokens: int = 1500) -> str:
        async with self.session.post(
            f"{self.url}/api/v1/chat/completions", timeout=aiohttp.ClientTimeout(total=120),
            headers={"Authorization": f"Bearer {self.key}"},
            json={"model": self.model, "max_tokens": max_tokens, "reasoning": {"effort": "low"},
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        ) as response:
            try:
                data = await response.json()
            except (aiohttp.ContentTypeError, ValueError):
                data = {}
            status = response.status
        # A problem during writing arrives as HTTP 200 with an "error" inside.
        choice = (data.get("choices") or [{}])[0]
        error = data.get("error") or choice.get("error")
        if status == 200 and not error:
            return (choice.get("message") or {}).get("content") or ""
        error = error if isinstance(error, dict) else {}
        code = error.get("code") if status == 200 else status
        if code == 403 and not (error.get("metadata") or {}).get("limit_source"):
            return ""  # this one question was refused; the next one can still be answered
        raise AIProblem({
            401: "OpenRouter no longer accepts this connection. Click Change AI and connect it again.",
            402: "Your OpenRouter account needs credit. Add some at openrouter.ai/credits.",
            403: "SkillBot reached its spending limit on OpenRouter. Raise it at openrouter.ai/settings/keys.",
            400: "OpenRouter can't use this AI right now. Click Change AI and choose another one.",
            404: "This AI isn't available any more. Click Change AI and choose another one.",
        }.get(code, "OpenRouter is busy. SkillBot keeps trying."))

    async def check(self) -> None:
        """Send the smallest possible question, so a problem shows now and not on the first real one."""
        await self.chat("Reply with OK.", "OK?", max_tokens=16)
