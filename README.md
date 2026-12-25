<div align="center">
  <img src="public/skill_logo.png" alt="Skill Bot logo" width="175" />

<h1>Skill Bot</h1>
<h3>Answers questions in your Discord server from your projects' own docs</h3>
</div>

Contributors ask the same setup and "where do I start" questions again and again. With Skill Bot they
type `/ask` in Discord and get an answer from your GitHub organization's own docs, with a link to the
file it came from.

You install a small Windows app, add Skill Bot to your server with one button and choose your
projects. The answers are written by an AI on your own computer, or by one you connect through
OpenRouter. Nobody copies a token or an API key.

> **Early version.** Skill Bot's shared service, the relay, isn't public yet, so there is nothing to
> download. For now you run both parts yourself, as described below.
>
> **Looking for the bot you host yourself, with your own Discord token?** It is on the
> [`self-hosted`](https://github.com/AOSSIE-Org/SkillBot/tree/self-hosted) branch. If you have a copy of it, get
> updates with `git pull upstream self-hosted`, not `main`.

## How it works

```text
/ask in Discord  →  relay  →  Skill Bot app on your computer  →  relay  →  answer in Discord
```

- **The relay** (`relay/`) runs once, for everyone. It holds the one Discord bot token, links servers to
  apps and passes questions and answers along. It runs no AI.
- **The app** (`app/`) is run by one person in each community. It reads the docs and gets the
  answers from the AI they chose.

Connecting a server ends on a page that shows the computer's name and a six-digit code. The same code is in
the app's window. Nothing is connected until someone who manages the server has compared them and clicked
**Connect**, so a link from a stranger can't quietly take over a server.

If the app is off, questions are saved and answered when it is back. [PRIVACY.md](PRIVACY.md) says what
is kept, and where.

## Choosing an AI

| | On this computer | OpenRouter |
|---|---|---|
| AI | Ollama with `llama3.2` | Gemini, GPT, Claude and others |
| Cost | Free | The person pays OpenRouter for what they use |
| Setup | About 2 GB to download | Approve SkillBot on OpenRouter's page |
| Who sees questions and docs | Stays on the computer | OpenRouter and the company behind the chosen AI |

The OpenRouter key goes straight from OpenRouter to the app and is kept in the system's
credential store. The relay never sees it.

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
(`%LOCALAPPDATA%\SkillBot` on Windows).

On Windows, closing the window leaves SkillBot running, with an icon by the clock. Right-click the
icon to quit. Only one copy runs at a time, so quit the copy you started from the source code before
you open the installed one.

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

### 4. Keep the relay running on your own computer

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

### 5. Put the relay online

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

### 6. Cut off one app

If an app is misused, or its computer is lost, cancel its key. Run this where the relay runs, with the same
settings:

```sh
venv/Scripts/python -m relay apps          # every app, with its computer and Discord server
venv/Scripts/python -m relay remove ID     # cancels one
```

It stops answering at once, and the running relay disconnects it within seconds. Nobody else notices. That
computer can only come back if someone who manages a Discord server connects it again. To keep it out of one
server, the server's admins can also remove SkillBot there.

## Tests

```sh
venv/Scripts/python -m unittest discover -s tests -t .
```

They run offline, with stand-ins for Discord, GitHub, Ollama and OpenRouter.

## Known gaps

- Publish the app in the Microsoft Store, or sign the installer. Until then Windows warns people who
  download it that the publisher is unknown. A Store version needs its own way to start
  automatically (see `app/autostart.py`).
- Make a Mac version. The app runs there from the source code, but without the icon, automatic start
  or an installer.
- Connect a Claude account directly, through Anthropic's Linked billing.

## Contributing

Contributions are welcome. See the [Contribution Guidelines](./CONTRIBUTING.md) and [AGENTS.md](./AGENTS.md).

## License

This project is licensed under the GNU General Public License v3.0. See the [LICENSE](LICENSE) file for details.
