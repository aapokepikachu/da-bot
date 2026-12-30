# Milo / gamblin_core.py: Gamblin: the shared session base class, buttons and helpers.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🎲 GAMBLIN -- a manager-started, button-only betting event
#
#   ?gamblin        (Manager only) -> lobby -> N rounds -> final standings
#   ?gamblin stop   (Manager only) -> ends it early (nothing unresolved is charged)
#
# Everything lives in MEMORY while it runs. A bet is only "held" (locked) until
# its reel stops; balances change at that moment, in memory. While a session is
# live: /slots, /ask (+ think buttons), /grouptrivia and the autosave are paused.
# When it ends, ONE batched save goes to Upstash (about 1 command per player
# whose balance changed) and everything resumes. Gamblin never touches the
# all-time "earned" leaderboard -- only current balances move.
# ---------------------------------------------------------------------------
_raw_gamblin_channel = os.getenv("GAMBLIN_CHANNEL_ID", "").strip()
GAMBLIN_CHANNEL_ID = int(_raw_gamblin_channel) if _raw_gamblin_channel.isdigit() else None
GAMBLIN_LOBBY_SECONDS = _env_int("GAMBLIN_LOBBY_SECONDS", 90)    # join window
GAMBLIN_ROUNDS = _env_int("GAMBLIN_ROUNDS", 3)                   # machines per session
GAMBLIN_BET_SECONDS = _env_int("GAMBLIN_BET_SECONDS", 45)        # time to pick reels and bet each round
GAMBLIN_MIN_BET = _env_int("GAMBLIN_MIN_BET", 5)
GAMBLIN_MAX_BET = max(GAMBLIN_MIN_BET, _env_int("GAMBLIN_MAX_BET", 1000))
GAMBLIN_MAX_PLAYERS = _env_int("GAMBLIN_MAX_PLAYERS", 25)
GAMBLIN_MAX_MULT = _env_int("GAMBLIN_MAX_MULT", 500)             # cap on the 3-of-a-kind payouts
GAMBLIN_RTP = 0.92                                               # long-run return: 92 back per 100 bet
GAMBLIN_PREFIX = "gmb:"

# The Gamblin reels are WEIGHTED (rare symbols are rarer). Every payout below is
# computed from these exact weights, so the odds shown are the odds you get.
G_SYMS = ["🍒", "🍋", "🍉", "🍇", "⭐", "7️⃣"]
G_WEIGHTS = [24, 21, 18, 16, 12, 9]
G_P = [w / sum(G_WEIGHTS) for w in G_WEIGHTS]


def _floor1(x: float) -> float:
    return math.floor(x * 10 + 1e-9) / 10


def _g_mult(p: float, cap: float | None = None) -> float:
    m = _floor1(GAMBLIN_RTP / p)
    return min(cap, m) if cap else m


def _fx(m: float) -> str:
    return f"x{m:g}"


# How a Slots Gamblin bet pays. You pick ONE symbol for each of the 3 reels and bet once. After the spin, the number of
# reels that matched your pick (1, 2 or 3) decides the payout. The multipliers are worked out from the exact chances
# of YOUR picks, so rarer picks pay more, and over a long time the house keeps only (100 - GAMBLIN_RTP)%.
#   - 1 match pays at least x1.2 (a win is always a real profit),
#   - 2 matches pay more, and 3 matches (all three) pay a big bonus.
G_TIER_SHARES = (0.55, 0.30, 0.15)          # how the long-run return is split between 1, 2 and 3 matches


def _g_match_chances(picks) -> list[float]:
    """Chance of EXACTLY k matches (k = 0..3) for these three picks (symbol indexes)."""
    ps = [G_P[i] for i in picks]
    out = [0.0, 0.0, 0.0, 0.0]
    for mask in range(8):
        pr, k = 1.0, 0
        for r in range(3):
            if mask >> r & 1:
                pr *= ps[r]
                k += 1
            else:
                pr *= 1 - ps[r]
        out[k] += pr
    return out


def _g_tiers(picks) -> dict[int, tuple[float, float]]:
    """{matches: (chance, multiplier)} for matches 1..3. Fair to the exact odds of these picks (house edge only)."""
    ch = _g_match_chances(picks)
    m1 = max(MIN_WIN_MULT, G_TIER_SHARES[0] * GAMBLIN_RTP / ch[1])
    rest = max(0.0, GAMBLIN_RTP - m1 * ch[1])
    s2, s3 = G_TIER_SHARES[1], G_TIER_SHARES[2]
    m2 = rest * (s2 / (s2 + s3)) / ch[2]
    m3 = rest * (s3 / (s2 + s3)) / ch[3]
    return {1: (ch[1], _floor1(m1)), 2: (ch[2], _floor1(m2)), 3: (ch[3], min(GAMBLIN_MAX_MULT, _floor1(m3)))}


def _g_tier_text(picks) -> str:
    t = _g_tiers(picks)
    win = sum(c for c, _ in t.values())
    return (f"1 match → **{_fx(t[1][1])}** · 2 matches → **{_fx(t[2][1])}** · all 3 → **{_fx(t[3][1])}** (bonus)\n"
            f"Chance of at least one match: **{win * 100:.0f}%**")


GAMBLIN: "GamblinSession | None" = None
GAMBLIN: "GamblinSession | None" = None


def gamblin_block_text(feature: str) -> str | None:
    """A friendly 'paused' note while Gamblin runs, else None."""
    if GAMBLIN is None:
        return None
    where = f" in <#{GAMBLIN_CHANNEL_ID}>" if GAMBLIN_CHANNEL_ID else ""
    return f"🎲 **Gamblin** is running{where} — {feature} is paused until it's over. Back soon! {MILO_EMOJI}"


def _gb(label: str, cid: str, style: str = "grey", disabled: bool = False) -> discord.ui.Button:
    styles = {
        "green": discord.ButtonStyle.success, "blue": discord.ButtonStyle.primary,
        "grey": discord.ButtonStyle.secondary, "red": discord.ButtonStyle.danger,
    }
    return discord.ui.Button(label=label, custom_id=cid, style=styles[style], disabled=disabled)


def _gview(*buttons: discord.ui.Button, per_row: int = 4) -> discord.ui.View:
    """A message's buttons, at most `per_row` (default 4) in a row: on a phone more than that gets squeezed and Discord cuts the labels to "…".
    Buttons have no callbacks: the raw on_interaction listener handles them."""
    view = discord.ui.View(timeout=1800)
    if len(buttons) > per_row * 5:
        per_row = 5                                       # Discord allows 5 rows: a very long list has to use all of it
    for k, b in enumerate(buttons):
        b.row = k // per_row
        view.add_item(b)
    return view


@dataclass
class GPlayer:
    uid: int
    pending: int = 0                 # points locked in bets that haven't resolved yet
    net: int = 0                     # profit/loss this session
    round_net: int = 0
    played: int = 0                  # bets settled this session (for /gamblinstats)
    wagered: int = 0
    best_win: int = 0
    draft: list = field(default_factory=lambda: [None, None, None])   # Slots Gamblin: the symbol picked on each reel (index) while choosing
    quick: int | None = None         # Slots Gamblin: a Quick Select (three of a kind) is active
    picks: tuple | None = None       # Slots Gamblin: the locked-in picks
    stake: int = 0                   # Slots Gamblin: the locked-in bet

    def reset_round(self) -> None:
        self.draft, self.quick, self.picks, self.stake, self.round_net = [None, None, None], None, None, 0, 0


def _g_avail(p: GPlayer) -> int:
    return POINTS.points(p.uid) - p.pending


class GamblinSession:
    NAME = "Gamblin"
    EMOJI = "🎰"
    JOIN_ID = "gmb:join"
    hosted_by = 0                        # the player's id when a player hosts this game with a game token (/host); such a game is not "today's game"

    @property
    def total_rounds(self) -> int:
        return GAMBLIN_ROUNDS

    def _on_end(self) -> None:
        """Runs once when a session ends (normally OR stopped early): a player's
        POSITIVE session profit counts towards the all-time leaderboard."""
        if getattr(self, "_credited", False):
            return
        self._credited = True
        for p in self.players.values():
            if p.net > 0:
                POINTS.add_earned(p.uid, p.net)
            if p.played:
                POINTS.record_session(p.uid, self.NAME, p.net, p.best_win, p.wagered)
                found = _game_by_name(self.NAME)                                # by the session's own name (the Slots game calls itself "Gamblin")
                kind = found[0] if (found and not self.hosted_by) else None      # a hosted game still counts as "a Gamblin game", but not as today's game
                EXTRAS.quest_progress(p.uid, "gamblin", kind=kind)
                EXTRAS.quest_progress(p.uid, "gamblin_wagered", p.wagered)
                if p.net > 0:
                    EXTRAS.quest_progress(p.uid, "gamblin_win")

    def __init__(self, channel, started_by: int) -> None:
        self.channel = channel
        self.started_by = started_by
        self.players: dict[int, GPlayer] = {}
        self.phase = "lobby"             # lobby -> betting -> ending
        self.round = 0
        self.stage = 0                   # which reel's betting window (1-3)
        self.window_open = False
        self.deadline = 0.0
        self.reels: list[str] = []
        self.revealed = 0
        self.msg: discord.Message | None = None
        self.lobby_msg: discord.Message | None = None
        self.task: asyncio.Task | None = None
        self.shutting_down = False
        self.aborted = False
        self.potion_notes: list[str] = []

    # ---- small helpers ---------------------------------------------------
    async def _send(self, **kw):
        kw.setdefault("allowed_mentions", discord.AllowedMentions.none())
        try:
            return await self.channel.send(**kw)
        except discord.HTTPException:
            logger.warning("Gamblin: couldn't post a message", exc_info=True)
            return None

    async def _edit(self, msg, **kw):
        if msg is None:
            return
        try:
            await msg.edit(**kw)
        except discord.HTTPException:
            logger.warning("Gamblin: couldn't edit a message", exc_info=True)

    def _settle(self, p: GPlayer, stake: int, payout: int) -> int:
        """A bet resolved: release the hold and move the real balance. Returns profit."""
        p.pending -= stake
        full, payout = payout, cap_payout(stake, payout)
        if payout < full:
            self.potion_notes.append(f"🧢 <@{p.uid}> win capped at **+{MAX_WIN_CAP:,}**")
        delta = payout - stake
        p.played += 1
        p.wagered += stake
        p.best_win = max(p.best_win, delta)
        POINTS.apply_gamble(p.uid, delta)
        p.net += delta
        p.round_net += delta
        note_result(p.uid, delta)
        extra, note = potion_on_settle(p.uid, stake, payout)      # a potion bonus moves the balance only: not profit, not leaderboard
        if extra:
            POINTS.add_balance(p.uid, extra)
            EXTRAS.econ_add("in", "potions", extra)
            self.potion_notes.append(note)
        return delta

    async def _post_notes(self) -> None:
        """Potion bonuses and auto-claimed quests of the people at this table."""
        lines, self.potion_notes = self.potion_notes, []
        for uid in self.players:
            got = sum(n for n, _ in EXTRAS.quest_news.get(uid, []))
            if got and self.phase == "ending":
                lines.append(f"📜 <@{uid}> quests done: **+{got:,}** paid automatically")
                EXTRAS.quest_news.pop(uid, None)
        if lines:
            await self._send(content="\n".join(lines)[:2000])

    # ---- the whole show ----------------------------------------------------
    async def run(self) -> None:
        global GAMBLIN
        try:
            await self._lobby()
            if not self.players:
                await self._send(content=f"{self.EMOJI} Nobody joined, so {self.NAME} is cancelled. Everything's back to normal! 🐾")
            else:
                for r in range(1, self.total_rounds + 1):
                    await self._play_round(r)
                    await self._post_notes()
                    if getattr(self, "stop_early", False):
                        break
                    if r < self.total_rounds:
                        await asyncio.sleep(8)
                await self._finish()
                await self._winner_card()
        except asyncio.CancelledError:
            self.aborted = True
            self.phase = "ending"
            self.window_open = False
            logger.info("Gamblin was stopped early.")
            note = (
                f"{self.EMOJI} Milo is restarting, so {self.NAME} ended early. Bets that hadn't landed yet were never charged."
                if self.shutting_down else
                f"{self.EMOJI} {self.NAME} was ended early by a manager. Bets that hadn't landed yet were never charged."
            )
            await self._send(content=note)
        except Exception:
            logger.exception("Gamblin crashed -- ending the session safely")
            self.aborted = True
            await self._send(content=f"{self.EMOJI} Something broke, so {self.NAME} ended early. Unresolved bets were never charged.")
        finally:
            for p in self.players.values():
                p.pending = 0
            self.phase = "ending"
            self.window_open = False
            if self.msg is not None:
                await self._edit(self.msg, view=None)
            try:
                self._on_end()
            except Exception:
                logger.exception("%s end-of-session hook failed", self.NAME)
            if GAMBLIN is self:
                GAMBLIN = None
        await self._post_notes()
        if self.players:
            lines = [f"<@{p.uid}> {p.net:+,}" for p in sorted(self.players.values(), key=lambda q: -q.net)]
            await log_event(
                f"{self.EMOJI} {self.NAME} {'ended early' if self.aborted else 'finished'} — {len(self.players)} players:\n" + "\n".join(lines)
            )
        if not self.shutting_down:
            ok, people, detail = await POINTS.flush("gamblin")
            if ok:
                logger.info("Gamblin: saved to Upstash (%d people).", people)
            else:
                logger.warning("Gamblin: save failed (%s) -- autosave will retry.", detail)

    def _lobby_embed(self, end_ts: int) -> discord.Embed:
        return discord.Embed(
            title="🎰 GAMBLIN is starting!",
            description=(
                "**[ ❔ | ❔ | ❔ ]**\n"
                f"Press **Join** to play with your {PTS_NAME}. Starts <t:{end_ts}:R>.\n\n"
                f"• {GAMBLIN_ROUNDS} rounds · bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)}\n"
                "• Pick **one symbol for each of the 3 reels**, then bet. Match 1, 2 or all 3 reels to win\n"
                "• Your winnings count towards the **leaderboard**\n"
                "• Everything is buttons — no typing needed\n"
                "• `/slots`, `/ask` and `/solo` are paused until it's over"
            ),
            color=discord.Color.gold(),
        )

    async def _lobby(self) -> None:
        end_ts = int(time.time()) + GAMBLIN_LOBBY_SECONDS
        embed = self._lobby_embed(end_ts)
        self.lobby_msg = await self._send(
            content="@everyone", embed=embed, view=_gview(_gb(f"Join {self.NAME}", self.JOIN_ID, "green"), _potion_button()),
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )
        if self.lobby_msg is None:
            raise RuntimeError("couldn't post the lobby message (check Milo's permissions in the Gamblin channel)")
        await asyncio.sleep(GAMBLIN_LOBBY_SECONDS)
        self.phase = "betting"
        try:
            await self.lobby_msg.delete()
        except discord.HTTPException:
            pass

    def _chances_line(self) -> str:
        return " · ".join(f"{s} {p * 100:.0f}%" for s, p in zip(G_SYMS, G_P))

    def _round_embed(self, status: str) -> discord.Embed:
        shown = [self.reels[i] if i < self.revealed else "❔" for i in range(3)]
        embed = discord.Embed(
            title=f"🎰 Gamblin — Round {self.round}/{GAMBLIN_ROUNDS}",
            description=f"**[ {' | '.join(shown)} ]**\n{status}",
            color=discord.Color.gold(),
        )
        if self.phase == "betting" and self.window_open:
            embed.add_field(name="How it pays", inline=False, value=(
                "Pick **one symbol per reel**, then bet. After the spin you win if **any** of your picks match their reel.\n"
                "More matches pay more, and **all 3** matching pays a big bonus. Your exact payouts are shown before you lock in.\n"
                f"Chance a reel shows each symbol: {self._chances_line()}"))
        embed.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)} · one bet per round")
        return embed

    async def _play_round(self, r: int) -> None:
        self.round = r
        self.reels = random.choices(G_SYMS, weights=G_WEIGHTS, k=3)   # same weights as the odds
        self.revealed = 0
        for p in self.players.values():
            p.reset_round()
        self.phase = "betting"
        self.stage = 1
        self.deadline = time.time() + GAMBLIN_BET_SECONDS
        self.msg = await self._send(
            embed=self._round_embed(f"Bets close <t:{int(self.deadline)}:R>\nTap **Pick your reels**."),
            view=_gview(_gb("🎰 Pick your reels", "gmb:open", "green")),
        )
        if self.msg is None:
            raise RuntimeError("couldn't post the round message")
        self.window_open = True
        await asyncio.sleep(GAMBLIN_BET_SECONDS)
        self.window_open = False                       # sync from here on: no late bets can sneak in

        bettors = [p for p in self.players.values() if p.stake and p.picks]
        if not bettors:
            self.empty_rounds = getattr(self, "empty_rounds", 0) + 1
            note = "Nobody bet this round."
            if self.empty_rounds >= 2:
                self.stop_early = True
                note += " Two quiet rounds in a row, so the table is closing."
            await self._edit(self.msg, embed=self._round_embed(note), view=None)
            return
        self.empty_rounds = 0

        for stage in (1, 2, 3):                        # the spin: one reel at a time
            self.stage = stage
            await self._edit(self.msg, embed=self._round_embed(f"🌀 Reel {stage} is spinning…"), view=None)
            await asyncio.sleep(2.2)
            self.revealed = stage
        await self._edit(self.msg, embed=self._round_embed("Round over!"), view=None)
        await self._results(bettors)

    async def _results(self, bettors: list) -> None:
        lines = []
        for p in bettors:
            picks, stake = p.picks, p.stake
            hits = [G_SYMS[picks[i]] == self.reels[i] for i in range(3)]
            k = sum(hits)
            marks = " ".join(f"{G_SYMS[picks[i]]}{'✅' if hits[i] else '❌'}" for i in range(3))
            if k:
                mult = _g_tiers(picks)[k][1]
                profit = self._settle(p, stake, _pk_payout(stake, mult))
                lines.append(f"✅ <@{p.uid}> {marks} · {k}/3 · bet **{stake:,}** ({_fx(mult)}) → **+{profit:,}**")
            else:
                self._settle(p, stake, 0)
                lines.append(f"❌ <@{p.uid}> {marks} · 0/3 · bet **{stake:,}** → −{stake:,}")
        movers = [p for p in self.players.values() if p.round_net]
        if movers:
            lines += ["", "**Round result**"] + [f"<@{p.uid}> {p.round_net:+,} → balance **{_bal_show(p.uid)}**"
                                                for p in sorted(movers, key=lambda q: -q.round_net)]
        embed = discord.Embed(title=f"🎰 Final: [ {' | '.join(self.reels)} ]", description="\n".join(lines)[:4000], color=discord.Color.gold())
        await self._send(embed=embed)

    async def _winner_card(self) -> None:
        """A separate, specially designed message for the biggest winner (in the design they bought)."""
        if not self.players:
            return
        top = max(self.players.values(), key=lambda p: (p.net, -p.uid))
        if top.net <= 0:
            return
        stats = POINTS.stats.get(top.uid, {})
        await self._send(embed=_render_win_card(
            style_of(top.uid, "win"), top.uid, f"{self.EMOJI} {self.NAME}", top.net, top.best_win,
            top.best_win > stats.get("bw", 0), stats.get("s", 0) + 1))

    async def _finish(self) -> None:
        self.phase = "ending"
        ranked = sorted(self.players.values(), key=lambda q: (-q.net, q.uid))
        medals = ["🥇", "🥈", "🥉"]
        lines = [
            f"{medals[i] if i < 3 else f'`#{i + 1}`'} <@{p.uid}> — **{p.net:+,}** (balance {_bal_show(p.uid)})"
            + (f" · 🏆 +{p.net:,} to leaderboard" if p.net > 0 else "")
            for i, p in enumerate(ranked)
        ]
        embed = discord.Embed(
            title="🎰 Gamblin is over!",
            description="\n".join(lines)[:4000] + f"\n\n💾 Saving everyone's {PTS_NAME}… `/slots` and `/ask` are back!",
            color=discord.Color.gold(),
        )
        await self._send(embed=embed)


# ---- button handling (raw on_interaction -> here) -------------------------------------
async def _gpanel(interaction: discord.Interaction, text: str, view: discord.ui.View | None = None) -> None:
    """Show a private panel: edit it in place if the click came from one, else open a new one."""
    msg = interaction.message
    if msg is not None and msg.flags.ephemeral:
        await interaction.response.edit_message(content=text, view=view)
    else:
        kwargs = {"view": view} if view is not None else {}
        await interaction.response.send_message(text, ephemeral=True, **kwargs)


def _gstake_error(p: GPlayer, amt: int) -> str | None:
    avail = _g_avail(p)
    if amt < GAMBLIN_MIN_BET:
        return f"Minimum bet is {pfmt(GAMBLIN_MIN_BET)}."
    if amt > GAMBLIN_MAX_BET:
        return f"Maximum bet is {pfmt(GAMBLIN_MAX_BET)}."
    if amt > avail:
        return f"You only have {pfmt(avail)} free to bet."
    return loss_limit_error(p.uid, p.pending + amt)


# ---- Slots Gamblin panels -----------------------------------------------------------------------------
# These are Discord "Components V2" layouts (discord.py 2.6+): text headings between rows of buttons, so the
# panel can look like   REEL 1 / 🍒 🍋 🍇 ⭐ 7️⃣  ...  Quick Select ...  Bet →.
# Which symbols you picked is kept on your GPlayer, so every click just redraws the panel from that.
def _g_text(text: str) -> discord.ui.TextDisplay:
    return discord.ui.TextDisplay(text[:3900])


def _g_layout(*items) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=1800)       # buttons have no callbacks: the raw on_interaction listener handles them
    for item in items:
        view.add_item(item)
    return view


def _g_rows(buttons: list) -> list:
    """Split buttons into rows of 3 (6 symbols = 2 neat rows; a row holds at most 5)."""
    return [discord.ui.ActionRow(*buttons[i:i + 3]) for i in range(0, len(buttons), 3)]


GAMBLIN_BET_PERCENTS = (5, 10, 25, 30, 40, 50, 75, 100)         # quick-bet buttons, as % of the table's max bet


def _g_bet_steps(top: int) -> list[int]:
    return sorted({top * p // 100 for p in GAMBLIN_BET_PERCENTS if top * p // 100 >= GAMBLIN_MIN_BET})


def _g_bet_options(avail: int, cap: int, top: int | None = None) -> list[tuple[str, int, str]]:
    """(label, amount, colour) of the quick-bet buttons: the steps you can afford, then your own limit in red
    (all you have) when it isn't one of them. The label is just the number."""
    steps = _g_bet_steps(top or GAMBLIN_MAX_BET)
    out = [(str(a), a, "grey") for a in steps if a <= cap]
    if cap >= GAMBLIN_MIN_BET and cap not in steps:
        out.append((str(cap), cap, "red"))
    return out


def _g_picker_layout(p: GPlayer, note: str = "") -> discord.ui.LayoutView:
    # Discord allows 40 components per message: this layout uses 39 (kept under on purpose).
    ready = all(d is not None for d in p.draft)
    locked_quick = p.quick is not None
    items: list = []
    for r in range(3):
        pick = f"  ▸  {G_SYMS[p.draft[r]]}" if p.draft[r] is not None else ""
        title = f"**REEL {r + 1}**{pick}"
        if r == 0:
            title = ("## 🎰 Pick your reels\nPick **one symbol on each reel**, or use **Quick Select** for three of a kind."
                     + (f"\n{note}" if note else "") + f"\n\n{title}")
        items.append(_g_text(title))
        items += _g_rows([_gb(sym, f"gmb:r:{r}:{i}", "green" if p.draft[r] == i else "grey", disabled=locked_quick)
                          for i, sym in enumerate(G_SYMS)])
    items.append(_g_text("**QUICK SELECT**" + ("  (press the green one again to undo)" if locked_quick else "")))
    items += _g_rows([_gb(sym * 3, f"gmb:q:{i}", "green" if p.quick == i else "grey", disabled=locked_quick and p.quick != i)
                      for i, sym in enumerate(G_SYMS)])
    items.append(discord.ui.ActionRow(
        _gb("Bet →", "gmb:go", "blue", disabled=not ready),
        _gb("Clear", "gmb:clr", "grey", disabled=not ready and p.quick is None and all(d is None for d in p.draft)),
    ))
    return _g_layout(*items)


def _g_picks_text(p: GPlayer) -> str:
    return "  ".join(G_SYMS[i] for i in p.draft)


def _g_stake_layout(p: GPlayer, note: str = "") -> discord.ui.LayoutView:
    avail = _g_avail(p)
    cap = min(avail, GAMBLIN_MAX_BET)
    head = (f"## 💰 Your bet\nYour reels: **{_g_picks_text(p)}**\n{_g_tier_text(p.draft)}\n"
            f"You have {pcompact(avail, True)} free (max bet {GAMBLIN_MAX_BET}). How much?" + (f"\n{note}" if note else ""))
    if cap < GAMBLIN_MIN_BET:
        return _g_layout(_g_text(head + f"\nYou need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet."),
                         discord.ui.ActionRow(_gb("← Reels", "gmb:edit", "grey")))
    buttons = [_gb(label, f"gmb:conf:{amt}", style) for label, amt, style in _g_bet_options(avail, cap)]
    buttons.append(_gb("✏️ Custom", "gmb:cust", "blue"))
    rows = _g_rows(buttons)                                  # 3 in a row, so phones don't squeeze them
    return _g_layout(_g_text(head), *rows, discord.ui.ActionRow(_gb("← Reels", "gmb:edit", "grey")))


def _g_confirm_layout(p: GPlayer, amt: int) -> discord.ui.LayoutView:
    t = _g_tiers(p.draft)
    rows = "\n".join(f"{k} match{'es' if k > 1 else ''} → **{_pk_payout(amt, t[k][1]):,}** back (+{_pk_payout(amt, t[k][1]) - amt:,})"
                     + (" · bonus" if k == 3 else "") for k in (1, 2, 3))
    text = (f"## 🔒 Lock your bet?\nReels: **{_g_picks_text(p)}** · bet **{amt:,}**\n{rows}\n"
            f"No match → −{amt:,}\n⚠️ Once locked, it can't be changed.")
    return _g_layout(_g_text(text), discord.ui.ActionRow(
        _gb(f"🔒 Lock {amt}", f"gmb:lock:{amt}", "green"), _gb("← Amount", "gmb:go", "grey")))


async def _gshow(interaction: discord.Interaction, layout: discord.ui.LayoutView) -> None:
    """Show a private panel: edit it in place if the click came from one, else open a new one."""
    msg = interaction.message
    if msg is not None and msg.flags.ephemeral:
        await interaction.response.edit_message(view=layout)
    else:
        await interaction.response.send_message(view=layout, ephemeral=True)


def _g_bet_error(g: "GamblinSession", p: GPlayer) -> str | None:
    if g.phase != "betting" or not g.window_open:
        return "⏳ Betting is closed right now — wait for the next round."
    if p.stake:
        return f"🔒 You're already locked in: {pfmt(p.stake)} on {'  '.join(G_SYMS[i] for i in p.picks)}."
    return None


class GamblinStakeModal(discord.ui.Modal):
    """The popup for typing your own bet amount (a popup, not a chat message)."""

    def __init__(self, cap: int) -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.amount = discord.ui.TextInput(
            label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{cap})", placeholder=str(cap), min_length=1, max_length=7,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if type(g) is GamblinSession else None
        if p is None:
            await interaction.response.send_message("🎰 That Gamblin session is over.", ephemeral=True)
            return
        err = _g_bet_error(g, p)
        raw = str(self.amount.value).strip().replace(",", "")
        if err is None and not all(d is not None for d in p.draft):
            err = "Pick your reels first."
        if err is None and not raw.isdigit():
            err = "Numbers only please 🐾"
        if err is None:
            err = _gstake_error(p, int(raw))
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _gshow(interaction, _g_confirm_layout(p, int(raw)))


async def handle_gamblin_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    g = GAMBLIN
    if g is None or type(g) is not GamblinSession:
        await say("🎰 That Gamblin session is over — catch the next one! 🐾")
        return
    parts = custom_id.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id

    if action == "join":
        if g.phase != "lobby":
            await say("🎰 Gamblin already started — join the next one!")
        elif uid in g.players:
            await say("You're already in! 🎰")
        elif frozen_block(uid):
            await say(frozen_block(uid))
        elif len(g.players) >= GAMBLIN_MAX_PLAYERS:
            await say("🎰 The table is full!")
        elif POINTS.points(uid) < GAMBLIN_MIN_BET:
            await say(f"You need at least {pfmt(GAMBLIN_MIN_BET)} to play (you have {POINTS.points(uid)}). Win some in `/slots`!")
        else:
            g.players[uid] = GPlayer(uid)
            await interaction.response.send_message(
                f"🎰 <@{uid}> is participating! ({len(g.players)} in)",
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            )
        return

    if action == "open":                          # "Pick your reels" on the round message: anyone can sit down while betting is open
        if g.phase != "betting" or not g.window_open:
            await say("⏳ Betting is closed right now — wait for the next round.")
            return
        err = _join_table(g, uid, GPlayer, "🎰")
        if err:
            await say(err)
            return
        p = g.players[uid]
        err = _g_bet_error(g, p)
        if err:
            await say(err)
            return
        await _gshow(interaction, _g_picker_layout(p))
        return

    p = g.players.get(uid)
    if p is None:
        await say("🎰 You're not in this Gamblin — tap **Pick your reels** during the betting window!")
        return
    err = _g_bet_error(g, p)
    if err:
        await say(err)
        return
    ready = all(isinstance(d, int) for d in p.draft)

    if action == "r" and len(parts) == 4 and parts[2] in ("0", "1", "2") and parts[3].isdigit() and int(parts[3]) < len(G_SYMS):
        r, sym = int(parts[2]), int(parts[3])
        if p.quick is not None:
            await say("⚡ Quick Select is on — press **Bet →**, or undo it first.")
            return
        p.draft[r] = None if p.draft[r] == sym else sym          # press again to un-pick
        await _gshow(interaction, _g_picker_layout(p))
        return
    if action == "q" and len(parts) == 3 and parts[2].isdigit() and int(parts[2]) < len(G_SYMS):
        sym = int(parts[2])
        if p.quick == sym:                                       # pressing the active quick button undoes it
            p.quick, p.draft = None, [None, None, None]
        elif p.quick is not None:
            await say("⚡ Quick Select is on — press **Bet →**, or undo it first.")
            return
        else:
            p.quick, p.draft = sym, [sym, sym, sym]
        await _gshow(interaction, _g_picker_layout(p))
        return
    if action == "clr":
        p.quick, p.draft = None, [None, None, None]
        await _gshow(interaction, _g_picker_layout(p))
        return
    if action == "edit":
        await _gshow(interaction, _g_picker_layout(p))
        return
    if action in ("go", "cust", "conf", "lock") and not ready:
        await _gshow(interaction, _g_picker_layout(p, "👆 Pick a symbol on **every** reel first (or use Quick Select)."))
        return
    if action == "go":
        await _gshow(interaction, _g_stake_layout(p))
        return
    if action == "cust":
        cap = min(_g_avail(p), GAMBLIN_MAX_BET)
        if cap < GAMBLIN_MIN_BET:
            await say(f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet.")
            return
        await interaction.response.send_modal(GamblinStakeModal(cap))
        return
    if action in ("conf", "lock") and len(parts) == 3 and parts[2].isdigit():
        amt = int(parts[2])
        err = _gstake_error(p, amt)
        if err is not None:
            await say(err)
            return
        if action == "conf":
            await _gshow(interaction, _g_confirm_layout(p, amt))
            return
        # lock: instant memory work, no awaits between the checks and the commit.
        p.picks, p.stake = tuple(p.draft), amt
        p.pending += amt
        await _gshow(interaction, _g_layout(_g_text(
            f"## 🔒 Locked\n**{pfmt(amt)}** on **{'  '.join(G_SYMS[i] for i in p.picks)}**\n{_g_tier_text(p.picks)}\n"
            "Wait for the reels — good luck! 🍀")))
        return

    await say("That button looks broken — tap **Pick your reels** again.")


async def _gamblin_shutdown() -> None:
    """Called from close(): stop a live session cleanly before the final save."""
    g = GAMBLIN
    if g is None or g.task is None:
        return
    g.shutting_down = True
    g.task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(g.task), timeout=5)
    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
        pass


