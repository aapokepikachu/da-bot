# Milo / events.py: Present Drops, bonus events, ?economy, ?status.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🎁 PRESENT DROP: a manager-started, time-limited event. Everyone can grab the same gift once, as many people as
# want, until the time is up; then the button is disabled automatically. One mechanism for every occasion: the
# theme only changes the emoji, title and colour (Christmas, New Year, birthday ...).
# ---------------------------------------------------------------------------
PRESENT_MAX_AMOUNT = _env_int("PRESENT_MAX_AMOUNT", 100_000)       # most points one person can get from one drop (a typo guard)
PRESENT_MAX_MINUTES = _env_int("PRESENT_MAX_MINUTES", 120)         # longest a drop can run
PRESENT_MAX_ACTIVE = 3                                              # drops running at the same time
PD_PREFIX = "pd:"
PRESENT_THEMES: dict[str, tuple[str, str, str, int]] = {            # key -> (emoji, title, button text, side colour)
    "gift": ("🎁", "Present Drop", "Claim my present", 0xF1C40F),
    "christmas": ("🎄", "Christmas Present Drop", "Open my Christmas present", 0x2ECC71),
    "newyear": ("🎆", "New Year Present Drop", "Grab my New Year gift", 0x9B59B6),
    "birthday": ("🎂", "Birthday Present Drop", "Claim my birthday gift", 0xE91E63),
    "halloween": ("🎃", "Halloween Treat Drop", "Grab my treat", 0xE67E22),
    "valentine": ("💝", "Valentine's Drop", "Claim my gift", 0xFF5C8A),
    "easter": ("🐣", "Easter Egg Drop", "Grab my egg", 0x1ABC9C),
    "party": ("🎉", "Party Drop", "Join the party", 0x3498DB),
}
_drop_tasks: dict[str, asyncio.Task] = {}


# ---------------------------------------------------------------------------
# 🎉 BONUS EVENTS: a manager starts extra rewards (and stops them, or lets a timer stop them). One common mechanism
# for every occasion: an event is a name + a set of bonuses + an optional end time. To add a NEW kind of bonus,
# add it to BONUS_KINDS and call EXTRAS.event_bonus("<kind>") wherever it should apply.
# ---------------------------------------------------------------------------
BONUS_KINDS: dict[str, tuple[str, str, int]] = {       # kind -> (emoji, what it adds, the most one event may add)
    "daily": ("🎁", "on every /daily", 10_000),
    "slots": ("🎰", "free /slots spins a day", 500),
    "lottery": ("🎟️", "added to every lottery pot", 100_000),
}
BONUS_MAX_ACTIVE = 3
BONUS_MAX_DAYS = 30
BONUS_MAX_AHEAD_DAYS = 60                                          # how far ahead a bonus event can be scheduled
_bonus_tasks: dict[str, asyncio.Task] = {}


def _bonus_lines(event: dict) -> list[str]:
    out = []
    for kind, n in event["b"].items():
        emoji, what, _ = BONUS_KINDS[kind]
        out.append(f"{emoji} **+{n:,}** {what}" if kind == "slots" else f"{emoji} **+{pfmt(n)}** {what}")
    return out


def _bonus_embed(event: dict, ended: bool = False) -> discord.Embed:
    if ended:
        return discord.Embed(title=f"🎉 {event['n']} — ended", color=discord.Color.light_grey(),
                             description="The bonuses are over. Thanks for playing! 🐾\n" + "\n".join(_bonus_lines(event)))
    when = f"Ends <t:{event['end']}:R> (<t:{event['end']}:f>)" if event["end"] else "Until a manager stops it"
    e = discord.Embed(title=f"🎉 {event['n']}", color=discord.Color.gold(),
                      description="Extra rewards are **on**. They apply automatically, nothing to claim!\n\n" + "\n".join(_bonus_lines(event)) + f"\n\n⏰ {when}")
    e.set_footer(text="Bonus event")
    return e


async def _end_bonus(event_id: str) -> dict | None:
    """Stop an event for good: the bonuses stop applying, its message says it ended and it is wiped from the database."""
    _bonus_tasks.pop(event_id, None)
    done = await EXTRAS.bonus_finish(event_id)
    if done is None:
        return None
    if done["msg"]:
        msg = await _drop_message({"ch": done["ch"], "msg": done["msg"]})
        if msg is not None:
            try:
                await msg.edit(content=None, embed=_bonus_embed(done, ended=True))
            except discord.HTTPException:
                logger.warning("Couldn't update the ended bonus message %s", done["msg"])
    await log_event(f"🎉 Bonus event `{event_id}` ({done['n']}) ended.")
    return done


async def _bonus_announce(event_id: str, event: dict) -> None:
    """A scheduled bonus event has started: post its announcement now (it was saved with the channel, the ping flag and `silent`)."""
    ch = await _sg_channel(event["ch"])
    if ch is None:
        await log_event(f"⚠️ Bonus event `{event_id}` started but I couldn't reach its channel to announce it.")
        return
    try:
        sent = await ch.send("@everyone" if event.get("p") else None, embed=_bonus_embed(event), allowed_mentions=discord.AllowedMentions(everyone=bool(event.get("p"))))
    except discord.HTTPException:
        await log_event(f"⚠️ Bonus event `{event_id}` started but posting its announcement failed.")
        return
    event["msg"] = sent.id
    await EXTRAS.bonus_create(event_id, event)
    await log_event(f"🎉 Scheduled bonus event `{event_id}` ({event['n']}) has started.")


async def _bonus_timer(event_id: str) -> None:
    try:
        event = EXTRAS.bonus_events.get(event_id)
        if event is not None and event.get("s"):                                # scheduled: wait for the start, then announce it
            await asyncio.sleep(max(0, event["s"] - time.time()))
            event = EXTRAS.bonus_events.get(event_id)
            if event is not None and not event["msg"] and not event.get("sil"):
                await _bonus_announce(event_id, event)
        if event is None or not event["end"]:
            return                                                              # stopped before it started / runs until a manager stops it
        await asyncio.sleep(max(0, event["end"] - time.time()))
        await _end_bonus(event_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Bonus event timer %s failed", event_id)


def _start_bonus_timer(event_id: str) -> None:
    task = asyncio.create_task(_bonus_timer(event_id))
    _bonus_tasks[event_id] = task
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _free_spins() -> int:
    """Free /slots spins per person today: the normal number plus any running bonus event."""
    return SLOTS_FREE_SPINS + EXTRAS.event_bonus("slots")


def _daily_reward_now(streak: int) -> int:
    """What /daily pays right now: the normal reward plus any running bonus event."""
    return _daily_reward(streak) + EXTRAS.event_bonus("daily")


def _drop_embed(drop: dict, closed: bool = False, count: int = 0) -> discord.Embed:
    emoji, title, _, color = PRESENT_THEMES.get(drop["theme"], PRESENT_THEMES["gift"])
    text = (drop["text"] + "\n\n") if drop["text"] else ""
    if closed:
        e = discord.Embed(title=f"{emoji} {title} — closed", color=discord.Color.light_grey(),
                          description=f"{text}**{count}** {'person' if count == 1 else 'people'} grabbed **{pfmt(drop['amt'])}** each — "
                                      f"**{pfmt(drop['amt'] * count)}** given out in total. See you at the next one! 🐾")
        return e
    e = discord.Embed(title=f"{emoji} {title}", color=discord.Color(color),
                      description=f"{text}Everybody can grab **{pfmt(drop['amt'])}** — one each, no matter how many of you there are!\n"
                                  f"⏰ Ends <t:{drop['end']}:R> (<t:{drop['end']}:t>)")
    e.set_footer(text="Press the button below · one claim per person")
    return e


def _drop_view(drop_id: str, theme: str, seconds: int, disabled: bool = False) -> discord.ui.View:
    emoji, _, label, _ = PRESENT_THEMES.get(theme, PRESENT_THEMES["gift"])
    view = discord.ui.View(timeout=max(60, seconds + 120))              # no callbacks: the raw on_interaction listener handles it
    view.add_item(discord.ui.Button(label="Closed" if disabled else label, emoji=emoji, custom_id=PD_PREFIX + drop_id,
                                    style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.success, disabled=disabled))
    return view


async def _drop_message(drop: dict) -> discord.Message | None:
    try:
        channel = bot.get_channel(drop["ch"]) or await bot.fetch_channel(drop["ch"])
        return await channel.fetch_message(drop["msg"])
    except Exception:                      # the drop must still close even if its message can't be reached (deleted, no access ...)
        logger.warning("Couldn't reach the message of Present Drop %s", drop.get("msg"))
        return None


async def _end_drop(drop_id: str) -> dict | None:
    """Close a drop (timer ran out, or a manager ended it): no more claims, the button gets disabled, the result is shown."""
    _drop_tasks.pop(drop_id, None)
    done = await EXTRAS.drop_finish(drop_id)
    if done is None:
        return None
    msg = await _drop_message(done)
    if msg is not None:
        try:
            await msg.edit(content=None, embed=_drop_embed(done, closed=True, count=done["count"]), view=_drop_view(drop_id, done["theme"], 0, disabled=True))
        except discord.HTTPException:
            logger.warning("Couldn't update the closed Present Drop message %s", done["msg"])
    await log_event(f"🎁 Present Drop `{drop_id}` closed: {done['count']} claimed {done['amt']:,} each ({done['amt'] * done['count']:,} total).")
    return done


async def _drop_timer(drop_id: str) -> None:
    try:
        drop = EXTRAS.drops.get(drop_id)
        if drop is not None:
            await asyncio.sleep(max(0, drop["end"] - time.time()))
        await _end_drop(drop_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Present Drop timer %s failed", drop_id)


def _start_drop_timer(drop_id: str) -> None:
    task = asyncio.create_task(_drop_timer(drop_id))
    _drop_tasks[drop_id] = task
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _restart_timers() -> None:
    """Start the timer of every Present Drop, bonus event (running or scheduled) and surprise that has none: after a restart, and after a ?restore.
    (Hosted games and meetings need none: their background loops read the saved state every few seconds.)"""
    for drop_id in list(EXTRAS.drops):
        if drop_id not in _drop_tasks:
            _start_drop_timer(drop_id)
    for event_id, event in list(EXTRAS.bonus_events.items()):
        if (event["end"] or event.get("s")) and event_id not in _bonus_tasks:
            _start_bonus_timer(event_id)
    _sg_ensure_task()


async def _resume_timers() -> None:
    """After a restart: wait for the database, then carry on everything that was running (and close what ran out while Milo was off)."""
    await bot.wait_until_ready()
    while not EXTRAS.ready:
        await asyncio.sleep(2)
    _restart_timers()


async def handle_pd_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    if not (POINTS.ready and EXTRAS.ready):
        await say(_POINTS_UNAVAILABLE)
        return
    uid = interaction.user.id
    blocked = frozen_block(uid)
    if blocked:
        await say(blocked)
        return
    status, drop = await EXTRAS.drop_claim(custom_id[len(PD_PREFIX):], uid)
    if status == "ok":
        await say(f"{PRESENT_THEMES.get(drop['theme'], PRESENT_THEMES['gift'])[0]} You grabbed **+{pfmt(drop['amt'])}**! Balance: {pamt(POINTS.points(uid))} 🐾")
    elif status == "used":
        await say("You already grabbed this one! 🐾")
    elif status == "over":
        await say("⏰ This drop is over. Catch the next one! 🐾")
    else:
        await say("I couldn't record that just now. Please try again in a moment.")


# ---------------------------------------------------------------------------
# 📊 ?economy (where the points come from and go) and 🩺 ?status (is Milo healthy?)
# ---------------------------------------------------------------------------
def _week_code(day: str) -> int:
    """'2026-12-21' -> 202652 (year*100 + ISO week): a number, so the ledger can keep it."""
    year, week, _ = date.fromisoformat(day).isocalendar()
    return year * 100 + week


def _economy_embed(weekly: bool = False) -> discord.Embed:
    """The economy report. weekly=True is the report Milo posts every Monday: the 7 full days before today (today is not over yet)."""
    today = _day_info()[0]
    days7 = [_days_ago(today, i) for i in (range(1, 8) if weekly else range(7))]
    win = "last week" if weekly else "7d"
    balances = [b for b in POINTS.balance.values() if b > 0]
    total = sum(balances)
    e = discord.Embed(title="📊 Weekly economy report" if weekly else "📊 Economy report", color=discord.Color.teal())
    since = EXTRAS.econ.get("since")
    top = max(balances) if balances else 0
    e.description = (f"**{pfmt(total)}** in circulation across **{len(balances):,}** players"
                     + (f" · average **{total // len(balances):,}** · the richest holds **{top * 100 // total}%**" if total else "")
                     + f"\n🎟️ **{pfmt(POINTS.lottery.get('carry', 0))}** is held in the lottery pot (not in circulation)\n"
                     + (f"Flows are tracked since <t:{since}:D> — before that nothing was counted." if since else "No flows tracked yet. Play a little and run this again."))
    sums: dict[str, dict[str, tuple[int, int, int]]] = {}
    for flow, cats in (("in", ECON_IN), ("out", ECON_OUT)):
        rows, tot_all, tot_7, tot_today = [], 0, 0, 0
        for cat, label in cats.items():
            a, w, t = EXTRAS.econ_sum(flow, cat), EXTRAS.econ_sum(flow, cat, days7), EXTRAS.econ_sum(flow, cat, [today])
            tot_all, tot_7, tot_today = tot_all + a, tot_7 + w, tot_today + t
            if a:
                rows.append((a, f"{label} — {a:,} · {win} {w:,}" + ("" if weekly else f" · today {t:,}")))
        rows.sort(reverse=True)
        sums[flow] = {"total": (tot_all, tot_7, tot_today)}
        title = "📥 Created (where points came from)" if flow == "in" else "📤 Removed (where points went)"
        e.add_field(name=title, value=("\n".join(r for _, r in rows) + f"\n**Total — {tot_all:,} · {win} {tot_7:,}" + ("" if weekly else f" · today {tot_today:,}") + "**") if rows else "Nothing yet", inline=False)
    (in_all, in_7, in_t), (out_all, out_7, out_t) = sums["in"]["total"], sums["out"]["total"]
    e.add_field(name="⚖️ Net (created − removed)", value=(f"Last week **{in_7 - out_7:+,}** · all tracked time **{in_all - out_all:+,}**\n" if weekly else f"All tracked time **{in_all - out_all:+,}** · last 7 days **{in_7 - out_7:+,}** · today **{in_t - out_t:+,}**\n")
                + "_Gambling and the lottery move points around, so only part of this is new money._", inline=False)
    first_day = _days_ago(today, 6)
    active = sum(1 for v in POINTS.daily.values() if v.partition(":")[0] >= first_day)
    if active and in_7:
        made, kept = in_7 / 7 / active, (in_7 - out_7) / 7 / active
        lines = [f"👥 **{active}** active players (claimed `/daily` in the last 7 days)",
                 f"Each creates about **{made:,.0f}** a day and keeps about **{kept:,.0f}** a day on average (last 7 days)."]
        prices = sorted({shop_price(i) for i, v in CATALOG.items() if v.get("listed") and v.get("price")})
        if prices and kept > 0:
            picks = [prices[0], prices[len(prices) // 2], prices[-1]]
            lines.append("Shop price check (days of average saving): " + " · ".join(f"{pfmt(pr)} ≈ **{pr / kept:,.0f}** days" for pr in picks))
        elif prices:
            lines.append("The average player isn't saving anything right now, so shop prices look very far away.")
        e.add_field(name="🧮 Is the shop priced right?", value="\n".join(lines)[:1020], inline=False)
    return e


async def _weekly_economy_tick() -> bool:
    """Once a new ISO week has begun, post last week's economy report to the log channel (managers only). The very first run only
    remembers the week, so deploying never posts a half-empty report. Returns True when a report was posted."""
    code = _week_code(_day_info()[0])
    last = EXTRAS.econ.get("wk", 0)
    if last >= code:
        return False
    await EXTRAS.econ_mark_week(code)                                    # marked first: a failed post is never repeated every 30 minutes
    if not last or not EXTRAS.econ.get("since") or not LOG_CHANNEL_ID:
        return False
    ch = await _sg_channel(LOG_CHANNEL_ID)
    if ch is None:
        return False
    try:
        await ch.send(embed=_economy_embed(weekly=True))
    except discord.HTTPException:
        logger.warning("Couldn't post the weekly economy report", exc_info=True)
        return False
    return True


async def _weekly_economy_loop() -> None:
    await bot.wait_until_ready()
    while not (POINTS.ready and EXTRAS.ready):
        await asyncio.sleep(10)
    while True:
        try:
            await _weekly_economy_tick()
        except Exception:
            logger.exception("Weekly economy report failed")
        await asyncio.sleep(1800)


async def _status_embed() -> discord.Embed:
    e = discord.Embed(title=f"🩺 Milo status — {BOT_VERSION}", color=discord.Color.green())
    e.description = f"Up for **{_format_wait(time.time() - START_TIME)}** (since <t:{int(START_TIME)}:f>) · Python {sys.version.split()[0]} · discord.py {discord.__version__}"
    store = POINTS.store
    if store is None:
        db = "⚠️ **Not configured** — everything is memory only and is lost on a restart"
    else:
        started = time.perf_counter()
        try:
            await store._cmd("PING")
            db = f"✅ Upstash answered in **{(time.perf_counter() - started) * 1000:,.0f} ms**"
        except Exception as exc:
            db = f"❌ Upstash is **not reachable**: {str(exc)[:120]}"
    e.add_field(name="💾 Database", value=db, inline=False)
    saved = f"<t:{int(POINTS.last_saved)}:R>" if POINTS.last_saved else "not yet since this start"
    pending = POINTS.unsaved_users()
    extras_pending = len(EXTRAS._dirty) + len(EXTRAS._econ_pending) + len(EXTRAS._quest_dirty)
    e.add_field(name="🔄 Saving", value=(f"Points loaded: {'✅' if POINTS.ready else '❌ not yet'} · Extras loaded: {'✅' if EXTRAS.ready else '❌ not yet'}\n"
                                         f"Last save: {saved}" + (f" · last error: `{str(POINTS.last_error)[:100]}`" if POINTS.last_error else "") + "\n"
                                         f"Unsaved: **{len(pending)}** people, **{extras_pending}** other changes (saved every {POINTS_SAVE_SECONDS // 60} min; `?updateDB` saves now)"), inline=False)
    sched = [g for g in EXTRAS.daily.get("games", []) if g.get("status") == "pending"] if EXTRAS.daily.get("day") == _day_info()[0] else []
    e.add_field(name="🎮 Running now", value=(f"Gamblin: **{GAMBLIN.NAME if GAMBLIN else 'nothing'}** · scheduled games left today: **{len(sched)}**\n"
                                              f"Present Drops: **{len(EXTRAS.drops)}** · bonus events: **{len(EXTRAS.bonus_events)}** · lottery tickets today: **{POINTS.tickets_sold(_day_info()[0])}**\n"
                                              f"Players: **{len(POINTS.balance):,}** · frozen: **{len(POINTS.frozen)}** · redeem codes: **{len(EXTRAS.all_codes())}** · limited shop items: **{len(EXTRAS.limited)}**"), inline=False)
    loops = []
    for name, task in _loops.items():
        if not task.done():
            loops.append(f"✅ {name}")
        else:
            why = "" if task.cancelled() or task.exception() is None else f" ({str(task.exception())[:40]})"
            loops.append(f"❌ {name}{why}")
    e.add_field(name="🧵 Background tasks", value=" · ".join(loops)[:1020] if loops else "none started yet", inline=False)
    live = sum(1 for m in EXTRAS.meetings.values() if m["status"] == "live")
    sg = EXTRAS.surprise
    e.add_field(name="🐾 Hosting, meetings, surprise", inline=False, value=(
        f"Hosted games waiting: **{len(EXTRAS.hosts)}** (started today: {EXTRAS.host_meta['days'].get(_games_day(), 0)}/{HOST_MAX_PER_DAY}) · token records: **{len(EXTRAS.tokens)}**\n"
        f"Meetings: **{live}** live, **{len(EXTRAS.meetings) - live}** scheduled · rooms set up: **{len(MEETING_ROOM_IDS)}**\n"
        f"Surprise: **{(sg['phase'] + (', game' if sg['find'] else '')) if sg else 'none'}** · allowed givers: **{len(EXTRAS.sg_givers)}**"))

    def flag(ok: bool, name: str) -> str:
        return f"{'✅' if ok else '⚠️'} {name}"
    e.add_field(name="⚙️ Settings", value=" · ".join([flag(bool(ALLOWED_GUILD_ID), "ALLOWED_GUILD_ID"), flag(bool(MANAGER_ROLE_ID), "MANAGER_ROLE_ID"), flag(bool(LOG_CHANNEL_ID), "LOG_CHANNEL_ID"),
                                                       flag(bool(GAMBLIN_CHANNEL_ID), "GAMBLIN_CHANNEL_ID"), flag(bool(RESET_ANNOUNCE_CHANNEL_ID), "RESET_ANNOUNCE_CHANNEL_ID"),
                                                       flag(bool(MEETING_ROOM_IDS), "MEETING_ROOM_IDS"),
                                                       flag(bool(GROQ_API_KEY), "GROQ_API_KEY (/ask)")]), inline=False)
    return e

