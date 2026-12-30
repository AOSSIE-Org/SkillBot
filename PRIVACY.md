# Privacy Policy

This policy covers the **SkillBot** app and its relay: what they read, what they keep, and where data
goes. The self-hosted bot has its own policy, on the
[`self-hosted`](https://github.com/AOSSIE-Org/SkillBot/blob/self-hosted/PRIVACY.md) branch.

Two parts handle your data:

- **The app** runs on the computer of one person in each community (the "operator").
- **The relay** passes questions and answers between Discord and that app. Whoever runs the relay can
  technically see what passes through it.

## What SkillBot reads

- **Questions typed with `/ask`.** SkillBot can't read other messages: it doesn't ask Discord for access to
  message content, the member list or anyone's online status.
- **The names of the server and of the channels it can post in**, so the operator can choose one.
- **Public docs** of the GitHub projects the operator chose.
- **The name of the operator's computer**, when they ask for a link to add SkillBot to Discord. Whoever opens that
  link and approves it on Discord sees the name, so they know which computer they are connecting.

## Where questions go

Each question goes from Discord to the relay, and from there to the operator's app. The app then gives it to
the AI the operator chose:

- **On their computer (Ollama):** the question goes no further.
- **OpenRouter:** the question and the matching public docs are sent to OpenRouter and to the company behind the
  chosen AI. Their own privacy policies apply.

The answer goes back through the relay and is posted in Discord, where everyone in that channel can read it.

## What is kept

**On the relay**

- Each connected server's ID and name, the chosen channel, which app it belongs to and the name of that app's
  computer.
- Each waiting question, with the IDs of its channel, its message and the person who asked. It is deleted once the
  answer is posted. Unanswered questions expire after 7 days.
- A fingerprint (hash) of each app's key, not the key itself.

When SkillBot is removed from a server, the relay deletes that server, its waiting questions and the
computer's name. If the relay is offline when SkillBot is removed, it deletes that data the next time
it connects to Discord.

**On the operator's computer**

- The settings, a copy of the public docs, and a log of technical problems.
- The app's key for the relay, and the OpenRouter key if one is connected, in the system's own credential store. The
  version from the Microsoft Store keeps them encrypted in its own folder. The relay never receives the OpenRouter key.

Uninstalling the Windows app deletes all of this. On Linux, `skillbot --remove` deletes it, or
`./SkillBot.AppImage --remove` for the AppImage. Run it before you uninstall.

SkillBot does not sell, rent or share any of this data.

## Your choices

- Don't use `/ask` if you don't want SkillBot to handle your question.
- To ask what is kept about you, or to have it removed, contact the maintainers of the Discord server.

## Changes

Changes to this policy are made in this file, and its git history shows what changed and when.
