"""Discord Cog to add Emoji reactions to messages."""

import asyncio
import logging
import re

import discord
import prometheus_client  # type: ignore
from discord.ext import commands

from cogs import base_cog

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://\S+")
PROM_REACT_COUNTER = prometheus_client.Counter("react_count", "Reaction counter", ["emoji"])


class TrackReact(base_cog.BaseCog):
    """Respond to support posts with a track reactions."""

    qualified_name = "Track React"

    def __init__(
        self,
        aliases: dict[str, str],
        case_sensitive: set[str],
        no_react_channels: list[str],
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.reacts: dict[re.Pattern, discord.Emoji] = {}
        self.messages: dict[int, discord.Message] = {}
        self.aliases = aliases
        self.case_sensitive = case_sensitive
        self.no_react_channels = [c.removeprefix("#") for c in no_react_channels]

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Load Emojis on ready and configure react mapping."""
        guild = self.bot.get_guild(self.exercism_guild_id)
        if not guild:
            logger.error("Failed to find the guild.")
            return
        emojis = await guild.fetch_emojis()
        tracks = {
            e.name.removeprefix("track_"): e
            for e in emojis
            if e.name.startswith("track_")
        }
        for alias, src in self.aliases.items():
            if src not in tracks:
                logger.warning("Could not find track %s for alias %s", src, alias)
            else:
                tracks[alias] = tracks[src]

        re_reacts = {}
        for track, emoji in tracks.items():
            # Case sensitive for single char tracks and a whitelist.
            flags: re.RegexFlag | int = re.IGNORECASE
            if len(track) == 1 or track in self.case_sensitive:
                track = track.title()
                flags = 0

            # Mutli-word tracks: convert _ to .?
            track = track.replace("_", ".?")

            # For the ending word boundary, a word ends when we run out of
            # alnum or +, # since those are "regular" chars with regard to
            # language names.
            # For example, C should not match Car or C++ or C#.
            compiled = re.compile(r"\b" + track + r"(?![\w#+])", flags)
            re_reacts[compiled] = emoji
        self.reacts = re_reacts

        logger.debug(self.reacts)

    @staticmethod
    def parse_codeblocks(message: str) -> str:
        """Return a message with codeblocks removed."""
        lines = []
        in_block = False
        for line in message.splitlines():
            if line.startswith("```"):
                if not in_block:
                    parts = line.split()
                    if len(parts) == 1:
                        lines.append(parts[0].title())
                in_block = not in_block
            if not in_block:
                lines.append(line)
        return "\n".join(lines)

    async def add_reacts(self, message: discord.Message, content: str) -> None:
        """Add reactions to a Message object based on content."""
        if not message.guild:
            return
        if isinstance(message.channel, discord.TextChannel):
            channel_name = message.channel.name
        elif isinstance(message.channel, discord.Thread) and isinstance(
            message.channel.parent, discord.TextChannel
        ):
            channel_name = message.channel.parent.name
        else:
            channel_name = "Unhandled"
        logger.debug("Adding reacts to message in channel %s", channel_name)
        if channel_name in self.no_react_channels:
            logger.debug("Not reacting to message in %s", channel_name)
        if not message.channel.permissions_for(message.guild.me).add_reactions:
            logger.warning(
                "Missing add_reactions permission for %s in %s.",
                message.channel,
                message.guild.name,
            )
            return
        content = self.parse_codeblocks(content)
        content = re.sub(URL_RE, "", content)
        re_reacts = self.reacts
        reactions = set()
        for compiled, reaction in re_reacts.items():
            if compiled.search(content):
                reactions.add(reaction)

        react_names = [r.name for r in reactions]
        extra = {"tags": {"cog": "TrackReact", "message": message.id, "reactions": react_names}}
        logger.debug("Adding track reactions.", extra=extra)

        for reaction in reactions:
            try:
                await message.add_reaction(reaction)
            except discord.HTTPException as err:
                logger.warning(
                    "Failed to add reaction %s to message %d: %s",
                    reaction.name,
                    message.id,
                    err,
                )
                continue
            self.usage_stats[reaction.name] += 1
            PROM_REACT_COUNTER.labels(reaction.name).inc()
            await asyncio.sleep(0.1)

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        """Add Emoji reactions on a new thread."""
        await asyncio.sleep(0.5)

        if thread.id not in self.messages:
            logger.debug("Could not find message for thread %d", thread.id)
            return
        message = self.messages.pop(thread.id)
        if isinstance(message.channel, discord.Thread):
            await self.add_reacts(message, message.channel.name)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Add Emoji reactions on a new message."""
        if not message.guild:
            return
        if message.author.bot:
            return
        await self.add_reacts(message, message.content)
