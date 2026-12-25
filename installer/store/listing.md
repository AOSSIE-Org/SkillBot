# The page in the Microsoft Store

What to enter in [Partner Center](https://partner.microsoft.com/dashboard), so every submission says the same.

## Before the first submission

1. Create a developer account at <https://storedeveloper.microsoft.com>. It is free when started from there. An account
   for one person can't be changed into one for an organization later.
2. In Partner Center, click **New product**, then **MSIX or PWA app**, and reserve the name **SkillBot**. A name that
   isn't used within three months is given up.
3. Copy three values from **Product management > Product identity** into `identity.json`: `Package/Identity/Name`
   (`name`), `Package/Identity/Publisher` (`publisher`) and `Package/Properties/PublisherDisplayName`
   (`publisher_name`).
4. Put the relay online. Microsoft tests the app, so it has to work while they do.
5. On GitHub, run the **Windows app** job with the relay's address. Upload the `SkillBot.msix` it makes.

## Properties

- Category: **Developer tools**, **Utilities**. Price: free. Markets: all.
- Privacy policy: <https://github.com/AOSSIE-Org/SkillBot/blob/main/PRIVACY.md>
- Website: <https://github.com/AOSSIE-Org/SkillBot>. Support: <https://github.com/AOSSIE-Org/SkillBot/issues>
- Say **yes** to: uses personal information, and generative AI.
- Say **no** to: backups to OneDrive. The app's keys only work on the computer they were made on.

## Age ratings

- App type: **All other app types**.
- Say **yes** to online content, because the answers are written by AI. Say **no** to violence, sexuality, offensive
  language and drugs in it.
- Say **no** to everything else. People talk to each other in Discord, not in the app, and pay OpenRouter on its own
  site.

## Description

The Store wants the other programs an app needs, and its use of AI, to be named first. The list goes into **Product features**, one line in each box.

> SkillBot works with Discord, and with either Ollama (a free AI app you install separately) or an OpenRouter
> account. Its answers are written by AI, so check anything important.
>
> New contributors ask the same questions again and again: how do I set this up, where do I start? With SkillBot
> they type /ask in your Discord server and get an answer from your GitHub organization's own docs, with a link to the
> file it came from.
>
> Set it up in three steps: add it to your Discord server, choose your projects, choose your AI. There are no tokens
> or API keys to copy.
>
> - Answers link to their source, so people can read on.
> - The AI runs free on your own computer with Ollama. Or use Gemini, GPT, Claude and others through OpenRouter, and
>   pay OpenRouter for what you use.
> - SkillBot sees what people type with /ask, and none of your other messages.
> - It starts with your computer. Questions asked while it is off are saved, and answered when it is back.
> - Only someone who manages your Discord server can connect it, and they can remove it at any time.
>
> SkillBot is open source.

**Short description:** Answers questions in your Discord server from your GitHub projects' own docs.

**Search terms:** discord bot, github, documentation, open source, community, ollama, support

**Pictures:** the three in [`screenshots`](./screenshots), in that order. In the same folder, `poster.png` is the 9:16 poster art and
`box.png` the 1:1 box art.

## Submission options

Choose **Don't publish this submission until I select Publish now**, so passing the tests doesn't publish the app by
itself.

## Notes for certification

These go under **Supplemental info > Additional Testing Information**.

> SkillBot needs a Discord server you can manage and an AI.
>
> 1. Open SkillBot, click "Add to Discord", choose your server and approve. On the page that follows, check the
>    code and click "Connect".
> 2. Enter "AOSSIE-Org" as the GitHub organization, select "SkillBot" and "OrgExplorer", and click Continue.
> 3. Choose "On this computer" and follow the steps to install Ollama (about 2 GB for the AI model). Or choose
>    "OpenRouter" and sign in there.
> 4. In your Discord server, type: /ask How do I set up OrgExplorer?
>
> runFullTrust: SkillBot is a desktop program written in Python. It shows an icon by the clock, and starts Ollama when
> an answer needs it.
>
> Live generative AI: answers are written by the AI the person chose, only from their own docs. "Report a wrong or
> harmful answer" in the app sends a report to the developers.
