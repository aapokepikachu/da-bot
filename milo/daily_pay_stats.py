# Milo / daily_pay_stats.py: /daily, /pay, /gamblinstats.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🎁 /daily  ·  💸 /pay  ·  📊 /gamblinstats
# ---------------------------------------------------------------------------
DAILY_BASE = _env_int("DAILY_BASE", 15)                  # day-1 reward
DAILY_STREAK_BONUS = _env_int("DAILY_STREAK_BONUS", 5)   # extra per streak day...
DAILY_STREAK_CAP = _env_int("DAILY_STREAK_CAP", 7)       # ...up to this many days
DAILY_WEEK_BONUS = _env_int("DAILY_WEEK_BONUS", 50)      # extra on every 7th day in a row
PAY_DAILY_CAP = _env_int("PAY_DAILY_CAP", 200)           # most points one person can /pay per day
try:                                                      # a fee (in %) on every /pay that is BURNED; 0 turns it off
    PAY_FEE_PERCENT = min(50, max(0, int(os.getenv("PAY_FEE_PERCENT", "5").strip() or 5)))
except ValueError:
    PAY_FEE_PERCENT = 5


def pay_fee(amount: int) -> int:
    """The fee on a /pay, rounded UP, at least 1 when the fee is on. The sender pays amount + fee; the
    receiver gets the full amount; the fee just disappears (it's burned, which shrinks the economy a little)."""
    return 0 if PAY_FEE_PERCENT == 0 else max(1, -(-amount * PAY_FEE_PERCENT // 100))


def _daily_reward(streak: int) -> int:
    reward = DAILY_BASE + DAILY_STREAK_BONUS * (min(streak, DAILY_STREAK_CAP) - 1)
    if streak % 7 == 0:
        reward += DAILY_WEEK_BONUS
    return reward


def _day_before(day: str) -> str:
    return (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")


try:                                                      # streak insurance: % of the CURRENT balance to restore a broken streak; 0 turns it off
    STREAK_INSURANCE_PERCENT = min(100, max(0, int(os.getenv("STREAK_INSURANCE_PERCENT", "5").strip() or 5)))
except ValueError:
    STREAK_INSURANCE_PERCENT = 5
STREAK_INSURANCE_MAX_MISSED_DAYS = _env_int("STREAK_INSURANCE_MAX_MISSED_DAYS", 7)   # longer gaps can't be insured


def _days_between(a: str, b: str) -> int:
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


def _insurance_offer(uid: int, day: str) -> dict | None:
    """Can this person restore a broken streak right now? Returns the offer (with the exact fee) or None.
    Worked out from the saved daily state, so it can't be offered twice for the same gap: once they claim
    today, last == today and there is nothing left to insure."""
    if STREAK_INSURANCE_PERCENT <= 0:
        return None
    last, streak = POINTS.daily_state(uid)
    if not last or streak < 2 or last >= day or last == _day_before(day):
        return None
    missed = _days_between(last, day) - 1
    if missed > STREAK_INSURANCE_MAX_MISSED_DAYS:
        return None
    balance = POINTS.points(uid)
    if balance < 1:
        return None
    fee = max(1, -(-balance * STREAK_INSURANCE_PERCENT // 100))        # rounded UP; shown to the player before they accept
    return {"streak": streak, "missed": missed, "fee": fee, "balance": balance} if balance >= fee else None


def _daily_card(user: discord.abc.User, uid: int, new_streak: int, old_streak: int, lost: bool, fee: int = 0) -> discord.Embed:
    reward = _daily_reward_now(new_streak)
    extra = EXTRAS.event_bonus("daily")
    return _render_daily(style_of(uid, "daily"), user.mention, reward, new_streak, lost, old_streak, fee,
                         f"Balance: {pamt(POINTS.points(uid))} · Miss a day and the streak resets"
                         + (f" · 🎉 event bonus +{extra:,} included" if extra else ""))


def _insurance_embed(offer: dict) -> discord.Embed:
    e = discord.Embed(title="You missed your streak", color=discord.Color.orange(),
                      description=(f"You missed **{offer['missed']}** day{'s' if offer['missed'] != 1 else ''} and your "
                                   f"**{offer['streak']}-day** streak is about to reset.\n"
                                   f"Streak insurance can save it. **Nothing is charged unless you press Restore.**"))
    e.add_field(name="Insurance fee", value=f"**{pamt(offer['fee'])}**\n{STREAK_INSURANCE_PERCENT}% of your {pamt(offer['balance'])}")
    e.add_field(name="If you restore", value=f"Streak continues: **{offer['streak'] + 1}** days today\nReward: **+{pamt(_daily_reward_now(offer['streak'] + 1))}**")
    e.add_field(name="If you don't", value=f"Streak resets to **1**\nReward: **+{pamt(_daily_reward_now(1))}**")
    return e


# ---- the "what's left today" nudge: a small private message after /daily, /slots or /lottery ---------------
_CHORES_SEEN: dict[str, set] = {}          # day -> {(user id, trigger)}: each nudge is sent at most once a day per person and command


def _chores_text(uid: int, just_did: str) -> str | None:
    """What this person still hasn't done today, leaving out the thing they just did. The /quest line is always there."""
    day = _day_info()[0]
    todo = []
    if just_did != "daily" and POINTS.daily_state(uid)[0] < day:
        todo.append("`/daily` — your daily reward is waiting")
    if just_did != "slots":
        left = _free_spins() - POINTS.used(uid, day)[0]
        if left > 0:
            todo.append(f"`/slots` — **{left}** free spin{'s' if left != 1 else ''} left")
    if just_did != "lottery" and POINTS.ticket_count(uid, day) == 0:
        todo.append("`/lottery` — you have no ticket for tonight's draw")
    if just_did == "daily" and EXTRAS.ready and solo_left(uid) > 0:
        todo.append(f"`/solo` — **{solo_left(uid)}** solo plays left")
    todo.append("`/quest` — check your daily and weekly quests and complete them for rewards")
    head = {"daily": "✅ Daily claimed!", "slots": "🎰 Nice spin!", "lottery": "🎟️ Ticket bought, good luck!"}.get(just_did, "🐾")
    return f"{head} Still on today's list:\n" + "\n".join(f"• {t}" for t in todo)


async def _send_chores(interaction: discord.Interaction, just_did: str) -> None:
    """Send the nudge as a private follow-up. It is only a reminder, so a failure here never matters."""
    uid = interaction.user.id
    if just_did == "daily":
        await _auto_daily(interaction)
    news = EXTRAS.quest_news_text(uid)
    if news:
        try:
            await interaction.followup.send(news, ephemeral=True)
        except discord.HTTPException:
            pass
    day = _day_info()[0]
    for old in [d for d in _CHORES_SEEN if d != day]:
        del _CHORES_SEEN[old]
    seen = _CHORES_SEEN.setdefault(day, set())
    if (uid, just_did) in seen:
        return
    text = _chores_text(uid, just_did)
    if text is None:
        return
    seen.add((uid, just_did))
    try:
        await interaction.followup.send(text, ephemeral=True)
    except discord.HTTPException:
        pass


class StreakInsuranceView(discord.ui.View):
    """Private choice shown when someone comes back after missing a day. The fee is only taken on 'Restore'."""

    def __init__(self, user: discord.abc.User, offer: dict) -> None:
        super().__init__(timeout=120)
        self.user, self.offer, self.used = user, offer, False
        self.message: discord.Message | None = None
        self.restore_btn.label = f"Restore streak · {pamt(offer['fee'])}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't your daily 🐾", ephemeral=True)
            return False
        return True

    async def _public_card(self, interaction: discord.Interaction, embed: discord.Embed) -> None:
        try:
            await interaction.followup.send(embed=embed)
        except discord.HTTPException:
            logger.warning("Couldn't post a /daily card (the reward was still claimed).")

    @discord.ui.button(label="Restore streak", style=discord.ButtonStyle.success)
    async def restore_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        uid = self.user.id
        day = _day_info()[0]
        last, _ = POINTS.daily_state(uid)
        if last >= day:
            await interaction.response.edit_message(content="You already claimed today — nothing was charged.", embed=None, view=None)
            return
        blocked = frozen_block(uid) or gamblin_block_text("streak insurance")
        if blocked:
            await interaction.response.edit_message(content=blocked + "\nNothing was charged — run `/daily` again.", embed=None, view=None)
            return
        offer = _insurance_offer(uid, day)                              # re-check everything: it may have changed since the button was shown
        if offer is None or offer["streak"] != self.offer["streak"]:
            await interaction.response.edit_message(content="That offer is no longer available. Nothing was charged — run `/daily` again.", embed=None, view=None)
            return
        if offer["fee"] != self.offer["fee"]:                           # the balance moved, so the fee did: show the NEW exact fee first
            view = StreakInsuranceView(self.user, offer)
            await interaction.response.edit_message(content="Your balance changed, so the fee changed. Nothing was charged.", embed=_insurance_embed(offer), view=view)
            view.message = await interaction.original_response()
            return
        new_streak = offer["streak"] + 1
        POINTS.insure_daily(uid, day, new_streak, _daily_reward_now(new_streak), offer["fee"])      # no awaits since the checks
        await interaction.response.edit_message(content=f"Streak restored for {pamt(offer['fee'])}.", embed=None, view=None)
        await self._public_card(interaction, _daily_card(self.user, uid, new_streak, offer["streak"], False, offer["fee"]))
        await _send_chores(interaction, "daily")
        await log_event(f"🛡️ `/daily` <@{uid}> bought streak insurance: {offer['streak']}-day streak restored for {offer['fee']:,} "
                        f"({STREAK_INSURANCE_PERCENT}% of {offer['balance']:,}).")

    @discord.ui.button(label="Start fresh", style=discord.ButtonStyle.secondary)
    async def fresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        uid = self.user.id
        day = _day_info()[0]
        last, streak = POINTS.daily_state(uid)
        if last >= day:
            await interaction.response.edit_message(content="You already claimed today.", embed=None, view=None)
            return
        POINTS.claim_daily(uid, day, 1, _daily_reward_now(1))
        await interaction.response.edit_message(content="Streak reset — nothing was charged.", embed=None, view=None)
        await self._public_card(interaction, _daily_card(self.user, uid, 1, streak, streak > 1))
        await _auto_daily(interaction)
        await _send_chores(interaction, "daily")

    async def on_timeout(self) -> None:
        if self.message is not None and not self.used:
            try:
                await self.message.edit(content="You didn't choose, so nothing happened and nothing was charged. Run `/daily` again when you're ready.",
                                        embed=None, view=None)
            except discord.HTTPException:
                pass


@bot.tree.command(name="daily", description=f"Claim your daily {PTS_NAME} — keep your streak going for bigger rewards!")
async def daily_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    blocked = frozen_block(uid)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return

    day, secs = _day_info()
    last, streak = POINTS.daily_state(uid)
    if last >= day:                                           # instant memory check, no awaits before the claim
        await interaction.response.send_message(
            f"You've already claimed today. Streak: **{streak}** day{'s' if streak != 1 else ''}.\n"
            f"Come back in {_format_wait(secs)} for **+{pfmt(_daily_reward(streak + 1))}**.",
            ephemeral=True,
        )
        return
    if last and last != _day_before(day):                     # they missed at least one day
        offer = _insurance_offer(uid, day)
        if offer is not None and not gamblin_block_text("streak insurance"):
            view = StreakInsuranceView(interaction.user, offer)
            await interaction.response.send_message(embed=_insurance_embed(offer), view=view, ephemeral=True)
            view.message = await interaction.original_response()
            return
    new_streak = streak + 1 if last == _day_before(day) else 1
    POINTS.claim_daily(uid, day, new_streak, _daily_reward_now(new_streak))
    await interaction.response.send_message(embed=_daily_card(interaction.user, uid, new_streak, streak, streak > 1 and new_streak == 1))
    await _send_chores(interaction, "daily")


def _pay_error(sender_id: int, recipient: discord.abc.User, amount: int) -> str | None:
    if not POINTS.ready:
        return _POINTS_UNAVAILABLE
    blocked = gamblin_block_text("`/pay`")
    if blocked:
        return blocked
    for uid in (sender_id, recipient.id):
        if uid in POINTS.frozen:
            return (f"🧊 Your {PTS_NAME} are frozen, so you can't send {PTS_NAME} right now." if uid == sender_id
                    else f"🧊 That person's {PTS_NAME} are frozen, so they can't receive {PTS_NAME} right now.")
    if recipient.id == sender_id:
        return "You can't pay yourself 🐾"
    if recipient.bot:
        return f"Bots don't need {PTS_NAME} 🐾"
    if amount < 1:
        return f"Send at least {pamt(1)}."
    day, secs = _day_info()
    sent = POINTS.sent_today(sender_id, day)
    if sent + amount > PAY_DAILY_CAP:
        left = max(0, PAY_DAILY_CAP - sent)
        return (f"💸 Daily limit: you can send {pcompact(PAY_DAILY_CAP, True)} a day and you've sent **{sent}**. "
                f"**{left}** left (resets in {_format_wait(secs)}).")
    fee = pay_fee(amount)
    if POINTS.points(sender_id) < amount + fee:
        if fee:
            return (f"You need {pfmt(amount + fee)} to send {pamt(amount)} (that includes a {pamt(fee)} fee) "
                    f"and you have {pfmt(POINTS.points(sender_id))}.")
        return f"You only have {pfmt(POINTS.points(sender_id))}."
    return None


class PayConfirmView(discord.ui.View):
    """Private 'send it?' step so a typo can't send points to the wrong person."""

    def __init__(self, sender: discord.abc.User, recipient: discord.Member, amount: int) -> None:
        super().__init__(timeout=30)
        self.sender, self.recipient, self.amount = sender, recipient, amount
        self.used = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.sender.id:
            await interaction.response.send_message("This isn't your payment 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Send", emoji="💸", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        err = _pay_error(self.sender.id, self.recipient, self.amount)      # re-check: things may have changed
        if err:
            await interaction.response.edit_message(content=err, view=None)
            return
        day = _day_info()[0]
        fee = pay_fee(self.amount)
        tx = POINTS.record_pay(self.sender.id, self.recipient.id, self.amount, day, fee)
        # every number below comes from the transaction itself, not from a second calculation
        breakdown = (f"Amount sent: **{pamt(tx['sent'])}**\n"
                     f"Amount received: **{pamt(tx['received'])}**\n"
                     f"Amount burned: **{pamt(tx['burned'])}**"
                     + (f"  *(the fee is paid by the sender on top, so {pamt(tx['deducted'])} left your balance)*" if tx["burned"] else ""))
        await interaction.response.edit_message(
            content=f"✅ Sent {pfmt(tx['sent'])} to {self.recipient.display_name}.\n{breakdown}", view=None
        )
        try:
            await interaction.followup.send(
                f"💸 {self.sender.mention} sent {pamt(tx['sent'])} to {self.recipient.mention}.\n\n{breakdown}",
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            )
        except discord.HTTPException:
            logger.warning("Couldn't announce a /pay (the points were still sent).")
        await log_event(f"💸 `/pay` <@{self.sender.id}> → <@{self.recipient.id}> **{self.amount:,}** "
                        f"(+{fee:,} fee burned, {POINTS.sent_today(self.sender.id, day)}/{PAY_DAILY_CAP} sent today)")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="Cancelled — nothing sent. 🐾", view=None)


@bot.tree.command(name="pay", description=f"Send some of your {PTS_NAME} to another member (daily limit applies).")
@app_commands.describe(user=f"Who gets the {PTS_NAME}", amount=f"How many {PTS_NAME} to send")
async def pay_slash(interaction: discord.Interaction, user: discord.Member, amount: app_commands.Range[int, 1, 1_000_000]):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    err = _pay_error(interaction.user.id, user, amount)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    day = _day_info()[0]
    left = PAY_DAILY_CAP - POINTS.sent_today(interaction.user.id, day)
    view = PayConfirmView(interaction.user, user, amount)
    fee = pay_fee(amount)
    cost = (f"A **{PAY_FEE_PERCENT}%** fee ({pamt(fee)}) is burned, so you pay **{pamt(amount + fee)}** and they get the full amount.\n"
            if fee else "")
    await interaction.response.send_message(
        f"💸 Send {pcompact(amount, True)} to **{user.display_name}**?\n{cost}"
        f"You have {POINTS.points(interaction.user.id):,} · you can still send {left:,} today (limit {PAY_DAILY_CAP}).",
        view=view, ephemeral=True,
    )


@bot.tree.command(name="gamblinstats", description="See your Gamblin record and the hall of fame.")
@app_commands.describe(user="Whose stats to show (defaults to you)")
async def gamblinstats_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    target = user or interaction.user
    st = POINTS.stats.get(target.id)
    embed = discord.Embed(title=f"🎲 {target.display_name}'s Gamblin record", color=discord.Color.gold())
    if not st:
        embed.description = "No Gamblin games yet — join the next one when a manager starts it!"
    else:
        fav = max(st["gm"].items(), key=lambda kv: kv[1])[0] if st.get("gm") else "—"
        embed.add_field(name="Games played", value=f"{st['s']:,}")
        embed.add_field(name="Total profit", value=f"{st['net']:+,}")
        embed.add_field(name=f"{PTS_CAP} wagered", value=f"{st['wg']:,}")
        embed.add_field(name="Biggest single win", value=f"+{st['bw']:,}")
        embed.add_field(name="Best game", value=f"+{st['bs']:,}")
        embed.add_field(name="Favourite", value=fav)

    def holder(field: str) -> str:
        best = max(POINTS.stats.items(), key=lambda kv: kv[1].get(field, 0), default=None)
        if best is None or best[1].get(field, 0) <= 0:
            return "—"
        return f"<@{best[0]}> · **{best[1][field]:,}**" if field != "bw" and field != "bs" else f"<@{best[0]}> · **+{best[1][field]:,}**"

    def loser() -> str:
        worst = min(POINTS.stats.items(), key=lambda kv: kv[1].get("net", 0), default=None)
        return "—" if worst is None or worst[1].get("net", 0) >= 0 else f"<@{worst[0]}> · **{worst[1]['net']:,}**"

    embed.add_field(
        name="🏛️ Hall of fame",
        value=(
            f"🏅 Biggest single win: {holder('bw')}\n"
            f"💎 Best single game: {holder('bs')}\n"
            f"🎲 Most games played: {holder('s')}\n"
            f"📈 Highest total profit: {holder('net')}\n"
            f"📉 Biggest total loss: {loser()}"
        ),
        inline=False,
    )
    await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="nleaderboard", description="The biggest total losses in Gamblin games (the most negative profit is first).")
async def nleaderboard_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    red = sorted(((uid, st["net"]) for uid, st in POINTS.stats.items() if st.get("net", 0) < 0), key=lambda kv: (kv[1], kv[0]))     # most negative first
    medals = ["🥀", "💸", "📉"]
    embed = discord.Embed(title="📉 Gamblin losses leaderboard", color=discord.Color.dark_red(),
                          description="Total profit from all Gamblin games. The **more negative**, the higher you are. Only players who are in the red are listed.")
    if red:
        rows = [f"{medals[i] if i < 3 else f'`#{i + 1}`'} {_named(uid)} — **{net:,}**" for i, (uid, net) in enumerate(red[:10])]
        embed.add_field(name="Top 10", value="\n".join(rows), inline=False)
    else:
        embed.add_field(name="Top 10", value="Nobody is in the red. Everybody is winning! 🎉", inline=False)
    mine = POINTS.stats.get(interaction.user.id)
    if mine and mine.get("net", 0) < 0:
        pos = next(i for i, (uid, _) in enumerate(red) if uid == interaction.user.id) + 1
        embed.set_footer(text=f"You are #{pos} with {mine['net']:,} · /gamblinstats shows your full record")
    else:
        embed.set_footer(text="You are not in the red · /gamblinstats shows your full record")
    await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())

