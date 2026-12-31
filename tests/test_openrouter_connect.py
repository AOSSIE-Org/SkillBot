"""Tests for OpenRouter OAuth callback concurrency and failure status pages."""

import asyncio
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import aiohttp
from aiohttp import web

from app import openrouter


class OpenRouterCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_callbacks_exchange_code_once(self) -> None:
        token_calls = 0
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def auth_keys(_request: web.Request) -> web.Response:
            nonlocal token_calls
            token_calls += 1
            if token_calls == 1:
                first_started.set()
                await release_first.wait()
                return web.json_response({"key": "sk-real"})
            return web.json_response({"error": "code already used"}, status=400)

        oauth_app = web.Application()
        oauth_app.add_routes([web.post("/api/v1/auth/keys", auth_keys)])
        runner = web.AppRunner(oauth_app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            oauth_port = runner.addresses[0][1]
            oauth_url = f"http://127.0.0.1:{oauth_port}"

            auth_url_ready: asyncio.Future[str] = asyncio.get_running_loop().create_future()

            def open_browser(target: str) -> None:
                if not auth_url_ready.done():
                    auth_url_ready.set_result(target)

            async with aiohttp.ClientSession() as session:
                connect_task = asyncio.create_task(openrouter.connect(session, open_browser, url=oauth_url))
                auth_url = await asyncio.wait_for(auth_url_ready, timeout=5)
                params = parse_qs(urlparse(auth_url).query)
                callback_url = params["callback_url"][0]
                state = params["state"][0]
                hit_url = f"{callback_url}?code=one-time-code&state={state}"

                first_req = asyncio.create_task(session.get(hit_url))
                await asyncio.wait_for(first_started.wait(), timeout=5)
                second_req = asyncio.create_task(session.get(hit_url))
                await asyncio.sleep(0.05)
                release_first.set()

                resp1, resp2 = await asyncio.gather(first_req, second_req)
                body1, body2 = await resp1.text(), await resp2.text()
                resp1.close()
                resp2.close()
                key = await asyncio.wait_for(connect_task, timeout=5)

            self.assertEqual(token_calls, 1)
            self.assertEqual(key, "sk-real")
            self.assertIn("OpenRouter is connected", body1)
            self.assertIn("OpenRouter is already connected", body2)
        finally:
            await runner.cleanup()

    async def test_timeout_while_exchange_in_flight_shows_not_connected(self) -> None:
        exchange_started = asyncio.Event()
        release_exchange = asyncio.Event()

        async def auth_keys(_request: web.Request) -> web.Response:
            exchange_started.set()
            await release_exchange.wait()
            return web.json_response({"key": "sk-late"})

        oauth_app = web.Application()
        oauth_app.add_routes([web.post("/api/v1/auth/keys", auth_keys)])
        runner = web.AppRunner(oauth_app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            oauth_port = runner.addresses[0][1]
            oauth_url = f"http://127.0.0.1:{oauth_port}"

            auth_url_ready: asyncio.Future[str] = asyncio.get_running_loop().create_future()

            def open_browser(target: str) -> None:
                if not auth_url_ready.done():
                    auth_url_ready.set_result(target)

            with patch.object(openrouter, "APPROVE_SECONDS", 0.15):
                async with aiohttp.ClientSession() as session:
                    connect_task = asyncio.create_task(openrouter.connect(session, open_browser, url=oauth_url))
                    auth_url = await asyncio.wait_for(auth_url_ready, timeout=5)
                    params = parse_qs(urlparse(auth_url).query)
                    hit_url = f"{params['callback_url'][0]}?code=slow-code&state={params['state'][0]}"

                    req_task = asyncio.create_task(session.get(hit_url))
                    await asyncio.wait_for(exchange_started.wait(), timeout=5)
                    with self.assertRaises(TimeoutError):
                        await connect_task
                    release_exchange.set()
                    try:
                        resp = await req_task
                        body = await resp.text()
                        resp.close()
                        self.assertIn("OpenRouter was not connected", body)
                    except aiohttp.ClientError:
                        pass
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
