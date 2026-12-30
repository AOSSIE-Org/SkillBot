# Developing SkillBot

For people who want to change SkillBot, run its relay or build the installer. What SkillBot does is in the
[README](./README.md).

## How it works

```text
/ask in Discord  →  relay  →  SkillBot app on your computer  →  relay  →  answer in Discord
```

- **The relay** (`relay/`) runs once, for everyone. It holds the one Discord bot token, links servers to
  apps and passes questions and answers along. It runs no AI.
- **The app** (`app/`) is run by one person in each community. It reads the docs and gets the
  answers from the AI they chose.

Connecting a server ends on a page that shows the computer's name and a six-digit code. The same code is in
the app's window. Nothing is connected until someone who manages the server has compared them and clicked
**Connect**.

The OpenRouter key goes straight from OpenRouter to the app and is kept in the system's credential store. The
relay never sees it.

### Source links in answers

The footer links to the highest-ranked retrieved passage in each of up to two files. It shows
the original Markdown line numbers, including when indexing removes comments or HTML. These
links identify context supplied to the model. They do not verify individual claims. Passages
without a line range link to the file. Links follow the configured branch, so later edits can
shift the lines until the next documentation sync.

## Run it from the source code

You need Python 3.12 or newer and your own test Discord app, so no one has to share a bot token. The relay and
the app run on the same computer, and the relay accepts connections only from it.

### 1. Create a test Discord app (once)

Use a new app, not one a community already uses, and add it to a private test server.

1. Open <https://discord.com/developers/applications>, click **New Application** and name it.
2. On the **OAuth2** page, add this redirect and save: `http://localhost:8787/callback`
3. Copy `.env.example` to `.env`. From the same page, fill in the client ID and client secret.
4. On the **Bot** page, click **Reset Token** and put the token in `.env`.

Leave the privileged intents off. SkillBot doesn't read people's messages.

### 2. Run it

```sh
python -m venv venv
venv/Scripts/python -m pip install -r requirements.txt   # Mac and Linux: venv/bin/python
venv/Scripts/python -m relay     # first terminal
venv/Scripts/python -m app       # second terminal
```

The app keeps its settings, docs and log in the system's app data folder
(`%LOCALAPPDATA%\SkillBot` on Windows, `~/.local/share/skillbot` on Linux).

On Windows and Linux, closing the window leaves SkillBot running, with an icon by the clock. Right-click the
icon to quit, or run `venv/bin/python -m app --quit`. GNOME shows such icons only with an extension, which Ubuntu has.
Only one copy runs at a time, so quit the copy you started from the source code before you open the installed one.

### 3. Build the Windows installer

```sh
winget install JRSoftware.InnoSetup
venv/Scripts/python -m pip install -r requirements-build.txt
venv/Scripts/python installer/build.py --relay https://your-relay.example.org
```

This makes `dist/SkillBot-Setup.exe`. It needs no admin rights and asks no questions. Without
`--relay` the app looks for a relay on the same computer, which is only useful for testing. The
version number is in `app/__init__.py`.

The installed app:

- starts by itself when the person signs in, from the moment setup is finished. They can turn that
  off in SkillBot or in Windows' own startup settings.
- starts Ollama when it needs it, if Ollama is the chosen AI.
- keeps its settings when a newer installer is run over it.
- deletes its settings, docs and keys when it is uninstalled.

#### For the Microsoft Store

```sh
winget install Microsoft.WindowsSDK.10.0.26100
venv/Scripts/python installer/build.py --store --relay https://your-relay.example.org
```

This makes `dist/SkillBot.msix`. Windows only installs it once the Store has signed it. On every pull request, the
**Windows app** job on GitHub signs one with a test certificate, and installs, uses, updates and removes it. What to
enter in the Store is in [`installer/store/listing.md`](./installer/store/listing.md).

`app/msstore.py` has what is different in that version: its folder, its keys and its automatic start.

An update that arrives while the app runs can wait until its next start, which the job checks. If an update closes the
app instead, Microsoft's documentation says the Store starts it again. Packages installed by hand don't show this, so
check it with the first update in the Store.

### 4. Build the Linux packages

On Ubuntu 22.04, because the packages work on systems at least as new as the one they are built on. The libraries to
install first are in [`linux-app.yml`](./.github/workflows/linux-app.yml).

```sh
venv/bin/python -m pip install -r requirements-build.txt
venv/bin/python installer/build.py --relay https://your-relay.example.org
```

This makes `dist/SkillBot.deb`, `.rpm` and `.AppImage`, for 64-bit Intel and AMD computers. They are about 150 MB, because
they bring their own copy of the engine that draws the window. That way one build works on every distribution.

On every pull request, the **Linux app** job installs them on Ubuntu, Debian, Fedora, openSUSE and Arch, and uses the app
like a person would. To do the same on a computer you can throw away, install
[uv](https://docs.astral.sh/uv/getting-started/installation/), then run `sh installer/linux/check.sh dist/SkillBot.deb`.

### 5. Release

1. Change the version in `app/__init__.py` and `VERSION`, and write what is new in `installer/release.md`.
2. Merge that into `main`. The **Version Release** job builds and checks the Linux packages, then publishes them on GitHub.
3. For Windows, send the new package to the Store (see step 3).

The website and the README always link to the newest release. Linux doesn't update SkillBot by itself: people install the
new package over the old one, and it keeps its settings.

### 6. Keep the relay running on your own computer

This makes Windows start the relay when you sign in, without a window. Run it in PowerShell from this
folder. Messages go to `relay.log`.

```powershell
$me = "$env:USERDOMAIN\$env:USERNAME"
Register-ScheduledTask 'SkillBot relay' `
  -Action (New-ScheduledTaskAction "$PWD\venv\Scripts\pythonw.exe" '-m relay' "$PWD") `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $me) `
  -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0)
Start-ScheduledTask 'SkillBot relay'
```

`Stop-ScheduledTask 'SkillBot relay'` stops it until you next sign in.
`Unregister-ScheduledTask 'SkillBot relay'` removes it.

`/ask` works only while this computer is on, and only for a SkillBot app on this same computer.

### 7. Put the relay online

It has to be on all the time, so it needs a host. Any host that runs a `Dockerfile` and keeps a
folder works. On [Railway](https://docs.railway.com/pricing/free-trial) the free plan's $5 of monthly
usage is enough: the relay needs about 40 MB of memory, roughly $0.40 a month.

```sh
npm i -g @railway/cli
railway login
railway init --name skillbot-relay
railway add --service relay
railway volume add --mount-path /data
railway domain                    # prints the relay's address
railway variable set DISCORD_CLIENT_ID=...
railway variable --set-from-stdin DISCORD_CLIENT_SECRET
railway variable --set-from-stdin DISCORD_BOT_TOKEN
railway up
```

Then:

1. In the Discord Developer Portal, on the **OAuth2** page, add `https://<address>/callback` as a redirect.
2. Stop the relay on your own computer. Two relays with the same bot token would both answer `/ask`.
3. Build the installer with `--relay https://<address>`.

The address is built into the installer, so changing it later means everyone has to install again.
Use your own domain before you give SkillBot to many people. Railway's free plan can't do that for a
relay; its $5 a month plan can.

On a host the relay reads `PORT`, `RELAY_URL` (its public address) and `DATA_DIR` (the folder that is
kept). Railway sets all of these by itself. `.env` is never uploaded: `.railwayignore` and
`.dockerignore` let only the relay's own files through.

### 8. Cut off one app

If an app is misused, or its computer is lost, cancel its key. Run this where the relay runs, with the same
settings:

```sh
venv/Scripts/python -m relay apps          # every app, with its computer and Discord server
venv/Scripts/python -m relay remove ID     # cancels one
```

It stops answering at once, and the running relay disconnects it within seconds. Nobody else notices. That
computer can only come back if someone who manages a Discord server connects it again. To keep it out of one
server, the server's admins can also remove SkillBot there.

## Website

The website is the folder `site/`: plain HTML, CSS and JavaScript, with nothing to build. To see it, run
`python -m http.server -d site` and open <http://localhost:8000>. A change on `main` is published by
`.github/workflows/site.yml`. That needs **Settings > Pages > Source: GitHub Actions**, which an admin chooses once.

The setup video in `site/video/` shows the app's own window. When the window changes, the video needs a new recording.

Once SkillBot can be installed from the Microsoft Store, set `IN_STORE` to `true` at the top of `site/page.js`. The button
then leads there, and the line below the setup video that says it is coming goes away. Visitors without JavaScript see the
words in `site/index.html`, so change "Coming to the Microsoft Store" there too (two buttons and that line).

### Being found

Search engines and AI assistants such as ChatGPT describe SkillBot with the words they find on its public pages. These say
what it is, so change them together:

- the first lines of the README, and the repository's **About** text, which only an admin can change
- in `site/index.html`: the description, the facts in `application/ld+json` and the section "Before you add it"
- `site/llms.txt`, a short summary for AI tools

For the Microsoft Store release, add Windows to `operatingSystem` and to the last question in `site/index.html`, and to
`site/llms.txt`. If the website moves to another address, change it everywhere in `site/index.html` and `site/llms.txt`.
On an address of its own, the website can also have a `robots.txt`. It has to let in `OAI-SearchBot`, which
[ChatGPT's search](https://developers.openai.com/api/docs/bots) uses.

## Tests

```sh
venv/Scripts/python -m unittest discover -s tests -t .
```

They run offline, with stand-ins for Discord, GitHub, Ollama and OpenRouter.

## Planned

- The app in the Microsoft Store. The package is ready (see step 3).
- A Mac version, with its own icon, automatic start and installer. The app already runs there from the source code.
- Connecting a Claude account directly, through Anthropic's Linked billing.
