import re
from collections import defaultdict
from contextlib import suppress

import discord

SITE = "https://hitmandb.glaciermodding.org"
GAMES = {
    "alphaJan2015": "January Alpha (2015)",
    "alphaJuly2015": "July Alpha (2015)",
    "beta": "HITMAN Beta (2016)",
    "h1": "HITMAN (2016)",
    "sa": "HITMAN Sniper Assassin (2018)",
    "h2": "HITMAN 2 (2018)",
    "h3": "HITMAN 3 (2021)",
}
PAGE_SIZE = 6


def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def version_key(label):
    # Compare numeric components so hotfix 10 follows hotfix 9.
    return tuple(int(part) for part in re.findall(r"\d+", label))


def build_records(resource, catalog):
    packages = set(resource["resourcePackages"])
    groups = defaultdict(list)
    for index, build in enumerate(catalog["builds"]):
        matches = packages.intersection(build["resourcePackages"])
        if not matches:
            continue

        game, version = catalog["versions"][build["versionId"]]
        labels = [row[0] for row in catalog["linked"][index]] or [version]
        archives = set()
        places = set()
        for package in matches:
            chunk = catalog["chunks"][catalog["packages"][package][0]]
            archives.add(chunk["name"])
            location = catalog["locations"].get(game, {}).get(chunk.get("locationKey"), {})
            names = location.get("location") or []
            details = [location.get("name"), location.get("codename")]
            place = " · ".join(dict.fromkeys(filter(None, [*names, *details])))
            if place:
                places.add(place)

        reference = (build.get("manifestId") or build.get("buildVersion")
                     or build.get("buildId") or build.get("ioiBuildId"))
        if not reference and "codeChangelist" in build:
            reference = f"Code CL {build['codeChangelist']} / Asset CL {build.get('assetChangelist', '?')}"

        groups[game].append({
            "labels": labels,
            "archives": archives,
            "places": places,
            "store": build.get("storefront", "internal"),
            "reference": reference,
        })
    return groups


def game_summary(records):
    labels = {label for r in records for label in r["labels"]}
    versions = sorted(labels, key=version_key)
    span = versions[0] if len(versions) == 1 else f"First {versions[0]} · Last {versions[-1]}"
    places = sorted({place for r in records for place in r["places"]})
    archives = sorted({name for r in records for name in r["archives"]})
    lines = [span]
    if places:
        lines.append(shorten("\n".join(places), 300))
    lines.append(shorten(", ".join(archives), 350))
    return "\n".join(lines)


def resource_embed(resource, groups):
    title = f"{resource['hash']}.{resource['type']}"
    embed = discord.Embed(title=title, color=0x00BFA5)
    path = resource["path"]
    embed.description = f"`{shorten(path, 1000)}`" if path else "Unknown path"
    if resource["markedDynamic"]:
        embed.description += "\n**Dynamic resource**"

    archives = {name for rows in groups.values() for row in rows for name in row["archives"]}
    counts = [(len(resource["resourcePackages"]), "package"),
              (len(archives), "archive"), (len(groups), "game")]
    summary = " · ".join(f"{n} {label}{'s' if n != 1 else ''}" for n, label in counts)
    embed.add_field(name="Recorded in", value=summary, inline=False)

    for game, records in groups.items():
        # Leave room for all game headings and the footer.
        budget = min(1024, 4400 // len(groups))
        embed.add_field(name=GAMES.get(game, game),
                        value=shorten(game_summary(records), budget), inline=False)
    embed.set_footer(text="Powered by HitmanDB")
    return embed


class ResourceView(discord.ui.View):
    """Navigate a snapshot of the matching resources without new API calls."""

    def __init__(self, author_id, resources, catalog):
        super().__init__(timeout=180)
        self.author_id = author_id
        self.message = None
        self.resources = resources
        self.groups = [build_records(item, catalog) for item in resources]
        self.selected = 0 if len(resources) == 1 else None
        self.page = None
        if len(resources) > 1:
            self.selector = discord.ui.Select(
                placeholder="Choose a resource type",
                options=[discord.SelectOption(label=r["type"], value=str(i))
                         for i, r in enumerate(resources)],
            )
            self.selector.callback = self.choose_type
            self.add_item(self.selector)
        self.link = discord.ui.Button(label="Open in HitmanDB", url=SITE)
        self.add_item(self.link)

    async def interaction_check(self, interaction):
        if interaction.user.id == self.author_id:
            return True
        await interaction.response.send_message("Run /resource to open your own lookup.", ephemeral=True)
        return False

    async def on_timeout(self):
        for item in self.children:
            if item is not self.link:
                item.disabled = True
        if self.message:
            with suppress(discord.HTTPException):
                await self.message.edit(view=self)

    def render(self):
        hash_value = self.resources[0]["hash"]
        self.link.url = f"{SITE}/#explore?q={hash_value}"
        self.previous.disabled = self.page in (None, 0)
        self.next_page.disabled = True
        self.history.disabled = self.selected is None
        self.history.label = "Build history" if self.page is None else "Resource details"
        if self.selected is None:
            return discord.Embed(title=hash_value, description="Choose a resource type below.")

        resource = self.resources[self.selected]
        groups = self.groups[self.selected]
        self.link.url += f"&t={resource['type']}"
        self.history.disabled = not groups
        if self.page is None:
            return resource_embed(resource, groups)

        rows = [(game, row) for game, records in groups.items() for row in records]
        rows.sort(key=lambda pair: max(map(version_key, pair[1]["labels"])), reverse=True)
        start = self.page * PAGE_SIZE
        self.next_page.disabled = start + PAGE_SIZE >= len(rows)
        embed = discord.Embed(title=f"{hash_value}.{resource['type']} · Build history", color=0x00BFA5)
        for game, row in rows[start:start + PAGE_SIZE]:
            name = f"{GAMES.get(game, game)} · {row['store']}"
            lines = [shorten(", ".join(row["labels"]), 350)]
            if row["reference"]:
                lines.append(f"`{row['reference']}`")
            lines.append(shorten(", ".join(sorted(row["archives"])), 350))
            embed.add_field(name=name, value="\n".join(lines), inline=False)
        embed.set_footer(text=f"{start + 1}–{min(start + PAGE_SIZE, len(rows))} of {len(rows)} builds")
        return embed

    async def update(self, interaction):
        await interaction.response.edit_message(embed=self.render(), view=self)

    async def choose_type(self, interaction):
        self.selected = int(self.selector.values[0])
        self.page = None
        await self.update(interaction)

    @discord.ui.button(label="Build history", style=discord.ButtonStyle.primary)
    async def history(self, interaction, button):
        self.page = 0 if self.page is None else None
        await self.update(interaction)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        await self.update(interaction)

    @discord.ui.button(label="Next")
    async def next_page(self, interaction, button):
        self.page += 1
        await self.update(interaction)
