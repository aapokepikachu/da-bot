# Milo / profile.py: /inventory, /inspect, /customize, /redeem.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🎒 /inventory: everything you own, and equip it without going through the shop
# ---------------------------------------------------------------------------
def _owned_in(uid: int, cat: str) -> list[str]:
    own = set(POINTS.shop_state(uid)["own"])
    return [i for i, v in CATALOG.items() if v["cat"] == cat and i in own]          # catalog order


def _inventory_embed(uid: int, cat: str | None = None) -> discord.Embed:
    e = discord.Embed(title="🎒 Your inventory", color=discord.Color.teal(),
                      description="Everything you own. Pick a category, choose an item and press **Equip** — no shop needed.\n"
                                  "Want more? `/shop` · Parts of your profile: `/customize`")
    for c, (emoji, label, _) in SHOP_CATEGORIES.items():
        eq = style_of(uid, c)
        owned = _owned_in(uid, c)
        names = ", ".join(item_name(i) for i in owned) or "nothing yet"
        text = f"Equipped: **{_CAT_NONE_LABEL[c] if eq == 'classic' else item_name(eq)}**\nOwned ({len(owned)}): {names}"
        e.add_field(name=f"{'▶ ' if c == cat else ''}{emoji} {label}", value=text[:1020], inline=False)
    if auto_daily_owned(uid):
        e.add_field(name="🤖 Auto Daily", inline=False, value=(
            f"**{'ON' if auto_daily_on(uid) else 'OFF'}** · on `/daily`: up to {AUTO_DAILY_TICKETS} lottery tickets, all slot spins and bonus packs."))
    return e


class InventoryView(discord.ui.View):
    def __init__(self, owner_id: int, cat: str | None = None, sel: str | None = None) -> None:
        super().__init__(timeout=300)
        self.owner_id, self.cat, self.sel = owner_id, cat, sel
        self._build()

    def _build(self) -> None:
        self.clear_items()
        uid = self.owner_id
        cat_opts = []
        for c, (emoji, label, _) in SHOP_CATEGORIES.items():
            eq = style_of(uid, c)
            cat_opts.append(discord.SelectOption(label=label, value=c, emoji=emoji, default=c == self.cat,
                                                 description=f"Equipped: {_CAT_NONE_LABEL[c] if eq == 'classic' else item_name(eq)} · own {len(_owned_in(uid, c))}"[:100]))
        self.cat_select = discord.ui.Select(placeholder="Pick a category…", options=cat_opts, row=0)
        self.cat_select.callback = self._cat_picked
        self.add_item(self.cat_select)
        if auto_daily_owned(uid):
            on = auto_daily_on(uid)
            auto = discord.ui.Button(label=f"Auto Daily: {'ON' if on else 'OFF'}", emoji="🤖", row=3,
                                     style=discord.ButtonStyle.success if on else discord.ButtonStyle.secondary)
            auto.callback = self._auto
            self.add_item(auto)
        if self.cat is None:
            return
        eq = style_of(uid, self.cat)
        if self.sel is None:
            self.sel = eq
        opts = [discord.SelectOption(label=_CAT_NONE_LABEL[self.cat], value="classic", description="The default", default=self.sel == "classic")]
        for i in _owned_in(uid, self.cat)[:24]:
            opts.append(discord.SelectOption(label=item_name(i)[:100], value=i, default=self.sel == i,
                                             description=("✅ equipped" if i == eq else "owned")))
        self.item_select = discord.ui.Select(placeholder="Pick an item…", options=opts, row=1)
        self.item_select.callback = self._item_picked
        self.add_item(self.item_select)
        already = self.sel == eq
        self.equip_btn = discord.ui.Button(
            label="Equipped ✓" if already else ("Use default" if self.sel == "classic" else "Equip"),
            style=discord.ButtonStyle.secondary if already else discord.ButtonStyle.success, disabled=already, row=2)
        self.equip_btn.callback = self._equip
        self.add_item(self.equip_btn)
        self.preview_btn = discord.ui.Button(label="Preview", emoji="👀", style=discord.ButtonStyle.secondary, row=2)
        self.preview_btn.callback = self._preview
        self.add_item(self.preview_btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/inventory` 🐾", ephemeral=True)
            return False
        return True

    async def _show(self, interaction: discord.Interaction, content: str | None = None) -> None:
        self._build()
        await interaction.response.edit_message(content=content, embed=_inventory_embed(self.owner_id, self.cat), view=self)

    async def _auto(self, interaction: discord.Interaction) -> None:
        on = auto_daily_toggle(self.owner_id)
        await self._show(interaction, f"🤖 Auto Daily is now **{'ON' if on else 'OFF'}**.")

    async def _cat_picked(self, interaction: discord.Interaction) -> None:
        self.cat, self.sel = self.cat_select.values[0], None
        await self._show(interaction)

    async def _item_picked(self, interaction: discord.Interaction) -> None:
        self.sel = self.item_select.values[0]
        await self._show(interaction)

    async def _equip(self, interaction: discord.Interaction) -> None:
        if self.cat is None or self.sel is None:
            return
        if not POINTS.equip(self.owner_id, self.cat, None if self.sel == "classic" else self.sel):
            await interaction.response.send_message("You don't own that (anymore).", ephemeral=True)
            self.sel = None
            return
        name = _CAT_NONE_LABEL[self.cat] if self.sel == "classic" else item_name(self.sel)
        await self._show(interaction, f"✅ Equipped: **{name}**.")

    async def _preview(self, interaction: discord.Interaction) -> None:
        if self.cat is None or self.sel is None:
            await interaction.response.send_message("Pick an item first.", ephemeral=True)
            return
        style = _CLASSIC_PREVIEW[self.cat] if self.sel == "classic" else self.sel
        name = _CAT_NONE_LABEL[self.cat] if self.sel == "classic" else item_name(self.sel)
        await interaction.response.send_message(f"👀 **{name}** — this is how it looks:",
                                                embed=_shop_preview(self.owner_id, style, interaction.user), ephemeral=True)


async def _inventory_item_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """The designs you own, as you type (name and category)."""
    if not POINTS.ready:
        return []
    own = set(POINTS.shop_state(interaction.user.id)["own"])
    rows = [(f"{item_name(i)} · {SHOP_CATEGORIES[v['cat']][1]}", i) for i, v in CATALOG.items() if i in own and v["cat"] in SHOP_CATEGORIES]
    return [app_commands.Choice(name=n[:100], value=i) for n, i in rows if current.lower() in n.lower() or current.lower() in i.lower()][:25]


async def _send_inventory(interaction: discord.Interaction, item: str | None = None) -> None:
    """The inventory screen (the /inventory command, and the Inventory button under /points). With `item` it is equipped first."""
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    note, cat = None, None
    if item:
        info = CATALOG.get(item)
        if info is None or not POINTS.equip(uid, info["cat"], item):
            note = "You don't own that item. Pick one of the suggestions while you type."
        else:
            note, cat = f"✅ Equipped: **{item_name(item)}**.", info["cat"]
    await interaction.response.send_message(content=note, embed=_inventory_embed(uid, cat), view=InventoryView(uid, cat), ephemeral=True)


@bot.tree.command(name="inventory", description="See everything you own and equip your player tags, inspect cards and other designs.")
@app_commands.describe(item="Optional: start typing the name of a design you own to equip it right away")
@app_commands.autocomplete(item=_inventory_item_autocomplete)
async def inventory_slash(interaction: discord.Interaction, item: str | None = None):
    await _send_inventory(interaction, item)


# ---------------------------------------------------------------------------
# 🪪 /inspect  (profile card)  ·  🎟️ /redeem
# ---------------------------------------------------------------------------
def _game_by_name(name: str) -> tuple[str, str, str] | None:
    """(kind, emoji, label) for the name Milo stores in stats (a session's NAME)."""
    for kind, (emoji, label, cls) in GAMBLIN_GAMES.items():
        if cls.NAME == name:
            return kind, emoji, label
    return None


def _favourite_game(uid: int) -> str | None:
    """The game shown on /inspect: the one they picked in /customize, else the one they've played most."""
    gm = (POINTS.stats.get(uid) or {}).get("gm") or {}
    kind = EXTRAS.fav.get(uid)
    if kind in GAMBLIN_GAMES:
        emoji, label, cls = GAMBLIN_GAMES[kind]
        plays = gm.get(cls.NAME, 0)
    elif gm:
        found = [(plays, g) for g, plays in gm.items() if _game_by_name(g)]
        if not found:
            return None
        plays, name = max(found)
        _, emoji, label = _game_by_name(name)
    else:
        return None
    return f"{emoji} {label}" + (f"\n{plays:,} played" if plays else "")


# Sidebar colours for the /inspect card (picked in /customize). key -> (label, swatch, (r, g, b))
PROFILE_COLORS: dict[str, tuple[str, str, tuple[int, int, int]]] = {
    "blurple": ("Blurple (default)", "💠", (88, 101, 242)),
    "red": ("Red", "🟥", (237, 66, 69)),
    "orange": ("Orange", "🟧", (250, 140, 40)),
    "gold": ("Gold", "🟨", (255, 200, 0)),
    "green": ("Green", "🟩", (67, 181, 129)),
    "teal": ("Teal", "🩵", (32, 178, 170)),
    "blue": ("Blue", "🟦", (52, 120, 246)),
    "purple": ("Purple", "🟪", (155, 89, 182)),
    "pink": ("Pink", "🌸", (255, 105, 180)),
    "white": ("White", "⬜", (240, 240, 240)),
}


# What /customize can show or hide on the card: key -> (label, emoji)
PROFILE_SECTIONS: dict[str, tuple[str, str]] = {
    "balance": ("Balance", "💰"), "rank": ("Rank", "🏆"), "earned": ("Lifetime earned", "📈"), "streak": ("Daily streak", "🔥"),
    "gamblin": ("Gamblin", "🎲"), "fav": ("Favourite game", "⭐"), "hosted": ("Games hosted", "🐾"), "equipped": ("Equipped designs", "🎨"), "joined": ("Server join date", "📅"),
}
PROFILE_AVATARS = {"small": "Small (top right)", "large": "Large (bottom)", "none": "Hidden"}
PROFILE_DIVIDERS: dict[str, tuple[str, str]] = {            # key -> (label, the line drawn under the name); "default" = the card design's own line
    "default": ("The card's own", ""), "paws": ("Paw prints", "🐾 · 🐾 · 🐾 · 🐾 · 🐾"), "stars": ("Stars", "✦ ✧ ✦ ✧ ✦ ✧ ✦ ✧ ✦"),
    "hearts": ("Hearts", "💗 · 💗 · 💗 · 💗 · 💗"), "waves": ("Waves", "🌊 ～～～～～～～～ 🌊"), "line": ("Plain line", "━━━━━━━━━━━━━━━━━━"),
    "none": ("No line", ""),
}
PROFILE_FEATURED: dict[str, tuple[str, str]] = {            # the big number at the top of the card: key -> (label, emoji)
    "balance": ("Balance", "💰"), "earned": ("Lifetime earned", "📈"), "streak": ("Daily streak", "🔥"),
    "bestwin": ("Best Gamblin win", "🏆"), "profit": ("Gamblin profit", "📊"), "rank": ("Leaderboard rank", "🥇"),
}
PROFILE_STATUS = ("🐱", "👑", "🔥", "⭐", "🍀", "🌙", "💎", "🎰", "🧶", "🦆", "🚀", "🎲")          # an emoji in front of your name
PROFILE_BIO_MAX = 100
PROFILE_MAX_SEASONS = 3


def _clean_profile_opts(raw) -> dict | None:
    """Keep only known, valid /customize options (so an odd saved value can't break /inspect)."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    out: dict = {}
    bio = " ".join(str(data.get("bio") or "").split())[:PROFILE_BIO_MAX]
    if bio:
        out["bio"] = discord.utils.escape_mentions(bio)
    hide = [k for k in PROFILE_SECTIONS if isinstance(data.get("hide"), list) and k in data["hide"]]
    if hide:
        out["hide"] = hide
    if data.get("av") in PROFILE_AVATARS and data.get("av") != "small":
        out["av"] = data["av"]
    if isinstance(data.get("hex"), str) and re.fullmatch(r"[0-9a-f]{6}", data["hex"].lower()):
        out["hex"] = data["hex"].lower()
    if data.get("feat") in PROFILE_FEATURED or data.get("feat") == "off":
        out["feat"] = data["feat"]
    if data.get("div") in PROFILE_DIVIDERS and data.get("div") != "default":
        out["div"] = data["div"]
    if data.get("emo") in PROFILE_STATUS:
        out["emo"] = data["emo"]
    if isinstance(data.get("seasons"), list):
        seen: list[str] = []
        for label in data["seasons"]:
            if isinstance(label, str) and 0 < len(label) <= 100 and label not in seen:
                seen.append(label)
        if seen:
            out["seasons"] = seen[:PROFILE_MAX_SEASONS]
    return out or None


def parse_hex_color(text: str) -> str | None:
    """'#f80', 'FF8800' ... -> 'ff8800'. None if it isn't a hex colour."""
    t = (text or "").strip().lstrip("#").lower()
    if re.fullmatch(r"[0-9a-f]{3}", t):
        t = "".join(c * 2 for c in t)
    return t if re.fullmatch(r"[0-9a-f]{6}", t) else None


# How each Inspect Card looks. Nothing here uses code boxes (custom emoji and bold do not work inside them).
#   layout: grid (stat fields) / list (one line per stat) / quote (the stats in a quote block)
#   head = big title line, divider = line under the name, mark = bullet, feat = the big number at the top (a /customize pick wins),
#   fields = emoji in front of each field name (grid), color = side bar (a /customize colour wins), av = default avatar size.
INSPECT_DESIGNS: dict[str, dict] = {
    "classic": {"layout": "grid"},
    "card_lucky_paw": {"layout": "list", "color": (67, 181, 129), "title": "🍀  {name}", "head": "## 🍀 Lucky Paw 🍀", "mark": "🍀",
                       "divider": "🌿 · · · · · · · · · · 🌿", "feat": "balance", "footer": "May your spins be lucky"},
    "card_night_owl": {"layout": "quote", "color": (88, 80, 190), "title": "🌙  {name}", "head": "## 🌙 Night Owl", "mark": "✦",
                       "divider": "· ˚ ✦ · ⋆ · ˚ ✦ · ⋆ · ˚", "feat": "streak", "footer": "Still up? So is Milo"},
    "card_high_roller": {"layout": "grid", "color": (200, 30, 60), "title": "♠ ♥  {name}  ♦ ♣", "head": "## ♠️ HIGH ROLLER ♠️", "fields": "♠♥♦♣",
                         "divider": "♠️ ♥️ ♦️ ♣️ ♠️ ♥️ ♦️ ♣️", "feat": "balance", "footer": "The house always fears you"},
    "card_yarn_tycoon": {"layout": "list", "color": (255, 196, 0), "title": "🧶  {name}", "head": "## 🧶 YARN TYCOON 🧶", "mark": "🧵",
                         "divider": "━━━━━━━━━━━━━━━━━━", "feat": "earned", "av": "large", "footer": "Built one yarn at a time"},
    "card_christmas": {"layout": "quote", "color": (196, 30, 58), "title": "🎄  {name}", "head": "## 🎄 Winter Wonderland ❄️", "mark": "❄️",
                       "divider": "❄️ · · · 🎄 · · · ❄️", "feat": "streak", "footer": "Merry Christmas from Milo"},
    "card_newyear": {"layout": "quote", "color": (255, 200, 60), "title": "🎆  {name}", "head": "## 🥂 Midnight Gala 🎆", "mark": "✦",
                     "divider": "✦ · · · 🎇 · · · ✦", "feat": "streak", "footer": "Happy New Year from Milo"},
    "card_jackpot_hunter": {"layout": "quote", "color": (150, 80, 255), "title": "🎰  {name}", "head": "## 🎰 7️⃣ 7️⃣ 7️⃣ 🎰", "mark": "💎",
                            "divider": "💎 ─────────── 💎", "feat": "bestwin", "footer": "Hunting the next 777"},
}


def _streak_now(uid: int) -> int:
    """The running daily streak (0 once it has been broken)."""
    day, _ = _day_info()
    last, streak = POINTS.daily_state(uid)
    return streak if last and last >= _day_before(day) else 0


def _season_rank(uid: int, label: str) -> int | None:
    for h in EXTRAS.history:
        if h.get("label") == label:
            for i, row in enumerate(h.get("top", [])):
                if int(row[0]) == uid:
                    return i + 1
    return None


def _inspect_sections(uid: int, seasons: list[str] | None = None) -> dict[str, tuple[str, list[str]]]:
    """key -> (label, value lines) for every part of the card, before /customize hides any."""
    st = POINTS.stats.get(uid)
    rank = POINTS.rank_of(uid)
    out: dict[str, tuple[str, list[str]]] = {
        "balance": ("Balance", [SURPRISE_HIDDEN if _blackout() else pcompact(POINTS.points(uid), True)]),
        "rank": (f"Rank · {EXTRAS.season_label()}", [f"#{rank}" if rank else f"{EXTRAS.season_earned(uid):,}/{LEADERBOARD_MIN_POINTS:,} to join"]),
    }
    if seasons:
        rows = [f"**{label}** · " + (f"#{r}" if (r := _season_rank(uid, label)) else "unranked") for label in seasons
                if any(h.get("label") == label for h in EXTRAS.history)]
        if rows:
            out["pastranks"] = ("Past seasons", rows)
    out["earned"] = ("Lifetime earned", [f"{POINTS.total_earned(uid):,}"])
    out["streak"] = ("Daily streak", [f"🔥 **{_streak_now(uid)}**"])
    if st and st.get("s"):
        out["gamblin"] = ("Gamblin", [f"{st['s']:,} games", f"{st['net']:+,} profit", f"Best win **+{st['bw']:,}**"])
    else:
        out["gamblin"] = ("Gamblin", ["No games yet"])
    fav = _favourite_game(uid)
    if fav:
        out["fav"] = ("Favourite game", fav.split("\n"))
    hosted = EXTRAS.hosted_total(uid)
    if hosted:
        top = EXTRAS.top_host_week()
        out["hosted"] = ("Games hosted", [f"{hosted:,}"] + (["👑 Top host this week"] if top and top[0] == uid else []))
    eq = []
    for cat in ("daily", "slots", "quick", "win", "jackpot"):
        item = style_of(uid, cat)
        if item != "classic":
            eq.append(f"{SHOP_CATEGORIES[cat][1]}: **{CATALOG[item]['name']}**")
    out["equipped"] = ("Equipped designs", eq or ["Classic everything"])
    return out


def _featured(uid: int, key: str) -> tuple[str, str, str]:
    """(label, emoji, value) of the big number at the top of the card."""
    label, emoji = PROFILE_FEATURED[key]
    st = POINTS.stats.get(uid) or {}
    if key == "balance":
        value = SURPRISE_HIDDEN if _blackout() else pcompact(POINTS.points(uid))
    elif key == "earned":
        value = f"{POINTS.total_earned(uid):,}"
    elif key == "streak":
        value = str(_streak_now(uid))
    elif key == "bestwin":
        value = f"+{st['bw']:,}" if st.get("bw") else "—"
    elif key == "profit":
        value = f"{st['net']:+,}" if st.get("s") else "—"
    else:
        rank = POINTS.rank_of(uid)
        value = f"#{rank}" if rank else "unranked"
    return label, emoji, value


def _profile_color(uid: int, design: dict | None = None) -> discord.Color:
    """A hex colour beats a preset colour, which beats the card design's own colour."""
    hexcode = EXTRAS.opts.get(uid, {}).get("hex")
    if hexcode:
        return discord.Color(int(hexcode, 16))
    key = EXTRAS.color.get(uid)
    if key in PROFILE_COLORS:
        return discord.Color.from_rgb(*PROFILE_COLORS[key][2])
    if design and design.get("color"):
        return discord.Color.from_rgb(*design["color"])
    return discord.Color.blurple()


def _profile_embed(target: discord.Member | discord.User, design_id: str | None = None) -> discord.Embed:
    uid = target.id
    if design_id is None:
        design_id = style_of(uid, "inspect")
    design = INSPECT_DESIGNS.get(design_id, INSPECT_DESIGNS["classic"])
    opts = EXTRAS.opts.get(uid, {})
    hidden = set(opts.get("hide", ()))
    tag = _tag_of(uid)

    divider = PROFILE_DIVIDERS[opts["div"]][1] if opts.get("div") else design.get("divider", "")
    feat = opts.get("feat") or design.get("feat")
    top = [design["head"]] if design.get("head") else []
    top.append(f"@{target.name}" + (f"  ·  {tag}" if tag else ""))
    if opts.get("bio"):
        top.append(f"*{opts['bio']}*")
    if divider:
        top.append(divider)
    if feat in PROFILE_FEATURED:
        label, emoji, value = _featured(uid, feat)
        top.append(f"# {emoji} {value}\n*{label}*")

    shown_big = feat if feat in PROFILE_FEATURED else None            # the big number already shows that stat, so it isn't repeated below
    parts = {k: v for k, v in _inspect_sections(uid, opts.get("seasons")).items() if k not in hidden and k != shown_big}
    layout, mark = design["layout"], design.get("mark", "▸")
    name = (f"{opts['emo']} " if opts.get("emo") else "") + target.display_name
    e = discord.Embed(title=design.get("title", "{name}").format(name=name)[:256], color=_profile_color(uid, design))
    if layout == "grid":
        e.description = "\n".join(top)
        suits = design.get("fields", "")
        for i, (key, (label, lines)) in enumerate(parts.items()):
            deco = f"{suits[i % len(suits)]} " if suits else ""
            e.add_field(name=f"{deco}{label}", value="\n".join(lines), inline=key not in ("equipped", "pastranks"))
    else:
        bullet = "> " if layout == "quote" else ""
        rows = [f"{bullet}{mark} **{label}** · " + " · ".join(lines) for label, lines in parts.values()]
        e.description = "\n".join(top) + "\n\n" + "\n".join(rows)
    e.description = (e.description or "")[:4000]

    av = opts.get("av") or design.get("av", "small")
    if av == "large":
        e.set_image(url=target.display_avatar.url)
    elif av == "small":
        e.set_thumbnail(url=target.display_avatar.url)                # avatar: small, top-right
    foot = []
    if uid in POINTS.frozen:
        foot.append("Frozen by a manager")
    else:
        if design.get("footer"):
            foot.append(design["footer"])
        if "joined" not in hidden and isinstance(target, discord.Member) and target.joined_at:
            foot.append(f"In the server since {target.joined_at:%d %b %Y}")
    if foot:
        e.set_footer(text=" · ".join(foot))
    return e


class AboutMeModal(discord.ui.Modal, title="About me"):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.bio = discord.ui.TextInput(label="Shown on your /inspect card", required=False, max_length=PROFILE_BIO_MAX,
                                        default=EXTRAS.opts.get(owner_id, {}).get("bio", ""), placeholder="Leave empty to remove it")
        self.add_item(self.bio)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        text = " ".join(str(self.bio.value or "").split())
        err = await EXTRAS.set_opts(self.owner_id, bio=text or None)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await interaction.response.send_message("Saved. Your about-me line is on your `/inspect` card." if text else "Removed your about-me line.", ephemeral=True)


class HexColorModal(discord.ui.Modal, title="Card colour (hex code)"):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        cur = EXTRAS.opts.get(owner_id, {}).get("hex")
        self.code = discord.ui.TextInput(label="Hex code, like #FF8800", required=False, max_length=7, min_length=0,
                                         default=f"#{cur}" if cur else "", placeholder="Leave empty to go back to the normal colour")
        self.add_item(self.code)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.code.value or "").strip()
        code = parse_hex_color(raw) if raw else None
        if raw and code is None:
            await interaction.response.send_message("That isn't a hex colour. Use 3 or 6 digits (0-9, A-F), like `#FF8800` or `#f80`.", ephemeral=True)
            return
        err = await EXTRAS.set_opts(self.owner_id, hex=code)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await interaction.response.send_message(f"Saved. Your card colour is now **#{code.upper()}**." if code else "Removed your hex colour.", ephemeral=True)


class CustomizeView(discord.ui.View):
    """/customize, in four pages (Discord only allows 5 rows): Look, Content, Past ranks, About me.
    Each choice saves the moment it's picked."""
    PAGES = {"look": ("🎨", "Look", "Colour, hex colour, divider line, avatar size"),
             "content": ("📋", "Content", "Parts shown, big number, favourite game"),
             "seasons": ("🏆", "Past ranks", "Show your finish in up to 3 old seasons"),
             "about": ("✏️", "About me", "A short line and an emoji by your name")}

    def __init__(self, owner_id: int, page: str = "look") -> None:
        super().__init__(timeout=300)
        self.owner_id, self.page = owner_id, page
        self._build()

    def _add(self, item: discord.ui.Item, callback) -> None:
        item.callback = callback
        self.add_item(item)

    def _build(self) -> None:
        self.clear_items()
        uid = self.owner_id
        opts = EXTRAS.opts.get(uid, {})
        self.page_select = discord.ui.Select(
            placeholder="What do you want to customize?", row=0,
            options=[discord.SelectOption(label=label, value=key, emoji=emoji, description=desc, default=key == self.page)
                     for key, (emoji, label, desc) in self.PAGES.items()])
        self._add(self.page_select, self._page_picked)
        if self.page == "look":
            cc = EXTRAS.color.get(uid, "blurple")
            self.color_select = discord.ui.Select(
                placeholder="Colour…", row=1,
                options=[discord.SelectOption(label=label, value=key, emoji=swatch, default=key == cc) for key, (label, swatch, _) in PROFILE_COLORS.items()])
            self._add(self.color_select, self._picked_color)
            self.divider_select = discord.ui.Select(
                placeholder="Divider line…", row=2,
                options=[discord.SelectOption(label=label, value=key, description=line or None, default=key == opts.get("div", "default"))
                         for key, (label, line) in PROFILE_DIVIDERS.items()])
            self._add(self.divider_select, self._picked_divider)
            self.avatar_select = discord.ui.Select(
                placeholder="Avatar size…", row=3,
                options=[discord.SelectOption(label=label, value=key, emoji="🖼️", default=key == opts.get("av", "small")) for key, label in PROFILE_AVATARS.items()])
            self._add(self.avatar_select, self._picked_avatar)
            self._add(discord.ui.Button(label="Hex colour", emoji="🎨", style=discord.ButtonStyle.primary, row=4), self._hex)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=4), self._preview)
        elif self.page == "content":
            hidden = set(opts.get("hide", ()))
            self.sections_select = discord.ui.Select(
                placeholder="Parts shown on your card…", row=1, min_values=0, max_values=len(PROFILE_SECTIONS),
                options=[discord.SelectOption(label=label, value=key, emoji=emoji, default=key not in hidden) for key, (label, emoji) in PROFILE_SECTIONS.items()])
            self._add(self.sections_select, self._picked_sections)
            feat = opts.get("feat", "default")
            fopts = [discord.SelectOption(label="The card's own", value="default", default=feat == "default"),
                     discord.SelectOption(label="Nothing", value="off", default=feat == "off")]
            fopts += [discord.SelectOption(label=label, value=key, emoji=emoji, default=feat == key) for key, (label, emoji) in PROFILE_FEATURED.items()]
            self.featured_select = discord.ui.Select(placeholder="Big number at the top…", row=2, options=fopts)
            self._add(self.featured_select, self._picked_featured)
            cur = EXTRAS.fav.get(uid)
            gopts = [discord.SelectOption(label="Automatic: most played", value="auto", emoji="📊", default=cur is None, description="Shows the game you've played the most")]
            for kind, (emoji, label, _) in GAMBLIN_GAMES.items():
                gopts.append(discord.SelectOption(label=label, value=kind, emoji=emoji, default=cur == kind))
            self.select = discord.ui.Select(placeholder="Favourite game…", options=gopts, row=3)
            self._add(self.select, self._picked)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=4), self._preview)
        elif self.page == "seasons":
            chosen = set(opts.get("seasons", ()))
            history = list(reversed(EXTRAS.history))[:25]
            if history:
                sopts = []
                for h in history:
                    r = _season_rank(uid, h["label"])
                    sopts.append(discord.SelectOption(label=h["label"][:100], value=h["label"], emoji="🏆", default=h["label"] in chosen,
                                                      description=(f"You finished #{r}" if r else "You weren't in the top 25")))
                self.seasons_select = discord.ui.Select(placeholder="Pick up to 3 seasons to show…", row=1, min_values=0,
                                                        max_values=min(PROFILE_MAX_SEASONS, len(sopts)), options=sopts)
                self._add(self.seasons_select, self._picked_seasons)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=2), self._preview)
        else:
            cur_emo = opts.get("emo")
            eopts = [discord.SelectOption(label="No emoji", value="none", default=cur_emo is None)]
            eopts += [discord.SelectOption(label=f"{e} by my name", value=e, emoji=e, default=cur_emo == e) for e in PROFILE_STATUS]
            self.status_select = discord.ui.Select(placeholder="Emoji in front of your name…", row=1, options=eopts)
            self._add(self.status_select, self._picked_status)
            self._add(discord.ui.Button(label="About me", emoji="✏️", style=discord.ButtonStyle.primary, row=2), self._about)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=2), self._preview)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/customize` 🐾", ephemeral=True)
            return False
        return True

    async def _saved(self, interaction: discord.Interaction, err: str | None, text: str) -> None:
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        self._build()
        await interaction.response.edit_message(content=text, view=self)

    async def _page_picked(self, interaction: discord.Interaction) -> None:
        self.page = self.page_select.values[0]
        self._build()
        await interaction.response.edit_message(content=_customize_text(self.owner_id, self.page), view=self)

    async def _picked(self, interaction: discord.Interaction) -> None:
        value = self.select.values[0]
        err = await EXTRAS.set_fav(self.owner_id, None if value == "auto" else value)
        shown = _favourite_game(self.owner_id)
        await self._saved(interaction, err, "Saved. Your `/inspect` profile will show: " + (shown.replace("\n", " · ") if shown else "nothing yet (play a game!)"))

    async def _picked_color(self, interaction: discord.Interaction) -> None:
        value = self.color_select.values[0]
        err = await EXTRAS.set_color(self.owner_id, None if value == "blurple" else value)
        await self._saved(interaction, err, f"Saved. Your `/inspect` card colour is now **{PROFILE_COLORS[value][0]}**."
                          + (" (Your hex colour still wins — remove it with the Hex colour button.)" if "hex" in EXTRAS.opts.get(self.owner_id, {}) else ""))

    async def _picked_divider(self, interaction: discord.Interaction) -> None:
        value = self.divider_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, div=None if value == "default" else value)
        await self._saved(interaction, err, f"Saved. Divider line: **{PROFILE_DIVIDERS[value][0]}**.")

    async def _picked_avatar(self, interaction: discord.Interaction) -> None:
        value = self.avatar_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, av=None if value == "small" else value)
        await self._saved(interaction, err, f"Saved. Avatar on your card: **{PROFILE_AVATARS[value]}**.")

    async def _picked_sections(self, interaction: discord.Interaction) -> None:
        shown = set(self.sections_select.values)
        err = await EXTRAS.set_opts(self.owner_id, hide=[k for k in PROFILE_SECTIONS if k not in shown])
        await self._saved(interaction, err, f"Saved. Your card shows {len(shown)} of {len(PROFILE_SECTIONS)} parts.")

    async def _picked_featured(self, interaction: discord.Interaction) -> None:
        value = self.featured_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, feat=None if value == "default" else value)
        name = {"default": "the card's own", "off": "nothing"}.get(value) or PROFILE_FEATURED[value][0]
        await self._saved(interaction, err, f"Saved. Big number at the top: **{name}**.")

    async def _picked_seasons(self, interaction: discord.Interaction) -> None:
        picked = list(self.seasons_select.values)[:PROFILE_MAX_SEASONS]
        err = await EXTRAS.set_opts(self.owner_id, seasons=picked)
        await self._saved(interaction, err, f"Saved. Your card shows your finish in {len(picked)} season{'s' if len(picked) != 1 else ''}." if picked
                          else "Saved. No past seasons on your card.")

    async def _picked_status(self, interaction: discord.Interaction) -> None:
        value = self.status_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, emo=None if value == "none" else value)
        await self._saved(interaction, err, "Saved. The emoji is in front of your name." if value != "none" else "Saved. No emoji by your name.")

    async def _hex(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(HexColorModal(self.owner_id))

    async def _about(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(AboutMeModal(self.owner_id))

    async def _preview(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("👀 This is your card right now:", embed=_profile_embed(interaction.user),
                                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


def _customize_text(uid: int, page: str) -> str:
    cur = _favourite_game(uid)
    color = PROFILE_COLORS.get(EXTRAS.color.get(uid, "blurple"), PROFILE_COLORS["blurple"])[0]
    if "hex" in EXTRAS.opts.get(uid, {}):
        color = f"#{EXTRAS.opts[uid]['hex'].upper()} (hex)"
    emoji, label, desc = CustomizeView.PAGES[page]
    notes = {
        "look": "A hex colour beats the preset colour, and either beats the colour of your Inspect Card. Colour now: " + color,
        "content": "Untick anything you don't want on your card. Favourite now: " + (cur.replace(chr(10), ' · ') if cur else 'nothing yet'),
        "seasons": "Pick up to 3 old leaderboard seasons to show your finish (top 25) on your card.",
        "about": "Your name line: emoji + name. The About me line is shown under it.",
    }
    return (f"**{emoji} Customize your profile — {label}**\n{notes[page]}\n"
            "Inspect Cards and Player tags are equipped in `/inventory` (bought in `/shop`). Everything saves the moment you pick it.")


@bot.tree.command(name="customize", description="Customize your /inspect profile (colours, parts, past ranks, avatar, about me…).")
async def customize_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    await interaction.response.send_message(_customize_text(uid, "look"), view=CustomizeView(uid), ephemeral=True)


@bot.tree.command(name="inspect", description="View a player's profile card (yours by default).")
@app_commands.describe(user="Whose profile to show (defaults to you)")
async def inspect_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    target = user or interaction.user
    if target.bot:
        await interaction.response.send_message("Bots don't have profiles 🐾", ephemeral=True)
        return
    await interaction.response.send_message(embed=_profile_embed(target), allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="redeem", description="Redeem a code for a reward.")
@app_commands.describe(code="The code to redeem")
async def redeem_slash(interaction: discord.Interaction, code: app_commands.Range[str, 1, 40]):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    blocked = frozen_block(interaction.user.id)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return
    status, info = await EXTRAS.redeem(interaction.user.id, code)
    if status == "ok":
        e = discord.Embed(title="Code redeemed", color=discord.Color.green(),
                          description="\n".join(f"• {l}" for l in info["lines"]) or "Done.")
        e.set_footer(text=f"Code: {info['code']} · equip cosmetics in /inventory")
        await interaction.response.send_message(embed=e, ephemeral=True)
        await log_event(f"🎟️ `/redeem` <@{interaction.user.id}> used `{info['code']}`")
        return
    msg = {
        "invalid": "That code isn't valid. It may have been removed, or check the spelling.",
        "expired": "That code has expired.",
        "used": "You've already redeemed that code.",
        "error": "I couldn't record that redemption right now, so nothing was given. Please try again in a moment.",
    }[status]
    await interaction.response.send_message(msg, ephemeral=True)

