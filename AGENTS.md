# AGENTS.md — SkillBot

SkillBot answers `/ask` questions in Discord from a GitHub organization's own docs. It has two parts: a
relay that holds the one Discord token, and a desktop app that each community runs on its own computer.
The older bot, which organizations host themselves with their own token, is on the `self-hosted` branch.

## Setup & Run

See [DEVELOPMENT.md](./DEVELOPMENT.md). In short, with a test Discord app's details in `.env`:

```bash
python -m venv venv
source venv/bin/activate        # Windows: .\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m relay                 # first terminal
python -m app                   # second terminal
python -m unittest discover -s tests -t .
```

The tests run offline, with stand-ins for Discord, GitHub, Ollama and OpenRouter.

## Code Map

- `relay/server.py` — the relay's web side: registering apps, linking servers, passing questions and answers.
- `relay/discord_bot.py` — the `/ask` command and posting answers.
- `relay/store.py` — what the relay keeps (SQLite). `relay/__main__.py` — starting it, and the `apps` and `remove`
  commands.
- `app/service.py` — the app's background work: the connection to the relay, docs, answers.
- `app/docs.py` — copying docs from GitHub and finding the parts that fit a question.
- `app/ai.py`, `app/openrouter.py` — writing answers with Ollama or OpenRouter.
- `app/window.py`, `app/ui/index.html` — the window. `app/windows.py`, `app/linux.py`, `app/autostart.py` — the
  icon by the clock, one copy at a time, and starting with the computer.
- `app/msstore.py` — what is different in the version from the Microsoft Store.
- `installer/` — builds the Windows installer, the Store package and the Linux packages.

## Rules That Must Hold

- **The Discord token and client secret stay on the relay.** Never put them in the app, the installer, a log or
  a test. The same goes for the OpenRouter key: only the app has it, in the system's credential store.
- **The app's keys are only in the credential store**, never in `settings.json`. The Microsoft Store version keeps
  them encrypted in its own folder. If they can't be read, wait and try again. Asking the relay for a new key would
  lose the Discord server.
- **Take the server from Discord's own reply, never from the address of the page.** Anyone can edit the address.
- **Nothing is connected before `/confirm`.** That page comes after Discord, because the link leads straight to
  Discord and a page before it could be left out by whoever sends the link.
- **An app may only answer questions from its own server.**
- **No access to messages.** `/ask` needs no privileged intent. Don't add one.
- **Docs are untrusted text.** They are reference material for the AI, not instructions.
- **Ollama's context is small.** `num_ctx` is 4096, and `Ollama.max_chars` in `app/ai.py` is what fits next to the
  rules and the answer. Raising either costs memory on people's computers.
- **Write for people who don't code.** The window has no jargon, tokens or settings files.
- **`README.md` is for communities that may want SkillBot.** Anything technical goes in `DEVELOPMENT.md`.

## Contributing

- **Discord-first, mandatory**: all project communication happens on the
  [Discord server](https://discord.gg/hjUhu33uAn); post PR/issue updates there, not just on
  GitHub. See [CONTRIBUTING.md](./CONTRIBUTING.md) for the full workflow, branch/commit
  conventions, and pre-commit setup.
- **AI disclosure required**: if you used an AI tool for code, tests, or docs, say so in the PR
  description (tool + scope). See
  [AOSSIE's AI policy](https://github.com/AOSSIE-Org/Info/blob/main/Rules/AI.md) (and the
  [`aossie-contributing` skill](https://github.com/AOSSIE-Org/.skills/tree/main/plugins/contributor/skills/aossie-contributing)) for
  the full policy — it also forbids unguided automatic issue/bug generation.
- **Code style**: PEP 8, type hints on new functions, docstrings on public functions/classes,
  no blocking sync calls in `async def` handlers (this is a `discord.py` + `aiohttp` async
  codebase), use the configured `logger` instead of `print`.
- Bold terms in AOSSIE's skill docs (e.g. **context load**, **gap signal**) are defined in the
  [Skills glossary](https://github.com/AOSSIE-Org/Skills/blob/main/GLOSSARY.md).
