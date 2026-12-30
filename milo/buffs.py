# Milo / buffs.py: 🧪 potions (bought in /shop -> Buffs or /potions) and their saved records.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🧪 POTIONS -- small Gamblin boosts
#
# The draws (reels, ducks, wheel, cards ...) are shared by the whole table, so no potion changes them. A potion
# works when YOUR bet settles: a lucky refund of a lost bet, or a little extra on a win. ONE potion is active at
# a time and it can't be drunk while you have a bet waiting. Prices are higher than what a potion can pay on
# average even at the maximum bet, so they remove points from the economy.
# A record per player also holds the lottery pity counter ("lp").
# ---------------------------------------------------------------------------
POTION_PREFIX = "pot:"
POTION_MAX_HELD = 5
POTION_HOUR = 3600
POTION_BONUS_CAP = 500                     # most one win can get extra
POTION_STAKE_CAP = 100                     # potions work on at most this much of a bet, so bigger bets can't make them profitable

POTIONS: dict[str, dict] = {
    "paw":   {"emoji": "🍀", "name": "Lucky Paw", "price": 30, "timed": False,
              "blurb": "Next bet: if it loses, 20% chance to get your whole bet back."},
    "tonic": {"emoji": "💰", "name": "Golden Tonic", "price": 40, "timed": False,
              "blurb": "Next bet: if it wins, +30% extra profit."},
    "net":   {"emoji": "🛡️", "name": "Safety Net", "price": 45, "timed": False,
              "blurb": "Your next LOST bet returns 40% of it. Waits until you lose."},
    "hour":  {"emoji": "⏳", "name": "Lucky Hour", "price": 150, "timed": True,
              "blurb": "1 hour: every lost bet has an 8% chance to be refunded."},
    "gold":  {"emoji": "🌟", "name": "Golden Hour", "price": 150, "timed": True,
              "blurb": "1 hour: every win gets +10% extra profit."},
    "diamond": {"emoji": "💎", "name": "Diamond Tonic", "price": 70, "timed": False,
                "blurb": "Next bet: if it wins, +60% extra profit."},
    "honey": {"emoji": "🍯", "name": "Honey Hour", "price": 100, "timed": True,
              "blurb": "1 hour: every lost bet returns 5%."},
}


def _clean_buff(raw) -> dict | None:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        inv = {k: min(POTION_MAX_HELD, int(v)) for k, v in (data.get("inv") or {}).items() if k in POTIONS and int(v) > 0}
        on = data.get("on") if data.get("on") in POTIONS else ""
        rec = {"inv": inv, "on": on, "until": max(0, int(data.get("until") or 0)), "lp": max(0, min(100, int(data.get("lp") or 0)))}
        if data.get("sd"):                                          # today's solo plays
            rec["sd"], rec["sn"] = str(data["sd"])[:10], max(0, int(data.get("sn") or 0))
        if data.get("lday"):                                        # today's net result, for the loss limit
            rec["lday"], rec["lnet"] = str(data["lday"])[:10], int(data.get("lnet") or 0)
        if data.get("ad"):                                          # Auto Daily bundle: owned, switched on
            rec["ad"], rec["adon"] = 1, 1 if data.get("adon") else 0
        return rec
    except (TypeError, ValueError, AttributeError):
        return None


def buff_rec(uid: int) -> dict:
    """The player's record, to read or edit. Call buff_changed() after editing it."""
    return EXTRAS.buffs.setdefault(uid, {"inv": {}, "on": "", "until": 0, "lp": 0})


def buff_changed(uid: int) -> None:
    EXTRAS._buff_dirty.add(uid)                                 # saved with the next flush, after the balances


def buff_active(uid: int) -> str:
    """The id of the running potion, or "". An expired hour potion is cleared here."""
    r = EXTRAS.buffs.get(uid)
    if not r or not r["on"]:
        return ""
    if POTIONS[r["on"]]["timed"] and time.time() >= r["until"]:
        r["on"], r["until"] = "", 0
        buff_changed(uid)
    return r["on"]


def _waiting_bet(uid: int) -> int:
    """Points this player has locked in the running game or solo round."""
    if uid in SOLO_HELD:
        return SOLO_HELD[uid]
    p = GAMBLIN.players.get(uid) if GAMBLIN is not None else None
    return p.pending if p is not None else 0


def potion_buy(uid: int, pid: str) -> str | None:
    """Buy one potion. Returns an error text, or None. No awaits, so a double press can't overspend."""
    if not (POINTS.ready and EXTRAS.ready):
        return _POINTS_UNAVAILABLE
    if frozen_block(uid):
        return frozen_block(uid)
    pot, r = POTIONS[pid], buff_rec(uid)
    if r["inv"].get(pid, 0) >= POTION_MAX_HELD:
        return f"You can hold at most {POTION_MAX_HELD} of one potion."
    free = POINTS.points(uid) - (0 if uid in SOLO_HELD else _waiting_bet(uid))
    if free < pot["price"]:
        return f"{pot['emoji']} **{pot['name']}** costs {pfmt(pot['price'])} and you have {pamt(free)} free."
    POINTS.add_balance(uid, -pot["price"])
    EXTRAS.econ_add("out", "potions", pot["price"])
    r["inv"][pid] = r["inv"].get(pid, 0) + 1
    buff_changed(uid)
    EXTRAS.quest_progress(uid, "spend", pot["price"])
    return None


def potion_use(uid: int, pid: str) -> str | None:
    """Drink one. Returns an error text, or None."""
    if not EXTRAS.ready:
        return _POINTS_UNAVAILABLE
    if frozen_block(uid):
        return frozen_block(uid)
    if GAMBLIN is not None and GAMBLIN.phase != "lobby":
        return "⏳ A game is running. Potions can be drunk only before it starts."
    if _waiting_bet(uid):
        return "⏳ You have a bet waiting. Drink it after this bet settles."
    on = buff_active(uid)
    if on:
        return f"You already have {POTIONS[on]['emoji']} **{POTIONS[on]['name']}** active. One potion at a time."
    r = buff_rec(uid)
    if r["inv"].get(pid, 0) < 1:
        return "You don't have that potion. Buy it first."
    r["inv"][pid] -= 1
    if not r["inv"][pid]:
        del r["inv"][pid]
    r["on"], r["until"] = pid, int(time.time()) + POTION_HOUR if POTIONS[pid]["timed"] else 0
    buff_changed(uid)
    return None


def potion_on_settle(uid: int, stake: int, payout: int) -> tuple[int, str]:
    """A Gamblin bet settled. Returns (extra points to pay, a line about it). A push (payout == stake) uses nothing."""
    pid = buff_active(uid)
    if not pid or payout == stake:
        return 0, ""
    won, extra = payout > stake, 0
    if stake > POTION_STAKE_CAP:                                 # work on the first 100 of a bigger bet
        payout, stake = payout * POTION_STAKE_CAP // stake, POTION_STAKE_CAP
    if pid == "paw" and not won and random.random() < 0.20:
        extra = stake
    elif pid == "tonic" and won:
        extra = min(POTION_BONUS_CAP, (payout - stake) * 30 // 100)
    elif pid == "diamond" and won:
        extra = min(POTION_BONUS_CAP, (payout - stake) * 60 // 100)
    elif pid == "honey" and not won:
        extra = (stake - payout) * 5 // 100
    elif pid == "net" and not won:
        extra = (stake - payout) * 40 // 100
    elif pid == "hour" and not won and random.random() < 0.08:
        extra = stake - payout
    elif pid == "gold" and won:
        extra = min(POTION_BONUS_CAP, (payout - stake) * 10 // 100)
    if pid in ("paw", "tonic", "diamond") or (pid == "net" and not won):
        buff_rec(uid)["on"] = ""
        buff_changed(uid)
    if extra <= 0:
        return 0, ""
    return extra, f"{POTIONS[pid]['emoji']} <@{uid}> {POTIONS[pid]['name']}: **+{extra:,}**"


def _potion_embed(uid: int) -> discord.Embed:
    on, r = buff_active(uid), EXTRAS.buffs.get(uid) or {"inv": {}, "until": 0}
    now = "nothing"
    if on:
        now = f"{POTIONS[on]['emoji']} **{POTIONS[on]['name']}**" + (f" · ends <t:{r['until']}:R>" if POTIONS[on]["timed"] else " · waiting for your bet")
    e = discord.Embed(title="🧪 Buffs", color=discord.Color.purple(),
                      description=f"Balance: **{pfmt(POINTS.points(uid))}**\nActive: {now}\nOne potion at a time. Works in Gamblin and /solo, on up to 100 of a bet.")
    for pid, p in POTIONS.items():
        e.add_field(name=f"{p['emoji']} {p['name']} — {pamt(p['price'])}", value=f"{p['blurb']}\nYou have **{r['inv'].get(pid, 0)}**", inline=False)
    return e


class PotionView(OwnerView):
    """Pick a potion, then Buy or Use it."""

    def __init__(self, owner_id: int, sel: str | None = None) -> None:
        super().__init__(owner_id, timeout=300)
        self.sel = sel
        self._render()

    def _render(self) -> discord.Embed:
        self.clear_items()
        inv = (EXTRAS.buffs.get(self.owner_id) or {}).get("inv", {})
        pick = discord.ui.Select(placeholder="Pick a potion…", row=0, options=[
            discord.SelectOption(label=f"{p['name']} (you have {inv.get(pid, 0)})", value=pid, emoji=p["emoji"], default=pid == self.sel)
            for pid, p in POTIONS.items()])

        async def picked(interaction: discord.Interaction) -> None:
            self.sel = pick.values[0]
            await self._show(interaction)

        pick.callback = picked
        self.add_item(pick)
        self._add("Buy", self._buy, 1, discord.ButtonStyle.success, "🛒", disabled=self.sel is None)
        self._add("Use", self._use, 1, discord.ButtonStyle.primary, "🧪", disabled=not inv.get(self.sel or "", 0))
        return _potion_embed(self.owner_id)

    async def _act(self, interaction: discord.Interaction, fn, done: str) -> None:
        err = fn(self.owner_id, self.sel)
        p = POTIONS[self.sel]
        await interaction.response.edit_message(content=err or f"{p['emoji']} {done} **{p['name']}**.", embed=self._render(), view=self)

    async def _buy(self, interaction: discord.Interaction) -> None:
        await self._act(interaction, potion_buy, "Bought")

    async def _use(self, interaction: discord.Interaction) -> None:
        await self._act(interaction, potion_use, "You drank")


_LOBBY_ONLY = "⏳ The game has started. Potions can only be used before it starts."


class LobbyPotionView(OwnerView):
    """Behind the lobby's 'Use potion' button: your potions if you have any, else quick buy."""

    def __init__(self, owner_id: int, shopping: bool = False) -> None:
        super().__init__(owner_id, timeout=120)
        self.shopping = shopping
        self.embed = self._render()

    def _render(self) -> discord.Embed:
        self.clear_items()
        on = buff_active(self.owner_id)
        inv = (EXTRAS.buffs.get(self.owner_id) or {}).get("inv", {})
        buying = self.shopping or not (inv or on)
        shown = list(POTIONS) if buying else [k for k in POTIONS if inv.get(k)]
        lines = []
        if on:
            lines.append(f"Active: {POTIONS[on]['emoji']} **{POTIONS[on]['name']}**")
        for i, pid in enumerate(shown):
            p = POTIONS[pid]
            lines.append(f"{p['emoji']} **{p['name']}** " + (f"· {pamt(p['price'])}" if buying else f"×{inv[pid]}") + f"\n{p['blurb']}")
            if buying:
                self._add(str(p["price"]), self._act(potion_buy, pid, "Bought"), i // 3, discord.ButtonStyle.success, p["emoji"])
            elif not on:
                self._add(f"Use {p['name']}", self._act(potion_use, pid, "You drank"), i // 3, discord.ButtonStyle.primary, p["emoji"])
        if not buying:
            self._add("Buy more", self._toggle, 3, discord.ButtonStyle.secondary, "🛒")
        elif inv or on:
            self._add("My potions", self._toggle, 3, discord.ButtonStyle.secondary, "🎒")
        title = "🛒 Quick buy" if buying else "🎒 Your potions"
        if buying:
            lines.insert(0, f"Balance: **{pfmt(POINTS.points(self.owner_id))}**")
        return discord.Embed(title=title, description="\n".join(lines), color=discord.Color.purple())

    async def _show_again(self, interaction: discord.Interaction, note: str | None) -> None:
        self.embed = self._render()
        await interaction.response.edit_message(content=note, embed=self.embed, view=self)

    async def _toggle(self, interaction: discord.Interaction) -> None:
        self.shopping = not self.shopping
        await self._show_again(interaction, None)

    def _act(self, fn, pid: str, done: str):
        async def press(interaction: discord.Interaction) -> None:
            if GAMBLIN is None or GAMBLIN.phase != "lobby":                      # an old panel after the start
                await interaction.response.edit_message(content=_LOBBY_ONLY, embed=None, view=None)
                return
            err = fn(self.owner_id, pid)
            if err is None:
                self.shopping = False                                            # after buying, show it ready to use
            await self._show_again(interaction, err or f"{POTIONS[pid]['emoji']} {done} **{POTIONS[pid]['name']}**.")
        return press


async def _send_potions(interaction: discord.Interaction, lobby: bool = False) -> None:
    """The /potions command, and (lobby=True) the 'Use potion' button next to Join."""
    if lobby and (GAMBLIN is None or GAMBLIN.phase != "lobby"):
        await interaction.response.send_message(_LOBBY_ONLY, ephemeral=True)
        return
    if interaction.guild_id is not None and not is_allowed_guild(interaction.guild_id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    view = LobbyPotionView(interaction.user.id) if lobby else PotionView(interaction.user.id)
    await interaction.response.send_message(embed=view.embed if lobby else view.current_embed(), view=view, ephemeral=True)


@bot.tree.command(name="potions", description="Buy and drink potions for Gamblin games.")
async def potions_slash(interaction: discord.Interaction):
    await _send_potions(interaction)


def _potion_button() -> discord.ui.Button:
    return _gb("🧪 Use potion", POTION_PREFIX + "open", "blue")
