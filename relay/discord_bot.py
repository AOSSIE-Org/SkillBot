"""The relay's Discord side: the /ask command, and posting answers."""

import logging
import time

import discord
from discord import app_commands

from .store import Store

logger = logging.getLogger("relay.discord")

MAX_WAITING = 20  # questions one server can have waiting
EDIT_SECONDS = 10 * 60  # later than this, post a new reply so the person gets notified
NO_PINGS = discord.AllowedMentions.none()


class SkillBotDiscord(discord.Client):
    def __init__(self, store: Store):
        # Only server and channel lists. /ask needs no access to people's messages.
        super().__init__(intents=discord.Intents(guilds=True), allowed_mentions=NO_PINGS)
        self.store = store
        self.relay = None  # set in __main__.py
        self.tree = app_commands.CommandTree(self)

        @self.tree.command(name="ask", description="Ask a question about this community's projects")
        @app_commands.guild_only()
        @app_commands.describe(question="For example: How do I set up the project?")
        async def ask(interaction: discord.Interaction, question: app_commands.Range[str, 3, 300]):
            await self.ask(interaction, question)

    async def setup_hook(self) -> None:
        await self.tree.sync()

    async def _reconcile_channel(self, guild: discord.Guild) -> None:
        if getattr(guild, "unavailable", False):
            return
        row = self.store.server(guild.id)
        if not row:
            return
        channel_id = row["channel_id"]
        if not channel_id or guild.get_channel(channel_id) is not None:
            return
        # Re-read before clearing so a channel selected while awaiting I/O isn't wiped.
        current = self.store.server(guild.id)
        if not current or current["channel_id"] != channel_id:
            return
        self.store.set_channel(guild.id, None)
        logger.info("Cleared stale channel %s in server %s", channel_id, guild.id)
        if getattr(self, "relay", None):
            await self.relay.send_server(current["app_id"])

    async def on_ready(self) -> None:
        logger.info("Connected to Discord as %s in %d servers", self.user, len(self.guilds))
        for row in self.store.servers():
            guild_id = row["guild_id"]
            if not any(g.id == guild_id for g in self.guilds):
                app_id = self.store.unlink_server(guild_id)
                logger.info("Removed stale server %s (bot left while offline)", guild_id)
                if app_id and getattr(self, "relay", None):
                    await self.relay.send_server(app_id)
                continue

            guild = self.get_guild(guild_id)
            if guild is None or getattr(guild, "unavailable", False):
                continue
            await self._reconcile_channel(guild)

    async def on_guild_available(self, guild: discord.Guild) -> None:
        await self._reconcile_channel(guild)

    async def ask(self, interaction: discord.Interaction, question: str) -> None:
        async def private(text: str) -> None:
            await interaction.response.send_message(text, ephemeral=True)

        server = self.store.server(interaction.guild_id)
        if not server:
            return await private("SkillBot isn't connected yet. Ask the person who added it to open the SkillBot app.")
        in_thread = isinstance(interaction.channel, discord.Thread)
        home = interaction.channel.parent_id if in_thread else interaction.channel_id
        channel_id = server["channel_id"]
        if channel_id and home != channel_id:
            guild = self.get_guild(interaction.guild_id)
            if guild is not None and not getattr(guild, "unavailable", False) and guild.get_channel(channel_id) is None:
                current = self.store.server(interaction.guild_id)
                if not current or current["channel_id"] != channel_id:
                    return await private(
                        "The configured channel changed. Please try `/ask` again."
                    )
                self.store.set_channel(interaction.guild_id, None)
                logger.info("Cleared stale channel %s in server %s", channel_id, interaction.guild_id)
                try:
                    return await private(
                        "The configured channel was deleted, so it has been cleared. Please try `/ask` again."
                    )
                finally:
                    if getattr(self, "relay", None):
                        await self.relay.send_server(current["app_id"])
            return await private(f"Please ask in <#{channel_id}>.")
        can = interaction.app_permissions
        if not (can.view_channel and (can.send_messages_in_threads if in_thread else can.send_messages)):
            return await private("I'm not allowed to post in this channel.")
        if len(self.store.waiting(interaction.guild_id)) >= MAX_WAITING:
            return await private("A lot of questions are waiting right now. Please try again a little later.")

        online = self.relay.online(server["app_id"])
        status = ("*Reading the docs…*" if online else
                  "*SkillBot is offline right now. Your question is saved and will be answered when it's back.*")
        sent = await interaction.response.send_message(f"> {question}\n{status}")
        row = self.store.add_question(
            interaction.guild_id, interaction.channel_id, sent.message_id, interaction.user.id, question)
        await self.relay.send_question(server["app_id"], row)

    def channels(self, guild_id: int) -> list[dict]:
        guild = self.get_guild(guild_id)
        if not guild:
            return []
        found = []
        for channel in sorted([*guild.text_channels, *guild.forums], key=lambda c: (c.category_id or 0, c.position)):
            can = channel.permissions_for(guild.me)
            # In a forum, people ask inside a post, which is a thread.
            can_post = can.send_messages_in_threads if isinstance(channel, discord.ForumChannel) else can.send_messages
            if can.view_channel and can_post:
                found.append({"id": str(channel.id), "name": channel.name})
        return found

    async def deliver(self, question, answer: str) -> bool:
        """Post an answer. False means it was not posted, so the question stays saved."""
        channel = self.get_partial_messageable(question["channel_id"], guild_id=question["guild_id"])
        message = channel.get_partial_message(question["message_id"])
        text = f"> {question['text']}\n{answer}"
        try:
            if time.time() - question["created"] < EDIT_SECONDS:
                await message.edit(content=text, allowed_mentions=NO_PINGS)
            else:
                await channel.send(
                    f"<@{question['user_id']}>\n{text}", suppress_embeds=True,
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, roles=False, replied_user=False, users=[discord.Object(question["user_id"])]))
            return True
        except discord.NotFound:
            return True  # the question or its channel was deleted, so nobody is waiting
        except discord.HTTPException as e:
            logger.error("Could not post answer %s: %s", question["id"], e)
            return False

    async def on_guild_join(self, guild: discord.Guild) -> None:
        server = self.store.server(guild.id)
        if server:  # approved before Discord told us the channel list
            await self.relay.send_server(server["app_id"])

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self._reconcile_channel(channel.guild)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        app_id = self.store.unlink_server(guild.id)
        if app_id:
            await self.relay.send_server(app_id)

