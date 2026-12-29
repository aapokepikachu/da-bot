# Milo / economy_quests.py: the economy ledger and /quest.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 📊 ECONOMY LEDGER and 📜 QUESTS
#
# The ledger counts every point created ("in") and removed ("out") by category, so ?economy can show where the
# points come from and go. Quests are small daily and weekly goals, paid when the player presses Claim in /quest.
# ---------------------------------------------------------------------------
ECON_IN: dict[str, str] = {
    "slots": "🎰 Slots wins", "daily": "🎁 /daily rewards", "bonus": "🎉 Bonus events", "drops": "🎁 Present Drops", "codes": "🎟️ Redeem codes",
    "quests": "📜 Quests", "gamblin": "🎲 Gamblin wins", "lottery": "🎟️ Lottery prizes and refunds", "manager": "🛠️ Manager grants",
    "surprise": "🎅 Surprise find-the-giver bonus (paid by Milo)", "host": "🐾 Game host rewards (paid by Milo)",
    "potions": "🧪 Potion bonuses",
}
ECON_OUT: dict[str, str] = {
    "shop": "🛍️ Shop", "packs": "🎰 Bonus spin packs", "fees": "💸 /pay fees (burned)", "insurance": "🛟 Streak insurance",
    "lottery": "🎟️ Lottery tickets", "gamblin": "🎲 Gamblin losses", "manager": "🛠️ Manager removals", "slots": "🎰 Paid spin costs", "potions": "🧪 Potions",
}
ECON_KEEP_DAYS = 15                                    # per-day ledger entries older than this are deleted

QUEST_REWARD_PERCENT = _env_int("QUEST_REWARD_PERCENT", 100)   # scales EVERY quest reward and bonus (50 = half, 200 = double)
QUEST_AUTO_CLAIM = os.getenv("QUEST_AUTO_CLAIM", "on").strip().lower() not in ("off", "0", "no", "false")
QUEST_DAILY_BONUS = 25                                 # extra for finishing every daily quest
QUEST_WEEKLY_BONUS = 200                               # extra for finishing every weekly quest
QUEST_GAME_REWARD = 20                                 # a quest "Play today's <game>"
QUEST_DAILY_PICKS = 2                                  # how many quests are drawn from the pool each day
# (id, event, goal, reward, text). Events (all counted from things that already happen, nothing here changes a game):
#   spin, spin_win, slots_won (points won in slots), daily, ticket, pack (bonus spin pack), pay,
#   spend (points paid in the shop / bonus packs / lottery tickets / streak insurance),
#   gamblin, gamblin_win, gamblin_wagered (points staked in Gamblin), and "gamblin:<kind>" = one particular game.
QUEST_DAILY_BASE = [
    ("q_spin", "spin", 10, 15, "Spin the slots {goal} times"),
    ("q_ticket", "ticket", 1, 10, "Buy a lottery ticket"),
    ("q_daily", "daily", 1, 10, "Claim your `/daily` reward"),
]
QUEST_DAILY_POOL = [                                    # QUEST_DAILY_PICKS different ones are picked per day (the same for everybody)
    ("q_win3", "spin_win", 3, 15, "Win {goal} slots spins"),
    ("q_slotwin", "slots_won", 100, 15, "Win {goal} points from slots"),
    ("q_gamblin", "gamblin", 1, 20, "Play any Gamblin game"),
    ("q_gwin", "gamblin_win", 1, 25, "Win a Gamblin game"),
    ("q_wager", "gamblin_wagered", 100, 20, "Bet {goal} points in Gamblin games"),
    ("q_pay", "pay", 1, 10, "Send a friend some points with `/pay`"),
    ("q_pack", "pack", 1, 10, "Buy a bonus spin pack"),
    ("q_spend", "spend", 50, 15, "Spend {goal} points (shop, packs, lottery)"),
]
QUEST_WEEKLY_BASE = [                                   # always there, every week
    ("w_daily", "daily", 7, 100, "Claim `/daily` on {goal} days"),
]
QUEST_WEEKLY_POOL = [                                   # QUEST_WEEKLY_PICKS different ones are drawn each week (the same for everybody), so every week looks different
    ("w_spin", "spin", 150, 100, "Spin the slots {goal} times"),
    ("w_gamblin", "gamblin", 5, 75, "Play {goal} Gamblin games"),
    ("w_gwin", "gamblin_win", 3, 75, "Win {goal} Gamblin games"),
    ("w_spend", "spend", 450, 60, "Spend {goal} points in total (shop, packs, lottery, insurance)"),
    ("w_slotwin", "slots_won", 400, 60, "Win {goal} points from slots in total"),
    ("w_wager", "gamblin_wagered", 500, 60, "Bet {goal} points in Gamblin games in total"),
    ("w_spinwin", "spin_win", 30, 60, "Win {goal} slots spins"),
    ("w_tickets", "ticket", 10, 40, "Buy {goal} lottery tickets"),
    ("w_pay", "pay", 3, 40, "Send friends points with `/pay` {goal} times"),
    ("w_packs", "pack", 3, 30, "Buy {goal} bonus spin packs"),
]
QUEST_WEEKLY_PICKS = 5


def _qr(n: int) -> int:
    """A quest reward after QUEST_REWARD_PERCENT."""
    return max(1, round(n * QUEST_REWARD_PERCENT / 100))


def _days_ago(day: str, n: int) -> str:
    for _ in range(n):
        day = _day_before(day)
    return day


def _week_id(day: str) -> str:
    """'2026-W48': the ISO week (Monday to Sunday) of a YYYY-MM-DD day."""
    iso = datetime.strptime(day, "%Y-%m-%d").isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _quest_dict(t: tuple) -> dict:
    qid, event, goal, reward, text = t
    return {"id": qid, "event": event, "goal": goal, "reward": _qr(reward), "text": text.format(goal=f"{goal:,}")}


def _daily_quests(day: str) -> list[dict]:
    """Today's quests: the three standards, QUEST_DAILY_PICKS picks from the pool (the same for everybody that day), and up to two
    'play today's game' quests from the Gamblin games Milo scheduled for today."""
    quests = [_quest_dict(t) for t in QUEST_DAILY_BASE]
    quests += [_quest_dict(t) for t in random.Random(day).sample(QUEST_DAILY_POOL, min(QUEST_DAILY_PICKS, len(QUEST_DAILY_POOL)))]
    if EXTRAS.daily.get("day") == day:
        seen: list[str] = []
        for g in sorted(EXTRAS.daily.get("games", []), key=lambda x: x.get("ts", 0)):
            kind = g.get("kind")
            if kind in GAMBLIN_GAMES and kind not in seen and g.get("status") != "missed":
                seen.append(kind)
        for kind in seen[:2]:
            emoji, name, _ = GAMBLIN_GAMES[kind]
            quests.append({"id": f"q_g_{kind}", "event": f"gamblin:{kind}", "goal": 1, "reward": _qr(QUEST_GAME_REWARD), "text": f"Play today's {emoji} {name} game"})
    return quests


def _weekly_quests(day: str | None = None) -> list[dict]:
    """This week's quests: the standing one plus QUEST_WEEKLY_PICKS drawn from the pool. The draw is seeded by the ISO week, so it is
    the same all week for everybody and different next week."""
    week = _week_id(day or _day_info()[0])
    quests = [_quest_dict(t) for t in QUEST_WEEKLY_BASE]
    quests += [_quest_dict(t) for t in random.Random("weekly-" + week).sample(QUEST_WEEKLY_POOL, min(QUEST_WEEKLY_PICKS, len(QUEST_WEEKLY_POOL)))]
    return quests


def _clean_quest_record(raw) -> dict | None:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    out: dict = {}
    for scope in ("d", "w"):
        key = data.get(scope)
        if isinstance(key, str) and len(key) <= 10:
            out[scope] = key
            prog = data.get(scope + "p")
            out[scope + "p"] = {str(k)[:30]: int(v) for k, v in prog.items() if isinstance(v, int) and 0 <= v <= 100_000} if isinstance(prog, dict) else {}
            claimed = data.get(scope + "c")
            out[scope + "c"] = [str(x)[:30] for x in claimed][:30] if isinstance(claimed, list) else []
            if data.get(scope + "b"):
                out[scope + "b"] = 1
    return out if "d" in out or "w" in out else None


def _next_week_ts() -> int:
    now = datetime.now(_LIMIT_TZ)
    ahead = (7 - now.weekday()) % 7 or 7
    nxt = (now + timedelta(days=ahead)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(nxt.timestamp())


def _quest_bar(done: int, goal: int) -> str:
    filled = round(8 * done / goal) if goal else 8
    return "▰" * filled + "▱" * (8 - filled)


def _quest_ready_points(status: dict) -> int:
    """What pressing Claim would pay right now."""
    total = 0
    for sc in status.values():
        rows = sc["rows"]
        total += sum(r["reward"] for r in rows if r["progress"] >= r["goal"] and not r["claimed"])
        if rows and all(r["progress"] >= r["goal"] for r in rows) and not sc["bonus_claimed"]:
            total += sc["bonus"]
    return total


def _quest_embed(uid: int) -> discord.Embed:
    status = EXTRAS.quest_status(uid)
    e = discord.Embed(title="📜 Your quests", color=discord.Color.gold(),
                      description="Finished quests are **paid automatically**." if QUEST_AUTO_CLAIM else f"Finish quests, then press **Claim** to collect the {PTS_NAME}. Progress counts automatically.")
    titles = {"d": f"📅 Daily quests — new ones <t:{int(time.time()) + _day_info()[1]}:R>", "w": f"🗓️ Weekly quests — reset <t:{_next_week_ts()}:R>"}
    for scope in ("d", "w"):
        sc = status[scope]
        lines = []
        for r in sc["rows"]:
            icon = "✅" if r["claimed"] else ("🎁" if r["progress"] >= r["goal"] else "▫️")
            tail = " · claimed" if r["claimed"] else (" · **ready!**" if r["progress"] >= r["goal"] else "")
            lines.append(f"{icon} {r['text']}\n　{_quest_bar(r['progress'], r['goal'])} {r['progress']:,}/{r['goal']:,} · +{pfmt(r['reward'])}{tail}")
        lines.append(f"{'✅' if sc['bonus_claimed'] else '🏆'} Finish them all: **+{pfmt(sc['bonus'])}**" + (" · claimed" if sc["bonus_claimed"] else ""))
        chunks, cur = [], ""
        for line in lines:                                              # a field holds 1,024 characters: continue in a second field rather than cut a quest off
            if cur and len(cur) + len(line) + 1 > 980:
                chunks.append(cur)
                cur = ""
            cur = f"{cur}\n{line}" if cur else line
        chunks.append(cur)
        for i, chunk in enumerate(chunks):
            e.add_field(name=titles[scope] if i == 0 else "\u200b", value=chunk[:1020], inline=False)
    got = EXTRAS.tokens.get(uid, {})
    got = got.get("q") and got.get("w") == _week_id(_day_info()[0])
    e.set_footer(text=f"{HOST_TOKEN_NAME}: " + ("this week's bonus is already yours ✅" if got else f"claim {HOST_TOKEN_QUEST_NEED} weekly quest{'s' if HOST_TOKEN_QUEST_NEED != 1 else ''} for +1 this week") + " · /host")
    return e


class QuestView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self._build()

    def _build(self) -> None:
        self.clear_items()
        ready = _quest_ready_points(EXTRAS.quest_status(self.owner_id))
        claim = discord.ui.Button(label=f"Claim +{ready:,}" if ready else "Nothing to claim yet", emoji="🎁", disabled=not ready,
                                  style=discord.ButtonStyle.success if ready else discord.ButtonStyle.secondary, row=0)
        claim.callback = self._claim
        self.add_item(claim)
        refresh = discord.ui.Button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, row=0)
        refresh.callback = self._refresh
        self.add_item(refresh)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/quest` 🐾", ephemeral=True)
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction) -> None:
        self._build()
        await interaction.response.edit_message(content=None, embed=_quest_embed(self.owner_id), view=self)

    async def _claim(self, interaction: discord.Interaction) -> None:
        blocked = frozen_block(self.owner_id)
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        total, lines = await EXTRAS.quest_claim(self.owner_id)
        self._build()
        text = (f"🎁 **Claimed +{pfmt(total)}!** Balance: {pamt(POINTS.points(self.owner_id))}\n" + "\n".join(lines)) if total else ("\n".join(lines) if lines else "Nothing to claim yet — keep going! 🐾")
        await interaction.response.edit_message(content=text, embed=_quest_embed(self.owner_id), view=self)


@bot.tree.command(name="quest", description="Your daily and weekly quests: finish them and claim the rewards.")
async def quest_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid, extra = interaction.user.id, {}
    if QUEST_AUTO_CLAIM and not frozen_block(uid):
        await EXTRAS.quest_claim(uid)                      # anything that was ready before auto-claim
        news = EXTRAS.quest_news_text(uid)
        if news:
            extra["content"] = news
    await interaction.response.send_message(embed=_quest_embed(uid), view=QuestView(uid), ephemeral=True, **extra)

