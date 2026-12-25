<div align="center">

<img src="installer/logo.png" alt="SkillBot" width="112">

# SkillBot

**Your projects' docs, answering questions on Discord.**

[![Microsoft Store: coming soon](https://img.shields.io/badge/Microsoft_Store-coming_soon-5b2c83?style=for-the-badge)](#three-steps-to-set-it-up)

[![Windows 10 and 11](https://img.shields.io/badge/Windows-10_and_11-0078d4)](#three-steps-to-set-it-up)
[![Tests](https://img.shields.io/github/actions/workflow/status/AOSSIE-Org/SkillBot/windows-app.yml?branch=main&label=tests)](https://github.com/AOSSIE-Org/SkillBot/actions/workflows/windows-app.yml)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-2f5fd0)](LICENSE)
[![Discord](https://img.shields.io/discord/1022871757289422898?label=Discord&logo=discord&logoColor=white&color=5865f2)](https://discord.gg/hjUhu33uAn)

[What you get](#what-you-get) · [Set it up](#three-steps-to-set-it-up) · [Choose an AI](#choose-your-ai) · [Privacy](#privacy) · [Questions](#good-to-know)

</div>

"How do I set this up?" "Where do I start?" New contributors ask, and your maintainers answer, again and again.

With SkillBot they type `/ask` and get the answer right there in Discord. It comes from your GitHub organization's own
docs, with links to where it was found.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="public/ask-dark.png">
  <img src="public/ask-light.png" alt="In a Discord channel, a new contributor asks how to set up OrgExplorer. SkillBot answers with five steps and links to the README and CONTRIBUTING files." width="760">
</picture>
<br>
<sub>An answer SkillBot wrote from OrgExplorer's docs, with the free AI on a laptop.</sub>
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

SkillBot is coming to the Microsoft Store for Windows 10 and 11.
**[Join us on Discord](https://discord.gg/hjUhu33uAn)** to hear when it's there.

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

## Good to know

<details>
<summary><b>What does SkillBot cost?</b></summary>
<br>

Nothing. SkillBot is free, and so is the AI that runs on your own computer. If you choose OpenRouter instead, you pay
them for what you use.
</details>

<details>
<summary><b>Which docs does it read?</b></summary>
<br>

The public docs of the GitHub projects you select, such as the README and the contributing guide. You can change the
selection whenever you like.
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
