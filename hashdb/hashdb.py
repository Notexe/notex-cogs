import asyncio
import re
from contextlib import suppress

import aiohttp
import discord
from redbot.core import commands
from redbot.core.bot import Red
from redbot.core.i18n import Translator, cog_i18n

from .resource import SITE, ResourceView

_ = Translator("Converters", __file__)

PREVIOUS, CLOSE, NEXT = "◀️", "❌", "▶️"


async def search(session, query, resource_type, limit, offset):
    params = {"q": query, "limit": limit, "offset": offset}
    if resource_type.lower() != "any":
        params["type"] = resource_type.upper()

    async with session.get(f"{SITE}/api/search", params=params) as response:
        response.raise_for_status()
        data = await response.json()

    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("Invalid search results")
    if not isinstance(data.get("total"), int):
        raise ValueError("Missing result count")
    return data


def result_embed(data, offset):
    embed = discord.Embed(title="Hash Lookup", color=0xC60000)
    total = data["total"]
    credit = f"Powered by {SITE}"
    if not data["results"]:
        embed.description = "No results found."
        embed.set_footer(text=credit)
        return embed, 0

    # Reserve room for the footer within Discord's 6,000-character budget.
    for result in data["results"][:25]:
        name = f"{result['hash']}.{result['type']}"
        path = result["path"]
        if len(path) > 1022:
            path = path[:1021] + "…"
        value = f"`{path}`" if path else "Unknown path"
        if len(embed) + len(name) + len(value) > 5850:
            break
        embed.add_field(name=name, value=value, inline=False)

    shown = len(embed.fields)
    embed.set_footer(text=f"{offset + 1:,}–{offset + shown:,} of {total:,} • {credit}")
    return embed, shown


@cog_i18n(_)
class HashDB(commands.Cog):
    """Search HitmanDB for resource hashes and paths."""

    def __init__(self, bot: Red):
        self.bot = bot

    async def red_delete_data_for_user(self, **kwargs):
        """Nothing to delete."""
        return

    @commands.hybrid_command()
    async def resource(self, ctx: commands.Context, hash: str):
        """Show resource details and build history for a 16-digit hexadecimal hash."""
        query = hash.strip().upper()
        if not re.fullmatch(r"[0-9A-F]{16}", query):
            await ctx.reply("Enter a valid 16-character hexadecimal hash.")
            return

        if ctx.interaction:
            await ctx.defer()

        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                data = await search(session, query, "any", 25, 0)
                if not data["results"]:
                    await ctx.reply("Resource not found.")
                    return
                if data["total"] > 25:
                    await ctx.reply(f"Too many resource types to list. Open {SITE}/#explore?q={query}")
                    return

                async with session.get(f"{SITE}/api/catalog") as response:
                    response.raise_for_status()
                    catalog = await response.json()

            view = ResourceView(ctx.author.id, data["results"], catalog)
            embed = view.render()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError):
            await ctx.send("Could not load HitmanDB resource details. Please try again later.")
            return

        view.message = await ctx.reply(embed=embed, view=view)

    @commands.hybrid_command()
    async def hashdb(
        self,
        ctx: commands.Context,
        string: str,
        resourcetype: str = "any",
        numberofresults: int = 10,
    ):
        """Search HitmanDB by hash or path.

        Parameters
        ----------
        string : str
            The hash or path to search for.
        resourcetype : str
            A resource type such as TEMP, or any for all types.
        numberofresults : int
            Results requested per page (1–30). Long pages may be split.
        """
        if not 1 <= numberofresults <= 30:
            await ctx.reply("Choose between 1 and 30 results.")
            return

        if ctx.interaction:
            await ctx.defer()

        message = None
        offset = 0
        # Pages can vary in size when paths are long. Remember each start.
        previous_offsets = []

        def check(reaction, user):
            return (
                reaction.message.id == message.id
                and user == ctx.author
                and str(reaction.emoji) in (PREVIOUS, CLOSE, NEXT)
            )

        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while True:
                try:
                    data = await search(session, string, resourcetype, numberofresults, offset)
                    embed, shown = result_embed(data, offset)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
                    await ctx.send("Could not load HitmanDB results. Please try again later.")
                    break

                if message is None:
                    message = await ctx.reply(embed=embed)
                    if not shown or shown >= data["total"]:
                        return
                    try:
                        for emoji in (PREVIOUS, CLOSE, NEXT):
                            await message.add_reaction(emoji)
                    except discord.Forbidden:
                        await ctx.send("I need permission to add reactions to show more results.")
                        break
                else:
                    await message.edit(embed=embed)

                try:
                    while True:
                        reaction, user = await ctx.bot.wait_for(
                            "reaction_add", timeout=30, check=check
                        )
                        emoji = str(reaction.emoji)
                        if emoji == CLOSE:
                            await message.delete()
                            return

                        with suppress(discord.Forbidden):
                            await message.remove_reaction(reaction, user)

                        if emoji == PREVIOUS and previous_offsets:
                            offset = previous_offsets.pop()
                            break
                        if emoji == NEXT and shown and offset + shown < data["total"]:
                            previous_offsets.append(offset)
                            offset += shown
                            break
                except asyncio.TimeoutError:
                    break

        if message is not None:
            with suppress(discord.HTTPException):
                await message.clear_reactions()
