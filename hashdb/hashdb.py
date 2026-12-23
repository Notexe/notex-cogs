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

SEARCH_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError)
SEARCH_ERROR_MESSAGE = "Could not load HitmanDB results. Please try again later."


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


class SearchView(discord.ui.View):
    """Page through one user's search while respecting Discord's embed limits."""

    def __init__(self, author_id, session, query, resource_type, limit):
        super().__init__(timeout=180)
        self.author_id = author_id
        self.session = session
        self.query = query
        self.resource_type = resource_type
        self.limit = limit
        self.message = None
        self.lock = asyncio.Lock()
        # Long paths can shorten a page. Store actual offsets for Previous.
        self.offsets = [0]
        self.shown = 0

    async def interaction_check(self, interaction):
        if interaction.user.id == self.author_id:
            return True
        await interaction.response.send_message(
            "Run /hashdb to navigate your own results.", ephemeral=True
        )
        return False

    async def load_page(self, offsets):
        offset = offsets[-1]
        data = await search(self.session, self.query, self.resource_type, self.limit, offset)
        embed, shown = result_embed(data, offset)
        self.offsets = offsets
        self.shown = shown
        self.previous.disabled = len(offsets) == 1
        self.next_page.disabled = not shown or offset + shown >= data["total"]
        return embed

    async def navigate(self, interaction, forward):
        await interaction.response.defer()
        if self.lock.locked() or self.is_finished():
            return

        async with self.lock:
            if forward:
                if self.next_page.disabled:
                    return
                offsets = self.offsets + [self.offsets[-1] + self.shown]
            else:
                if self.previous.disabled:
                    return
                offsets = self.offsets[:-1]

            try:
                embed = await self.load_page(offsets)
            except SEARCH_ERRORS:
                await interaction.followup.send(SEARCH_ERROR_MESSAGE, ephemeral=True)
                return

            if not self.is_finished():
                await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        await self.navigate(interaction, False)

    @discord.ui.button(label="Next")
    async def next_page(self, interaction, button):
        await self.navigate(interaction, True)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger)
    async def close(self, interaction, button):
        await interaction.response.defer()
        self.stop()
        await interaction.delete_original_response()

    async def on_timeout(self):
        for button in self.children:
            button.disabled = True
        if self.message:
            with suppress(discord.HTTPException):
                await self.message.edit(view=self)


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

        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            view = SearchView(ctx.author.id, session, string, resourcetype, numberofresults)
            try:
                embed = await view.load_page([0])
            except SEARCH_ERRORS:
                await ctx.send(SEARCH_ERROR_MESSAGE)
                return

            if view.next_page.disabled:
                await ctx.reply(embed=embed)
                return

            view.message = await ctx.reply(embed=embed, view=view)
            # Keep the HTTP session open until Close or the inactivity timeout.
            await view.wait()
