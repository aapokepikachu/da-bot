# Milo / host.py: the Golden Paw token, /host, shop Misc.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🐾 HOST: the weekly game token ("Golden Paw") and /host. A player spends one token to run their own Gamblin game, now or at a
# time they choose, in the normal Gamblin channel.
#   Tokens: everybody gets HOST_TOKEN_FREE free ones every ISO week (they expire on Sunday), claiming HOST_TOKEN_QUEST_NEED weekly
#   quests gives one more that week, and /shop -> Misc sells them for HOST_TOKEN_PRICE (bought ones never expire).
#   Guards: one game at a time (the same slot the daily games use), the daily and manager-scheduled games always go first, a cooldown
#   between hosted games, a limit of hosted games per day, one booking per player, a short queue. A hosted game is NOT "today's
#   game" for quests, and the host earns a small reward per player that joined (paid by Milo).
# ---------------------------------------------------------------------------
HOST_TOKEN_FREE = 1                                                 # free tokens per week (the weekly quest adds one more)
HOST_TOKEN_QUEST_NEED = _env_int("HOST_TOKEN_QUEST_NEED", 1)        # weekly quests to claim for the extra token
HOST_TOKEN_PRICE = _env_int("HOST_TOKEN_PRICE", 1_000_000)          # /shop -> Misc
HOST_COOLDOWN_MIN = _env_int("HOST_COOLDOWN_MIN", 30)               # minutes between two hosted games (start to start)
HOST_MAX_PER_DAY = _env_int("HOST_MAX_PER_DAY", 3)                  # hosted games per day, for the whole server
HOST_REWARD_PER_PLAYER = _env_int("HOST_REWARD_PER_PLAYER", 25)     # the host earns this for every OTHER player who played in the game
HOST_REWARD_MAX = _env_int("HOST_REWARD_MAX", 250)
HOST_MAX_QUEUE = 5
HOST_SLOT_SECONDS = 20 * 60                                         # room a game takes on the table (they last about 10-15 minutes)
HOST_MAX_DAYS_AHEAD = 7
HOST_LATE_SECONDS = 3600                                            # a booking that could not start for this long is cancelled and refunded
_host_lock = asyncio.Lock()


def _host_windows(exclude: str | None = None) -> list[tuple[int, int, str]]:
    """Times the table is already promised: today's daily games, manager-scheduled games and other hosted games."""
    out = []
    for g in EXTRAS.daily.get("games", []):
        if g.get("kind") in GAMBLIN_GAMES and g.get("status") in ("pending", "started"):
            emoji, name, _ = GAMBLIN_GAMES[g["kind"]]
            out.append((int(g["ts"]), int(g["ts"]) + HOST_SLOT_SECONDS, f"{emoji} {name} (a daily game)"))
    for x in POINTS.schedule:
        if x.get("kind") in GAMBLIN_GAMES:
            emoji, name, _ = GAMBLIN_GAMES[x["kind"]]
            out.append((int(x["ts"]), int(x["ts"]) + HOST_SLOT_SECONDS, f"{emoji} {name} (a scheduled game)"))
    for h in EXTRAS.hosts.values():
        if h["id"] != exclude:
            emoji, name, _ = GAMBLIN_GAMES[h["kind"]]
            out.append((h["ts"], h["ts"] + HOST_SLOT_SECONDS, f"{emoji} {name} (another hosted game)"))
    return sorted(out)


def _host_plan(want: int, exclude: str | None = None) -> tuple[int | None, list[str], str | None]:
    """When a game wanted at `want` (0 = as soon as possible) can really start. Returns (time, notes, error).
    It never overlaps another game: if one is in the way, the start moves to right after it and the notes say so."""
    now = int(time.time())
    others = [h for h in EXTRAS.hosts.values() if h["id"] != exclude]
    if len(others) >= HOST_MAX_QUEUE:
        return None, [], f"The queue is full ({HOST_MAX_QUEUE} hosted games are waiting). Try again later."
    if want > now + HOST_MAX_DAYS_AHEAD * 86400:
        return None, [], f"That is too far away (the limit is {HOST_MAX_DAYS_AHEAD} days)."
    t, notes = max(want, now), []
    if want <= now and GAMBLIN is not None:
        notes.append(f"⚠️ {GAMBLIN.EMOJI} **{GAMBLIN.NAME}** is running right now. Yours starts when it is over.")
    ready_at = EXTRAS.host_meta["last"] + HOST_COOLDOWN_MIN * 60
    if t < ready_at:
        notes.append(f"⏳ Hosted games are at least {HOST_COOLDOWN_MIN} minutes apart, so the earliest is <t:{ready_at}:t>.")
        t = ready_at
    windows = _host_windows(exclude)
    moved = False
    for _ in range(60):
        clash = next((w for w in windows if w[0] < t + HOST_SLOT_SECONDS and t < w[1]), None)
        if clash is None:
            break
        notes.append(f"⚠️ {clash[2]} is on at <t:{clash[0]}:t>.")
        t, moved = clash[1], True
    if moved:
        notes.append(f"➡️ So yours will start at <t:{t}:t> (<t:{t}:R>).")
    day = _games_day(t)
    booked = EXTRAS.host_meta["days"].get(day, 0) + sum(1 for h in others if _games_day(h["ts"]) == day)
    if booked >= HOST_MAX_PER_DAY:
        return None, notes, f"{HOST_MAX_PER_DAY} hosted games are already planned for that day (the limit). Pick another day."
    if t > now + HOST_MAX_DAYS_AHEAD * 86400:
        return None, notes, f"The first free time is too far away (the limit is {HOST_MAX_DAYS_AHEAD} days)."
    return t, notes, None


def _host_position(ts: int, at: int, exclude: str | None = None) -> int:
    return 1 + sum(1 for h in EXTRAS.hosts.values() if h["id"] != exclude and (h["ts"], h["at"]) < (ts, at))


def _host_blocked(now: float) -> bool:
    """A daily or manager-scheduled game is due (or about to be): it goes first and hosted games wait."""
    for g in EXTRAS.daily.get("games", []):
        if g.get("status") == "pending" and g.get("kind") in GAMBLIN_GAMES and g["ts"] <= now + HOST_SLOT_SECONDS:
            return True
    return any(x.get("kind") in GAMBLIN_GAMES and x["ts"] <= now + HOST_SLOT_SECONDS for x in POINTS.schedule)


async def _host_book(uid: int, kind: str, want: int) -> tuple[bool, str]:
    """Take a token and put the game in the queue. Returns (ok, text for the player)."""
    if not (POINTS.ready and EXTRAS.ready):
        return False, _POINTS_UNAVAILABLE
    blocked = frozen_block(uid)
    if blocked:
        return False, blocked
    if kind not in GAMBLIN_GAMES:
        return False, "That game doesn't exist."
    async with _host_lock:                                           # planning and booking are one step: two people can't pick the same time
        if any(h["by"] == uid for h in EXTRAS.hosts.values()):
            return False, "❌ You already have a hosted game booked. Use `/host` to see it or cancel it (you get your token back)."
        slot, notes, err = _host_plan(want)
        if err:
            return False, "❌ " + err
        try:
            spent = await EXTRAS.tok_spend(uid)
        except StoreError:
            return False, "❌ I couldn't save that just now. Nothing was taken. Try again in a moment."
        if spent is None:
            return False, (f"❌ You have no {HOST_TOKEN_NAME}. You get 1 free every week, one more for claiming a weekly quest in `/quest`, "
                           f"or you can buy one in `/shop` → Misc.")
        now = int(time.time())
        entry = {"id": f"{now:x}{random.randrange(16 ** 3):03x}", "by": uid, "kind": kind, "ts": slot, "at": now, "src": spent[0], "wk": spent[1], "tries": 0}
        err = await EXTRAS.host_put(entry)
        if err:
            await EXTRAS.tok_refund(uid, spent[0], spent[1])
            return False, "❌ I couldn't save the booking. Your token was given back. Try again in a moment."
        pos = _host_position(slot, now, exclude=entry["id"])
    emoji, name, _ = GAMBLIN_GAMES[kind]
    free, paid = EXTRAS.tok_counts(uid)
    await log_event(f"🐾 <@{uid}> booked {emoji} {name} ({HOST_TOKEN_NAME}), planned for <t:{slot}:f>, queue position {pos}.")
    if slot > now + 120:                                             # a game far in the future is announced (no ping)
        channel = await _gamblin_channel()
        if channel is not None:
            try:
                await channel.send(embed=discord.Embed(title=f"{emoji} {name} is coming!", color=discord.Color.gold(),
                                                       description=f"<@{uid}> is hosting it with a {HOST_TOKEN_NAME}.\nStarts <t:{slot}:F> (<t:{slot}:R>) in this channel."),
                                   allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                logger.warning("Couldn't announce a hosted game", exc_info=True)
    lines = [f"✅ **Booked!** {emoji} **{name}** is planned for <t:{slot}:f> (<t:{slot}:R>). Queue position: **#{pos}**."]
    lines += notes
    lines.append(f"{HOST_TOKEN_EMOJI} I took 1 {HOST_TOKEN_NAME}. You have **{free}** free + **{paid}** bought left.")
    lines.append(f"🎁 When it ends you earn **{pamt(HOST_REWARD_PER_PLAYER)}** for every other player who joined (up to {pamt(HOST_REWARD_MAX)}). It doesn't count as today's game for quests.")
    lines.append("Changed your mind? Use `/host` before it starts to cancel and get your token back.")
    return True, "\n".join(lines)


async def _host_cancel_entry(entry: dict, why: str, refund: bool = True) -> None:
    await EXTRAS.host_drop(entry["id"])
    if refund:
        await EXTRAS.tok_refund(entry["by"], entry["src"], entry["wk"])
    emoji, name, _ = GAMBLIN_GAMES[entry["kind"]]
    await _sg_dm_user(entry["by"], f"{emoji} Your hosted **{name}** was cancelled: {why}." + (f" Your {HOST_TOKEN_NAME} was given back." if refund else ""))
    await log_event(f"🐾 Hosted {emoji} {name} by <@{entry['by']}> cancelled: {why}." + (" Token refunded." if refund else ""))


async def _run_due_hosts() -> None:
    if not EXTRAS.hosts or GAMBLIN is not None or not (POINTS.ready and EXTRAS.ready):
        return
    now = time.time()
    entry = min(EXTRAS.hosts.values(), key=lambda h: (h["ts"], h["at"]))
    if entry["ts"] > now:
        return
    if now > entry["ts"] + HOST_LATE_SECONDS:
        await _host_cancel_entry(entry, "the table stayed busy for too long")
        return
    if _host_blocked(now) or now < EXTRAS.host_meta["last"] + HOST_COOLDOWN_MIN * 60:
        return                                                       # a daily game goes first / the cooldown is not over: wait
    await EXTRAS.host_drop(entry["id"])                              # removed and saved BEFORE starting, so a restart can't start it twice
    channel, err = await _start_gamblin(entry["kind"], entry["by"], host_id=entry["id"])
    if err:
        entry["tries"] += 1
        if entry["tries"] >= 5:
            await EXTRAS.tok_refund(entry["by"], entry["src"], entry["wk"])
            await _sg_dm_user(entry["by"], f"❌ Your hosted game could not start ({err}). Your {HOST_TOKEN_NAME} was given back.")
            await log_event(f"🐾 Hosted game of <@{entry['by']}> could not start: {err}. Token refunded.")
        else:
            await EXTRAS.host_put(entry)                              # try again on the next tick
        return
    await EXTRAS.host_count(entry["by"])
    EXTRAS.host_meta["last"] = int(now)
    day = _games_day(int(now))
    EXTRAS.host_meta["days"][day] = EXTRAS.host_meta["days"].get(day, 0) + 1
    await EXTRAS.host_meta_save()


async def _host_loop() -> None:
    """Background task: starts the next hosted game when the table is free (checked every 20 seconds)."""
    await bot.wait_until_ready()
    while not (POINTS.ready and EXTRAS.ready):
        await asyncio.sleep(5)
    while True:
        await asyncio.sleep(20)
        try:
            await _run_due_hosts()
        except Exception:
            logger.exception("Hosted-games tick failed")


def _host_game_ended(session) -> None:
    """Done-callback of a hosted game's task (sync): the host's reward."""
    if getattr(session, "shutting_down", False):
        return
    try:
        task = asyncio.get_running_loop().create_task(_after_host_game(session))
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _after_host_game(session) -> None:
    host = getattr(session, "hosted_by", 0)
    if not host or getattr(session, "aborted", False):
        return
    n = sum(1 for p in session.players.values() if p.played and p.uid != host)         # OTHER players who placed a bet that was settled
    joined = len(session.players)                                                       # everybody who pressed "participate" (the host too, if they did)
    reward = min(HOST_REWARD_MAX, HOST_REWARD_PER_PLAYER * n)
    if reward <= 0:
        try:
            await session.channel.send(f"{HOST_TOKEN_EMOJI} Host reward: none this time — {joined} joined in all, but nobody else placed a bet.",
                                       allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
        return
    POINTS.add_balance(host, reward)                                 # like quest rewards: balance only, not "earned"
    EXTRAS.econ_add("in", "host", reward)
    await log_event(f"🐾 Host reward: <@{host}> earned {pamt(reward)} for {n} other player{'s' if n != 1 else ''}.")
    try:
        await session.channel.send(f"{HOST_TOKEN_EMOJI} Host reward: <@{host}> earns **{pfmt(reward)}** — {joined} joined in all, "
                                   f"{n} other player{'s' if n != 1 else ''} placed a bet.", allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


def _host_queue_embed() -> discord.Embed:
    """What is on the table now and what is coming: running game, daily games, scheduled games and hosted games, in time order."""
    e = discord.Embed(title="📋 Game queue", color=discord.Color.gold())
    if GAMBLIN is not None:
        who = f" · hosted by <@{GAMBLIN.hosted_by}>" if GAMBLIN.hosted_by else ""
        e.add_field(name="▶️ Running now", value=f"{GAMBLIN.EMOJI} **{GAMBLIN.NAME}**{who}", inline=False)
    else:
        e.add_field(name="▶️ Running now", value="Nothing. The table is free!", inline=False)
    rows: list[tuple[int, str]] = []
    for g in EXTRAS.daily.get("games", []):
        if g.get("kind") in GAMBLIN_GAMES and g.get("status") == "pending":
            emoji, name, _ = GAMBLIN_GAMES[g["kind"]]
            rows.append((int(g["ts"]), f"<t:{int(g['ts'])}:t> · {emoji} {name} · daily game"))
    for x in POINTS.schedule:
        if x.get("kind") in GAMBLIN_GAMES:
            emoji, name, _ = GAMBLIN_GAMES[x["kind"]]
            rows.append((int(x["ts"]), f"<t:{int(x['ts'])}:t> · {emoji} {name} · scheduled by a manager"))
    for h in sorted(EXTRAS.hosts.values(), key=lambda h: (h["ts"], h["at"])):
        emoji, name, _ = GAMBLIN_GAMES[h["kind"]]
        rows.append((h["ts"], f"<t:{h['ts']}:t> · {emoji} {name} · {HOST_TOKEN_EMOJI} hosted by <@{h['by']}>"))
    rows.sort()
    e.add_field(name="🕒 Coming up", value="\n".join(t for _, t in rows[:12])[:1000] if rows else "Nothing is planned. Book a game with `/host`!", inline=False)
    top = EXTRAS.top_host_week()
    e.add_field(name="👑 Top host this week", value=f"<@{top[0]}> · {top[1]} game{'s' if top[1] != 1 else ''}" if top else "Nobody yet. Be the first!", inline=False)
    e.set_footer(text=f"Daily games always go first · {HOST_MAX_PER_DAY} hosted games a day · /host to book yours")
    return e


@bot.tree.command(name="queue", description="See which games are coming up on the table, including hosted ones.")
async def queue_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    await interaction.response.send_message(embed=_host_queue_embed(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


# ---- /host: two windows (pick a game, then when) ---------------------------------------------------------------------------
class HostWizard(OwnerView):
    """/host in two windows: 1) pick the game, 2) start as soon as possible or at a time you choose, then Confirm."""
    cancel_text = "✖️ Cancelled. Nothing was booked and no token was used."

    def __init__(self, owner_id: int) -> None:
        super().__init__(owner_id)
        self.step = "game"
        self.kind: str | None = None
        self.mode, self.when = "now", 0
        self._render()

    def _render(self) -> discord.Embed:
        self.clear_items()
        uid = self.owner_id
        free, paid = EXTRAS.tok_counts(uid)
        e = discord.Embed(color=discord.Color.gold())
        e.set_footer(text="Nothing is booked until you press Confirm on the second window.")
        if self.step == "game":
            e.title = f"{HOST_TOKEN_EMOJI} Host your own game — window 1 of 2: pick a game"
            e.description = (
                f"You have: **{free}** free {HOST_TOKEN_NAME if free == 1 else HOST_TOKEN_NAME_PLURAL} this week + **{paid}** bought.\n\n"
                "**How it works — please read** 🐾\n"
                f"• Hosting costs **1 {HOST_TOKEN_NAME}**. Everybody gets **{HOST_TOKEN_FREE} free every week** (it expires on Sunday night), "
                f"claiming a weekly quest in `/quest` gives **+1 more**, or you can buy one in `/shop` → **Misc** ({pamt(HOST_TOKEN_PRICE)}). Bought ones never expire.\n"
                "• You pick a game and **when**: right away or at a time you choose. I run it in the Gamblin channel like the daily games.\n"
                f"• 🎁 **You earn points too:** **{pamt(HOST_REWARD_PER_PLAYER)}** for every OTHER player who joins and plays (up to {pamt(HOST_REWARD_MAX)}). Milo pays it, not the players.\n"
                "• It does **not** count as \"today's game\" for quests (it still counts for \"play any Gamblin game\").\n"
                "• Only **one game runs at a time**. If the table is busy or a daily game is on, you wait in a **queue** and I tell you the time. "
                "**Daily games always go first.**\n"
                f"• Fair play: at least **{HOST_COOLDOWN_MIN} minutes** between hosted games, **{HOST_MAX_PER_DAY} hosted games a day** for the whole server, "
                "**one booking per person**. Cancel before it starts and you get your token back.\n\n"
                "**Pick the game you want to host:**")
            for i, (kind, (emoji, name, _)) in enumerate(GAMBLIN_GAMES.items()):
                self._add(name, self._setter("kind", kind), i // 4, discord.ButtonStyle.success if kind == self.kind else discord.ButtonStyle.secondary, emoji=emoji)
            self._add("Next", lambda it: self._go(it, "when"), 2, discord.ButtonStyle.primary, emoji="▶️", disabled=self.kind is None)
            self._add("See the queue", self._queue, 2, emoji="📋")
            self._add("Cancel", self._cancel, 2, discord.ButtonStyle.danger, emoji="✖️")
            return e
        emoji, name, _ = GAMBLIN_GAMES[self.kind]
        want = 0 if self.mode == "now" else self.when
        slot, notes, err = _host_plan(want)
        e.title = f"{HOST_TOKEN_EMOJI} Host your own game — window 2 of 2: when?"
        lines = [f"🎮 Game: **{emoji} {name}**",
                 f"💰 Cost: **1 {HOST_TOKEN_NAME}** (you have {free} free + {paid} bought)",
                 "",
                 "• ▶️ **Start as soon as possible** — right away if the table is free, otherwise as soon as it is.",
                 "• 📅 **Pick a date & time** — type when you want it (24-hour clock).",
                 ""]
        if err:
            lines.append(f"❌ **{err}**")
        else:
            pos = _host_position(slot, int(time.time()))
            lines.append(f"🕒 **Planned start: {'right away' if slot <= time.time() + 30 else f'<t:{slot}:f> (<t:{slot}:R>)'}** · queue position **#{pos}**")
            lines += notes
        if free + paid <= 0:
            lines.append(f"\n❌ You have no {HOST_TOKEN_NAME}. Claim a weekly quest or buy one in `/shop` → Misc.")
        lines.append(f"\n🎁 You earn {pamt(HOST_REWARD_PER_PLAYER)} per other player (max {pamt(HOST_REWARD_MAX)}) · not counted as today's game · daily games go first.")
        e.description = "\n".join(lines)
        self._add("Start as soon as possible", self._setter("mode", "now"), 0, discord.ButtonStyle.success if self.mode == "now" else discord.ButtonStyle.secondary, emoji="▶️")
        self._add("Pick a date & time", self._time_modal, 0, discord.ButtonStyle.success if self.mode == "custom" else discord.ButtonStyle.secondary, emoji="📅")
        self._add("Back", lambda it: self._go(it, "game"), 1, emoji="◀️")
        self._add("Confirm", self._confirm, 1, discord.ButtonStyle.success, emoji="✅", disabled=bool(err) or free + paid <= 0)
        self._add("Cancel", self._cancel, 1, discord.ButtonStyle.danger, emoji="✖️")
        return e

    async def _queue(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=_host_queue_embed(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def _time_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(DateTimeModal(self, "When should it start?", self.when, HOST_MAX_DAYS_AHEAD, self._set_time))

    def _set_time(self, when: int) -> None:
        self.mode, self.when = "custom", when

    async def _confirm(self, interaction: discord.Interaction) -> None:
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="⏳ One moment…", embed=None, view=None)
        ok, text = await _host_book(self.owner_id, self.kind, 0 if self.mode == "now" else self.when)
        await interaction.edit_original_response(content=text)


class HostBookingView(OwnerView):
    """/host when you already have a booking: see it, or cancel it for your token back."""

    def __init__(self, owner_id: int, hid: str) -> None:
        super().__init__(owner_id, timeout=300)
        self.hid = hid

    @discord.ui.button(label="Cancel my booking (get my token back)", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = EXTRAS.hosts.get(self.hid)
        self.stop()
        if entry is None or entry["by"] != self.owner_id:
            await interaction.response.edit_message(content="That booking has already started or is gone.", embed=None, view=None)
            return
        await _host_cancel_entry(entry, "you cancelled it")
        await interaction.response.edit_message(content=f"🗑️ Cancelled. Your {HOST_TOKEN_NAME} was given back. Use `/host` to book another game.", embed=None, view=None)

    @discord.ui.button(label="See the queue", emoji="📋", style=discord.ButtonStyle.secondary)
    async def queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=_host_queue_embed(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary)
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="👍", embed=None, view=None)


def _host_booking_embed(entry: dict) -> discord.Embed:
    emoji, name, _ = GAMBLIN_GAMES[entry["kind"]]
    pos = _host_position(entry["ts"], entry["at"], exclude=entry["id"])
    free, paid = EXTRAS.tok_counts(entry["by"])
    return discord.Embed(title=f"{HOST_TOKEN_EMOJI} Your hosted game", color=discord.Color.gold(), description=(
        f"🎮 **{emoji} {name}**\n🕒 Planned for <t:{entry['ts']}:f> (<t:{entry['ts']}:R>) · queue position **#{pos}**\n"
        f"You have {free} free + {paid} bought {HOST_TOKEN_NAME_PLURAL} left.\n\n"
        "You can only have one booking at a time. Cancel it below if you want to change the game or the time."))


@bot.tree.command(name="host", description=f"Spend a {HOST_TOKEN_NAME} to host your own Gamblin game, now or at a time you choose."[:100])
async def host_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    blocked = frozen_block(uid)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return
    existing = next((h for h in EXTRAS.hosts.values() if h["by"] == uid), None)
    if existing is not None:
        await interaction.response.send_message(embed=_host_booking_embed(existing), view=HostBookingView(uid, existing["id"]), ephemeral=True)
        return
    wiz = HostWizard(uid)
    await interaction.response.send_message(embed=wiz.current_embed(), view=wiz, ephemeral=True)


# ---- /shop -> Misc: the token is sold here (it is not a cosmetic, so it has its own small screen) -----------------------------
def _shop_misc_embed(uid: int) -> discord.Embed:
    free, paid = EXTRAS.tok_counts(uid)
    e = discord.Embed(title="🧰 Misc", color=discord.Color.gold(),
                      description=f"Useful extras. Your balance: **{pfmt(POINTS.points(uid))}**")
    e.add_field(name=f"{HOST_TOKEN_EMOJI} {HOST_TOKEN_NAME} — {pamt(HOST_TOKEN_PRICE)}", inline=False, value=(
        "Lets you host your own Gamblin game with `/host`: you pick the game and when it starts, and you earn "
        f"{pamt(HOST_REWARD_PER_PLAYER)} for every other player who joins.\n"
        f"You get **{HOST_TOKEN_FREE} free every week** (it expires on Sunday night) and **+1** for claiming a weekly quest. **Bought ones never expire.**\n"
        f"You have: **{free}** free this week + **{paid}** bought."))
    e.add_field(name=f"🤖 Auto Daily bundle — {pamt(AUTO_DAILY_PRICE)}", inline=False, value=(
        f"Bought once. When you run `/daily` it buys up to {AUTO_DAILY_TICKETS} lottery tickets, buys the bonus spin packs and spins everything "
        "(tickets and packs are paid from your balance). Turn it on in `/inventory`."
        + ("\n**You own it.**" if auto_daily_owned(uid) else "")))
    e.set_footer(text="Misc items are not cosmetics.")
    return e


async def _misc_buy(uid: int) -> str:
    if not (POINTS.ready and EXTRAS.ready):
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/shop`")
    if blocked:
        return blocked
    price = HOST_TOKEN_PRICE
    if POINTS.points(uid) < price:
        return f"🧰 A {HOST_TOKEN_NAME} costs {pfmt(price)} and you have {pfmt(POINTS.points(uid))}. Keep grinding! 💪"
    POINTS.add_balance(uid, -price)                                  # no await between the check above and this line
    try:
        await EXTRAS.tok_add_paid(uid)
    except StoreError:
        POINTS.add_balance(uid, price)
        return "I couldn't save that just now. Nothing was taken. Try again in a moment."
    EXTRAS.econ_add("out", "shop", price)
    EXTRAS.quest_progress(uid, "spend", price)
    await log_event(f"🛍️ `/shop` <@{uid}> bought a {HOST_TOKEN_NAME} for {price:,}")
    free, paid = EXTRAS.tok_counts(uid)
    return f"🎉 You bought **1 {HOST_TOKEN_NAME}** for {pfmt(price)}! You now have {free} free + {paid} bought. Use `/host` to host a game."


class ShopMiscView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.buy_btn.label = f"Buy 1 · {pamt(HOST_TOKEN_PRICE)}"[:80]
        if auto_daily_owned(owner_id):
            self.auto_btn.disabled, self.auto_btn.label = True, "Auto Daily owned"
        else:
            self.auto_btn.label = f"Auto Daily · {pamt(AUTO_DAILY_PRICE)}"[:80]

    @discord.ui.button(label="Auto Daily", emoji="🤖", style=discord.ButtonStyle.primary, row=1)
    async def auto_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = self.owner_id
        if button.label.startswith("Confirm"):                      # second press buys
            text = auto_daily_buy(uid)
            await interaction.response.edit_message(content=text, embed=_shop_misc_embed(uid), view=ShopMiscView(uid))
            return
        button.label = f"Confirm · {pamt(AUTO_DAILY_PRICE)}"[:80]
        await interaction.response.edit_message(content="🤖 Press again to buy Auto Daily.", view=self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/shop` 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Buy", emoji="🛒", style=discord.ButtonStyle.success)
    async def buy_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = self.owner_id
        if POINTS.points(uid) < HOST_TOKEN_PRICE:
            await interaction.response.send_message(f"🧰 A {HOST_TOKEN_NAME} costs {pfmt(HOST_TOKEN_PRICE)} and you have {pfmt(POINTS.points(uid))}. Keep grinding! 💪", ephemeral=True)
            return
        await interaction.response.edit_message(
            content=f"🛍️ Buy **1 {HOST_TOKEN_NAME}** for **{pfmt(HOST_TOKEN_PRICE)}**? You have {pfmt(POINTS.points(uid))}. It is used up when you host a game.",
            embed=None, view=ShopMiscConfirmView(uid))

    @discord.ui.button(label="Back", emoji="↩️", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content=None, embed=_shop_home_embed(self.owner_id), view=ShopHomeView(self.owner_id))


class ShopMiscConfirmView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=60)
        self.owner_id, self.used = owner_id, False
        self.confirm_btn.label = f"Buy ({pamt(HOST_TOKEN_PRICE)})"[:80]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/shop` 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Buy", emoji="🛒", style=discord.ButtonStyle.success)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        text = await _misc_buy(self.owner_id)
        await interaction.response.edit_message(content=text, embed=_shop_misc_embed(self.owner_id), view=ShopMiscView(self.owner_id))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="Cancelled — nothing bought. 🐾", embed=_shop_misc_embed(self.owner_id), view=ShopMiscView(self.owner_id))

