# Milo / daily_schedule.py: the daily Gamblin schedule, the midnight announcement, the daily lottery.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🗓️ DAILY GAMBLIN SCHEDULE -- N random games a day + one guaranteed game, all automatic.
#
#   DAILY_RANDOM_GAMES=3        how many random games per day (0 = none; the fixed game still happens)
#   DAILY_GAMES_START_TIME=10:50  earliest a RANDOM game may start (24h HH:MM)
#   DAILY_GAMES_END_TIME=23:45    latest a RANDOM game may start
#   DAILY_FIXED_GAME_TIME=23:00   the guaranteed game every day ("off" turns it off)
#   DAILY_GAMES_TZ=Asia/Kolkata   timezone for all of the above (default: LIMIT_RESET_TZ, i.e. IST)
#
# The schedule is generated once per day, saved to Upstash, announced in the midnight message, and
# survives restarts without being regenerated. Each game is marked started / done / missed, so none
# is announced or started twice. A game that is more than 10 minutes late (Milo was offline) is skipped.
# ---------------------------------------------------------------------------
DAILY_GAME_GAP_MIN = 25          # minimum minutes between two game START times (a game lasts roughly 10-15 minutes)
DAILY_GAME_GRACE_SECONDS = 600   # a game more than this late is skipped instead of started


def _parse_hhmm(env_name: str, default: str) -> int | None:
    raw = os.getenv(env_name, "").strip() or default
    if raw.lower() in ("off", "none", "disabled", "no") and env_name == "DAILY_FIXED_GAME_TIME":
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if m and int(m.group(1)) <= 23 and int(m.group(2)) <= 59:
        return int(m.group(1)) * 60 + int(m.group(2))
    logger.warning("Ignoring invalid %s=%r (use 24h HH:MM, e.g. %s) -- using %s.", env_name, raw, default, default)
    h, _, mi = default.partition(":")
    return int(h) * 60 + int(mi)


def _env_nonneg(name: str, default: int, maximum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return min(maximum, max(0, int(raw)))
    except ValueError:
        logger.warning("Ignoring non-numeric %s=%r (using %d)", name, raw, default)
        return default


DAILY_RANDOM_GAMES = _env_nonneg("DAILY_RANDOM_GAMES", 3, 8)
DAILY_START_MIN = _parse_hhmm("DAILY_GAMES_START_TIME", "10:50")
DAILY_END_MIN = _parse_hhmm("DAILY_GAMES_END_TIME", "23:45")
DAILY_FIXED_MIN = _parse_hhmm("DAILY_FIXED_GAME_TIME", "23:00")
if DAILY_END_MIN < DAILY_START_MIN:
    logger.warning("DAILY_GAMES_END_TIME is before DAILY_GAMES_START_TIME -- using 10:50 to 23:45.")
    DAILY_START_MIN, DAILY_END_MIN = 10 * 60 + 50, 23 * 60 + 45


def _load_games_tz():
    name = os.getenv("DAILY_GAMES_TZ", "").strip()
    if not name:
        return _LIMIT_TZ
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        logger.warning("Unknown DAILY_GAMES_TZ=%r -- using %s instead.", name, LIMIT_RESET_TZ)
        return _LIMIT_TZ


_GAMES_TZ = _load_games_tz()


def _games_day(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time(), _GAMES_TZ).strftime("%Y-%m-%d")


def _games_hhmm(ts: int) -> str:
    return datetime.fromtimestamp(ts, _GAMES_TZ).strftime("%H:%M")


def _build_daily_schedule(day: str, now: float, rng: random.Random | None = None, bag: list | None = None) -> dict:
    """Pick today's games. Random games land on 5-minute marks inside the window, at least DAILY_GAME_GAP_MIN
    apart from each other and from the fixed game; the fixed game is added on top of the random count."""
    rng = rng or random
    midnight = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_GAMES_TZ)

    def ts_of(minute: int) -> int:
        return int((midnight + timedelta(minutes=minute)).timestamp())

    fixed_ts = ts_of(DAILY_FIXED_MIN) if DAILY_FIXED_MIN is not None else None
    picked: list[int] = []                                        # minutes of the random games
    candidates = [m for m in range(DAILY_START_MIN, DAILY_END_MIN + 1, 5)
                  if ts_of(m) > now + 120                          # generating late in the day: only the future is on offer
                  and (DAILY_FIXED_MIN is None or abs(m - DAILY_FIXED_MIN) >= DAILY_GAME_GAP_MIN)]
    rng.shuffle(candidates)
    for m in candidates:
        if len(picked) >= DAILY_RANDOM_GAMES:
            break
        if all(abs(m - p) >= DAILY_GAME_GAP_MIN for p in picked):
            picked.append(m)
    entries = [{"ts": ts_of(m), "fixed": False} for m in picked]
    if fixed_ts is not None and fixed_ts > now - DAILY_GAME_GRACE_SECONDS:
        entries.append({"ts": fixed_ts, "fixed": True})
    entries.sort(key=lambda e: e["ts"])
    keys, prev = list(GAMBLIN_GAMES), None
    bag = [k for k in (bag or []) if k in keys]                   # games still waiting for their turn (carried from day to day)
    used: set[str] = set()                                        # games already on today's list
    games = []
    for e in entries:
        ready = [k for k in bag if k not in used]
        if not ready:                                             # everyone had a turn: a new round (no repeat within the day)
            bag += [k for k in keys if k not in bag]
            ready = [k for k in bag if k not in used] or [k for k in keys if k != prev] or keys
        kind = rng.choice(ready)
        if kind in bag:
            bag.remove(kind)
        used.add(kind)
        prev = kind
        games.append({"id": f"{day}:{_games_hhmm(e['ts']).replace(':', '')}", "ts": e["ts"], "kind": kind,
                      "fixed": e["fixed"], "status": "pending"})
    return {"day": day, "games": games, "created": int(now), "bag": bag}


def _daily_lines(only_pending: bool = False) -> list[str]:
    lines = []
    for g in sorted(EXTRAS.daily.get("games", []), key=lambda x: x["ts"]):
        if g.get("kind") not in GAMBLIN_GAMES:
            continue
        status = g.get("status", "pending")
        if only_pending and status != "pending":
            continue
        emoji, name, _ = GAMBLIN_GAMES[g["kind"]]
        mark = {"done": " · ✅ played", "missed": " · ⏭️ skipped", "started": " · ▶️ live"}.get(status, "")
        tag = " · daily game" if g.get("fixed") else ""
        lines.append(f"{emoji} **{name}** — <t:{g['ts']}:t> (<t:{g['ts']}:R>){tag}{mark}")
    return lines


def _daily_schedule_field(embed: discord.Embed) -> None:
    """Add 'Today's Gamblin games' to an announcement embed (does nothing if there's no schedule)."""
    lines = _daily_lines()
    if lines:
        embed.add_field(name="🗓️ Today's Gamblin games", value="\n".join(lines)[:1024], inline=False)


async def _post_daily_schedule_embed() -> None:
    """Post the schedule in the Gamblin channel (no ping)."""
    lines = _daily_lines()
    channel = await _gamblin_channel()
    if not lines or channel is None:
        return
    embed = discord.Embed(title="🗓️ Today's Gamblin games", description="\n".join(lines)[:4000], color=discord.Color.gold())
    embed.set_footer(text=f"Times shown in your own timezone · scheduled in {_GAMES_TZ}")

    async def send() -> None:
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    await _retry_discord(send, "the daily game schedule post")


async def _announce_next_game() -> None:
    """After a game ends: say which game is next (relative timestamp, NO @everyone)."""
    now = time.time()
    nxt = next((g for g in sorted(EXTRAS.daily.get("games", []), key=lambda x: x["ts"])
                if g.get("status") == "pending" and g["ts"] > now and g.get("kind") in GAMBLIN_GAMES), None)
    if nxt is None:
        return
    channel = await _gamblin_channel()
    if channel is None:
        return
    emoji, name, _ = GAMBLIN_GAMES[nxt["kind"]]

    async def send() -> None:
        await channel.send(f"⏭️ The next game is **{emoji} {name}**, starting <t:{nxt['ts']}:R> (<t:{nxt['ts']}:t>).",
                           allowed_mentions=discord.AllowedMentions.none())
    await _retry_discord(send, "the next-game announcement")


async def _after_daily_game(gid: str) -> None:
    g = next((x for x in EXTRAS.daily.get("games", []) if x.get("id") == gid), None)
    if g is None or g.get("status") == "done":
        return                                    # already handled: never announce the same follow-up twice
    g["status"] = "done"
    await EXTRAS.save_daily()
    await _announce_next_game()


def _daily_game_ended(session, gid: str) -> None:
    """Done-callback of a scheduled game's task (sync). Skips the follow-up when Milo itself is shutting down."""
    if getattr(session, "shutting_down", False):
        return
    try:
        task = asyncio.get_running_loop().create_task(_after_daily_game(gid))
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _run_due_daily() -> None:
    if not EXTRAS.daily.get("games"):
        return
    now = time.time()
    missed_any = False
    for g in sorted(EXTRAS.daily["games"], key=lambda x: x["ts"]):
        if g.get("status") != "pending" or g["ts"] > now:
            continue
        kind = g.get("kind")
        if kind not in GAMBLIN_GAMES or now - g["ts"] > DAILY_GAME_GRACE_SECONDS:
            g["status"] = "missed"
            await EXTRAS.save_daily()
            missed_any = True
            await log_event(f"🗓️ Daily game {GAMBLIN_GAMES.get(kind, ('', str(kind)))[1]} (<t:{g['ts']}:t>) was skipped — "
                            "Milo was offline, or another game kept the table busy for too long.")
            continue
        if GAMBLIN is not None:
            continue                                         # another game is on: wait (up to the grace time)
        g["status"] = "started"                              # mark + save BEFORE starting, so a restart can't start it twice
        await EXTRAS.save_daily()
        channel, err = await _start_gamblin(kind, bot.user.id if bot.user else 0, daily_id=g["id"])
        if err:
            g["status"] = "pending"
            await EXTRAS.save_daily()
            if not g.get("err"):
                g["err"] = True
                await log_event(f"🗓️ Daily {GAMBLIN_GAMES[kind][1]} couldn't start yet: {err} (I'll keep trying for 10 minutes).")
        break                                                # one game at a time
    if missed_any and GAMBLIN is None:
        await _announce_next_game()


async def _daily_games_loop() -> None:
    """Background task (started ONCE in setup_hook): generates the day's schedule and starts games on time."""
    await bot.wait_until_ready()
    while not (POINTS.ready and EXTRAS.ready):
        await asyncio.sleep(5)
    while True:
        try:
            await EXTRAS.ensure_daily()
            await _run_due_daily()
        except Exception:
            logger.exception("Daily games scheduler tick failed")
        await asyncio.sleep(15)


# ---------------------------------------------------------------------------
# 🌅 Midnight announcement -- "everything has reset!" in your #general
#
# At 12:00 AM (LIMIT_RESET_TZ, default IST -- the same moment the daily limits
# reset) Milo posts one embed with an @everyone ping. Off unless
# RESET_ANNOUNCE_CHANNEL_ID is set. Memory only: costs 0 Upstash commands.
# ---------------------------------------------------------------------------
_raw_reset_channel = os.getenv("RESET_ANNOUNCE_CHANNEL_ID", "").strip()
RESET_ANNOUNCE_CHANNEL_ID = int(_raw_reset_channel) if _raw_reset_channel.isdigit() else None


def _reset_announce_embed() -> discord.Embed:
    ask = "🤖 `/ask` — your daily limits are fresh again"
    if THINK_TIERS:
        ask += ": " + " · ".join(f"{t.emoji} {t.label} ×{t.user_daily}" for t in THINK_TIERS)
    lines = [
        f"🎁 `/daily` — claim your free {PTS_NAME} and keep your streak going 🔥",
        f"🎰 `/slots` — your **{_free_spins()} free spins** are back (bonus packs too)",
        "📜 `/quest` — fresh daily quests are ready (and your weekly ones are still going)",
        "🎟️ `/lottery` — a new draw is open: buy tickets, one winner takes the whole pot",
        ask,
        f"💸 `/pay` — your {pamt(PAY_DAILY_CAP)} sending limit is back",
    ]
    embed = discord.Embed(title="🌅 New day — everything has reset!", description="\n".join(lines), color=discord.Color.gold())
    winners = POINTS.jackpot_winners(_day_before(_day_info()[0]))
    if winners:
        names = " ".join(f"<@{u}>" + (f" ×{n}" if n > 1 else "") for u, n in sorted(winners.items(), key=lambda kv: (-kv[1], kv[0]))[:25])
        embed.add_field(name="💥 Yesterday's 777 winners", value=f"{names}\nCongratulations! 🎉", inline=False)
    _daily_schedule_field(embed)
    embed.set_footer(text=f"Limits reset every day at 12:00 AM ({LIMIT_RESET_TZ})")
    return embed


async def _post_reset_announcement() -> None:
    try:
        await EXTRAS.ensure_daily()                      # the new day's schedule must exist before it is announced
    except Exception:
        logger.exception("Couldn't prepare the daily Gamblin schedule")

    async def send() -> None:
        channel = bot.get_channel(RESET_ANNOUNCE_CHANNEL_ID) or await bot.fetch_channel(RESET_ANNOUNCE_CHANNEL_ID)
        await channel.send(
            content="@everyone", embed=_reset_announce_embed(),
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )
    if await _retry_discord(send, "the midnight announcement"):
        await log_event("📣 Midnight reset announcement posted.")
        if GAMBLIN_CHANNEL_ID and GAMBLIN_CHANNEL_ID not in (RESET_ANNOUNCE_CHANNEL_ID, LOTTERY_CHANNEL_ID):
            await _post_daily_schedule_embed()           # the Gamblin channel gets the schedule too (no ping)
    else:
        await log_event("⚠️ I couldn't post the midnight reset announcement — check my permissions in that channel "
                        "(or Discord was blocking this host; see the Render logs).")


async def _daily_reset_announcer() -> None:
    """Background task: posts the moment the day changes. If Milo was offline at
    midnight (a redeploy right then) that day's announcement is simply skipped."""
    await bot.wait_until_ready()
    last = _day_info()[0]
    while True:
        day, secs = _day_info()
        if day != last:
            last = day
            await _post_reset_announcement()
            continue
        await asyncio.sleep(max(0.5, min(secs, 30)))      # wakes right at midnight, not up to a minute late


# ---------------------------------------------------------------------------
# 🎟️ DAILY LOTTERY -- /lottery  (a raffle: everybody buys tickets, ONE winner takes the whole pot)
#
# Every ticket is one entry in tonight's draw (12:00 AM, LIMIT_RESET_TZ). The pot is every ticket sold
# (tickets x LOTTERY_TICKET_COST) plus anything rolled over from earlier draws. One ticket is drawn at
# random, so more tickets = better odds. To keep it a gamble, 2 or 3 EMPTY tickets are mixed into every
# draw; if one of them comes up, nobody wins and the pot rolls over to tomorrow. That chance is capped
# (LOTTERY_NOWIN_MAX_PERCENT, default 15%), so it stays rare. With fewer than LOTTERY_MIN_PLAYERS players
# there is no draw and everybody is refunded. Tickets + the pot are saved to the database; if Milo is
# offline at midnight the draw happens when it comes back. Prizes move balances only (not the leaderboard).
# ---------------------------------------------------------------------------
LOTTERY_EMPTY_TICKETS = (2, 3)                               # how many empty tickets are mixed in (picked at random per draw)
LOTTERY_NOWIN_MAX = min(50, max(0, _env_int("LOTTERY_NOWIN_MAX_PERCENT", 15))) / 100
LOTTERY_MIN_PLAYERS = max(1, _env_int("LOTTERY_MIN_PLAYERS", 2))


LOTTERY_PITY_MAX = max(0, min(10, _env_int("LOTTERY_PITY_MAX", 3)))   # most bonus entries for a losing run (0 = off)


def _lottery_pity(uid: int, bought: int) -> int:
    """Free extra entries: one per draw lost in a row, never more than the tickets bought tonight or LOTTERY_PITY_MAX."""
    return min((EXTRAS.buffs.get(uid) or {}).get("lp", 0), LOTTERY_PITY_MAX, bought)


def _lottery_pot(day: str) -> int:
    return POINTS.tickets_sold(day) * LOTTERY_COST + POINTS.lottery["carry"]


def _lottery_nowin_chance(sold: int, ghosts: float = sum(LOTTERY_EMPTY_TICKETS) / len(LOTTERY_EMPTY_TICKETS)) -> float:
    """Chance that an EMPTY ticket comes up (so nobody wins), for a draw with `sold` real tickets."""
    return min(LOTTERY_NOWIN_MAX, ghosts / (sold + ghosts)) if sold else 0.0


def _lottery_embed(uid: int) -> discord.Embed:
    day = _day_info()[0]
    sold, players = POINTS.tickets_sold(day), len(POINTS.tickets.get(day, {}))
    mine = POINTS.ticket_count(uid, day)
    e = discord.Embed(
        title="🎟️ Daily Lottery", color=discord.Color.gold(),
        description=(
            f"Buy tickets — **one winner takes the whole pot**. More tickets, better chance.\n"
            f"The draw is every night at 12:00 AM ({LIMIT_RESET_TZ}). A ticket costs {pfmt(LOTTERY_COST)} · "
            f"up to **{LOTTERY_MAX_TICKETS}** per person per draw.\n"
            f"A few empty tickets are mixed in, so now and then nobody wins and the pot rolls over."
        ))
    e.add_field(name="💰 Pot right now", value=f"**{pfmt(_lottery_pot(day))}**" + (f"\n({pamt(POINTS.lottery['carry'])} rolled over)" if POINTS.lottery["carry"] else ""))
    if EXTRAS.event_bonus("lottery"):
        e.add_field(name="🎉 Bonus event", value=f"**+{pfmt(EXTRAS.event_bonus('lottery'))}** is added to the pot at the draw", inline=False)
    e.add_field(name="🎫 Tickets sold", value=f"**{sold:,}** from {players} player{'s' if players != 1 else ''}")
    bonus_mine = _lottery_pity(uid, mine)
    entries = sold + sum(_lottery_pity(u, len(v)) for u, v in POINTS.tickets.get(day, {}).items())
    chance = ((mine + bonus_mine) / entries) * (1 - _lottery_nowin_chance(sold)) if sold else 0.0
    e.add_field(name=f"Your tickets ({mine}/{LOTTERY_MAX_TICKETS})", inline=False,
                value=(f"You hold **{mine}** — about **{chance * 100:.0f}%** to win tonight's pot." if mine else "You have none yet — grab one below!")
                + (f"\n🍀 Includes **+{bonus_mine}** pity entr{'y' if bonus_mine == 1 else 'ies'}." if bonus_mine else ""))
    if LOTTERY_PITY_MAX:
        e.add_field(name="🍀 Pity entries", inline=False,
                    value=f"Each draw you lose adds 1 free entry next time (max {LOTTERY_PITY_MAX}, never more than you buy). Winning resets it.")
    if players < LOTTERY_MIN_PLAYERS:
        e.add_field(name="Heads up", inline=False, value=f"It takes at least {LOTTERY_MIN_PLAYERS} players to run the draw. With fewer, everyone is refunded.")
    last = POINTS.lottery.get("last")
    if isinstance(last, dict) and last.get("kind"):
        if last["kind"] == "win":
            text = f"<@{last['winner']}> won **{pfmt(last['pot'])}** ({last['tickets']:,} tickets, {last['players']} players)"
        elif last["kind"] == "nowin":
            text = f"An empty ticket came up — nobody won, the pot rolled over to **{pfmt(last['carry'])}**"
        else:
            text = "Not enough players — everyone was refunded"
        e.add_field(name=f"Last draw ({last['day']})", value=text, inline=False)
    e.set_footer(text=f"Prizes never count for the leaderboard · {pamt(LOTTERY_COST)} per ticket")
    return e


def _lottery_max_qty(uid: int) -> int:
    day = _day_info()[0]
    return max(0, min(LOTTERY_MAX_TICKETS - POINTS.ticket_count(uid, day), POINTS.points(uid) // LOTTERY_COST))


def _lottery_buy_error(uid: int, qty: int = 1) -> str | None:
    if not POINTS.ready:
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/lottery`")
    if blocked:
        return blocked
    mine = POINTS.ticket_count(uid, _day_info()[0])
    if mine >= LOTTERY_MAX_TICKETS:
        return f"🎟️ You already have {LOTTERY_MAX_TICKETS} tickets for tonight's draw — good luck!"
    if mine + qty > LOTTERY_MAX_TICKETS:
        return f"🎟️ You can only hold {LOTTERY_MAX_TICKETS} tickets per draw (you have {mine})."
    if POINTS.points(uid) < LOTTERY_COST * qty:
        return f"🎟️ {qty} ticket{'s' if qty != 1 else ''} cost{'' if qty != 1 else 's'} {pfmt(LOTTERY_COST * qty)} and you have {pamt(POINTS.points(uid))}."
    return None


def _lottery_buy(uid: int, qty: int) -> None:
    """Take the money and record the tickets. Instant memory work (no awaits), saved with the next autosave."""
    day = _day_info()[0]
    for _ in range(qty):
        POINTS.buy_ticket(uid, day, (0, 0, 0), LOTTERY_COST, 0)         # a ticket is just an entry; (0,0,0) keeps the saved format


class LotteryMenuView(discord.ui.View):
    """Buy 1 / 5 / max tickets. Re-checked at click time; the panel refreshes after every buy."""

    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        room = _lottery_max_qty(owner_id)
        sizes = [q for q in (1, 5) if q <= room]
        if room >= 2 and room not in sizes:
            sizes.append(room)
        for q in sizes:
            b = discord.ui.Button(label=(f"Buy max ({q})" if q == room and q not in (1, 5) else f"Buy {q}"), emoji="🎟️",
                                  style=discord.ButtonStyle.success if q == 1 else discord.ButtonStyle.primary)
            b.callback = self._buyer(q)
            self.add_item(b)
        if not sizes:
            self.add_item(discord.ui.Button(label="No more tickets to buy", disabled=True, style=discord.ButtonStyle.secondary))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/lottery` 🐾", ephemeral=True)
            return False
        return True

    def _buyer(self, qty: int):
        async def callback(interaction: discord.Interaction) -> None:
            err = _lottery_buy_error(self.owner_id, qty)
            if err:
                await interaction.response.send_message(err, ephemeral=True)
                return
            _lottery_buy(self.owner_id, qty)
            await interaction.response.edit_message(
                content=f"✅ Bought **{qty}** ticket{'s' if qty != 1 else ''} (−{pfmt(LOTTERY_COST * qty)}). Good luck! 🍀",
                embed=_lottery_embed(self.owner_id), view=LotteryMenuView(self.owner_id))
            await _send_chores(interaction, "lottery")
        return callback


@bot.tree.command(name="lottery", description="Daily lottery — buy tickets, one winner takes the whole pot at midnight!")
async def lottery_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    await interaction.response.send_message(
        embed=_lottery_embed(interaction.user.id), view=LotteryMenuView(interaction.user.id), ephemeral=True,
    )


def _lottery_draw(day: str, rng: random.Random | None = None) -> dict | None:
    """Draw one day's raffle and pay the winner. Instant memory work.
    Returns the result, or None if there was nothing to draw (or it was already drawn)."""
    rng = rng or random
    state = POINTS.lottery
    if state["drawn"] >= day:
        return None
    tickets = {u: len(v) for u, v in POINTS.tickets.get(day, {}).items() if v}
    total = sum(tickets.values())
    if total == 0:
        POINTS.finish_lottery(day, state["carry"], None)
        return None
    carry = state["carry"]
    base = {"day": day, "tickets": total, "players": len(tickets), "winner": 0, "winner_tickets": 0, "ghosts": 0}
    if len(tickets) < LOTTERY_MIN_PLAYERS:                                 # not enough people: give everything back
        for uid, n in tickets.items():
            POINTS.add_balance(uid, n * LOTTERY_COST)
            EXTRAS.econ_add("in", "lottery", n * LOTTERY_COST)
        result = dict(base, kind="refund", pot=0, carry=carry)
    else:
        ghosts = rng.choice(LOTTERY_EMPTY_TICKETS)
        bonus = EXTRAS.event_bonus("lottery")                              # a running bonus event adds this to the pot (a refund night adds nothing)
        pot = total * LOTTERY_COST + carry + bonus
        base["bonus"] = bonus
        if rng.random() < min(LOTTERY_NOWIN_MAX, ghosts / (total + ghosts)):   # an empty ticket came up: nobody wins
            carry = pot
            result = dict(base, kind="nowin", pot=pot, carry=carry, ghosts=ghosts)
        else:
            weights = {u: n + _lottery_pity(u, n) for u, n in tickets.items()}
            pick = rng.randrange(sum(weights.values()))                    # one entry, every entry equally likely
            winner = 0
            for uid, n in sorted(weights.items()):
                if pick < n:
                    winner = uid
                    break
                pick -= n
            POINTS.add_balance(winner, pot)
            EXTRAS.econ_add("in", "lottery", pot - bonus)                   # what the pot held from tickets and roll-overs
            EXTRAS.econ_add("in", "bonus", bonus)                           # what a bonus event added tonight
            carry = LOTTERY_SEED
            result = dict(base, kind="win", pot=pot, carry=carry, winner=winner, winner_tickets=tickets[winner], ghosts=ghosts)
    if result["kind"] != "refund" and EXTRAS.ready:                        # (never write over records that have not loaded) pity: losers gain one, the winner starts over
        for uid in tickets:
            lost = 0 if uid == result["winner"] else min(LOTTERY_PITY_MAX, buff_rec(uid)["lp"] + 1)
            buff_rec(uid)["lp"] = lost
            buff_changed(uid)
    POINTS.finish_lottery(day, carry, result)
    POINTS.tickets.pop(day, None)
    return result


def _lottery_result_embed(r: dict) -> discord.Embed:
    e = discord.Embed(title=f"🎟️ Lottery draw — {r['day']}", color=discord.Color.gold())
    lines = [f"{r['tickets']:,} ticket{'s' if r['tickets'] != 1 else ''} from {r['players']} player{'s' if r['players'] != 1 else ''} went into the draw."]
    if r.get("bonus"):
        lines.append(f"🎉 A bonus event added **{pfmt(r['bonus'])}** to the pot.")
    if r["kind"] == "win":
        lines.append(f"\n🏆 <@{r['winner']}> won the whole pot: **{pfmt(r['pot'])}** 🎉")
        lines.append(f"They held {r['winner_tickets']} of {r['tickets']} tickets.")
    elif r["kind"] == "nowin":
        lines.append(f"\n🫥 An **empty ticket** came up — nobody wins tonight!\nThe pot rolls over: **{pfmt(r['carry'])}** is up for grabs tomorrow.")
    else:
        lines.append(f"\nNot enough players (at least {LOTTERY_MIN_PLAYERS} needed), so everybody got their {PTS_NAME} back.")
    lines.append("\nNew tickets are on sale now — `/lottery`!")
    e.description = "\n".join(lines)
    return e


async def _post_lottery_result(r: dict) -> None:
    try:
        await EXTRAS.ensure_daily()
    except Exception:
        logger.exception("Couldn't prepare the daily Gamblin schedule")
    embed = _lottery_result_embed(r)
    _daily_schedule_field(embed)
    channel_id = LOTTERY_CHANNEL_ID or RESET_ANNOUNCE_CHANNEL_ID
    if channel_id:
        async def send() -> None:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        await _retry_discord(send, "the lottery result post")
    await log_event(f"🎟️ Lottery {r['day']}: {r['kind']} — {r['tickets']} tickets, {r['players']} players, pot {pamt(r['pot'])}"
                    + (f", winner <@{r['winner']}>" if r["kind"] == "win" else "") + f", rollover now {pamt(r['carry'])}.")


async def _lottery_settle(day: str) -> None:
    result = _lottery_draw(day)
    if result is None:
        return
    await POINTS.flush("lottery draw")          # prizes + the new pot are saved right away
    await _post_lottery_result(result)


async def _lottery_loop() -> None:
    """Background task: draws at the daily reset, and catches up on any day that was
    missed because Milo was offline at midnight."""
    await bot.wait_until_ready()
    while not POINTS.ready:
        await asyncio.sleep(5)
    today = _day_info()[0]
    for old_day in sorted(d for d in POINTS.tickets if d < today):
        await _lottery_settle(old_day)
    last = today
    while True:
        day, secs = _day_info()
        if day != last:
            ended, last = last, day
            await _lottery_settle(ended)
            continue
        await asyncio.sleep(max(0.5, min(secs, 30)))

