# Milo / perks.py: bet safety (daily loss limit, max win), and the Auto Daily bundle.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

DAILY_LOSS_LIMIT = max(0, _env_int("DAILY_LOSS_LIMIT", 3000))     # net Gamblin + solo loss a day (0 = off)
MAX_WIN_CAP = max(0, _env_int("MAX_WIN_CAP", 10_000))             # most profit one bet can pay (0 = off)
BIG_WIN_SHOUT = max(0, _env_int("BIG_WIN_SHOUT", 1000))           # solo profit that is announced (0 = off)
AUTO_DAILY_PRICE = max(1, _env_int("AUTO_DAILY_PRICE", 3000))     # /shop -> Misc, bought once
AUTO_DAILY_TICKETS = 5


def lost_today(uid: int) -> int:
    r = EXTRAS.buffs.get(uid) or {}
    return max(0, -r.get("lnet", 0)) if r.get("lday") == _day_info()[0] else 0


def note_result(uid: int, delta: int) -> None:
    """Add one bet's result to today's net."""
    if not (DAILY_LOSS_LIMIT and EXTRAS.ready):
        return
    r, day = buff_rec(uid), _day_info()[0]
    r["lnet"] = (r.get("lnet", 0) if r.get("lday") == day else 0) + delta
    r["lday"] = day
    buff_changed(uid)


def loss_limit_error(uid: int, at_risk: int) -> str | None:
    """`at_risk` = bets already waiting + the new one."""
    if not DAILY_LOSS_LIMIT or lost_today(uid) + at_risk <= DAILY_LOSS_LIMIT:
        return None
    room = max(0, DAILY_LOSS_LIMIT - lost_today(uid) - at_risk)
    return (f"🛑 Daily loss limit: {pfmt(DAILY_LOSS_LIMIT)}. You're down {pamt(lost_today(uid))} today"
            + (" — try a smaller bet." if room or at_risk else ". Come back after midnight."))


def cap_payout(stake: int, payout: int) -> int:
    return min(payout, stake + MAX_WIN_CAP) if MAX_WIN_CAP else payout


# ---- Auto Daily bundle -----------------------------------------------------------------------------------------
def auto_daily_owned(uid: int) -> bool:
    return bool((EXTRAS.buffs.get(uid) or {}).get("ad"))


def auto_daily_on(uid: int) -> bool:
    return auto_daily_owned(uid) and bool(EXTRAS.buffs[uid].get("adon"))


def auto_daily_buy(uid: int) -> str:
    if not (POINTS.ready and EXTRAS.ready):
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/shop`")
    if blocked:
        return blocked
    if auto_daily_owned(uid):
        return "You already own the Auto Daily bundle. Turn it on or off in `/inventory`."
    if POINTS.points(uid) < AUTO_DAILY_PRICE:
        return f"🤖 Auto Daily costs {pfmt(AUTO_DAILY_PRICE)} and you have {pfmt(POINTS.points(uid))}."
    POINTS.add_balance(uid, -AUTO_DAILY_PRICE)                      # no awaits since the checks
    EXTRAS.econ_add("out", "shop", AUTO_DAILY_PRICE)
    r = buff_rec(uid)
    r["ad"], r["adon"] = 1, 0                                       # off until they switch it on
    buff_changed(uid)
    EXTRAS.quest_progress(uid, "spend", AUTO_DAILY_PRICE)
    return "🤖 **Auto Daily bought!** It is **off**. Go to `/inventory` and turn it on."


def auto_daily_toggle(uid: int) -> bool:
    r = buff_rec(uid)
    r["adon"] = 0 if r.get("adon") else 1
    buff_changed(uid)
    return bool(r["adon"])


def _auto_daily_run(uid: int) -> str | None:
    """Tickets, then every spin, buying the bonus packs too. No awaits, so nothing can slip in between."""
    if not (EXTRAS.ready and auto_daily_on(uid)):
        return None
    blocked = frozen_block(uid) or gamblin_block_text("Auto Daily")
    if blocked:
        return "🤖 Auto Daily skipped.\n" + blocked
    day = _day_info()[0]
    tickets = min(AUTO_DAILY_TICKETS - POINTS.ticket_count(uid, day), _lottery_max_qty(uid))
    if tickets > 0:
        _lottery_buy(uid, tickets)
    spins, packs = _batch_spin(uid, day), 0
    while _pack_buy_error(uid, day) is None:
        _buy_pack(uid, day)
        packs += 1
        spins += _batch_spin(uid, day)
    for n, sp in enumerate(spins, 1):
        sp["n"] = n
    lines = ["🤖 **Auto Daily**",
             f"🎟️ Lottery: **{max(0, tickets)}** ticket(s) bought ({pamt(LOTTERY_COST * max(0, tickets))})",
             f"🛍️ Bonus packs: **{packs}** ({pamt(SLOTS_PACK_COST * packs)})"]
    lines.append(f"🎰 {len(spins)} spins\n{_batch_summary_text(spins)}" if spins else "🎰 No spins left today.")
    lines.append(f"Balance: **{_bal_show(uid)}** · switch off in `/inventory`")
    return "\n".join(lines)[:2000]


async def _auto_daily(interaction: discord.Interaction) -> None:
    text = _auto_daily_run(interaction.user.id)
    if text:
        try:
            await interaction.followup.send(text, ephemeral=True)
        except discord.HTTPException:
            logger.warning("Couldn't send the Auto Daily summary (everything was still done)", exc_info=True)
