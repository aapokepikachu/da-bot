# Milo / games.py: Gamblin games: Blackjack, Duck Race, Roulette, Lucky Dice, Higher or Lower.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🃏 BLACKJACK GAMBLIN -- started from ?gamblin (pick "Blackjack", or ?gamblin bj)
#
# Button-only, runs in GAMBLIN_CHANNEL_ID, and halts exactly the same things as
# every other Gamblin game (/slots, /ask + think buttons, /grouptrivia, autosave). Only one
# Gamblin of either kind can run at a time.
#
# Rules: 6 decks, fresh shoe every round. Dealer stands on all 17s. Blackjack pays
# 3:2 (rounded down). Win = 1:1, push = stake back. You can Hit, Stand or Double
# down (first two cards only). No split / insurance / surrender. If the dealer has
# blackjack the round ends at once (you can't double into it).
#
# Leaderboard: a player's POSITIVE session profit is added to their all-time
# "total earned" when the session ends (so winning counts, but you can't farm the
# board by winning and losing over and over within one session).
# ---------------------------------------------------------------------------
GAMBLIN_BJ_ROUNDS = _env_int("GAMBLIN_BJ_ROUNDS", 5)
GAMBLIN_BJ_BET_SECONDS = _env_int("GAMBLIN_BJ_BET_SECONDS", 30)
GAMBLIN_BJ_TURN_SECONDS = _env_int("GAMBLIN_BJ_TURN_SECONDS", 40)
BJ_PREFIX = "bj:"
_BJ_RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
_BJ_SUITS = ["♠", "♥", "♦", "♣"]
_BJ_FACE = {"J", "Q", "K"}


def _bj_shoe() -> list[tuple[str, str]]:
    cards = [(r, s) for _ in range(6) for r in _BJ_RANKS for s in _BJ_SUITS]
    random.shuffle(cards)
    return cards


def _bj_total(cards) -> int:
    total = sum(11 if r == "A" else 10 if r in _BJ_FACE or r == "10" else int(r) for r, _ in cards)
    aces = sum(1 for r, _ in cards if r == "A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def _bj_is_natural(cards) -> bool:
    return len(cards) == 2 and _bj_total(cards) == 21


def _bj_fmt(cards, hide_second: bool = False) -> str:
    shown = [f"`{r}{s}`" for r, s in cards]
    if hide_second and len(shown) >= 2:
        shown = [shown[0], "`🂠`"]
    return " ".join(shown) if shown else "—"


@dataclass
class BJHand:
    cards: list
    bet: int
    status: str = ""                # "" = still playing; "stand" / "bust" / "bj"
    doubled: bool = False
    split: bool = False             # this hand came from a split (a two-card 21 on it is NOT a blackjack)


@dataclass
class BJPlayer(GPlayer):
    bet: int = 0                    # the opening bet this round (0 = didn't bet). Each hand keeps its own bet in BJHand.
    hands: list = field(default_factory=list)   # one hand, or two after a split

    def reset_round(self) -> None:
        super().reset_round()
        self.bet, self.hands = 0, []

    @property
    def done(self) -> bool:
        return bool(self.hands) and all(h.status for h in self.hands)

    @property
    def active(self) -> "BJHand | None":
        """The hand being played now: the first one that isn't finished (hand 1, then hand 2 after a split)."""
        return next((h for h in self.hands if not h.status), None)


def _bj_value(rank: str) -> int:
    return 11 if rank == "A" else 10 if rank in _BJ_FACE or rank == "10" else int(rank)


def _bj_can_split(p: "BJPlayer", avail: int) -> bool:
    """A pair (two cards of the same value, so K-Q counts), only once per round, and you must be able to cover a second bet."""
    h = p.active
    return (h is not None and len(p.hands) == 1 and len(h.cards) == 2
            and _bj_value(h.cards[0][0]) == _bj_value(h.cards[1][0]) and avail >= h.bet)


def _bj_do_split(p: "BJPlayer", shoe: list) -> bool:
    """Split the pair into two hands, each with the original bet and one new card. Returns True if they were aces
    (split aces get one card each and then stand, as at a real table). A 21 after a split is just 21, not a blackjack."""
    h = p.hands[0]
    first, second = h.cards
    h.cards, h.split = [first, shoe.pop()], True
    p.hands.append(BJHand([second, shoe.pop()], h.bet, split=True))
    p.pending += h.bet
    aces = first[0] == "A"
    for hand in p.hands:
        if aces or _bj_total(hand.cards) == 21:
            hand.status = "stand"
    return aces


def _bj_payout(h: BJHand, dealer_total: int, dealer_bj: bool) -> int:
    """What one hand gets back (its stake included). Blackjack pays 3:2, a win 1:1, a push returns the stake."""
    bet = h.bet
    if h.status == "bust":
        return 0
    if h.status == "bj" and not dealer_bj:
        return bet + bet * 3 // 2
    if dealer_bj:
        return bet if h.status == "bj" else 0
    total = _bj_total(h.cards)
    if dealer_total > 21 or total > dealer_total:
        return bet * 2
    return bet if total == dealer_total else 0


class BlackjackSession(GamblinSession):
    NAME = "Blackjack"
    EMOJI = "🃏"
    JOIN_ID = "bj:join"

    def __init__(self, channel, started_by: int) -> None:
        super().__init__(channel, started_by)
        self.bj = ""                 # "" -> "bet" -> "deal" -> "play" -> "dealer" -> "done"
        self.dealer: list = []
        self.shoe: list = []
        self.dirty = False
        self.empty_rounds = 0
        self.stop_early = False
        self._credited = False

    @property
    def total_rounds(self) -> int:
        return GAMBLIN_BJ_ROUNDS

    def _lobby_embed(self, end_ts: int) -> discord.Embed:
        return discord.Embed(
            title="🃏 BLACKJACK is starting!",
            description=(
                "**[ `A♠` | `K♥` ]**\n"
                f"Press **Join** to play with your {PTS_NAME}. Starts <t:{end_ts}:R>.\n\n"
                f"• {GAMBLIN_BJ_ROUNDS} rounds vs the dealer · bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)}\n"
                "• **Hit / Stand / Double / Split** — blackjack pays **3:2**, dealer stands on 17\n"
                "• Your winnings count towards the **leaderboard**\n"
                "• Everything is buttons — no typing needed\n"
                "• `/slots` and `/ask` are paused until it's over"
            ),
            color=discord.Color.dark_green(),
        )

    # ---- drawing the table ----------------------------------------------------
    def _badge(self, h: BJHand) -> str:
        return {"": "🤔 thinking…", "stand": "✋ stand", "bust": "💥 bust", "bj": "🂡 BLACKJACK"}[h.status]

    def _table_embed(self, status: str, *, reveal: bool = False, results: "dict[int, list[str]] | None" = None) -> discord.Embed:
        e = discord.Embed(
            title=f"🃏 Blackjack — Round {self.round}/{GAMBLIN_BJ_ROUNDS}", color=discord.Color.dark_green()
        )
        lines = [status, ""]
        if self.dealer:
            if reveal:
                lines.append(f"🎩 **Dealer:** {_bj_fmt(self.dealer)} = **{_bj_total(self.dealer)}**")
            else:
                lines.append(f"🎩 **Dealer:** {_bj_fmt(self.dealer, hide_second=True)}")
            lines.append("")
        for p in self.players.values():
            if not p.bet or not p.hands:
                continue
            res = (results or {}).get(p.uid, [])
            if len(p.hands) == 1:
                h = p.hands[0]
                line = f"<@{p.uid}> {_bj_fmt(h.cards)} = **{_bj_total(h.cards)}** · bet {h.bet:,}{' ⏫' if h.doubled else ''} · {self._badge(h)}"
                if res:
                    line += f"  →  {res[0]}"
                lines.append(line)
            else:                                                     # split: one line per hand
                lines.append(f"<@{p.uid}> ✂️ **split**")
                for i, h in enumerate(p.hands):
                    line = f"　↳ **Hand {i + 1}:** {_bj_fmt(h.cards)} = **{_bj_total(h.cards)}** · bet {h.bet:,}{' ⏫' if h.doubled else ''} · {self._badge(h)}"
                    if i < len(res):
                        line += f"  →  {res[i]}"
                    lines.append(line)
        e.description = "\n".join(lines)[:4000]
        e.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)} · blackjack pays 3:2")
        return e

    # ---- one round --------------------------------------------------------------
    async def _play_round(self, r: int) -> None:
        self.round = r
        self.phase = "betting"
        self.bj = "bet"
        self.dealer, self.shoe, self.dirty = [], _bj_shoe(), False
        for p in self.players.values():
            p.reset_round()

        secs = GAMBLIN_BJ_BET_SECONDS
        self.deadline = time.time() + secs
        embed = discord.Embed(
            title=f"🃏 Blackjack — Round {r}/{GAMBLIN_BJ_ROUNDS}",
            description=(
                f"💰 **Place your bets!** Closing <t:{int(self.deadline)}:R>\n"
                f"Press **Place bet** — bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)}. "
                "New players can sit down any round."
            ),
            color=discord.Color.dark_green(),
        )
        self.msg = await self._send(embed=embed, view=_gview(_gb("💰 Place bet", "bj:bet", "green")))
        if self.msg is None:
            raise RuntimeError("couldn't post the round message")
        self.window_open = True
        await asyncio.sleep(secs)
        self.window_open = False                    # sync from here: no late bets

        bettors = [p for p in self.players.values() if p.bet > 0]
        if not bettors:
            self.empty_rounds += 1
            self.bj = "done"
            note = "Nobody bet this round."
            if self.empty_rounds >= 2:
                self.stop_early = True
                note += " Two quiet rounds in a row, so the table is closing."
            await self._edit(self.msg, embed=self._table_embed(note), view=None)
            return
        self.empty_rounds = 0

        # deal
        self.bj = "deal"
        for p in bettors:
            hand = BJHand([self.shoe.pop(), self.shoe.pop()], p.bet)
            if _bj_is_natural(hand.cards):
                hand.status = "bj"
            p.hands = [hand]
        self.dealer = [self.shoe.pop(), self.shoe.pop()]
        dealer_bj = _bj_is_natural(self.dealer)

        # player turns
        if not dealer_bj and any(not p.done for p in bettors):
            self.bj = "play"
            self.deadline = time.time() + GAMBLIN_BJ_TURN_SECONDS
            play_view = _gview(_gb("🃏 My hand", "bj:hand", "blue"))
            status = f"🃏 **Your move!** Tap **My hand** to Hit / Stand / Double / Split. Auto-stand <t:{int(self.deadline)}:R>"
            await self._edit(self.msg, embed=self._table_embed(status), view=play_view)
            last = time.time()
            while time.time() < self.deadline and any(not p.done for p in bettors):
                await asyncio.sleep(0.5)
                if self.dirty and time.time() - last >= 3:
                    self.dirty, last = False, time.time()
                    await self._edit(self.msg, embed=self._table_embed(status), view=play_view)
        self.bj = "dealer"                           # sync: no more actions
        for p in bettors:
            for h in p.hands:
                if not h.status:
                    h.status = "stand"

        # dealer
        await self._edit(self.msg, embed=self._table_embed("🎩 **Dealer reveals…**", reveal=True), view=None)
        await asyncio.sleep(1.5)
        if not dealer_bj and any(h.status == "stand" for p in bettors for h in p.hands):
            while _bj_total(self.dealer) < 17:
                self.dealer.append(self.shoe.pop())
                await self._edit(self.msg, embed=self._table_embed("🎩 **Dealer draws…**", reveal=True), view=None)
                await asyncio.sleep(1.5)

        # settle
        dt = _bj_total(self.dealer)
        results: dict[int, list[str]] = {}
        for p in bettors:
            results[p.uid] = []
            for h in p.hands:
                profit = self._settle(p, h.bet, _bj_payout(h, dt, dealer_bj))
                results[p.uid].append(f"✅ **+{profit:,}**" if profit > 0 else ("🤝 push" if profit == 0 else f"❌ **{profit:,}**"))
        self.bj = "done"
        verdict = "🂡 **Dealer has blackjack!**" if dealer_bj else (f"🎩 Dealer busts with {dt}!" if dt > 21 else f"🎩 Dealer stands on {dt}.")
        await self._edit(self.msg, embed=self._table_embed(f"{verdict}\n**Round over!**", reveal=True, results=results), view=None)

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
            title="🃏 Blackjack is over!",
            description="\n".join(lines)[:4000] + f"\n\n💾 Saving everyone's {PTS_NAME}… `/slots` and `/ask` are back!",
            color=discord.Color.dark_green(),
        )
        await self._send(embed=embed)


# ---- button handling (raw on_interaction -> here) -------------------------------------
async def _bj_stake_panel(interaction, p: BJPlayer) -> None:
    avail = _g_avail(p)
    cap = min(avail, GAMBLIN_MAX_BET)
    if cap < GAMBLIN_MIN_BET:
        await _gpanel(interaction, f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet (you have {avail:,}).")
        return
    buttons = [_gb(label, f"bj:conf:{amt}", style) for label, amt, style in _g_bet_options(avail, cap)]
    buttons.append(_gb("✏️ Custom", "bj:cust", "blue"))
    text = (
        f"🃏 **How much do you want to bet this round?**\n"
        f"You have {pcompact(avail, True)} free (max bet {GAMBLIN_MAX_BET}). Blackjack pays 3:2, win pays 1:1."
    )
    await _gpanel(interaction, text, _gview(*buttons))


async def _bj_confirm_panel(interaction, amt: int) -> None:
    text = f"Sit down with {pcompact(amt, True)}?\n⚠️ Once locked, it can't be changed (you can still Double later if you have the {PTS_NAME})."
    await _gpanel(interaction, text, _gview(
        _gb(f"🔒 Lock {amt}", f"bj:lock:{amt}", "green"),
        _gb("← Back", "bj:bet", "grey"),
    ))


def _bj_bet_error(g: "BlackjackSession", p: BJPlayer) -> str | None:
    if g.bj != "bet" or not g.window_open:
        return "⏳ Bets are closed right now — wait for the next round."
    if p.bet:
        return f"🔒 You already bet {p.bet:,} this round."
    return None


async def _bj_hand_panel(interaction, g: "BlackjackSession", p: BJPlayer, note: str = "") -> None:
    lines = []
    if note:
        lines += [note, ""]
    lines.append(f"🎩 Dealer shows: {_bj_fmt(g.dealer, hide_second=True)}" if g.bj == "play" else f"🎩 Dealer: {_bj_fmt(g.dealer)}")
    now = p.active
    for i, h in enumerate(p.hands):
        name = f"Hand {i + 1}" if len(p.hands) > 1 else "Your hand"
        arrow = "▶ " if h is now and len(p.hands) > 1 else ""
        state = {"": "", "stand": " · ✋ stand", "bust": " · 💥 bust", "bj": " · 🂡 BLACKJACK"}[h.status]
        lines.append(f"{arrow}🃏 {name}: {_bj_fmt(h.cards)} = **{_bj_total(h.cards)}** · 💰 {h.bet:,}{' (doubled)' if h.doubled else ''}{state}")
    view = None
    if now is not None:
        buttons = [_gb("🃏 Hit", "bj:hit", "green"), _gb("✋ Stand", "bj:stand", "grey")]
        if len(now.cards) == 2 and not now.doubled and _g_avail(p) >= now.bet:
            buttons.append(_gb("⏫ Double", "bj:dbl", "red"))
        if _bj_can_split(p, _g_avail(p)):
            buttons.append(_gb("✂️ Split", "bj:split", "blue"))
        view = _gview(*buttons)
    else:
        lines.append("🂡 Blackjack! Waiting for the dealer." if all(h.status == "bj" for h in p.hands) else
                     "💥 Bust!" if all(h.status == "bust" for h in p.hands) else "✋ You're done — wait for the dealer.")
    await _gpanel(interaction, "\n".join(lines), view)


class BJStakeModal(discord.ui.Modal):
    """Popup for typing your own blackjack bet."""

    def __init__(self, cap: int) -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.amount = discord.ui.TextInput(
            label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{cap})", placeholder=str(cap), min_length=1, max_length=7,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if isinstance(g, BlackjackSession) else None
        if p is None:
            await interaction.response.send_message("🃏 That Blackjack table is closed.", ephemeral=True)
            return
        err = _bj_bet_error(g, p)
        raw = str(self.amount.value).strip().replace(",", "")
        if err is None and not raw.isdigit():
            err = "Numbers only please 🐾"
        if err is None:
            err = _gstake_error(p, int(raw))
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _bj_confirm_panel(interaction, int(raw))


async def handle_bj_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    g = GAMBLIN
    if not isinstance(g, BlackjackSession):
        await say("🃏 That Blackjack table is closed — catch the next one! 🐾")
        return
    parts = custom_id.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id

    def try_join() -> str | None:
        """Add the clicker to the table. Returns an error text, or None on success."""
        if uid in g.players:
            return None
        if frozen_block(uid):
            return frozen_block(uid)
        if len(g.players) >= GAMBLIN_MAX_PLAYERS:
            return "🃏 The table is full!"
        if POINTS.points(uid) < GAMBLIN_MIN_BET:
            return f"You need at least {pfmt(GAMBLIN_MIN_BET)} to play (you have {POINTS.points(uid)}). Win some in `/slots`!"
        g.players[uid] = BJPlayer(uid)
        return None

    if action == "join":
        if g.phase != "lobby":
            await say("🃏 Already started — tap **Place bet** on the round message to sit down!")
        elif uid in g.players:
            await say("You're already in! 🃏")
        else:
            err = try_join()
            if err:
                await say(err)
            else:
                await interaction.response.send_message(
                    f"🃏 <@{uid}> is participating! ({len(g.players)} in)",
                    view=_gview(_potion_button()), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
                )
        return

    if action == "bet":
        if g.bj != "bet" or not g.window_open:
            await say("⏳ Bets are closed right now — wait for the next round.")
            return
        err = try_join()
        if err:
            await say(err)
            return
        p = g.players[uid]
        err = _bj_bet_error(g, p)
        if err:
            await say(err)
            return
        await _bj_stake_panel(interaction, p)
        return

    p = g.players.get(uid)
    if p is None:
        await say("🃏 You're not at this table — tap **Place bet** during the betting window to sit down!")
        return

    if action in ("conf", "lock", "cust"):
        err = _bj_bet_error(g, p)
        if err:
            await say(err)
            return
        if action == "cust":
            cap = min(_g_avail(p), GAMBLIN_MAX_BET)
            if cap < GAMBLIN_MIN_BET:
                await say(f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet.")
                return
            await interaction.response.send_modal(BJStakeModal(cap))
            return
        if len(parts) != 3 or not parts[2].isdigit():
            await say("That button looks broken — tap **Place bet** again.")
            return
        amt = int(parts[2])
        err = _gstake_error(p, amt)
        if err:
            await say(err)
            return
        if action == "conf":
            await _bj_confirm_panel(interaction, amt)
            return
        p.bet = amt                                   # lock: instant memory work, no awaits
        p.pending += amt
        await _gpanel(interaction, f"🔒 **Locked:** {pfmt(amt)}. Cards are dealt when betting closes — good luck! 🍀")
        return

    if action == "hand":
        if not p.bet:
            await say("🃏 You didn't bet this round — sit down next round!")
            return
        if g.bj not in ("play", "dealer", "done"):
            await say("⏳ Cards haven't been dealt yet.")
            return
        await _bj_hand_panel(interaction, g, p)
        return

    if action in ("hit", "stand", "dbl", "split"):
        h = p.active
        if g.bj != "play" or not p.bet or h is None:
            await say("⏳ That hand is already finished.")
            return
        which = f"Hand {p.hands.index(h) + 1}: " if len(p.hands) > 1 else ""
        note = ""
        if action == "stand":
            h.status = "stand"
            note = f"{which}✋ You stand."
        elif action == "hit":
            h.cards.append(g.shoe.pop())
            total = _bj_total(h.cards)
            if total > 21:
                h.status, note = "bust", f"{which}💥 You drew {_bj_fmt(h.cards[-1:])} — bust!"
            elif total == 21:
                h.status, note = "stand", f"{which}🎯 21! You stand automatically."
            else:
                note = f"{which}You drew {_bj_fmt(h.cards[-1:])}."
        elif action == "split":
            if not _bj_can_split(p, _g_avail(p)):
                await say("✂️ You can only split a pair on your first two cards, once, and you need a second bet's worth of "
                          f"{PTS_NAME} free ({h.bet:,}).")
                return
            aces = _bj_do_split(p, g.shoe)
            note = ("✂️ Split aces! One card each, then you stand." if aces else "✂️ Split! Each hand got a new card — play Hand 1 first.")
        else:  # double down
            if len(h.cards) != 2 or h.doubled:
                await say("⏫ You can only double on a hand's first two cards.")
                return
            if _g_avail(p) < h.bet:
                await say(f"⏫ You need {h.bet:,} more free {PTS_NAME} to double.")
                return
            extra = h.bet
            p.pending += extra
            h.bet += extra
            h.doubled = True
            h.cards.append(g.shoe.pop())
            total = _bj_total(h.cards)
            h.status = "bust" if total > 21 else "stand"
            note = f"{which}⏫ Doubled! You drew {_bj_fmt(h.cards[-1:])}" + (" — bust!" if total > 21 else ".")
        g.dirty = True
        await _bj_hand_panel(interaction, g, p, note)
        return

    await say("That button looks broken — tap **My hand** again.")



# ---------------------------------------------------------------------------
# 🦆 DUCK RACE + 🎡 ROULETTE + the single ?gamblin game picker
#
#   ?gamblin            (Manager only) -> pick a game with buttons -> lobby -> play
#   ?gamblin duck       (shortcut: slots / bj / duck / roulette / crash / dice / hilo)
#   ?gamblin stop       ends whatever is running (any game)
#
# All four games share the same engine: a lobby with an @everyone ping, rounds
# with private betting panels, stakes held until each result lands, a pause on
# /slots + /ask + /grouptrivia + autosave, and ONE batched save at the end.
# ---------------------------------------------------------------------------
GAMBLIN_DUCK_ROUNDS = _env_int("GAMBLIN_DUCK_ROUNDS", 3)
GAMBLIN_DUCK_BET_SECONDS = _env_int("GAMBLIN_DUCK_BET_SECONDS", 30)
GAMBLIN_RL_ROUNDS = _env_int("GAMBLIN_RL_ROUNDS", 4)
GAMBLIN_RL_BET_SECONDS = _env_int("GAMBLIN_RL_BET_SECONDS", 40)
RL_MAX_BETS = 5                      # most bets one player can place per spin
DK_PREFIX = "dk:"
RL_PREFIX = "rl:"


async def _stake_panel(interaction, p: GPlayer, header: str, conf_id, cust_id: str, back_id: str | None = None) -> None:
    """The shared 'how much?' panel: fixed bet steps (5, 10, 20 … 100) / All-in-or-Max / Custom popup."""
    avail = _g_avail(p)
    cap = min(avail, GAMBLIN_MAX_BET)
    if cap < GAMBLIN_MIN_BET:
        await _gpanel(interaction, f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet (you have {avail:,}).")
        return
    buttons = [_gb(label, conf_id(amt), style) for label, amt, style in _g_bet_options(avail, cap)]
    buttons.append(_gb("✏️ Custom", cust_id, "blue"))
    if back_id:
        buttons.append(_gb("← Back", back_id, "grey"))
    await _gpanel(
        interaction,
        f"{header}\nYou have {pcompact(avail, True)} free (max bet {GAMBLIN_MAX_BET}). How much?",
        _gview(*buttons),
    )


def _join_table(g: GamblinSession, uid: int, player_cls, emoji: str) -> str | None:
    """Add a person to a running table. Returns an error text, or None on success."""
    if uid in g.players:
        return None
    if frozen_block(uid):
        return frozen_block(uid)
    if len(g.players) >= GAMBLIN_MAX_PLAYERS:
        return f"{emoji} The table is full!"
    if POINTS.points(uid) < GAMBLIN_MIN_BET:
        return f"You need at least {pfmt(GAMBLIN_MIN_BET)} to play (you have {POINTS.points(uid)}). Win some in `/slots`!"
    g.players[uid] = player_cls(uid)
    return None


# =========================================================================
# 🦆 DUCK RACE
# =========================================================================
DUCKS = [("🟥", "Quackers"), ("🟦", "Sir Waddles"), ("🟩", "Puddles"),
         ("🟨", "Drake"), ("🟪", "Beaky"), ("🟧", "Feathers")]
DUCK_WEIGHTS = [28, 22, 18, 14, 10, 8]       # the win chances; shuffled between ducks every race
DUCK_TRACK = 16


@dataclass
class DKPlayer(GPlayer):
    bet: tuple | None = None                  # (duck index, stake)

    def reset_round(self) -> None:
        super().reset_round()
        self.bet = None


class DuckRaceSession(GamblinSession):
    NAME = "Duck Race"
    EMOJI = "🦆"
    JOIN_ID = "dk:join"

    def __init__(self, channel, started_by: int) -> None:
        super().__init__(channel, started_by)
        self.dk = ""                          # "" -> "bet" -> "race" -> "done"
        self.probs: list[float] = []
        self.mults: list[float] = []
        self.empty_rounds = 0
        self.stop_early = False

    @property
    def total_rounds(self) -> int:
        return GAMBLIN_DUCK_ROUNDS

    def _lobby_embed(self, end_ts: int) -> discord.Embed:
        return discord.Embed(
            title="🦆 DUCK RACE is starting!",
            description=(
                "**🟥🟦🟩🟨🟪🟧 — pick your duck!**\n"
                f"Press **Join** to play with your {PTS_NAME}. Starts <t:{end_ts}:R>.\n\n"
                f"• {GAMBLIN_DUCK_ROUNDS} races · bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)}\n"
                "• 6 ducks with different odds — the long shots pay the most\n"
                "• Your winnings count towards the **leaderboard**\n"
                "• Everything is buttons — no typing needed\n"
                "• `/slots` and `/ask` are paused until it's over"
            ),
            color=discord.Color.yellow(),
        )

    def _lineup(self) -> str:
        return "\n".join(
            f"{DUCKS[i][0]} **{DUCKS[i][1]}** — pays **{_fx(self.mults[i])}** · {self.probs[i] * 100:.0f}% to win"
            for i in range(6)
        )

    def _race_embed(self, status: str, pos: list[int] | None = None) -> discord.Embed:
        e = discord.Embed(title=f"🦆 Duck Race — Race {self.round}/{GAMBLIN_DUCK_ROUNDS}", color=discord.Color.yellow())
        lines = [status, ""]
        if pos is None:
            lines.append(self._lineup())
        else:
            for i in range(6):
                lines.append(f"{DUCKS[i][0]} {'·' * pos[i]}🦆{'·' * (DUCK_TRACK - pos[i])}🏁")
        e.description = "\n".join(lines)
        e.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)} · one bet per race")
        return e

    def _finish_order(self) -> list[int]:
        """Finishing order, drawn so that each duck's chance of WINNING is exactly its stated chance."""
        remaining = list(range(6))
        order: list[int] = []
        while remaining:
            pick = random.choices(remaining, weights=[self.probs[i] for i in remaining])[0]
            order.append(pick)
            remaining.remove(pick)
        return order

    async def _play_round(self, r: int) -> None:
        self.round = r
        self.phase = "betting"
        self.dk = "bet"
        weights = DUCK_WEIGHTS[:]
        random.shuffle(weights)                           # a different line-up of odds every race
        self.probs = [w / sum(weights) for w in weights]
        self.mults = [_g_mult(p) for p in self.probs]
        for p in self.players.values():
            p.reset_round()

        secs = GAMBLIN_DUCK_BET_SECONDS
        self.deadline = time.time() + secs
        self.msg = await self._send(
            embed=self._race_embed(f"💰 **Place your bets!** Closing <t:{int(self.deadline)}:R>"),
            view=_gview(_gb("💰 Place bet", "dk:bet", "green")),
        )
        if self.msg is None:
            raise RuntimeError("couldn't post the race message")
        self.window_open = True
        await asyncio.sleep(secs)
        self.window_open = False                          # sync from here: no late bets

        bettors = [p for p in self.players.values() if p.bet]
        if not bettors:
            self.empty_rounds += 1
            self.dk = "done"
            note = "Nobody bet on this race."
            if self.empty_rounds >= 2:
                self.stop_early = True
                note += " Two quiet races in a row, so the track is closing."
            await self._edit(self.msg, embed=self._race_embed(note), view=None)
            return
        self.empty_rounds = 0

        # the race
        self.dk = "race"
        order = self._finish_order()
        winner = order[0]
        ft = {d: 10 + rank + random.random() * 0.5 for rank, d in enumerate(order)}
        pos = [0] * 6
        for t in range(1, math.ceil(ft[winner]) + 2):
            for d in range(6):
                if t >= ft[d]:
                    new = DUCK_TRACK
                else:
                    new = min(DUCK_TRACK - 1, max(0, int(DUCK_TRACK * t / ft[d] + random.uniform(-1, 1))))
                pos[d] = max(pos[d], new)
            await self._edit(self.msg, embed=self._race_embed("🏁 **And they're off!**", pos), view=None)
            await asyncio.sleep(1.3)

        # results
        lines = []
        for p in bettors:
            duck, stake = p.bet
            if duck == winner:
                profit = self._settle(p, stake, math.floor(stake * self.mults[duck]))
                lines.append(f"✅ <@{p.uid}> {DUCKS[duck][0]} bet **{stake:,}** → **+{profit:,}**")
            else:
                self._settle(p, stake, 0)
                lines.append(f"❌ <@{p.uid}> {DUCKS[duck][0]} bet **{stake:,}** → −{stake:,}")
        self.dk = "done"
        medals = ["🥇", "🥈", "🥉"]
        podium = "  ".join(f"{medals[i]} {DUCKS[order[i]][0]} {DUCKS[order[i]][1]}" for i in range(3))
        e = self._race_embed(f"🏆 **{DUCKS[winner][0]} {DUCKS[winner][1]} wins!**\n{podium}", pos)
        e.add_field(name="Results", value="\n".join(lines)[:1000], inline=False)
        await self._edit(self.msg, embed=e, view=None)

    async def _finish(self) -> None:
        await _standings(self, "🦆 Duck Race is over!", discord.Color.yellow())


async def _standings(g: GamblinSession, title: str, color) -> None:
    g.phase = "ending"
    ranked = sorted(g.players.values(), key=lambda q: (-q.net, q.uid))
    medals = ["🥇", "🥈", "🥉"]
    lines = [
        f"{medals[i] if i < 3 else f'`#{i + 1}`'} <@{p.uid}> — **{p.net:+,}** (balance {_bal_show(p.uid)})"
        + (f" · 🏆 +{p.net:,} to leaderboard" if p.net > 0 else "")
        for i, p in enumerate(ranked)
    ]
    embed = discord.Embed(
        title=title,
        description="\n".join(lines)[:4000] + f"\n\n💾 Saving everyone's {PTS_NAME}… `/slots` and `/ask` are back!",
        color=color,
    )
    await g._send(embed=embed)


def _dk_bet_error(g: "DuckRaceSession", p: DKPlayer) -> str | None:
    if g.dk != "bet" or not g.window_open:
        return "⏳ Bets are closed right now — wait for the next race."
    if p.bet:
        d, stake = p.bet
        return f"🔒 You already bet {stake:,} on {DUCKS[d][0]} {DUCKS[d][1]} this race."
    return None


async def _dk_confirm_panel(interaction, g: "DuckRaceSession", duck: int, amt: int) -> None:
    m = g.mults[duck]
    payout = math.floor(amt * m)
    text = (
        f"Bet **{amt:,}** on {DUCKS[duck][0]} **{DUCKS[duck][1]}** (pays {_fx(m)})?\n"
        f"Win → **{payout:,}** back (+{payout - amt:,}) · Lose → −{amt:,}\n"
        "⚠️ Once locked, it can't be changed."
    )
    await _gpanel(interaction, text, _gview(
        _gb(f"🔒 Lock {amt}", f"dk:lock:{duck}:{amt}", "green"),
        _gb("← Back", f"dk:pick:{duck}", "grey"),
    ))


class DKStakeModal(discord.ui.Modal):
    def __init__(self, duck: int, cap: int) -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.duck = duck
        self.amount = discord.ui.TextInput(
            label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{cap})", placeholder=str(cap), min_length=1, max_length=7,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if isinstance(g, DuckRaceSession) else None
        if p is None:
            await interaction.response.send_message("🦆 That race is over.", ephemeral=True)
            return
        err = _dk_bet_error(g, p)
        raw = str(self.amount.value).strip().replace(",", "")
        if err is None and not raw.isdigit():
            err = "Numbers only please 🐾"
        if err is None:
            err = _gstake_error(p, int(raw))
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _dk_confirm_panel(interaction, g, self.duck, int(raw))


async def handle_dk_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    g = GAMBLIN
    if not isinstance(g, DuckRaceSession):
        await say("🦆 That race is over — catch the next one! 🐾")
        return
    parts = custom_id.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id

    if action == "join":
        if g.phase != "lobby":
            await say("🦆 The race already started — tap **Place bet** on the race message to join in!")
        elif uid in g.players:
            await say("You're already in! 🦆")
        else:
            err = _join_table(g, uid, DKPlayer, "🦆")
            if err:
                await say(err)
            else:
                await interaction.response.send_message(
                    f"🦆 <@{uid}> is participating! ({len(g.players)} in)",
                    view=_gview(_potion_button()), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
                )
        return

    if action == "bet":
        if g.dk != "bet" or not g.window_open:
            await say("⏳ Bets are closed right now — wait for the next race.")
            return
        err = _join_table(g, uid, DKPlayer, "🦆")
        if err:
            await say(err)
            return
        p = g.players[uid]
        err = _dk_bet_error(g, p)
        if err:
            await say(err)
            return
        buttons = [_gb(f"{DUCKS[i][0]} {DUCKS[i][1].split()[-1]} {_fx(g.mults[i])}", f"dk:pick:{i}", "grey") for i in range(6)]
        await _gpanel(interaction, "🦆 **Pick your duck** (one bet per race):\n" + g._lineup(), _gview(*buttons, per_row=3))      # 6 ducks: 3 per row, the names are long
        return

    p = g.players.get(uid)
    if p is None:
        await say("🦆 You're not in this race — tap **Place bet** during the betting window!")
        return
    if action not in ("pick", "conf", "lock", "cust") or len(parts) < 3 or not parts[2].isdigit() or int(parts[2]) > 5:
        await say("That button looks broken — tap **Place bet** again.")
        return
    duck = int(parts[2])
    err = _dk_bet_error(g, p)
    if err:
        await say(err)
        return

    if action == "pick":
        await _stake_panel(
            interaction, p,
            f"{DUCKS[duck][0]} **{DUCKS[duck][1]}** — pays **{_fx(g.mults[duck])}** · {g.probs[duck] * 100:.0f}% to win",
            lambda amt: f"dk:conf:{duck}:{amt}", f"dk:cust:{duck}", "dk:bet",
        )
        return
    if action == "cust":
        cap = min(_g_avail(p), GAMBLIN_MAX_BET)
        if cap < GAMBLIN_MIN_BET:
            await say(f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet.")
            return
        await interaction.response.send_modal(DKStakeModal(duck, cap))
        return
    if len(parts) != 4 or not parts[3].isdigit():
        await say("That button looks broken — tap **Place bet** again.")
        return
    amt = int(parts[3])
    err = _gstake_error(p, amt)
    if err:
        await say(err)
        return
    if action == "conf":
        await _dk_confirm_panel(interaction, g, duck, amt)
        return
    p.bet = (duck, amt)                                   # lock: instant memory work, no awaits
    p.pending += amt
    await _gpanel(interaction, f"🔒 **Locked:** {pfmt(amt)} on {DUCKS[duck][0]} **{DUCKS[duck][1]}** (pays {_fx(g.mults[duck])}). Good luck! 🍀")


# =========================================================================
# 🎡 ROULETTE  (European wheel: one green 0, numbers 0-36, real odds)
# =========================================================================
RL_RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


def _rl_label(n: int) -> str:
    return f"{n} {'🟢' if n == 0 else '🔴' if n in RL_RED else '⚫'}"


# target key -> (label, wins(n), multiplier, how many of the 37 numbers win)
RL_BETS: dict[str, tuple[str, object, int, int]] = {
    "red": ("🔴 Red", lambda n: n in RL_RED, 2, 18),
    "blk": ("⚫ Black", lambda n: n != 0 and n not in RL_RED, 2, 18),
    "odd": ("Odd", lambda n: n != 0 and n % 2 == 1, 2, 18),
    "even": ("Even", lambda n: n != 0 and n % 2 == 0, 2, 18),
    "low": ("1–18", lambda n: 1 <= n <= 18, 2, 18),
    "high": ("19–36", lambda n: 19 <= n <= 36, 2, 18),
    "d1": ("1st dozen (1–12)", lambda n: 1 <= n <= 12, 3, 12),
    "d2": ("2nd dozen (13–24)", lambda n: 13 <= n <= 24, 3, 12),
    "d3": ("3rd dozen (25–36)", lambda n: 25 <= n <= 36, 3, 12),
}


def _rl_target(t: str):
    """(label, wins(n), multiplier, winning-numbers-out-of-37) or None for a junk id."""
    if t in RL_BETS:
        return RL_BETS[t]
    if t.startswith("n") and t[1:].isdigit() and 0 <= int(t[1:]) <= 36:
        k = int(t[1:])
        return (f"Number {_rl_label(k)}", (lambda n, k=k: n == k), 36, 1)
    return None


@dataclass
class RLPlayer(GPlayer):
    bets: list = field(default_factory=list)      # [(target, stake), ...]

    def reset_round(self) -> None:
        super().reset_round()
        self.bets = []


class RouletteSession(GamblinSession):
    NAME = "Roulette"
    EMOJI = "🎡"
    JOIN_ID = "rl:join"

    def __init__(self, channel, started_by: int) -> None:
        super().__init__(channel, started_by)
        self.rl = ""                          # "" -> "bet" -> "spin" -> "done"
        self.history: list[int] = []
        self.empty_rounds = 0
        self.stop_early = False

    @property
    def total_rounds(self) -> int:
        return GAMBLIN_RL_ROUNDS

    def _lobby_embed(self, end_ts: int) -> discord.Embed:
        return discord.Embed(
            title="🎡 ROULETTE is starting!",
            description=(
                "**Place your bets, ladies and gentlemen!**\n"
                f"Press **Join** to play with your {PTS_NAME}. Starts <t:{end_ts}:R>.\n\n"
                f"• {GAMBLIN_RL_ROUNDS} spins · bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)} · up to {RL_MAX_BETS} bets a spin\n"
                "• Real European wheel (0–36): Red/Black/Odd/Even/Low/High **x2**, Dozens **x3**, one Number **x36**\n"
                "• Your winnings count towards the **leaderboard**\n"
                "• Everything is buttons — no typing needed\n"
                "• `/slots` and `/ask` are paused until it's over"
            ),
            color=discord.Color.red(),
        )

    def _hist_text(self) -> str:
        return " ".join(_rl_label(n) for n in self.history[-10:][::-1]) or "—"

    def _table_embed(self, status: str, lines: list[str] | None = None) -> discord.Embed:
        e = discord.Embed(title=f"🎡 Roulette — Spin {self.round}/{GAMBLIN_RL_ROUNDS}", color=discord.Color.red())
        e.description = (status + (("\n\n" + "\n".join(lines)) if lines else ""))[:4000]
        e.add_field(name="Last numbers", value=self._hist_text(), inline=False)
        e.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)} · max {RL_MAX_BETS} bets a spin")
        return e

    async def _play_round(self, r: int) -> None:
        self.round = r
        self.phase = "betting"
        self.rl = "bet"
        for p in self.players.values():
            p.reset_round()
        secs = GAMBLIN_RL_BET_SECONDS
        self.deadline = time.time() + secs
        self.msg = await self._send(
            embed=self._table_embed(
                f"💰 **Place your bets!** Closing <t:{int(self.deadline)}:R>\n"
                "Press **Place bets** — Red/Black, Odd/Even, Low/High, Dozens, or a single Number."
            ),
            view=_gview(_gb("💰 Place bets", "rl:bet", "green")),
        )
        if self.msg is None:
            raise RuntimeError("couldn't post the table message")
        self.window_open = True
        await asyncio.sleep(secs)
        self.window_open = False                          # sync from here: no late bets

        bettors = [p for p in self.players.values() if p.bets]
        if not bettors:
            self.empty_rounds += 1
            self.rl = "done"
            note = "No bets this spin."
            if self.empty_rounds >= 2:
                self.stop_early = True
                note += " Two quiet spins in a row, so the table is closing."
            await self._edit(self.msg, embed=self._table_embed(note), view=None)
            return
        self.empty_rounds = 0

        self.rl = "spin"
        result = random.randrange(37)
        for _ in range(3):
            await self._edit(self.msg, embed=self._table_embed(f"🎡 **The wheel is spinning…** `{random.randrange(37)}`"), view=None)
            await asyncio.sleep(1.2)

        lines = []
        for p in bettors:
            parts = []
            before = p.round_net
            for t, stake in p.bets:
                label, wins, mult, _ = _rl_target(t)
                if wins(result):
                    self._settle(p, stake, stake * mult)
                    parts.append(f"{label} ✅{stake:,}")
                else:
                    self._settle(p, stake, 0)
                    parts.append(f"{label} ❌{stake:,}")
            net = p.round_net - before
            lines.append(f"<@{p.uid}> **{net:+,}** · " + " · ".join(parts))
        self.history.append(result)
        self.rl = "done"
        status = f"🎡 **The ball lands on {_rl_label(result)}!**"
        await self._edit(self.msg, embed=self._table_embed(status, lines[:25]), view=None)

    async def _finish(self) -> None:
        await _standings(self, "🎡 Roulette is over!", discord.Color.red())


def _rl_bet_error(g: "RouletteSession", p: RLPlayer) -> str | None:
    if g.rl != "bet" or not g.window_open:
        return "⏳ Bets are closed right now — wait for the next spin."
    if len(p.bets) >= RL_MAX_BETS:
        return f"🔒 That's the maximum of {RL_MAX_BETS} bets for this spin."
    return None


def _rl_bets_text(p: RLPlayer) -> str:
    if not p.bets:
        return "No bets yet this spin."
    return "\n".join(f"• {_rl_target(t)[0]} — {pfmt(stake)}" for t, stake in p.bets)


async def _rl_type_panel(interaction, p: RLPlayer) -> None:
    buttons = [_gb(f"{RL_BETS[k][0]} {_fx(RL_BETS[k][2])}", f"rl:pick:{k}", "grey") for k in RL_BETS]
    buttons.append(_gb("🎯 Number x36", "rl:num", "blue"))
    text = (
        "🎡 **What do you want to bet on?**\n"
        f"Your bets ({len(p.bets)}/{RL_MAX_BETS}):\n{_rl_bets_text(p)}"
    )
    await _gpanel(interaction, text, _gview(*buttons))


async def _rl_stake_panel(interaction, p: RLPlayer, t: str) -> None:
    label, _, mult, count = _rl_target(t)
    await _stake_panel(
        interaction, p,
        f"🎡 Bet on **{label}** — pays **{_fx(mult)}** · {count}/37 chance",
        lambda amt: f"rl:conf:{t}:{amt}", f"rl:cust:{t}", "rl:bet",
    )


async def _rl_confirm_panel(interaction, t: str, amt: int) -> None:
    label, _, mult, count = _rl_target(t)
    text = (
        f"Bet **{amt:,}** on **{label}** (pays {_fx(mult)})?\n"
        f"Win → **{amt * mult:,}** back (+{amt * (mult - 1):,}) · Lose → −{amt:,}\n"
        "⚠️ Once locked, it can't be changed."
    )
    await _gpanel(interaction, text, _gview(
        _gb(f"🔒 Lock {amt}", f"rl:lock:{t}:{amt}", "green"),
        _gb("← Back", f"rl:pick:{t}", "grey"),
    ))


class RLStakeModal(discord.ui.Modal):
    def __init__(self, t: str, cap: int) -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.t = t
        self.amount = discord.ui.TextInput(
            label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{cap})", placeholder=str(cap), min_length=1, max_length=7,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if isinstance(g, RouletteSession) else None
        if p is None:
            await interaction.response.send_message("🎡 That table is closed.", ephemeral=True)
            return
        err = _rl_bet_error(g, p)
        raw = str(self.amount.value).strip().replace(",", "")
        if err is None and not raw.isdigit():
            err = "Numbers only please 🐾"
        if err is None:
            err = _gstake_error(p, int(raw))
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _rl_confirm_panel(interaction, self.t, int(raw))


class RLNumberModal(discord.ui.Modal):
    """Popup to pick the single number (0-36) for a straight-up bet."""

    def __init__(self) -> None:
        super().__init__(title="Bet on a number", timeout=300)
        self.number = discord.ui.TextInput(label="Number (0–36)", placeholder="17", min_length=1, max_length=2)
        self.add_item(self.number)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if isinstance(g, RouletteSession) else None
        if p is None:
            await interaction.response.send_message("🎡 That table is closed.", ephemeral=True)
            return
        err = _rl_bet_error(g, p)
        raw = str(self.number.value).strip()
        if err is None and not (raw.isdigit() and 0 <= int(raw) <= 36):
            err = "Pick a whole number from 0 to 36."
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _rl_stake_panel(interaction, p, f"n{int(raw)}")


async def handle_rl_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    g = GAMBLIN
    if not isinstance(g, RouletteSession):
        await say("🎡 That table is closed — catch the next one! 🐾")
        return
    parts = custom_id.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id

    if action == "join":
        if g.phase != "lobby":
            await say("🎡 Already started — tap **Place bets** on the table message to join in!")
        elif uid in g.players:
            await say("You're already in! 🎡")
        else:
            err = _join_table(g, uid, RLPlayer, "🎡")
            if err:
                await say(err)
            else:
                await interaction.response.send_message(
                    f"🎡 <@{uid}> is participating! ({len(g.players)} in)",
                    view=_gview(_potion_button()), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
                )
        return

    if action == "bet":
        if g.rl != "bet" or not g.window_open:
            await say("⏳ Bets are closed right now — wait for the next spin.")
            return
        err = _join_table(g, uid, RLPlayer, "🎡")
        if err:
            await say(err)
            return
        p = g.players[uid]
        err = _rl_bet_error(g, p)
        if err:
            await say(err)
            return
        await _rl_type_panel(interaction, p)
        return

    p = g.players.get(uid)
    if p is None:
        await say("🎡 You're not at this table — tap **Place bets** during the betting window!")
        return
    err = _rl_bet_error(g, p)
    if err:
        await say(err)
        return

    if action == "num":
        await interaction.response.send_modal(RLNumberModal())
        return
    if action not in ("pick", "conf", "lock", "cust") or len(parts) < 3 or _rl_target(parts[2]) is None:
        await say("That button looks broken — tap **Place bets** again.")
        return
    t = parts[2]
    if action == "pick":
        await _rl_stake_panel(interaction, p, t)
        return
    if action == "cust":
        cap = min(_g_avail(p), GAMBLIN_MAX_BET)
        if cap < GAMBLIN_MIN_BET:
            await say(f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet.")
            return
        await interaction.response.send_modal(RLStakeModal(t, cap))
        return
    if len(parts) != 4 or not parts[3].isdigit():
        await say("That button looks broken — tap **Place bets** again.")
        return
    amt = int(parts[3])
    err = _gstake_error(p, amt)
    if err:
        await say(err)
        return
    if action == "conf":
        await _rl_confirm_panel(interaction, t, amt)
        return
    p.bets.append((t, amt))                               # lock: instant memory work, no awaits
    p.pending += amt
    more = len(p.bets) < RL_MAX_BETS
    text = f"🔒 **Locked:** {pfmt(amt)} on {_rl_target(t)[0]}.\nYour bets ({len(p.bets)}/{RL_MAX_BETS}):\n{_rl_bets_text(p)}"
    await _gpanel(interaction, text, _gview(_gb("➕ Add another bet", "rl:bet", "blue")) if more else None)


# =========================================================================
# 🆕 MORE GAMBLIN GAMES: 🚀 Crash · 🎲 Lucky Dice · 🎴 Higher or Lower
#
# Same table as every other Gamblin game: join in the lobby (or tap Place bet any time), bet 5-100 with
# buttons, winnings count towards the leaderboard, /slots and /ask pause while it runs, one game at a time.
# Every payout is worked out from the real odds (GAMBLIN_RTP = 92 back per 100 bet, long run), so the odds
# shown are the odds you get. Everything is buttons; the only popup is the optional "Custom" bet amount.
# =========================================================================
GAMBLIN_DICE_ROUNDS = _env_int("GAMBLIN_DICE_ROUNDS", 4)
GAMBLIN_DICE_BET_SECONDS = _env_int("GAMBLIN_DICE_BET_SECONDS", 30)
GAMBLIN_HILO_ROUNDS = _env_int("GAMBLIN_HILO_ROUNDS", 5)
GAMBLIN_HILO_BET_SECONDS = _env_int("GAMBLIN_HILO_BET_SECONDS", 30)
GAMBLIN_CRASH_ROUNDS = _env_int("GAMBLIN_CRASH_ROUNDS", 4)
GAMBLIN_CRASH_BET_SECONDS = _env_int("GAMBLIN_CRASH_BET_SECONDS", 30)
try:
    GAMBLIN_CRASH_TICK_SECONDS = max(0.8, float(os.getenv("GAMBLIN_CRASH_TICK_SECONDS", "1.25")))   # seconds between rocket updates (Discord rate-limits edits)
except ValueError:
    GAMBLIN_CRASH_TICK_SECONDS = 1.25
CRASH_CAP = 100.0                      # the rocket stops here and everyone still in cashes out at x100
LD_PREFIX = "ld:"
HL_PREFIX = "hl:"
CR_PREFIX = "cr:"
CR_AUTO_CHOICES = (11, 12, 13, 14, 15, 20, 25, 30, 50, 100)   # auto cash-out choices, in tenths (x1.1 ... x10)
MIN_WIN_MULT = 1.2                     # one-pick games never offer a bet that pays less than this, so a WIN is always a real profit (min bet 5 -> at least +1)


def _pk_payout(stake: int, mult: float) -> int:
    """What a winning one-pick bet pays back. The epsilon stops float noise (e.g. 1.2 x 5 = 5.999...) from costing a point."""
    return math.floor(stake * mult + 1e-9)


def _crash_payout(stake: int, mult: float) -> int:
    """What a cash-out pays back: rounded to the NEAREST point (not down), and never less than the stake."""
    return max(stake, math.floor(stake * mult + 0.5 + 1e-9))


def _fmt_mult(m: float) -> str:
    return f"x{m:.2f}"


# ---------------------------------------------------------------------------
# One-pick games (Lucky Dice, Higher or Lower): everyone makes ONE bet per round on one outcome
# ---------------------------------------------------------------------------
@dataclass
class PKPlayer(GPlayer):
    bet: tuple | None = None                  # (option key, stake)

    def reset_round(self) -> None:
        super().reset_round()
        self.bet = None


class PickSession(GamblinSession):
    PREFIX = ""
    ROUNDS = 3
    BET_SECONDS = 30
    TITLE = ""
    COLOR = discord.Color.blurple()
    LOBBY_LINES: tuple[str, ...] = ()

    def __init__(self, channel, started_by: int) -> None:
        super().__init__(channel, started_by)
        self.pk = ""                          # "" -> "bet" -> "reveal" -> "done"
        self.options: dict[str, tuple[str, float, float]] = {}      # key -> (label, chance, multiplier)
        self.empty_rounds = 0
        self.stop_early = False

    @property
    def total_rounds(self) -> int:
        return self.ROUNDS

    def _lobby_embed(self, end_ts: int) -> discord.Embed:
        return discord.Embed(
            title=f"{self.TITLE} is starting!",
            description=(
                f"Press **Join** to play with your {PTS_NAME}. Starts <t:{end_ts}:R>.\n\n"
                f"• {self.ROUNDS} rounds · bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)} · one bet per round\n"
                + "".join(f"• {line}\n" for line in self.LOBBY_LINES)
                + "• Your winnings count towards the **leaderboard**\n"
                "• Everything is buttons — no typing needed\n"
                "• `/slots` and `/ask` are paused until it's over"
            ),
            color=self.COLOR,
        )

    # ---- what a game provides ----
    def _new_round(self) -> None:
        raise NotImplementedError

    def _table(self, outcome=None) -> str:
        """The text/art in the middle of the round message."""
        raise NotImplementedError

    async def _reveal(self):
        """Show the result (with a little animation) and return the outcome."""
        raise NotImplementedError

    def _wins(self, key: str, outcome) -> bool:
        raise NotImplementedError

    def _outcome_line(self, outcome) -> str:
        raise NotImplementedError

    # ---- shared round flow ----
    def _lineup(self) -> str:
        return "\n".join(f"{label} — pays **{_fx(m)}** · {p * 100:.0f}% chance" for label, p, m in self.options.values())

    def _round_embed(self, status: str, outcome=None, odds: bool = True) -> discord.Embed:
        e = discord.Embed(title=f"{self.TITLE} — Round {self.round}/{self.ROUNDS}", color=self.COLOR)
        e.description = f"{self._table(outcome)}\n{status}" + (f"\n\n{self._lineup()}" if odds and self.options else "")
        e.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)} · one bet per round")
        return e

    async def _play_round(self, r: int) -> None:
        self.round = r
        self.phase = "betting"
        self.pk = "bet"
        for p in self.players.values():
            p.reset_round()
        self._new_round()
        self.deadline = time.time() + self.BET_SECONDS
        self.msg = await self._send(
            embed=self._round_embed(f"💰 **Place your bets!** Closing <t:{int(self.deadline)}:R>"),
            view=_gview(_gb("💰 Place bet", f"{self.PREFIX}bet", "green")),
        )
        if self.msg is None:
            raise RuntimeError("couldn't post the round message")
        self.window_open = True
        await asyncio.sleep(self.BET_SECONDS)
        self.window_open = False                          # sync from here: no late bets

        bettors = [p for p in self.players.values() if p.bet]
        if not bettors:
            self.empty_rounds += 1
            self.pk = "done"
            note = "Nobody bet this round."
            if self.empty_rounds >= 2:
                self.stop_early = True
                note += " Two quiet rounds in a row, so the table is closing."
            await self._edit(self.msg, embed=self._round_embed(note, odds=False), view=None)
            return
        self.empty_rounds = 0

        self.pk = "reveal"
        outcome = await self._reveal()
        lines = []
        for p in bettors:
            key, stake = p.bet
            label, _, mult = self.options[key]
            if self._wins(key, outcome):
                profit = self._settle(p, stake, _pk_payout(stake, mult))
                lines.append(f"✅ <@{p.uid}> {label} · **{stake:,}** → **+{profit:,}**")
            else:
                self._settle(p, stake, 0)
                lines.append(f"❌ <@{p.uid}> {label} · **{stake:,}** → −{stake:,}")
        self.pk = "done"
        e = self._round_embed(f"{self._outcome_line(outcome)}", outcome, odds=False)
        e.add_field(name="Results", value="\n".join(lines)[:1000], inline=False)
        await self._edit(self.msg, embed=e, view=None)

    async def _finish(self) -> None:
        await _standings(self, f"{self.EMOJI} {self.NAME} is over!", self.COLOR)


def _pk_bet_error(g: PickSession, p: PKPlayer) -> str | None:
    if g.pk != "bet" or not g.window_open:
        return "⏳ Bets are closed right now — wait for the next round."
    if p.bet:
        key, stake = p.bet
        return f"🔒 You already bet {stake:,} on {g.options[key][0]} this round."
    return None


async def _pk_confirm_panel(interaction, g: PickSession, key: str, amt: int) -> None:
    label, _, m = g.options[key]
    payout = _pk_payout(amt, m)
    text = (f"Bet **{amt:,}** on {label} (pays {_fx(m)})?\n"
            f"Win → **{payout:,}** back (+{payout - amt:,}) · Lose → −{amt:,}\n"
            "⚠️ Once locked, it can't be changed.")
    await _gpanel(interaction, text, _gview(
        _gb(f"🔒 Lock {amt}", f"{g.PREFIX}lock:{key}:{amt}", "green"),
        _gb("← Back", f"{g.PREFIX}pick:{key}", "grey"),
    ))


class PKStakeModal(discord.ui.Modal):
    def __init__(self, cls: type, key: str, cap: int) -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.cls, self.key = cls, key
        self.amount = discord.ui.TextInput(label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{cap})", placeholder=str(cap), min_length=1, max_length=7)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if isinstance(g, self.cls) else None
        if p is None:
            await interaction.response.send_message("That game is over.", ephemeral=True)
            return
        err = _pk_bet_error(g, p) if isinstance(g, PickSession) else None
        raw = str(self.amount.value).strip().replace(",", "")
        if err is None and not raw.isdigit():
            err = "Numbers only please 🐾"
        if err is None:
            err = _gstake_error(p, int(raw))
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _pk_confirm_panel(interaction, g, self.key, int(raw))


async def handle_pick_click(interaction: discord.Interaction, custom_id: str, cls: type) -> None:
    async def say(text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    g = GAMBLIN
    if not isinstance(g, cls):
        await say("🎲 That game is over — catch the next one! 🐾")
        return
    parts = custom_id.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id
    emoji = g.EMOJI

    if action == "join":
        if g.phase != "lobby":
            await say(f"{emoji} It already started — tap **Place bet** on the round message to join in!")
        elif uid in g.players:
            await say(f"You're already in! {emoji}")
        else:
            err = _join_table(g, uid, PKPlayer, emoji)
            if err:
                await say(err)
            else:
                await interaction.response.send_message(f"{emoji} <@{uid}> is participating! ({len(g.players)} in)",
                                                        view=_gview(_potion_button()), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
        return

    if action == "bet":
        if g.pk != "bet" or not g.window_open:
            await say("⏳ Bets are closed right now — wait for the next round.")
            return
        err = _join_table(g, uid, PKPlayer, emoji)
        if err:
            await say(err)
            return
        p = g.players[uid]
        err = _pk_bet_error(g, p)
        if err:
            await say(err)
            return
        buttons = [_gb(f"{label} {_fx(m)}", f"{g.PREFIX}pick:{key}", "grey") for key, (label, _, m) in g.options.items()]
        await _gpanel(interaction, f"{emoji} **Pick your bet** (one per round):\n" + g._lineup(), _gview(*buttons))
        return

    p = g.players.get(uid)
    if p is None:
        await say(f"{emoji} You're not in this game — tap **Place bet** during the betting window!")
        return
    key = parts[2] if len(parts) > 2 else ""
    if action not in ("pick", "conf", "lock", "cust") or key not in g.options:
        await say("That button looks broken — tap **Place bet** again.")
        return
    err = _pk_bet_error(g, p)
    if err:
        await say(err)
        return
    label, prob, mult = g.options[key]

    if action == "pick":
        await _stake_panel(interaction, p, f"{label} — pays **{_fx(mult)}** · {prob * 100:.0f}% chance",
                           lambda amt: f"{g.PREFIX}conf:{key}:{amt}", f"{g.PREFIX}cust:{key}", f"{g.PREFIX}bet")
        return
    if action == "cust":
        cap = min(_g_avail(p), GAMBLIN_MAX_BET)
        if cap < GAMBLIN_MIN_BET:
            await say(f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet.")
            return
        await interaction.response.send_modal(PKStakeModal(cls, key, cap))
        return
    if len(parts) != 4 or not parts[3].isdigit():
        await say("That button looks broken — tap **Place bet** again.")
        return
    amt = int(parts[3])
    err = _gstake_error(p, amt)
    if err:
        await say(err)
        return
    if action == "conf":
        await _pk_confirm_panel(interaction, g, key, amt)
        return
    p.bet = (key, amt)                                    # lock: instant memory work, no awaits
    p.pending += amt
    await _gpanel(interaction, f"🔒 **Locked:** {pfmt(amt)} on {label} (pays {_fx(mult)}). Good luck! 🍀")


# =========================================================================
# 🎲 LUCKY DICE -- two dice, bet on how they land
# =========================================================================
_DIE = "⚀⚁⚂⚃⚄⚅"
# key -> (label, wins(a, b), number of the 36 outcomes that win)
LD_BETS: dict[str, tuple[str, object, int]] = {
    "u7": ("Under 7", lambda a, b: a + b < 7, 15),
    "s7": ("Lucky 7", lambda a, b: a + b == 7, 6),
    "o7": ("Over 7", lambda a, b: a + b > 7, 15),
    "db": ("Doubles", lambda a, b: a == b, 6),
    "se": ("Snake eyes (1+1)", lambda a, b: a == b == 1, 1),
    "bc": ("Boxcars (6+6)", lambda a, b: a == b == 6, 1),
}
assert all(n == sum(1 for a in range(1, 7) for b in range(1, 7) if f(a, b)) for _, f, n in LD_BETS.values())


def _dice_art(a: int | None, b: int | None) -> str:
    fa, fb = (_DIE[a - 1] if a else "?"), (_DIE[b - 1] if b else "?")
    return f"```\n┌───┐ ┌───┐\n│ {fa} │ │ {fb} │\n└───┘ └───┘\n```"


class LuckyDiceSession(PickSession):
    NAME = "Lucky Dice"
    EMOJI = "🎲"
    JOIN_ID = "ld:join"
    PREFIX = LD_PREFIX
    TITLE = "🎲 LUCKY DICE"
    COLOR = discord.Color.red()
    LOBBY_LINES = ("Two dice, six bets: Under 7, Lucky 7, Over 7, Doubles, Snake eyes or Boxcars",)

    @property
    def ROUNDS(self) -> int:                         # type: ignore[override]
        return GAMBLIN_DICE_ROUNDS

    @property
    def BET_SECONDS(self) -> int:                    # type: ignore[override]
        return GAMBLIN_DICE_BET_SECONDS

    def _new_round(self) -> None:
        self.options = {k: (label, n / 36, _g_mult(n / 36, GAMBLIN_MAX_MULT)) for k, (label, _, n) in LD_BETS.items()}

    def _table(self, outcome=None) -> str:
        return _dice_art(*outcome) if outcome else _dice_art(None, None)

    async def _reveal(self):
        for _ in range(3):
            await self._edit(self.msg, embed=self._round_embed("🎲 Rolling…", (random.randint(1, 6), random.randint(1, 6)), odds=False), view=None)
            await asyncio.sleep(1.1)
        return random.randint(1, 6), random.randint(1, 6)

    def _wins(self, key: str, outcome) -> bool:
        return bool(LD_BETS[key][1](*outcome))

    def _outcome_line(self, outcome) -> str:
        return f"🎲 **{outcome[0]} + {outcome[1]} = {sum(outcome)}**"


# =========================================================================
# 🎴 HIGHER OR LOWER -- a card is shown; will the next one be higher, lower or the same rank?
# =========================================================================
_SUITS = "♠♥♦♣"
_RANK_LABEL = {11: "J", 12: "Q", 13: "K", 14: "A"}


def _rank_text(r: int) -> str:
    return _RANK_LABEL.get(r, str(r))


def _card_art(card: tuple[int, str] | None) -> str:
    if card is None:
        return "```\n┌─────┐\n│░░░░░│\n│░░?░░│\n│░░░░░│\n└─────┘\n```"
    r, s = _rank_text(card[0]), card[1]
    return f"```\n┌─────┐\n│{r:<2}   │\n│  {s}  │\n│   {r:>2}│\n└─────┘\n```"


class HiLoSession(PickSession):
    NAME = "Higher or Lower"
    EMOJI = "🎴"
    JOIN_ID = "hl:join"
    PREFIX = HL_PREFIX
    TITLE = "🎴 HIGHER OR LOWER"
    COLOR = discord.Color.dark_green()
    LOBBY_LINES = ("A card is shown (always 5 to Jack) — bet if the next one is higher, lower or the same rank (Ace is high)",
                   "Ties lose for Higher and Lower; only **Same** wins them")

    def __init__(self, channel, started_by: int) -> None:
        super().__init__(channel, started_by)
        self.shown: tuple[int, str] = (2, "♠")
        self.nxt: tuple[int, str] = (3, "♠")

    @property
    def ROUNDS(self) -> int:                         # type: ignore[override]
        return GAMBLIN_HILO_ROUNDS

    @property
    def BET_SECONDS(self) -> int:                    # type: ignore[override]
        return GAMBLIN_HILO_BET_SECONDS

    def _new_round(self) -> None:
        deck = [(r, s) for r in range(2, 15) for s in _SUITS]
        # The shown card is always 5..J: from there BOTH Higher and Lower are unlikely enough to pay a real profit
        # (on an Ace, "Lower" would pay less than the stake). The next card comes from the other 51.
        self.shown = random.choice([c for c in deck if 5 <= c[0] <= 11])
        self.nxt = random.choice([c for c in deck if c != self.shown])
        r = self.shown[0]
        counts = {"hi": 4 * (14 - r), "lo": 4 * (r - 2), "eq": 3}
        names = {"hi": "⬆️ Higher", "lo": "⬇️ Lower", "eq": "🟰 Same rank"}
        opts = {k: (names[k], n / 51, _g_mult(n / 51, GAMBLIN_MAX_MULT)) for k, n in counts.items() if n > 0}
        self.options = {k: v for k, v in opts.items() if v[2] >= MIN_WIN_MULT}           # safety net on top of the 5..J rule

    def _table(self, outcome=None) -> str:
        if outcome is None:
            return f"Current card: **{_rank_text(self.shown[0])}{self.shown[1]}**\n{_card_art(self.shown)}"
        return (f"**{_rank_text(self.shown[0])}{self.shown[1]}**  →  **{_rank_text(outcome[0])}{outcome[1]}**\n"
                f"{_card_art(self.shown)}{_card_art(outcome)}")

    async def _reveal(self):
        await self._edit(self.msg, embed=self._round_embed("🃏 Drawing the next card…", None, odds=False), view=None)
        await asyncio.sleep(2.0)
        return self.nxt

    def _wins(self, key: str, outcome) -> bool:
        a, b = self.shown[0], outcome[0]
        return b > a if key == "hi" else b < a if key == "lo" else b == a

    def _outcome_line(self, outcome) -> str:
        a, b = self.shown[0], outcome[0]
        return f"🎴 It's **{_rank_text(b)}{outcome[1]}** — {'higher' if b > a else 'lower' if b < a else 'the same rank'}!"


# =========================================================================
# 🚀 CRASH -- a rocket climbs; cash out before it crashes
#
# The crash point is drawn so that the chance the rocket gets past x is exactly GAMBLIN_RTP / x
# (x1.00 instant crash 8% of the time), so cashing out at ANY multiplier is worth the same in the
# long run. The point is decided before take-off and never changes. You can cash out by hand, or
# pick an auto cash-out when you bet. A manual cash-out pays the last multiplier shown.
# =========================================================================
@dataclass
class CRPlayer(GPlayer):
    bet: int = 0
    auto: float = 0.0                         # auto cash-out multiplier (0 = manual)
    cashed: float = 0.0                       # the multiplier they cashed out at (0 = still in / lost)

    def reset_round(self) -> None:
        super().reset_round()
        self.bet, self.auto, self.cashed = 0, 0.0, 0.0


def _crash_point(rng: random.Random | None = None) -> tuple[float, bool]:
    """(crash multiplier, capped). capped=True means the rocket would have flown past CRASH_CAP."""
    rng = rng or random
    raw = GAMBLIN_RTP / (1 - rng.random())                  # P(raw >= x) = RTP / x for x >= RTP
    if raw >= CRASH_CAP:
        return CRASH_CAP, True
    return max(1.0, math.floor(raw * 100) / 100), False


class CrashSession(GamblinSession):
    NAME = "Crash"
    EMOJI = "🚀"
    JOIN_ID = "cr:join"

    def __init__(self, channel, started_by: int) -> None:
        super().__init__(channel, started_by)
        self.cr = ""                          # "" -> "bet" -> "fly" -> "done"
        self.mult = 1.0
        self.crashed = False
        self.empty_rounds = 0
        self.stop_early = False

    @property
    def total_rounds(self) -> int:
        return GAMBLIN_CRASH_ROUNDS

    def _lobby_embed(self, end_ts: int) -> discord.Embed:
        return discord.Embed(
            title="🚀 CRASH is starting!",
            description=(
                "**Cash out before the rocket crashes!**\n"
                f"Press **Join** to play with your {PTS_NAME}. Starts <t:{end_ts}:R>.\n\n"
                f"• {GAMBLIN_CRASH_ROUNDS} rounds · bets {GAMBLIN_MIN_BET}–{pfmt(GAMBLIN_MAX_BET)} · one bet per round\n"
                "• The rocket climbs from x1.00. Press **Cash out** any time to lock in the multiplier — or set an auto cash-out when you bet\n"
                f"• It can crash at any moment (even right away). Max x{CRASH_CAP:g}\n"
                "• Your winnings count towards the **leaderboard**\n"
                "• `/slots` and `/ask` are paused until it's over"
            ),
            color=discord.Color.orange(),
        )

    def _flight_embed(self, status: str, big: str, bettors: list[CRPlayer]) -> discord.Embed:
        e = discord.Embed(title=f"🚀 Crash — Round {self.round}/{GAMBLIN_CRASH_ROUNDS}", color=discord.Color.orange())
        out = [p for p in bettors if p.cashed]
        e.description = f"## {big}\n{status}"
        e.add_field(name="Still flying", value=str(len(bettors) - len(out)))
        e.add_field(name="Cashed out", value=str(len(out)))
        if out:
            e.add_field(name="💸 Out", value="\n".join(f"<@{p.uid}> {_fmt_mult(p.cashed)}" for p in out[:8])[:1000], inline=False)
        e.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)}")
        return e

    def _bet_embed(self, status: str) -> discord.Embed:
        e = discord.Embed(title=f"🚀 Crash — Round {self.round}/{GAMBLIN_CRASH_ROUNDS}", color=discord.Color.orange(),
                          description=f"{status}\n\nThe rocket can crash at any moment — it pays out the multiplier you cash out at.\n"
                                      f"Chance it gets past x2: **{GAMBLIN_RTP / 2 * 100:.0f}%** · x5: **{GAMBLIN_RTP / 5 * 100:.0f}%** · x10: **{GAMBLIN_RTP / 10 * 100:.1f}%**")
        e.set_footer(text=f"{len(self.players)} players · bets {GAMBLIN_MIN_BET}–{pamt(GAMBLIN_MAX_BET)} · one bet per round")
        return e

    async def _play_round(self, r: int) -> None:
        self.round = r
        self.phase = "betting"
        self.cr = "bet"
        self.crashed = False
        self.mult = 1.0
        for p in self.players.values():
            p.reset_round()
        self.deadline = time.time() + GAMBLIN_CRASH_BET_SECONDS
        self.msg = await self._send(embed=self._bet_embed(f"💰 **Place your bets!** Takeoff <t:{int(self.deadline)}:R>"),
                                    view=_gview(_gb("💰 Place bet", "cr:bet", "green")))
        if self.msg is None:
            raise RuntimeError("couldn't post the round message")
        self.window_open = True
        await asyncio.sleep(GAMBLIN_CRASH_BET_SECONDS)
        self.window_open = False

        bettors: list[CRPlayer] = [p for p in self.players.values() if p.bet]
        if not bettors:
            self.empty_rounds += 1
            self.cr = "done"
            note = "Nobody bet on this launch."
            if self.empty_rounds >= 2:
                self.stop_early = True
                note += " Two quiet launches in a row, so the pad is closing."
            await self._edit(self.msg, embed=self._bet_embed(note), view=None)
            return
        self.empty_rounds = 0

        crash_at, capped = _crash_point()
        self.cr = "fly"
        out_view = _gview(_gb("💸 Cash out", "cr:out", "green"))
        m = 1.0
        if crash_at > 1.0:
            await self._edit(self.msg, embed=self._flight_embed("🚀 **Lift-off!** Press Cash out whenever you like.", _fmt_mult(m), bettors), view=out_view)
            while True:
                await asyncio.sleep(GAMBLIN_CRASH_TICK_SECONDS)
                nm = min(CRASH_CAP, round(max(m + 0.01, m * 1.12), 2))
                for p in bettors:                              # auto cash-outs happen exactly at their chosen multiplier
                    if not p.cashed and p.auto and p.auto <= nm and p.auto < crash_at:
                        p.cashed = p.auto
                if nm >= crash_at:
                    break                                      # nothing awaits between here and the flag below
                m = nm
                self.mult = m
                await self._edit(self.msg, embed=self._flight_embed("🚀 Still climbing…", _fmt_mult(m), bettors), view=out_view)
        # the rocket is done: nothing can be cashed out from now on
        self.crashed = not capped
        self.cr = "done"
        if capped:
            for p in bettors:
                if not p.cashed:
                    p.cashed = CRASH_CAP
        lines = []
        for p in bettors:
            if p.cashed:
                profit = self._settle(p, p.bet, _crash_payout(p.bet, p.cashed))
                lines.append(f"✅ <@{p.uid}> **{p.bet:,}** cashed out at **{_fmt_mult(p.cashed)}** → **{profit:+,}**")
            else:
                self._settle(p, p.bet, 0)
                lines.append(f"❌ <@{p.uid}> **{p.bet:,}** → −{p.bet:,}")
        headline = (f"🏁 The rocket reached the limit — **{_fmt_mult(CRASH_CAP)}**!" if capped
                    else f"💥 **Crashed at {_fmt_mult(crash_at)}**")
        e = self._flight_embed(headline, _fmt_mult(crash_at), bettors)
        e.add_field(name="Results", value="\n".join(lines)[:1000], inline=False)
        await self._edit(self.msg, embed=e, view=None)

    async def _finish(self) -> None:
        await _standings(self, "🚀 Crash is over!", discord.Color.orange())


def _cr_bet_error(g: CrashSession, p: CRPlayer) -> str | None:
    if g.cr != "bet" or not g.window_open:
        return "⏳ Bets are closed right now — wait for the next launch."
    if p.bet:
        return f"🔒 You already bet {p.bet:,} on this launch" + (f" (auto cash-out at {_fmt_mult(p.auto)})." if p.auto else " (cash out by hand).")
    return None


async def _cr_cashout_panel(interaction, amt: int) -> None:
    """After the amount: ONE tap locks the bet. Pick how you cash out: by hand, or an automatic multiplier."""
    buttons = [_gb(f"🖐 Manual {amt}", f"cr:lock:{amt}:0", "green")]
    buttons += [_gb(f"⚙️ Auto {_fmt_mult(a / 10)}", f"cr:lock:{amt}:{a}", "blue" if a < 20 else "grey") for a in CR_AUTO_CHOICES]
    buttons.append(_gb("← Back", "cr:bet", "grey"))
    await _gpanel(interaction,
                  (f"Bet **{amt:,}** on the rocket — how do you want to cash out?\n"
                   "🖐 **Manual:** you press Cash out in time.\n"
                   "⚙️ **Auto:** Milo cashes you out at exactly that multiplier — **you get it only if the rocket gets there**, "
                   "and there's no latency to worry about.\n"
                   "⚠️ Once locked, it can't be changed."),
                  _gview(*buttons))


class CRStakeModal(discord.ui.Modal):
    def __init__(self, cap: int) -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.amount = discord.ui.TextInput(label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{cap})", placeholder=str(cap), min_length=1, max_length=7)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        g = GAMBLIN
        p = g.players.get(interaction.user.id) if isinstance(g, CrashSession) else None
        if p is None:
            await interaction.response.send_message("That game is over.", ephemeral=True)
            return
        err = _cr_bet_error(g, p)
        raw = str(self.amount.value).strip().replace(",", "")
        if err is None and not raw.isdigit():
            err = "Numbers only please 🐾"
        if err is None:
            err = _gstake_error(p, int(raw))
        if err is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await _cr_cashout_panel(interaction, int(raw))


async def handle_cr_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    g = GAMBLIN
    if not isinstance(g, CrashSession):
        await say("🚀 That rocket is gone — catch the next one! 🐾")
        return
    parts = custom_id.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id

    if action == "join":
        if g.phase != "lobby":
            await say("🚀 It already launched — tap **Place bet** on the round message to join in!")
        elif uid in g.players:
            await say("You're already in! 🚀")
        else:
            err = _join_table(g, uid, CRPlayer, "🚀")
            if err:
                await say(err)
            else:
                await interaction.response.send_message(f"🚀 <@{uid}> is participating! ({len(g.players)} in)",
                                                        view=_gview(_potion_button()), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
        return

    if action == "out":                                   # the cash-out button: instant memory work, no awaits before the flag
        p = g.players.get(uid)
        if p is None or not p.bet:
            await say("🚀 You don't have a bet on this launch.")
        elif g.cr != "fly" or g.crashed:
            await say("💥 Too late — the rocket is gone!" if g.crashed else "⏳ Not flying right now.")
        elif p.cashed:
            await say(f"You already cashed out at {_fmt_mult(p.cashed)} 💸")
        else:
            p.cashed = g.mult
            await say(f"💸 **Cashed out at {_fmt_mult(p.cashed)}!** Pays {pfmt(_crash_payout(p.bet, p.cashed))} when the rocket lands.")
        return

    if action == "bet":
        if g.cr != "bet" or not g.window_open:
            await say("⏳ Bets are closed right now — wait for the next launch.")
            return
        err = _join_table(g, uid, CRPlayer, "🚀")
        if err:
            await say(err)
            return
        p = g.players[uid]
        err = _cr_bet_error(g, p)
        if err:
            await say(err)
            return
        await _stake_panel(interaction, p, "🚀 **How much do you want to put on the rocket?**", lambda amt: f"cr:conf:{amt}", "cr:cust", None)
        return

    p = g.players.get(uid)
    if p is None:
        await say("🚀 You're not in this game — tap **Place bet** during the betting window!")
        return
    err = _cr_bet_error(g, p)
    if err:
        await say(err)
        return
    if action == "cust":
        cap = min(_g_avail(p), GAMBLIN_MAX_BET)
        if cap < GAMBLIN_MIN_BET:
            await say(f"You need at least {GAMBLIN_MIN_BET} free {PTS_NAME} to bet.")
            return
        await interaction.response.send_modal(CRStakeModal(cap))
        return
    if action not in ("conf", "lock") or len(parts) < 3 or not parts[2].isdigit():
        await say("That button looks broken — tap **Place bet** again.")
        return
    amt = int(parts[2])
    err = _gstake_error(p, amt)
    if err:
        await say(err)
        return
    if action == "conf":
        await _cr_cashout_panel(interaction, amt)
        return
    auto10 = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else -1
    if auto10 != 0 and auto10 not in CR_AUTO_CHOICES:
        await say("That button looks broken — tap **Place bet** again.")
        return
    p.bet, p.auto = amt, auto10 / 10                       # lock: instant memory work, no awaits
    p.pending += amt
    how = f"auto cash-out at **{_fmt_mult(p.auto)}**" if p.auto else "cash out by hand with the button on the rocket message"
    await _gpanel(interaction, f"🔒 **Locked:** {pfmt(amt)} on the rocket — {how}. Good luck! 🍀")


# =========================================================================
# ?gamblin -- ONE command for every game
# =========================================================================
GAMBLIN_GAMES = {
    "slots": ("🎰", "Slots", GamblinSession),
    "bj": ("🃏", "Blackjack", BlackjackSession),
    "duck": ("🦆", "Duck Race", DuckRaceSession),
    "roulette": ("🎡", "Roulette", RouletteSession),
    "crash": ("🚀", "Crash", CrashSession),
    "dice": ("🎲", "Lucky Dice", LuckyDiceSession),
    "hilo": ("🎴", "Higher or Lower", HiLoSession),
}
_GAMBLIN_ALIASES = {
    "slots": "slots", "slot": "slots", "bj": "bj", "blackjack": "bj", "duck": "duck",
    "ducks": "duck", "duckrace": "duck", "roulette": "roulette", "rl": "roulette",
    "crash": "crash", "rocket": "crash", "cr": "crash", "dice": "dice", "luckydice": "dice", "ld": "dice",
    "hilo": "hilo", "hl": "hilo", "highlow": "hilo", "higherlower": "hilo", "cards": "hilo",
}


async def _gamblin_preflight():
    """Everything that must be true before a game can start. Returns (channel, error_text)."""
    if GAMBLIN is not None:
        return None, f"{GAMBLIN.EMOJI} {GAMBLIN.NAME} is already running. Use `?gamblin stop` to end it."
    if not GAMBLIN_CHANNEL_ID:
        return None, "⚠️ Set `GAMBLIN_CHANNEL_ID` first so I know where to run Gamblin."
    if not POINTS.ready:
        return None, f"❌ {PTS_CAP} haven't loaded from the database yet. Try again in a minute."
    channel = bot.get_channel(GAMBLIN_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(GAMBLIN_CHANNEL_ID)
        except discord.HTTPException:
            channel = None
    if not isinstance(channel, discord.TextChannel):
        return None, "❌ I can't find the Gamblin channel — check `GAMBLIN_CHANNEL_ID` and my permissions there."
    return channel, None


def _clear_gamblin(session) -> None:
    """Runs whenever a game's task ends, however it ended. Guarantees the 'Gamblin is
    running' pause can never get stuck on (e.g. if a game is stopped before it began)."""
    global GAMBLIN
    if GAMBLIN is session:
        GAMBLIN = None


async def _start_gamblin(kind: str, manager_id: int, daily_id: str | None = None, host_id: str | None = None):
    """Start a game. Returns (channel, error_text). daily_id marks a game from the daily schedule, so the
    next one is announced when this one ends. host_id marks a game a player hosts with a game token (/host)."""
    global GAMBLIN
    channel, err = await _gamblin_preflight()
    if err:
        return None, err
    if GAMBLIN is not None:                                        # (the preflight can wait on Discord: another loop may have started one meanwhile)
        return None, f"{GAMBLIN.EMOJI} {GAMBLIN.NAME} is already running."
    emoji, name, cls = GAMBLIN_GAMES[kind]
    GAMBLIN = cls(channel, manager_id)
    if host_id:
        GAMBLIN.hosted_by = manager_id                              # set before the game starts: it must never count as "today's game"
    GAMBLIN.task = asyncio.create_task(GAMBLIN.run())
    _background_tasks.add(GAMBLIN.task)
    GAMBLIN.task.add_done_callback(_background_tasks.discard)
    GAMBLIN.task.add_done_callback(lambda _t, _s=GAMBLIN: _clear_gamblin(_s))   # safety net: the flag ALWAYS clears
    if daily_id:
        GAMBLIN.task.add_done_callback(lambda _t, _s=GAMBLIN, _id=daily_id: _daily_game_ended(_s, _id))
    if host_id:
        GAMBLIN.task.add_done_callback(lambda _t, _s=GAMBLIN: _host_game_ended(_s))
    await log_event(f"{emoji} {name} started " + ("by the daily schedule" if daily_id else f"hosted by <@{manager_id}>" if host_id else f"by <@{manager_id}>") + f" in {channel.mention}.")
    if host_id:
        try:
            await channel.send(f"{HOST_TOKEN_EMOJI} <@{manager_id}> is hosting this {emoji} **{name}** with a {HOST_TOKEN_NAME}! "
                               f"The host earns {pamt(HOST_REWARD_PER_PLAYER)} for every other player who joins.", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
    return channel, None


class GamblinPicker(discord.ui.View):
    """'Which game?' -- only the manager who typed ?gamblin can press it."""

    def __init__(self, owner_id: int, when_ts: int | None = None) -> None:
        super().__init__(timeout=60)
        self.owner_id = owner_id
        self.when_ts = when_ts                      # set -> schedule the pick instead of starting it now
        self.message: discord.Message | None = None
        for key, (emoji, name, _) in GAMBLIN_GAMES.items():
            button = discord.ui.Button(label=name, emoji=emoji, style=discord.ButtonStyle.success)
            button.callback = self._make_callback(key)
            self.add_item(button)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the manager who typed this can pick 🐾", ephemeral=True)
            return False
        return True

    def _make_callback(self, key: str):
        async def callback(interaction: discord.Interaction) -> None:
            self.stop()
            emoji, name, _ = GAMBLIN_GAMES[key]
            if self.when_ts:
                await interaction.response.edit_message(content=f"🗓️ Scheduling **{name}**…", view=None)
                await interaction.edit_original_response(content=await _schedule_gamblin(key, self.when_ts, interaction.user.id))
                await asyncio.sleep(20)
                try:
                    await interaction.delete_original_response()
                except discord.HTTPException:
                    pass
                return
            await interaction.response.edit_message(content=f"{emoji} Starting **{name}**…", view=None)
            channel, err = await _start_gamblin(key, interaction.user.id)
            if err:
                await interaction.edit_original_response(content=err)
            else:
                await interaction.edit_original_response(content=f"{emoji} **{name}** is starting in {channel.mention}!")
            await asyncio.sleep(10)
            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass
        return callback

    async def _cancel(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", view=None)
        await asyncio.sleep(3)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

    async def on_timeout(self) -> None:
        if self.message is not None:
            try:
                await self.message.delete()
            except discord.HTTPException:
                pass


# ---- hidden Manager-only command: ?gamblin [game | stop] ---------------------------------
async def _handle_gamblin_command(message: discord.Message) -> None:
    if message.guild is None or not isinstance(message.author, discord.Member):
        return
    words = message.content.strip().lower().split()
    only_list = len(words) == 3 and words[1] == "schedule" and words[2] in ("list", "ls")
    if not (is_full_manager(message.author) or (is_limited_manager(message.author) and only_list)):
        return  # not authorised -- stay silent, like ?send / ?rolemenu / ?updateDB
    try:
        await message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

    async def reply(text: str) -> None:
        await message.channel.send(text, delete_after=30 if not only_list else 60, allowed_mentions=discord.AllowedMentions.none())

    arg = words[1] if len(words) > 1 else ""

    if arg in ("stop", "end", "cancel"):
        if GAMBLIN is None:
            await reply("🎲 Nothing is running.")
        else:
            GAMBLIN.task.cancel()
            await reply(f"{GAMBLIN.EMOJI} Ending {GAMBLIN.NAME}… unresolved bets won't be charged.")
        return

    if arg == "schedule":
        await _handle_schedule(message, words[2:], reply)
        return

    if arg:
        kind = _GAMBLIN_ALIASES.get(arg)
        if kind is None:
            await reply("Games: `slots`, `bj`, `duck`, `roulette`, `crash`, `dice`, `hilo` — or just `?gamblin` to pick with buttons. `?gamblin stop` ends any game.")
            return
        channel, err = await _start_gamblin(kind, message.author.id)
        await reply(err or f"{GAMBLIN_GAMES[kind][0]} {GAMBLIN_GAMES[kind][1]} is starting in {channel.mention}!")
        return

    _, err = await _gamblin_preflight()
    if err:
        await reply(err)
        return
    view = GamblinPicker(message.author.id)
    view.message = await message.channel.send("🎲 **Which Gamblin game?** (pick one — I'll ping everyone and start)", view=view)


