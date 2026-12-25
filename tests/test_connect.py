"""Offline tests: the real relay and the real app, with stand-ins for Discord, GitHub, Ollama
and OpenRouter."""

import asyncio
import base64
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import aiohttp
import discord
from aiohttp import web

from app import openrouter
from app.ai import NOT_FOUND, write_answer
from app.docs import Docs, FriendlyError, Part, copy_docs, list_repos, parse_github, split
from app.service import Service
from relay.__main__ import keep_running, place, reserve
from relay.discord_bot import SkillBotDiscord
from relay.server import Relay
from relay.store import Store


class FakeSecrets(dict):
    def set(self, name, value):
        self[name] = value
        return True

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
        self.secrets = FakeSecrets()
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
        service = Service(folder, self.relay_url, self.ollama_url, self.router_url, self.secrets)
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

    async def approve(self, service, code="good", **extra) -> tuple[int, str]:
        state = parse_qs(urlparse(await service.discord_link()).query)["state"][0]
        self.last_state = state
        async with self.http.get(f"{self.relay_url}/callback", params={"state": state, "code": code, **extra}) as r:
            return r.status, await r.text()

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
        _, page = await self.approve(await self.start_app())
        self.assertNotIn("<script>", page)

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
        self.assertEqual((self.secrets, again.snapshot()["ready"]), ({}, False))

    async def test_openrouter_ignores_a_reply_it_did_not_ask_for(self):
        service = await self.start_app()
        self.assertIn("not connected", await self.connect_openrouter(service, state="wrong"))
        self.assertEqual((self.secrets, service.state["openrouter"]["status"]), ({}, "waiting"))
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
