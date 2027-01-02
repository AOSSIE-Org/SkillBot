"""Offline tests: the real relay and the real app, with stand-ins for Discord, GitHub, Ollama
and OpenRouter."""

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import aiohttp
import discord
from aiohttp import web

from app import openrouter
from app.ai import NOT_FOUND, write_answer
from app.config import Config, Secrets, StoreProblem
from app.docs import Docs, FriendlyError, Part, cache_case_sensitive, copy_docs, list_repos, parse_github, split
from app.service import Service
from relay.__main__ import keep_running, manage, place, reserve
from relay.discord_bot import SkillBotDiscord
from relay.server import Relay, clean_name
from relay.store import Store


def setUpModule():
    """No test here may reach this computer's real credential store, even by mistake."""
    real = patch("app.config.keyring", Mock(get_password=Mock(side_effect=AssertionError("the real store")),
                                            set_password=Mock(side_effect=AssertionError("the real store"))))
    real.start()
    unittest.addModuleCleanup(real.stop)


class FakeSecrets(dict):
    broken = False

    def get(self, name):
        if self.broken:
            raise StoreProblem
        return super().get(name)

    def set(self, name, value):
        if self.broken:
            raise StoreProblem
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


class FakeDiscord:
    def __init__(self):
        self.posted, self.fail = [], False

    def channels(self, guild_id):
        return [{"id": "50", "name": "help"}, {"id": "51", "name": "general"}]

    async def deliver(self, question, answer):
        if self.fail:
            return False
        self.posted.append((question["guild_id"], question["text"], answer))
        return True


async def serve(test, app) -> str:
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    test.addAsyncCleanup(runner.cleanup)
    return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


async def until(condition, seconds=8):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.02)


class ConnectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store, self.discord = Store(), FakeDiscord()
        self.guild = {"id": "900", "name": "Test Server"}

        async def token(request):
            form = await request.post()
            return web.json_response({"guild": self.guild} if form["code"] == "good" else {},
                                     status=200 if form["code"] == "good" else 400)

        discord_site = web.Application()
        discord_site.add_routes([web.post("/api/v10/oauth2/token", token)])
        self.relay = Relay(self.store, "id", "secret", "http://localhost", self.discord, await serve(self, discord_site))
        self.relay_url = await serve(self, self.relay.web_app())

        self.model_there, self.chats = True, []

        async def tags(_):
            return web.json_response({"models": [{"name": "llama3.2:latest"}] if self.model_there else []})

        async def pull(_):
            self.model_there = True
            return web.Response(text='{"status":"pulling manifest"}\n{"total":100,"completed":60}\n{"status":"success"}\n')

        async def chat(request):
            self.chats.append(await request.json())
            return web.json_response({"message": {"content": "Run `npm install`."}})

        async def version(_):
            return web.json_response({"version": "1"})

        ollama = web.Application()
        ollama.add_routes([web.get("/api/version", version), web.get("/api/tags", tags),
                           web.post("/api/pull", pull), web.post("/api/chat", chat)])
        self.ollama_url = await serve(self, ollama)
        self.router_url = await serve(self, self.fake_openrouter())
        self.secrets, self.other_secrets = FakeSecrets(), FakeSecrets()
        self.http = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)

    def fake_openrouter(self) -> web.Application:
        self.router_error, self.router_chats = None, []

        async def keys(request):
            data = await request.json()
            challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=")
            right = data["code"] == "good" and challenge.decode() == self.challenge
            return web.json_response({"key": "sk-test"} if right else {}, status=200 if right else 403)

        async def models(_):
            def model(number, name, price):
                return {"id": number, "name": name, "pricing": {"prompt": str(price), "completion": str(price)}}
            return web.json_response({"data": [model("~openai/big-latest", "OpenAI: Big Latest", 0.00001),
                                               model("~google/small-latest", "Google: Small Latest", 0.0000001),
                                               model("other/thing", "Other", 0)]})

        async def chat(request):
            if self.router_error:
                status, error = self.router_error
                return web.json_response({"error": error}, status=status)
            self.router_chats.append((request.headers["Authorization"], await request.json()))
            return web.json_response({"choices": [{"message": {"content": "Run `npm install`, says the cloud."}}]})

        site = web.Application()
        site.add_routes([web.post("/api/v1/auth/keys", keys), web.get("/api/v1/models", models),
                         web.post("/api/v1/chat/completions", chat)])
        return site

    async def connect_openrouter(self, service, code="good", state=None) -> str:
        """Do what the person and OpenRouter do in the browser. Returns the page they end on."""
        opened = []
        with patch("app.service.webbrowser.open", opened.append):
            await service.connect_openrouter()
            await until(lambda: opened)
        query = {k: v[0] for k, v in parse_qs(urlparse(opened[0]).query).items()}
        self.challenge = query["code_challenge"]
        self.assertEqual(query["code_challenge_method"], "S256")
        self.assertTrue(query["callback_url"].startswith("http://localhost:"))
        back = {"code": code, "state": state or query["state"]}
        async with self.http.get(query["callback_url"].replace("localhost", "127.0.0.1"), params=back) as response:
            return await response.text()

    async def start_app(self, name="a", ready=True) -> Service:
        folder = self.folder / name
        service = Service(folder, self.relay_url, self.ollama_url, self.router_url,
                          self.secrets if name == "a" else self.other_secrets)
        if ready:
            path = folder / "docs" / "Org" / "OrgExplorer" / "README.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# OrgExplorer\n## Setup\nRun `npm install` to set up OrgExplorer.", encoding="utf-8")
            service.config.save(owner="Org", repos=[{"name": "OrgExplorer", "branch": "main"}],
                                ai=service.config.get("ai", "ollama"))
            service.refresh_docs = lambda: asyncio.sleep(0)
        task = asyncio.create_task(service.run())

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        service.stop = stop
        self.addAsyncCleanup(stop)
        await until(lambda: service.state["online"])
        return service

    async def approve_on_discord(self, service, code="good", computer="HOME-LAPTOP", **extra) -> tuple[int, str]:
        """Ends on the page that asks to connect the computer. Nothing is connected yet."""
        with patch("app.service.platform.node", return_value=computer):
            state = parse_qs(urlparse(await service.discord_link()).query)["state"][0]
        self.last_state = state
        async with self.http.get(f"{self.relay_url}/callback", params={"state": state, "code": code, **extra}) as r:
            return r.status, await r.text()

    async def click_connect(self, page: str) -> tuple[int, str]:
        self.assertIn('<form method="post" action="/confirm">', page)
        key = re.search(r'name="key" value="([^"]+)"', page)[1]
        async with self.http.post(f"{self.relay_url}/confirm", data={"key": key}) as r:
            return r.status, await r.text()

    async def approve(self, service, **more) -> tuple[int, str]:
        status, page = await self.approve_on_discord(service, **more)
        return await self.click_connect(page) if status == 200 else (status, page)

    def ask(self, text="How do I set up OrgExplorer?", guild=900):
        return self.store.add_question(guild, 50, 1, 7, text)

    async def test_from_approval_to_posted_answer(self):
        service = await self.start_app()
        self.assertIsNone(service.state["server"])
        status, page = await self.approve(service)
        self.assertEqual(status, 200)
        self.assertIn("Connected to Test Server", page)
        await until(lambda: service.state["server"])

        await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
        await until(lambda: self.discord.posted)
        guild, _, answer = self.discord.posted[0]
        self.assertEqual(guild, 900)
        self.assertIn("npm install", answer)
        self.assertIn("github.com/Org/OrgExplorer/blob/main/README.md", answer)
        self.assertIn("Run `npm install` to set up", self.chats[0]["messages"][1]["content"])
        await until(lambda: service.state["answered"] == 1)
        self.assertEqual(self.store.waiting(900), [])  # deleted once answered

    async def test_server_comes_from_discord_not_from_the_address(self):
        service = await self.start_app()
        await self.approve(service, guild_id="12345")
        self.assertIsNone(self.store.server(12345))
        self.assertIsNotNone(self.store.server(900))

    async def test_link_works_once_and_bad_code_links_nothing(self):
        service = await self.start_app()
        self.assertEqual((await self.approve(service, code="bad"))[0], 502)
        self.assertIsNone(self.store.server(900))
        await self.approve(service)
        async with self.http.get(f"{self.relay_url}/callback", params={"state": self.last_state, "code": "good"}) as r:
            self.assertEqual(r.status, 400)

    async def test_server_name_is_escaped_on_the_page(self):
        self.guild["name"] = "<script>x</script>"
        _, asking = await self.approve_on_discord(await self.start_app(), computer="<b>&\u202epc\x1b[0m</b>")
        _, connected = await self.click_connect(asking)
        self.assertIn("&lt;b&gt;&amp; pc [0m&lt;/b&gt;", asking)
        for page in (asking, connected):
            self.assertIn("&lt;script&gt;", page)
            self.assertNotIn("<script>", page)

    async def test_nothing_is_connected_until_the_computer_is_confirmed(self):
        service = await self.start_app()
        self.assertIsNone(service.snapshot()["code"])
        _, page = await self.approve_on_discord(service)
        self.assertIn("Connect Test Server to this computer?", page)
        self.assertIn("HOME-LAPTOP", page)
        self.assertRegex(service.snapshot()["code"], r"^\d{3} \d{3}$")
        self.assertIn(f"<dd>{service.snapshot()['code']}</dd>", page)  # the same code in both places
        await asyncio.sleep(0.1)
        self.assertIsNone(self.store.server(900))
        self.assertIsNone(service.state["server"])

        async with self.http.post(f"{self.relay_url}/confirm", data={"key": "guess"}) as r:
            self.assertEqual(r.status, 400)
        async with self.http.post(f"{self.relay_url}/confirm") as r:
            self.assertEqual(r.status, 400)
        self.assertIsNone(self.store.server(900))

        self.assertEqual((await self.click_connect(page))[0], 200)
        await until(lambda: service.state["server"])
        self.assertIsNone(service.snapshot()["code"])  # no longer needed
        self.assertEqual(self.store.server(900)["computer"], "HOME-LAPTOP")
        self.assertEqual((await self.click_connect(page))[0], 400)  # works once

    async def test_confirming_too_late_or_for_a_removed_app(self):
        service = await self.start_app()
        _, page = await self.approve_on_discord(service)
        for approval in self.relay.approvals.values():
            approval.expires = time.time() - 1
        self.assertEqual((await self.click_connect(page))[0], 400)
        _, page = await self.approve_on_discord(service)
        self.store.remove_app(self.store.apps()[0]["id"])
        self.assertEqual((await self.click_connect(page))[0], 400)
        self.assertIsNone(self.store.server(900))

    async def test_a_strangers_computer_shows_its_own_name_and_code_and_what_it_would_replace(self):
        mine, stranger = await self.start_app("a"), await self.start_app("b")
        _, page = await self.approve_on_discord(mine)
        self.assertNotIn("would replace it", page)
        await self.click_connect(page)
        await mine.discord_link()  # the code an admin would get from the right person
        _, page = await self.approve_on_discord(stranger, computer="STRANGER-PC")
        self.assertIn("STRANGER-PC", page)
        self.assertNotIn(mine.snapshot()["code"], page)
        self.assertIn("is connected to the computer \u201cHOME-LAPTOP\u201d now. This one would replace it.", page)
        self.assertEqual(self.store.server(900)["computer"], "HOME-LAPTOP")  # still connected to the right one

    async def test_pages_cannot_be_put_inside_another_site(self):
        async with self.http.get(self.relay_url) as r:
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")
            self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])

    async def test_apps_from_before_computers_had_names_still_connect(self):
        service = await self.start_app()
        async with self.http.post(f"{self.relay_url}/api/link",  # no body, as they do it
                                  headers={"Authorization": f"Bearer {service.token}"}) as r:
            state = parse_qs(urlparse((await r.json())["url"]).query)["state"][0]
        async with self.http.get(f"{self.relay_url}/callback", params={"state": state, "code": "good"}) as r:
            page = await r.text()
        self.assertIn("No name given", page)
        self.assertEqual((await self.click_connect(page))[0], 200)
        for body in ("[]", '{"name": 5}'):
            async with self.http.post(f"{self.relay_url}/api/link", data=body,
                                      headers={"Authorization": f"Bearer {service.token}"}) as r:
                self.assertEqual(r.status, 200)
        async with self.http.post(f"{self.relay_url}/api/link", data="nonsense",
                                  headers={"Authorization": f"Bearer {service.token}"}) as r:
            self.assertEqual(r.status, 400)

    async def test_removing_one_app_leaves_the_others_alone(self):
        with patch("relay.server.CHECK_REMOVED_SECONDS", 0.1):
            relay = Relay(self.store, "id", "secret", "http://localhost", self.discord, self.relay.discord_url)
            self.relay, self.relay_url = relay, await serve(self, relay.web_app())
            removed, other = await self.start_app("a"), await self.start_app("b")
            await self.approve(removed)
            self.guild = {"id": "901", "name": "Other"}
            await self.approve(other, computer="OTHER-PC")
            question, old_token = self.ask(), removed.token
            other_socket, removed_socket = other.socket, removed.socket
            self.assertTrue(self.store.remove_app(self.store.server(900)["app_id"]))

            # Already before the relay notices, it can't answer any more.
            await removed_socket.send_json({"type": "answer", "id": question["id"], "text": "fake"})
            await until(lambda: removed.token and removed.token != old_token and removed.state["online"])
            self.assertEqual(self.discord.posted, [])
            self.assertIsNone(self.store.app_for_token(old_token))
            self.assertIsNone(removed.state["server"])
            self.assertIsNone(self.store.server(900))
            self.assertEqual(self.secrets["relay"], removed.token)

            self.assertIs(other.socket, other_socket)  # never lost its connection
            await self.relay.send_question(self.store.server(901)["app_id"], self.ask(guild=901))
            await until(lambda: self.discord.posted)
            self.assertEqual(self.discord.posted[0][0], 901)

    async def test_key_for_the_relay_is_only_in_the_credential_store(self):
        service = await self.start_app()
        await self.approve(service)
        token = self.secrets["relay"]
        self.assertEqual(token, service.token)
        self.assertNotIn(token, service.config.path.read_text(encoding="utf-8"))
        self.assertNotIn(token, str(service.snapshot()))
        self.assertNotIn(token, "".join(self.store.db.iterdump()))
        await service.stop()
        again = await self.start_app()
        await until(lambda: again.state["server"])  # still the same app after a restart
        self.assertEqual(again.token, token)

    async def old_settings(self) -> str:
        """The settings of an early version that is connected to a server. Returns its key."""
        token = self.store.register_app()
        self.store.link_server(900, self.store.app_for_token(token), "Test Server")
        (self.folder / "a").mkdir()
        (self.folder / "a" / "settings.json").write_text(json.dumps({"token": token}), encoding="utf-8")
        return token

    async def test_key_moves_out_of_the_settings_file(self):
        token = await self.old_settings()
        service = await self.start_app()
        await until(lambda: service.state["server"])  # the update keeps the connection
        self.assertEqual(self.secrets, {"relay": token})
        self.assertNotIn("token", json.loads(service.config.path.read_text(encoding="utf-8")))
        self.assertEqual(len(self.store.apps()), 1)

    async def test_old_key_stays_usable_when_it_cannot_be_moved(self):
        token = await self.old_settings()
        self.secrets.broken = True
        service = await self.start_app()
        await until(lambda: service.state["server"])
        self.assertEqual(json.loads(service.config.path.read_text(encoding="utf-8"))["token"], token)
        self.store.remove_app(self.store.server(900)["app_id"])  # and it is given up when the relay refuses it
        self.secrets.broken = False
        await next(iter(self.relay.sockets.values())).close()
        await until(lambda: service.token and service.token != token)
        self.assertNotIn("token", json.loads(service.config.path.read_text(encoding="utf-8")))

    async def test_a_store_that_cannot_be_read_never_costs_the_connection(self):
        first = await self.start_app()
        await self.approve(first)
        token = first.token
        await first.stop()
        self.secrets.broken = True
        service = Service(self.folder / "a", self.relay_url, self.ollama_url, self.router_url, self.secrets)
        task = asyncio.create_task(service.run())
        self.addCleanup(task.cancel)
        await until(lambda: service.state["problem"])
        self.assertIn("password store", service.state["problem"])
        with self.assertRaisesRegex(FriendlyError, "password store"):
            await service.discord_link()
        self.assertEqual(len(self.store.apps()), 1)  # it didn't ask for a new key
        self.secrets.broken = False
        await until(lambda: service.state["server"])
        self.assertEqual((service.token, service.state["problem"]), (token, None))

    async def test_asks_for_one_key_even_if_it_cannot_be_saved_at_first(self):
        service = Service(self.folder / "a", self.relay_url, secrets=self.secrets)
        service.session = self.http
        with patch.object(self.secrets, "set", side_effect=StoreProblem):
            for _ in range(3):
                with self.assertRaises(FriendlyError):
                    await service.discord_link()
        links = await asyncio.gather(service.discord_link(), service.discord_link())
        self.assertEqual((len(links), len(self.store.apps())), (2, 1))
        self.assertEqual(self.secrets["relay"], service.token)

    async def test_question_asked_while_offline_is_answered_on_return(self):
        service = await self.start_app()
        await self.approve(service)
        await service.stop()
        app_id = self.store.server(900)["app_id"]
        await until(lambda: not self.relay.online(app_id))
        await self.relay.send_question(app_id, self.ask())
        await self.start_app()  # same folder, so the same app
        await until(lambda: self.discord.posted)

    async def test_failed_post_is_kept_and_sent_again_without_asking_the_ai_twice(self):
        service = await self.start_app()
        await self.approve(service)
        self.discord.fail = True
        app_id = self.store.server(900)["app_id"]
        await self.relay.send_question(app_id, self.ask())
        await until(lambda: service.answers)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.store.waiting(900)), 1)
        self.discord.fail = False
        await self.relay.sockets[app_id].close()  # the connection drops; the app returns by itself
        await until(lambda: self.discord.posted)
        self.assertEqual(len(self.chats), 1)

    async def test_failed_post_is_tried_again_without_a_new_connection(self):
        with patch("app.service.RESEND_SECONDS", 0.2):
            service = await self.start_app()
            await self.approve(service)
            self.discord.fail = True
            await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
            await until(lambda: service.answers)
            self.discord.fail = False
            await until(lambda: service.state["answered"] == 1)
            await asyncio.sleep(0.5)
        self.assertEqual((len(self.discord.posted), len(self.chats)), (1, 1))  # posted once, written once

    async def test_an_unexpected_problem_does_not_stop_the_app(self):
        with patch("app.service.RESTART_SECONDS", 0.05), \
             patch("app.service.Docs.find", side_effect=[ValueError("a bug"), []]), \
             patch("app.service.Service.check_ollama", side_effect=[KeyError("another bug")]) as check:
            with self.assertLogs("skillbot", "WARNING") as logs:
                service = await self.start_app()
                check.side_effect = None
                service.state["ollama"] = {"status": "ready"}
                await self.approve(service)
                await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
                await until(lambda: self.discord.posted)
        self.assertIn("a bug", "".join(logs.output))
        self.assertIn("watch_ai stopped unexpectedly", "".join(logs.output))

    async def test_starts_ollama_when_it_is_off(self):
        real, self.ollama_url = self.ollama_url, "http://127.0.0.1:9"  # nothing listens there

        def start(ollama):
            ollama.url = real

        with patch("app.service.Ollama.installed", return_value=Path("ollama")), \
             patch("app.service.Ollama.start", autospec=True, side_effect=start) as started:
            service = await self.start_app()
            await until(lambda: service.snapshot()["ready"])
        started.assert_called_once()

    async def test_docs_wait_for_the_internet(self):
        service = Service(self.folder, self.relay_url, secrets=self.secrets)
        service.config.save(owner="Org", repos=[{"name": "A", "branch": "main"}])
        saved = self.folder / "docs/Org/A/README.md"
        saved.parent.mkdir(parents=True)
        saved.write_text("# A\nHello", encoding="utf-8")
        copied = asyncio.Event()

        async def refresh():
            copied.set()

        service.refresh_docs = refresh
        task = asyncio.create_task(service.keep_docs_fresh())
        self.addCleanup(task.cancel)
        await until(lambda: service.docs)  # the saved copy can be used straight away
        await asyncio.sleep(0.1)
        self.assertFalse(copied.is_set())
        service.state["online"] = True
        await asyncio.wait_for(copied.wait(), 3)

    async def test_questions_wait_for_the_first_copy_of_the_docs(self):
        """The computer was switched off before setup had copied anything."""
        Config(self.folder / "a").save(owner="Org", repos=[{"name": "OrgExplorer", "branch": "main"}], ai="ollama")
        copied = asyncio.Event()

        async def refresh(service):
            await copied.wait()
            path = service.folder / "docs/Org/OrgExplorer/README.md"
            path.parent.mkdir(parents=True)
            path.write_text("# OrgExplorer\nRun `npm install`.", encoding="utf-8")
            service.docs = Docs(service.folder / "docs", "Org", service.config["repos"])

        with patch.object(Service, "refresh_docs", refresh):
            await self.approve(await self.start_app(ready=False))
            await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
            await asyncio.sleep(0.8)
            self.assertEqual(self.discord.posted, [])
            copied.set()
            await until(lambda: self.discord.posted)
        self.assertIn("npm install", self.discord.posted[0][2])

    async def test_a_crash_while_posting_is_logged_and_keeps_the_question(self):
        service = await self.start_app()
        await self.approve(service)
        self.discord.deliver = Mock(side_effect=TypeError("a bug"))
        with self.assertLogs("relay", "ERROR") as logs:
            await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
            await until(lambda: self.discord.deliver.called)
            await asyncio.sleep(0.1)
        self.assertIn("a bug", logs.output[0])
        self.assertEqual(len(self.store.waiting(900)), 1)
        self.assertTrue(service.state["online"])

    async def test_an_app_cannot_answer_another_servers_question(self):
        first, second = await self.start_app("a"), await self.start_app("b")
        await self.approve(first)
        self.guild = {"id": "901", "name": "Other"}
        await self.approve(second)
        question = self.ask()
        await second.socket.send_json({"type": "answer", "id": question["id"], "text": "fake"})
        await asyncio.sleep(0.2)
        self.assertEqual(self.discord.posted, [])
        self.assertIsNotNone(self.store.question(question["id"]))

    async def test_concurrent_answers_deliver_once(self) -> None:
        token = self.store.register_app()
        app_id = self.store.app_for_token(token)
        self.store.link_server(900, app_id, "Test Server")
        question = self.ask()
        started, release = asyncio.Event(), asyncio.Event()
        calls, sent = 0, []

        async def deliver(q: sqlite3.Row, answer: str) -> bool:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            self.discord.posted.append((q["guild_id"], q["text"], answer))
            return True

        async def send(target: str, data: dict[str, Any]) -> None:
            sent.append((target, data))

        self.discord.deliver = deliver
        self.relay.send = send
        payload = {"type": "answer", "id": question["id"], "text": "ans"}
        first = asyncio.create_task(self.relay.handle(app_id, payload))
        await started.wait()
        second = asyncio.create_task(self.relay.handle(app_id, payload))
        await asyncio.sleep(0)
        self.assertIn(question["id"], self.relay.delivering)
        self.assertEqual((calls, sent), (1, []))
        release.set()
        await asyncio.gather(first, second)
        self.assertEqual(calls, 1)
        self.assertEqual(sent, [(app_id, {"type": "delivered", "id": question["id"]})])
        self.assertNotIn(question["id"], self.relay.delivering)
        self.assertIsNone(self.store.question(question["id"]))

    async def test_failed_deliver_clears_delivering_for_retry(self) -> None:
        token = self.store.register_app()
        app_id = self.store.app_for_token(token)
        self.store.link_server(900, app_id, "Test Server")
        question = self.ask()
        payload = {"type": "answer", "id": question["id"], "text": "ans"}
        orig_deliver = self.discord.deliver
        self.discord.deliver = Mock(side_effect=RuntimeError("boom"))
        with self.assertLogs("relay", "ERROR"):
            await self.relay.handle(app_id, payload)
        self.assertNotIn(question["id"], self.relay.delivering)
        self.assertIsNotNone(self.store.question(question["id"]))

        self.discord.deliver, self.discord.fail = orig_deliver, True
        await self.relay.handle(app_id, payload)
        self.assertNotIn(question["id"], self.relay.delivering)
        self.assertIsNotNone(self.store.question(question["id"]))

        self.discord.fail = False
        await self.relay.handle(app_id, payload)
        self.assertEqual(len(self.discord.posted), 1)
        self.assertNotIn(question["id"], self.relay.delivering)
        self.assertIsNone(self.store.question(question["id"]))

    async def test_failed_old_close_cleans_up_socket(self) -> None:
        token = self.store.register_app()
        app_id = self.store.app_for_token(token)
        request = SimpleNamespace(headers={"Authorization": f"Bearer {token}"})

        async def prepare(_: Any) -> None:
            pass

        for error in (RuntimeError("close failed"), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                async def close(err: BaseException = error) -> None:
                    raise err

                self.relay.sockets[app_id] = SimpleNamespace(close=close)
                fake_ws = SimpleNamespace(prepare=prepare, closed=False)
                with patch("relay.server.web.WebSocketResponse", return_value=fake_ws):
                    with self.assertRaises(type(error)):
                        await self.relay.connect(request)
                self.assertFalse(self.relay.online(app_id))
                self.assertNotIn(app_id, self.relay.sockets)

        replacement = SimpleNamespace(closed=False)

        async def replace_and_fail() -> None:
            self.relay.sockets[app_id] = replacement
            raise RuntimeError("close failed")

        self.relay.sockets[app_id] = SimpleNamespace(close=replace_and_fail)
        fake_ws = SimpleNamespace(prepare=prepare, closed=False)
        with patch("relay.server.web.WebSocketResponse", return_value=fake_ws):
            with self.assertRaises(RuntimeError):
                await self.relay.connect(request)
        self.assertIs(self.relay.sockets.get(app_id), replacement)

    async def test_send_waiting_skips_delivering_and_deleted_questions(self) -> None:
        token = self.store.register_app()
        app_id = self.store.app_for_token(token)
        self.store.link_server(900, app_id, "Test Server")
        q1, q2, q3 = self.ask("one"), self.ask("two"), self.ask("three")
        self.relay.delivering.add(q2["id"])
        sent: list[int] = []

        async def send(_: str, data: dict[str, Any]) -> None:
            sent.append(data["id"])
            if data["id"] == q1["id"]:
                self.store.delete_question(q3["id"])

        self.relay.send = send
        try:
            await self.relay.send_waiting(app_id)
        finally:
            self.relay.delivering.discard(q2["id"])
        self.assertEqual(sent, [q1["id"]])

    async def test_moving_a_server_to_another_computer(self):
        first, second = await self.start_app("a"), await self.start_app("b")
        await self.approve(first)
        await until(lambda: first.state["server"])
        await self.approve(second)
        await until(lambda: first.state["server"] is None and second.state["server"])

    async def test_channel_must_belong_to_the_server(self):
        service = await self.start_app()
        await self.approve(service)
        await service.socket.send_json({"type": "set_channel", "channel_id": "999"})
        await service.socket.send_json({"type": "set_channel", "channel_id": "50"})
        await until(lambda: service.state["server"] and service.state["server"]["channel_id"] == "50")

    async def test_bad_messages_and_bad_tokens(self):
        service = await self.start_app()
        await self.approve(service)
        for bad in ("nonsense", "[]", '{"type":"answer"}', '{"type":"answer","id":"x","text":""}'):
            await service.socket.send_str(bad)
        await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
        await until(lambda: self.discord.posted)
        async with self.http.post(f"{self.relay_url}/api/link", headers={"Authorization": "Bearer wrong"}) as r:
            self.assertEqual(r.status, 401)

    async def test_front_page_and_limit_on_new_apps(self):
        async with self.http.get(self.relay_url) as r:
            self.assertIn("relay is running", await r.text())

        async def register(address):
            async with self.http.post(f"{self.relay_url}/api/register", headers={"X-Real-IP": address}) as r:
                return r.status

        self.assertEqual([await register("1.1.1.1") for _ in range(11)], [200] * 10 + [429])
        self.assertEqual(await register("2.2.2.2"), 200)  # others can still join
        with patch("relay.server.NEW_APPS_IN_TOTAL", 11):
            self.assertEqual(await register("3.3.3.3"), 429)
        self.relay.registered = [(t - 3601, a) for t, a in self.relay.registered]
        self.assertEqual(await register("1.1.1.1"), 200)  # an hour later

    async def test_model_download(self):
        self.model_there = False
        service = await self.start_app()
        await until(lambda: service.state["ollama"]["status"] == "no_model")
        self.assertFalse(service.snapshot()["ready"])
        await service.use_ollama()
        self.assertTrue(service.snapshot()["ready"])

    async def test_openrouter_from_connecting_to_posted_answer(self):
        service = await self.start_app()
        await self.approve(service)
        self.assertIn("OpenRouter is connected", await self.connect_openrouter(service))
        await until(lambda: service.state["openrouter"]["models"])
        self.assertEqual([m["name"] for m in service.state["openrouter"]["models"]], ["Small", "Big"])
        self.assertEqual(service.snapshot()["ai"], "ollama")  # unchanged until one is chosen
        await service.use_openrouter("~google/small-latest")
        await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
        await until(lambda: self.discord.posted)
        self.assertIn("says the cloud", self.discord.posted[0][2])
        self.assertEqual(self.chats, [])  # Ollama was not used
        self.assertEqual(self.router_chats[-1][0], "Bearer sk-test")
        self.assertEqual(self.router_chats[-1][1]["model"], "~google/small-latest")
        # The key is only in the credential store: not in the settings file, the window or the relay.
        self.assertNotIn("sk-test", service.config.path.read_text(encoding="utf-8"))
        self.assertNotIn("sk-test", str(service.snapshot()))
        self.assertNotIn("sk-test", "".join(self.store.db.iterdump()))

        await service.stop()
        again = await self.start_app()  # still connected after a restart
        self.assertTrue(again.snapshot()["ready"])
        await again.disconnect_openrouter()
        self.assertEqual((list(self.secrets), again.snapshot()["ready"]), (["relay"], False))

    async def test_openrouter_ignores_a_reply_it_did_not_ask_for(self):
        service = await self.start_app()
        self.assertIn("not connected", await self.connect_openrouter(service, state="wrong"))
        self.assertEqual((list(self.secrets), service.state["openrouter"]["status"]), (["relay"], "waiting"))
        self.assertIn("not connected", await self.connect_openrouter(service, code="bad"))
        await until(lambda: service.state["openrouter"]["status"] == "off")
        self.assertIn("try again", service.state["openrouter"]["error"])

    async def test_openrouter_problems(self):
        ai = openrouter.OpenRouter(self.http, "k", "m", self.router_url)
        for error, words in (
            ((401, {"code": 401}), "connect it again"), ((402, {"code": 402}), "needs credit"),
            ((403, {"code": 403, "metadata": {"limit_source": "openrouter_key_limit"}}), "spending limit"),
            ((404, {"code": 404}), "choose another"), ((429, {"code": 429}), "keeps trying"),
            ((200, {"code": 502}), "keeps trying"), ((500, "text"), "keeps trying"),
        ):
            self.router_error = error
            with self.assertRaisesRegex(FriendlyError, words, msg=str(error)):
                await ai.check()
        self.router_error = (403, {"code": 403, "message": "flagged"})  # only this question is refused
        self.assertEqual(await ai.chat("", ""), "")

    async def test_question_waits_for_credit_and_is_answered_after_switching(self):
        service = await self.start_app()
        await self.approve(service)
        await self.connect_openrouter(service)
        await until(lambda: service.state["openrouter"]["status"] == "connected")
        await service.use_openrouter("~google/small-latest")
        self.router_error = (402, {"code": 402})
        await self.relay.send_question(self.store.server(900)["app_id"], self.ask())
        await until(lambda: service.state["problem"])
        self.assertIn("needs credit", service.state["problem"])
        self.assertEqual(self.discord.posted, [])
        await service.use_ollama()
        await until(lambda: self.discord.posted)
        self.assertIsNone(service.state["problem"])

    async def test_github_listing_and_copying(self):
        def repo(name, **changes):
            return {"name": name, "default_branch": "main", "description": None, "fork": False,
                    "archived": False, "owner": {"login": "Org"}, **changes}

        async def repos(request):
            if request.match_info["owner"] != "org":
                raise web.HTTPNotFound()
            return web.json_response([repo("A"), repo("B", fork=True), repo("C", archived=True), repo("..")])

        async def raw(request):
            if request.match_info["path"] != "Org/A/main/README.md":
                raise web.HTTPNotFound()
            return web.Response(text="# A\nHello")

        site = web.Application()
        site.add_routes([web.get("/users/{owner}/repos", repos), web.get("/{path:.*}", raw)])
        url = await serve(self, site)
        owner, found = await list_repos(self.http, "github.com/org", url)
        self.assertEqual((owner, [(r["name"], r["selected"]) for r in found]),
                         ("Org", [("A", True), ("B", False), ("C", False)]))
        with self.assertRaisesRegex(FriendlyError, "no organization"):
            await list_repos(self.http, "nobody", url)
        self.assertEqual(await copy_docs(self.http, owner, found[:1], self.folder, raw=url), 1)
        self.assertEqual(Docs(self.folder, owner, found[:1]).parts[0].text, "# A\nHello")

    async def test_copying_case_variants_and_github_contributing(self) -> None:
        """Discovers lowercase README and GitHub contribution paths with correct source URLs."""
        repos = [{"name": "Guide", "branch": "main"}]
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "README.md").write_text("# Old cache", encoding="utf-8")

        requested = await self.copy_document_fixture({
            "Org/Guide/main/readme.md": "# Guide\nLowercase README content.",
            "Org/Guide/main/.github/CONTRIBUTING.md": "# Contributing\nContribution instructions.",
        })

        entries = {path.name for path in repo_folder.iterdir()}
        self.assertEqual(entries, {"readme.md", ".github"})

        docs = Docs(self.folder, "Org", repos)
        self.assertEqual({part.file for part in docs.parts}, {"readme.md", ".github/CONTRIBUTING.md"})
        self.assertEqual(len(docs.parts), 2)
        self.assertEqual(
            {part.url for part in docs.parts},
            {
                "https://github.com/Org/Guide/blob/main/readme.md",
                "https://github.com/Org/Guide/blob/main/.github/CONTRIBUTING.md",
            },
        )
        self.assertIn("Org/Guide/main/README.md", requested)
        self.assertIn("Org/Guide/main/readme.md", requested)

    async def test_case_distinct_readmes_coexist_on_case_sensitive_filesystems(self) -> None:
        """Downloads and indexes distinct README spellings only when the cache supports them."""
        probe = self.folder / "CaseSensitivityProbe"
        probe.write_text("probe", encoding="utf-8")
        case_sensitive = not probe.with_name("casesensitivityprobe").exists()
        probe.unlink()
        if not case_sensitive:
            self.skipTest("The filesystem is case-insensitive")

        requested = await self.copy_document_fixture({
            "Org/Guide/main/README.md": "# Uppercase README",
            "Org/Guide/main/readme.md": "# Lowercase README",
        })

        repo_folder = self.folder / "Org" / "Guide"
        self.assertEqual({path.name for path in repo_folder.iterdir()}, {"README.md", "readme.md"})
        self.assertIn("Org/Guide/main/README.md", requested)
        self.assertIn("Org/Guide/main/Readme.md", requested)
        self.assertIn("Org/Guide/main/readme.md", requested)

        docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])
        self.assertEqual({part.file for part in docs.parts}, {"README.md", "readme.md"})
        self.assertEqual(
            {part.url for part in docs.parts},
            {
                "https://github.com/Org/Guide/blob/main/README.md",
                "https://github.com/Org/Guide/blob/main/readme.md",
            },
        )

    async def test_case_sensitivity_probe_retries_after_temporary_error(self) -> None:
        """Retries a failed filesystem probe and caches the later successful result."""
        folder = self.folder / "case-sensitivity-retry"
        folder.mkdir()
        create_temporary_directory = tempfile.TemporaryDirectory

        with patch(
            "app.docs.tempfile.TemporaryDirectory",
            side_effect=OSError("temporary probe failure"),
        ) as temporary_directory:
            self.assertIsNone(cache_case_sensitive(folder))
            self.assertEqual(temporary_directory.call_count, 1)

            temporary_directory.side_effect = create_temporary_directory
            result = cache_case_sensitive(folder)
            self.assertIsInstance(result, bool)
            self.assertEqual(temporary_directory.call_count, 2)

            self.assertIs(cache_case_sensitive(folder), result)
            self.assertEqual(temporary_directory.call_count, 2)

    async def test_docs_does_not_create_missing_cache_directory(self) -> None:
        """Leaves an absent cache directory untouched during Docs initialization."""
        folder = self.folder / "missing-doc-cache"

        docs = Docs(folder, "Org", [{"name": "Guide", "branch": "main"}])

        self.assertFalse(folder.exists())
        self.assertEqual(docs.parts, [])

    async def test_docs_matches_differently_cased_name_once_on_case_insensitive_filesystem(self) -> None:
        """Matches an on-disk casing variant once using its actual path and content."""
        if cache_case_sensitive(self.folder) is not False:
            self.skipTest("The filesystem is not confirmed case-insensitive")

        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        cached = repo_folder / "rEaDmE.Md"
        cached.write_text("# Cached with unusual casing", encoding="utf-8")

        docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])

        self.assertEqual(len(docs.parts), 1)
        self.assertEqual(docs.parts[0].file, "rEaDmE.Md")
        self.assertEqual(docs.parts[0].text, "# Cached with unusual casing")
        self.assertEqual(docs.parts[0].url, "https://github.com/Org/Guide/blob/main/rEaDmE.Md")

    async def test_docs_preserves_exact_name_matching_on_case_sensitive_filesystem(self) -> None:
        """Matches configured names exactly and ignores unconfigured casing variants."""
        if cache_case_sensitive(self.folder) is not True:
            self.skipTest("The filesystem is not confirmed case-sensitive")

        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "readme.md").write_text("# Exact configured spelling", encoding="utf-8")
        (repo_folder / "rEaDmE.md").write_text("# Unconfigured spelling", encoding="utf-8")

        docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])

        self.assertEqual(len(docs.parts), 1)
        self.assertEqual(docs.parts[0].file, "readme.md")
        self.assertEqual(docs.parts[0].text, "# Exact configured spelling")

    async def test_docs_keeps_configured_precedence_when_case_variants_are_grouped(self) -> None:
        """Prefers the earliest configured spelling and indexes a grouped file only once."""
        if cache_case_sensitive(self.folder) is not True:
            self.skipTest("The test needs separate case-only cache paths")

        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "readme.md").write_text("# Lowercase copy", encoding="utf-8")
        (repo_folder / "README.md").write_text("# Preferred copy", encoding="utf-8")

        with patch("app.docs.cache_case_sensitive", return_value=False):
            docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])

        self.assertEqual(len(docs.parts), 1)
        self.assertEqual(docs.parts[0].file, "README.md")
        self.assertEqual(docs.parts[0].text, "# Preferred copy")

    async def test_docs_uses_deterministic_fallback_for_unconfigured_casing(self) -> None:
        """Selects a stable fallback when no cached spelling matches DOC_FILES exactly."""
        if cache_case_sensitive(self.folder) is not True:
            self.skipTest("The test needs separate case-only cache paths")

        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "rEaDmE.md").write_text("# Later fallback", encoding="utf-8")
        (repo_folder / "ReadME.MD").write_text("# Sorted fallback", encoding="utf-8")

        with patch("app.docs.cache_case_sensitive", return_value=False):
            docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])

        self.assertEqual(len(docs.parts), 1)
        self.assertEqual(docs.parts[0].file, "ReadME.MD")
        self.assertEqual(docs.parts[0].text, "# Sorted fallback")

    async def test_preferred_document_variant_removes_obsolete_cached_variant(self) -> None:
        """Keeps the preferred spelling and removes an obsolete cached alternative."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "readme.md").write_text("# Obsolete cache", encoding="utf-8")
        requested = await self.copy_document_fixture({"Org/Guide/main/README.md": "# Preferred README"})

        self.assertIn("Org/Guide/main/README.md", requested)
        self.assertEqual({path.name for path in repo_folder.iterdir()}, {"README.md"})
        docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])
        self.assertEqual(len(docs.parts), 1)
        self.assertEqual(docs.parts[0].url, "https://github.com/Org/Guide/blob/main/README.md")

    async def test_all_missing_document_variants_remove_cached_files(self) -> None:
        """Removes cached root README variants only after each exact URL returns 404."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "README.md").write_text("# Stale README", encoding="utf-8")

        requested = await self.copy_document_fixture({})

        readme_paths = {
            "Org/Guide/main/README.md",
            "Org/Guide/main/Readme.md",
            "Org/Guide/main/readme.md",
        }
        self.assertEqual(
            set(requested) & readme_paths,
            readme_paths,
        )
        self.assertFalse(any(path.name.lower() == "readme.md" for path in repo_folder.iterdir()))
        self.assertEqual(Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}]).parts, [])

    async def test_temporary_network_failure_preserves_cached_document(self) -> None:
        """Keeps and indexes the original cache after transient failures across variants."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "README.md").write_text("# Cached README", encoding="utf-8")

        requested = await self.copy_document_fixture({
            "Org/Guide/main/README.md": 503,
            "Org/Guide/main/readme.md": 503,
        })

        self.assertIn("Org/Guide/main/README.md", requested)
        self.assertIn("Org/Guide/main/Readme.md", requested)
        self.assertIn("Org/Guide/main/readme.md", requested)
        self.assertEqual({path.name for path in repo_folder.iterdir()}, {"README.md"})
        self.assertEqual((repo_folder / "README.md").read_text(encoding="utf-8"), "# Cached README")
        docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])
        self.assertEqual(docs.parts[0].text, "# Cached README")

    async def test_transient_failure_continues_to_successful_filename_variant(self) -> None:
        """Tries lower-priority spellings after transient failures and uses the successful URL."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "README.md").write_text("# Old cache", encoding="utf-8")

        requested = await self.copy_document_fixture({
            "Org/Guide/main/README.md": 503,
            "Org/Guide/main/readme.md": "# Lowercase README",
        })

        self.assertTrue({
            "Org/Guide/main/README.md",
            "Org/Guide/main/Readme.md",
            "Org/Guide/main/readme.md",
        } <= set(requested))
        entries = {path.name for path in repo_folder.iterdir()}
        docs = Docs(self.folder, "Org", [{"name": "Guide", "branch": "main"}])
        if {"README.md", "readme.md"} <= entries:
            self.assertEqual({part.file for part in docs.parts}, {"README.md", "readme.md"})
            self.assertEqual(
                {part.url for part in docs.parts},
                {
                    "https://github.com/Org/Guide/blob/main/README.md",
                    "https://github.com/Org/Guide/blob/main/readme.md",
                },
            )
            self.assertEqual((repo_folder / "README.md").read_text(encoding="utf-8"), "# Old cache")
        else:
            self.assertEqual(entries, {"readme.md"})
            self.assertEqual(len(docs.parts), 1)
            self.assertEqual(docs.parts[0].text, "# Lowercase README")
            self.assertEqual(docs.parts[0].url, "https://github.com/Org/Guide/blob/main/readme.md")

    async def test_failed_cache_install_restores_old_file_and_cleans_temporary_files(self) -> None:
        """Restores the original cache when installing a downloaded replacement fails."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        cached = repo_folder / "README.md"
        cached.write_text("# Recoverable README", encoding="utf-8")
        replace = os.replace

        def fail_download_install(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
            if Path(source).name.startswith(".skillbot-download-") and Path(destination).name == "README.md":
                raise OSError("simulated install failure")
            replace(source, destination)

        with patch("app.docs.os.replace", side_effect=fail_download_install):
            with self.assertRaisesRegex(OSError, "simulated install failure"):
                await self.copy_document_fixture({"Org/Guide/main/README.md": "# New README"})

        self.assertEqual(cached.read_text(encoding="utf-8"), "# Recoverable README")
        self.assertFalse(any(path.name.startswith((".skillbot-download-", ".skillbot-backup-"))
                             for path in repo_folder.iterdir()))

    async def test_failed_cache_restore_preserves_recoverable_backup(self) -> None:
        """Leaves a backup intact when both replacement and rollback fail."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        (repo_folder / "README.md").write_text("# Recoverable README", encoding="utf-8")
        replace = os.replace

        def fail_install_and_restore(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
            source_name, destination_name = Path(source).name, Path(destination).name
            if source_name.startswith(".skillbot-download-") and destination_name == "README.md":
                raise OSError("simulated install failure")
            if source_name.startswith(".skillbot-backup-") and destination_name == "README.md":
                raise OSError("simulated restore failure")
            replace(source, destination)

        with patch("app.docs.os.replace", side_effect=fail_install_and_restore):
            with self.assertRaisesRegex(OSError, "simulated install failure"):
                await self.copy_document_fixture({"Org/Guide/main/README.md": "# New README"})

        backups = [path for path in repo_folder.iterdir() if path.name.startswith(".skillbot-backup-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "# Recoverable README")
        self.assertFalse(any(path.name.startswith(".skillbot-download-") for path in repo_folder.iterdir()))

    async def test_partial_download_temporary_file_is_removed(self) -> None:
        """Removes a partially written download while retaining the previous cache."""
        repo_folder = self.folder / "Org" / "Guide"
        repo_folder.mkdir(parents=True)
        cached = repo_folder / "README.md"
        cached.write_text("# Original README", encoding="utf-8")
        create_temporary_file = tempfile.NamedTemporaryFile

        class PartialWriter:
            def __init__(self, file: Any):
                self.file = file
                self.name = file.name

            def __enter__(self) -> "PartialWriter":
                return self

            def __exit__(self, *args: Any) -> bool:
                self.file.close()
                return False

            def write(self, content: bytes) -> int:
                self.file.write(content[:4])
                raise OSError("simulated temporary write failure")

        def partial_temporary_file(*args: Any, **kwargs: Any) -> PartialWriter:
            return PartialWriter(create_temporary_file(*args, **kwargs))

        with patch("app.docs.tempfile.NamedTemporaryFile", side_effect=partial_temporary_file):
            with self.assertRaisesRegex(OSError, "simulated temporary write failure"):
                await self.copy_document_fixture({"Org/Guide/main/README.md": "# New README"})

        self.assertEqual(cached.read_text(encoding="utf-8"), "# Original README")
        self.assertFalse(any(path.name.startswith((".skillbot-download-", ".skillbot-backup-"))
                             for path in repo_folder.iterdir()))

    async def copy_document_fixture(self, responses: dict[str, str | int]) -> list[str]:
        """Serve configured raw-file responses and return the requested repository paths."""
        requested = []

        async def raw(request):
            path = request.match_info["path"]
            requested.append(path)
            if path not in responses:
                raise web.HTTPNotFound()
            response = responses[path]
            if isinstance(response, int):
                return web.Response(status=response)
            return web.Response(text=response)

        site = web.Application()
        site.add_routes([web.get("/{path:.*}", raw)])
        url = await serve(self, site)
        repos = [{"name": "Guide", "branch": "main"}]
        await copy_docs(self.http, "Org", repos, self.folder, raw=url)
        return requested


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_lists_text_and_forum_channels_the_bot_can_use(self):
        def channel(kind, number, name, **can):
            made = Mock(spec=kind, id=number, category_id=1, position=number)
            made.name = name
            made.permissions_for.return_value = discord.Permissions(**can)
            return made

        text, forum = discord.TextChannel, discord.ForumChannel
        guild = SimpleNamespace(me=None, forums=[
            channel(forum, 2, "questions", view_channel=True, send_messages_in_threads=True),
            channel(forum, 5, "read-only-forum", view_channel=True, send_messages=True),
        ], text_channels=[
            channel(text, 1, "general", view_channel=True, send_messages=True),
            channel(text, 3, "hidden", send_messages=True),
            channel(text, 4, "read-only", view_channel=True),
        ])
        bot = SkillBotDiscord(Store())
        bot.get_guild = lambda _: guild
        self.assertEqual([c["name"] for c in bot.channels(9)], ["general", "questions"])


class PostingTests(unittest.IsolatedAsyncioTestCase):
    """autospec makes these fail if discord.py doesn't accept what we pass."""

    async def deliver(self, age_seconds):
        store = Store()
        question = dict(store.add_question(9, 50, 60, 7, "How?"), created=time.time() - age_seconds)
        with patch.object(discord.PartialMessage, "edit", autospec=True) as edit, \
             patch.object(discord.abc.Messageable, "send", autospec=True) as send:
            self.assertTrue(await SkillBotDiscord(store).deliver(question, "Like this."))
        return edit, send

    async def test_recent_question_is_edited(self):
        edit, send = await self.deliver(5)
        self.assertEqual(edit.call_args.kwargs["content"], "> How?\nLike this.")
        self.assertEqual((edit.call_args.args[0].id, edit.call_args.args[0].channel.id), (60, 50))
        send.assert_not_called()

    async def test_late_answer_is_a_new_message_that_pings_only_the_asker(self):
        edit, send = await self.deliver(3600)
        edit.assert_not_called()
        self.assertTrue(send.call_args.args[1].startswith("<@7>\n> How?"))
        self.assertEqual(send.call_args.kwargs["allowed_mentions"].to_dict(), {"parse": [], "users": [7]})


class ManageTests(unittest.TestCase):
    """The commands for whoever runs the relay, on a relay.db made by the first version."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        place = patch.dict("os.environ", {"DATA_DIR": folder.name})
        place.start()
        self.addCleanup(place.stop)

    def run_command(self, *words) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as text, \
             patch("relay.__main__.Store", side_effect=self.open_store):
            manage(*words)
        return text.getvalue()

    def open_store(self, path) -> Store:
        store = Store(path)
        self.addCleanup(store.db.close)  # Windows can't delete the folder while it is open
        return store

    def old_relay(self):
        db = sqlite3.connect(self.folder / "relay.db")
        db.executescript("""
            CREATE TABLE apps (id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, created REAL NOT NULL);
            CREATE TABLE links (state_hash TEXT PRIMARY KEY, app_id TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE servers (
                guild_id INTEGER PRIMARY KEY, app_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL, channel_id INTEGER);
            INSERT INTO apps VALUES ('aaaa', 'x', 1766600000), ('bbbb', 'y', 1766600000), ('cccc', 'z', 1766600000);
            INSERT INTO servers VALUES (900, 'aaaa', 'First \x1b[31mServer', 50), (901, 'bbbb', 'Second', NULL);""")
        db.close()

    def test_list_and_remove(self):
        self.old_relay()
        lines = self.run_command("apps").splitlines()
        self.assertEqual([line.split()[0] for line in lines], ["ID", "aaaa", "bbbb", "cccc"])
        self.assertNotIn("\x1b", lines[1])
        self.assertIn("Removed", self.run_command("remove", "aaaa"))
        store = self.open_store(str(self.folder / "relay.db"))
        self.assertEqual([a["id"] for a in store.apps()], ["bbbb", "cccc"])
        self.assertIsNone(store.server(900))
        self.assertEqual(store.server(901)["name"], "Second")

    def test_mistakes_are_explained(self):
        with self.assertRaisesRegex(SystemExit, "Start the relay once"):
            self.run_command("apps")
        self.old_relay()
        for words, text in ((("remove", "nope"), "no app nope"), (("remove",), "Use:"), (("delete", "aaaa"), "Use:")):
            with self.assertRaisesRegex(SystemExit, text):
                self.run_command(*words)

    def test_clean_name(self):
        self.assertEqual(clean_name(" a\n\tb\u202e\u200bc "), "a b c")
        self.assertEqual(len(clean_name("x" * 100)), 40)
        self.assertEqual([clean_name(n) for n in ("", " \n", None, 5)], [None] * 4)


class SecretsTests(unittest.TestCase):
    def test_no_key_and_a_problem_are_told_apart(self):
        class WindowsError_(Exception):  # Windows' own errors are not KeyringErrors
            pass

        with patch("app.config.keyring") as store:
            store.get_password.return_value = None
            self.assertIsNone(Secrets().get("relay"))
            for name in ("get_password", "set_password", "delete_password"):
                getattr(store, name).side_effect = WindowsError_("my-secret-key")
            with self.assertLogs("skillbot", "ERROR") as logs:
                with self.assertRaises(StoreProblem):
                    Secrets().get("relay")
                with self.assertRaises(StoreProblem):
                    Secrets().set("relay", "my-secret-key")
                Secrets().delete("relay")
        self.assertEqual(len(logs.output), 3)
        self.assertNotIn("my-secret-key", "".join(logs.output))


class PlaceTests(unittest.TestCase):
    def place(self, **settings):
        with patch.dict("os.environ", settings, clear=True):
            return place()

    def test_own_computer_accepts_only_itself(self):
        self.assertEqual(self.place()[:3], ("http://localhost:8787", "127.0.0.1", 8787))

    def test_host(self):
        railway = {"PORT": "9000", "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app", "RAILWAY_VOLUME_MOUNT_PATH": "/data"}
        self.assertEqual(self.place(**railway), ("https://x.up.railway.app", "0.0.0.0", 9000, Path("/data")))
        self.assertEqual(self.place(**railway, RELAY_URL="https://relay.example.org")[0], "https://relay.example.org")

    def test_host_must_have_https_and_storage_that_is_kept(self):
        for settings, words in (({"DATA_DIR": "/data"}, "public address"),
                                ({"DATA_DIR": "/data", "RELAY_URL": "http://x.org"}, "public address"),
                                ({"RELAY_URL": "https://x.org"}, "volume")):
            with self.assertRaisesRegex(SystemExit, words):
                self.place(PORT="9000", **settings)


class KeepRunningTests(unittest.IsolatedAsyncioTestCase):
    async def test_waits_for_the_internet_and_slows_down_after_other_problems(self):
        offline, bug = aiohttp.ClientConnectionError("no internet"), RuntimeError("a bug")
        with patch("relay.__main__.main", side_effect=[offline, offline, bug, bug, bug, offline, None]) as main, \
             patch("relay.__main__.asyncio.sleep") as sleep, self.assertLogs("relay", "WARNING"):
            await keep_running()
        self.assertEqual(main.call_count, 7)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [15, 15, 15, 30, 60, 15])

    async def test_a_wrong_setting_or_second_relay_stops_at_once(self):
        with patch("relay.__main__.main", side_effect=SystemExit("Missing settings")), self.assertRaises(SystemExit):
            await keep_running()
        first = reserve("127.0.0.1", 0)
        self.addCleanup(first.close)
        first.listen()
        with self.assertRaisesRegex(SystemExit, "already running"):
            reserve("127.0.0.1", first.getsockname()[1])


class DocsTests(unittest.IsolatedAsyncioTestCase):
    def test_github_addresses(self):
        for text, expected in {
            "AOSSIE-Org": ("AOSSIE-Org", None), " github.com/AOSSIE-Org/ ": ("AOSSIE-Org", None),
            "https://github.com/orgs/AOSSIE-Org/repositories": ("AOSSIE-Org", None),
            "https://www.github.com/AOSSIE-Org/SkillBot.git": ("AOSSIE-Org", "SkillBot"),
        }.items():
            self.assertEqual(parse_github(text), expected, text)
        for text in ("", "https://gitlab.com/x", "github.com/", "../..", "my org", "https://github.com.evil.com/x"):
            with self.assertRaises(FriendlyError, msg=text):
                parse_github(text)

    def test_split_ignores_comments_in_code(self):
        self.assertEqual(len(split("# One\n```sh\n# not a heading\nnpm i\n```\n# Two\ntext")), 2)

    def test_split_preserves_long_lines(self):
        content = "word " * 699 + "word"
        parts = split(content)
        reconstructed = "".join(parts)

        self.assertGreater(len(parts), 1)
        self.assertEqual(reconstructed, content)

    def test_split_preserves_searchable_words_at_chunk_boundaries(self):
        content = ("alpha " * 199) + "beta\ninstallation"

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "Demo" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text(content, encoding="utf-8")

            docs = Docs(
                Path(folder),
                "Org",
                [{"name": "Demo", "branch": "main"}],
            )

            results = docs.find("installation")

            self.assertTrue(results)
            self.assertTrue(
                any("installation" in part.text for part in results)
            )

    def test_named_repository_wins(self):
        with tempfile.TemporaryDirectory() as folder:
            repos = []
            for name in ("Social", "SocialShareButton", "OrgExplorer"):
                path = Path(folder) / "Org" / name / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text(f"# {name}\n## Setup\nInstall and set up {name} here.", encoding="utf-8")
                repos.append({"name": name, "branch": "main"})
            docs = Docs(Path(folder), "Org", repos)
            for question in ("set up social share button?", "how to setup SocialShareButton", "social-share-button install"):
                self.assertEqual(docs.find(question)[0].repo, "SocialShareButton", question)
            self.assertEqual(docs.find("zzz qqq"), [])

    def test_pasted_search_terms_match_plain_text(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "Tools" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text("# Local\nInstall Ollama.\n# Cloud\nConnect OpenRouter.", encoding="utf-8")
            docs = Docs(Path(folder), "Org", [{"name": "Tools", "branch": "main"}])
            for plain, pasted in (("Ollama", "Ｏｌｌａｍａ"), ("OpenRouter", "Open\u200bRouter"),
                                  ("Ollama", "Oll\u200bama")):
                with self.subTest(pasted=pasted):
                    expected = docs.find(plain)
                    self.assertTrue(expected)
                    self.assertEqual(docs.find(pasted), expected)

    def test_pasted_repository_name_keeps_its_ranking_boost(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repos = []
            for name in ("Other", "Dev-Tools"):
                path = Path(folder) / "Org" / name / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text("Install the package.", encoding="utf-8")
                repos.append({"name": name, "branch": "main"})
            docs = Docs(Path(folder), "Org", repos)
            self.assertEqual(docs.find("ＤｅｖＴｏｏｌｓ install")[0].repo, "Dev-Tools")
            self.assertEqual(docs.find("ｄｅｖｔｏｏｌｓ install")[0].repo, "Dev-Tools")
            self.assertEqual(docs.find("Dev-Tools install")[0].repo, "Dev-Tools")

    async def test_answer_limits(self):
        class Long:
            async def chat(self, *_):
                return "```\n" + "x" * 5000

        part = Part("R", "README.md", "text", "https://github.com/o/R/blob/main/README.md")
        answer = await write_answer(Long(), "q", [part])
        self.assertLessEqual(len(answer), 1500)
        self.assertEqual(answer.count("```"), 2)
        self.assertEqual(await write_answer(Long(), "q", []), NOT_FOUND)


if __name__ == "__main__":
    unittest.main()
