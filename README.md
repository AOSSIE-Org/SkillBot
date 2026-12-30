<div align="center">

<img src="installer/logo.png" alt="SkillBot" width="112">

# SkillBot

**Your projects' docs, answering questions on Discord.**

[![Download for Linux](https://img.shields.io/badge/Linux-download-2e8b57?style=for-the-badge&logo=linux&logoColor=white)](#get-skillbot)
[![Microsoft Store: coming soon](https://img.shields.io/badge/Microsoft_Store-coming_soon-5b2c83?style=for-the-badge)](#get-skillbot)

[![Windows 10 and 11](https://img.shields.io/badge/Windows-10_and_11-0078d4)](#get-skillbot)
[![Linux](https://img.shields.io/badge/Linux-Ubuntu,_Debian,_Fedora_and_more-e95420)](#get-skillbot)
[![Price: free](https://img.shields.io/badge/price-free-2e8b57)](#good-to-know)
[![AI: on your computer or OpenRouter](https://img.shields.io/badge/AI-on_your_computer_or_OpenRouter-5b2c83)](#choose-your-ai)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-2f5fd0)](LICENSE)
[![Discord](https://img.shields.io/discord/1022871757289422898?label=Discord&logo=discord&logoColor=white&color=5865f2)](https://discord.gg/hjUhu33uAn)

[![Tests](https://img.shields.io/github/actions/workflow/status/AOSSIE-Org/SkillBot/windows-app.yml?branch=main&label=tests)](https://github.com/AOSSIE-Org/SkillBot/actions/workflows/windows-app.yml)
[![Code scan by CodeQL](https://img.shields.io/github/actions/workflow/status/AOSSIE-Org/SkillBot/codeql.yml?branch=main&label=code%20scan)](https://github.com/AOSSIE-Org/SkillBot/actions/workflows/codeql.yml)
[![Secret scan by Gitleaks](https://img.shields.io/github/actions/workflow/status/AOSSIE-Org/SkillBot/gitleaks-scanning.yml?branch=main&label=secret%20scan)](https://github.com/AOSSIE-Org/SkillBot/actions/workflows/gitleaks-scanning.yml)
[![Dependency scan by OSV-Scanner](https://img.shields.io/github/actions/workflow/status/AOSSIE-Org/SkillBot/osv-scanner-scheduled.yml?branch=main&label=dependency%20scan)](https://github.com/AOSSIE-Org/SkillBot/actions/workflows/osv-scanner-scheduled.yml)

[![Contributors](https://img.shields.io/github/contributors/AOSSIE-Org/SkillBot?color=2f5fd0)](https://github.com/AOSSIE-Org/SkillBot/graphs/contributors)
[![Last commit](https://img.shields.io/github/last-commit/AOSSIE-Org/SkillBot/main?color=2f5fd0)](https://github.com/AOSSIE-Org/SkillBot/commits/main)
[![Pull requests: welcome](https://img.shields.io/badge/pull_requests-welcome-2f5fd0)](CONTRIBUTING.md)

[What you get](#what-you-get) · [Get SkillBot](#get-skillbot) · [Set it up](#three-steps-to-set-it-up) · [Choose an AI](#choose-your-ai) · [Privacy](#privacy) · [Security](#security) · [Questions](#good-to-know)

</div>

"How do I set this up?" "Where do I start?" New contributors ask, and your maintainers answer, again and again.

**SkillBot is a free, open-source Discord bot for open-source projects.** People type `/ask` and get the answer right
there in Discord. It comes from the README and docs in your own GitHub repositories, with links to where it was found.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="public/ask-dark.png">
  <img src="public/ask-light.png" alt="In a Discord channel, a new contributor asks how to set up a project. SkillBot answers with five steps and links to the README and CONTRIBUTING files." width="760">
</picture>
<br>
<sub>A real answer from SkillBot, written with the free AI on a laptop.</sub>
</div>

## What you get

<table>
<tr>
<td width="50%" valign="top"><b>Answers you can check</b><br>Every answer from your docs links to its source, so people can read on.</td>
<td width="50%" valign="top"><b>No technical setup</b><br>There are no tokens or API keys to copy.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>The AI you want</b><br>Free on your own computer, or Gemini, GPT, Claude and others through OpenRouter.</td>
<td width="50%" valign="top"><b>Private conversations stay private</b><br>SkillBot sees what people type with <code>/ask</code>, and no other messages.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>It runs by itself</b><br>It starts with your computer. Questions asked while it is off are saved, and answered when it is back.</td>
<td width="50%" valign="top"><b>You decide</b><br>Only someone who manages your Discord server can connect it, and they can remove it at any time.</td>
</tr>
</table>

## Get SkillBot

**Linux**, for 64-bit Intel and AMD computers:

| Your system | Download | Then |
|---|---|---|
| Ubuntu, Debian, Mint | [SkillBot.deb](https://github.com/AOSSIE-Org/SkillBot/releases/latest/download/SkillBot.deb) | `sudo apt install ./SkillBot.deb` |
| Fedora | [SkillBot.rpm](https://github.com/AOSSIE-Org/SkillBot/releases/latest/download/SkillBot.rpm) | `sudo dnf install ./SkillBot.rpm` |
| openSUSE | [SkillBot.rpm](https://github.com/AOSSIE-Org/SkillBot/releases/latest/download/SkillBot.rpm) | `sudo zypper install --allow-unsigned-rpm ./SkillBot.rpm` |
| Arch and others | [SkillBot.AppImage](https://github.com/AOSSIE-Org/SkillBot/releases/latest/download/SkillBot.AppImage) | Allow it to run as a program, then open it |

It works on Ubuntu 22.04, Debian 12 and anything newer. After installing, open SkillBot like any other app.

**Windows 10 and 11:** SkillBot is coming to the Microsoft Store. **[Join us on Discord](https://discord.gg/hjUhu33uAn)**
to hear when it's there.

## Three steps to set it up

<table>
<tr>
<th width="33%">1. Add it to Discord</th>
<th width="33%">2. Choose your projects</th>
<th width="33%">3. Choose your AI</th>
</tr>
<tr>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="public/step-1-dark.png"><img src="public/step-1-light.png" alt="SkillBot's window with the button Add to Discord"></picture></td>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="public/step-2-dark.png"><img src="public/step-2-light.png" alt="A list of GitHub projects to select, and the Discord channel people can ask in"></picture></td>
<td><picture><source media="(prefers-color-scheme: dark)" srcset="public/step-3-dark.png"><img src="public/step-3-light.png" alt="A choice between an AI on this computer and OpenRouter"></picture></td>
</tr>
<tr>
<td valign="top">Click one button and pick your server.</td>
<td valign="top">Enter your GitHub organization and select what SkillBot should know about.</td>
<td valign="top">Pick one, and people can start asking.</td>
</tr>
</table>

## Choose your AI

| | On your computer | OpenRouter |
|---|---|---|
| **AI** | Llama 3.2, with the free app Ollama | Gemini, GPT, Claude and others |
| **Cost** | Free | You pay OpenRouter for what you use |
| **Setup** | One download, about 2 GB | Sign in to OpenRouter and approve |
| **Who runs the AI** | You, on your own computer | OpenRouter and the company behind the AI you choose |

You can switch at any time.

## Privacy

Questions and answers pass through SkillBot's service on their way and are deleted from it once answered. Your
data is never sold. [PRIVACY.md](PRIVACY.md) explains exactly what is read, where it goes and what is kept.

## Security

SkillBot's code is open, so anyone can check what it does. Each time it is updated, it is scanned for security problems,
for leaked passwords and keys, and for dependencies with known vulnerabilities. The scan for leaked passwords and keys
also runs every day, and the others every week.

## Good to know

<details>
<summary><b>What does SkillBot cost?</b></summary>
<br>

Nothing. SkillBot is free, and so is the AI that runs on your own computer. If you choose OpenRouter instead, you pay
them for what you use.
</details>

<details>
<summary><b>Do I need a server or a Discord bot token?</b></summary>
<br>

No. SkillBot runs on the computer you already have. You click **Add to Discord**, pick your Discord server and approve.
</details>

<details>
<summary><b>Which docs does it read?</b></summary>
<br>

The public docs of the GitHub projects you select, when they have them: `README.md`, `CONTRIBUTING.md`, `SETUP.md` and
`FAQ.md`, plus `README.md`, `setup.md` and `installation.md` in the `docs` folder. You can change the selection whenever
you like.
</details>

<details>
<summary><b>What if the docs don't have the answer?</b></summary>
<br>

SkillBot is told to say so instead of guessing, and points people to your maintainers.
</details>

<details>
<summary><b>Can I choose where people ask?</b></summary>
<br>

Yes. Pick one channel, or allow every channel SkillBot can post in.
</details>

## For developers

SkillBot is open source, and contributions are welcome. Start with [DEVELOPMENT.md](./DEVELOPMENT.md) and the
[Contribution Guidelines](./CONTRIBUTING.md).

Would you rather host a bot yourself, with your own Discord token? That version is on the
[`self-hosted`](https://github.com/AOSSIE-Org/SkillBot/tree/self-hosted) branch.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).

<div align="center">
<br>
<sub>Made by the open-source community at <a href="https://aossie.org">AOSSIE</a>.</sub>
</div>
