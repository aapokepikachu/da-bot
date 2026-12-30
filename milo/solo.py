# Milo / solo.py: 🎯 /solo -- any Gamblin game, ONE round, played alone, with a daily limit.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🎯 SOLO -- odds, payouts and cards are the Gamblin games' own functions.
#   * The stake leaves the balance when the round starts, so it can't be spent twice. It comes back if Milo restarts mid-round.
#   * Solo counts for the leaderboard and /gamblinstats, NOT for Gamblin quests.
#   * Paused while a group game runs.
# ---------------------------------------------------------------------------
SOLO_DAILY_LIMIT = max(1, _env_int("SOLO_DAILY_LIMIT", 10))
SOLO_MAX_BET = max(GAMBLIN_MIN_BET, _env_int("SOLO_MAX_BET", 100))
SOLO_MAX_PLAYERS = max(1, _env_int("SOLO_MAX_PLAYERS", 4))
SOLO_IDLE_SECONDS = 120                  # a seat is freed after this long without a press
_raw_solo_channel = os.getenv("SOLO_CHANNEL_ID", "").strip()
SOLO_CHANNEL_ID = int(_raw_solo_channel) if _raw_solo_channel.isdigit() else None       # unset = any channel
SOLO_SEATS: dict[int, float] = {}        # user id -> when the seat frees up
SOLO_HELD: dict[int, int] = {}          # user id -> points locked in a round that is being played (also means "busy")
SOLO_TABLES: dict[tuple[int, str], tuple] = {}      # (user, game) -> the odds/card shown, kept until played (no re-rolling with Back)


def solo_left(uid: int) -> int:
    r = EXTRAS.buffs.get(uid) or {}
    return SOLO_DAILY_LIMIT - (r.get("sn", 0) if r.get("sd") == _day_info()[0] else 0)


def solo_seat(uid: int) -> str | None:
    """Take or refresh one of the seats. Returns an error text when all are taken."""
    now = time.time()
    for u in [u for u, end in SOLO_SEATS.items() if end <= now and u not in SOLO_HELD]:
        del SOLO_SEATS[u]
    if uid not in SOLO_SEATS and len(SOLO_SEATS) >= SOLO_MAX_PLAYERS:
        return f"🎯 {SOLO_MAX_PLAYERS} people are playing solo right now. Try again in a minute."
    SOLO_SEATS[uid] = now + SOLO_IDLE_SECONDS
    return None


def solo_stake_error(uid: int, amt: int) -> str | None:
    if amt < GAMBLIN_MIN_BET:
        return f"Minimum bet is {pfmt(GAMBLIN_MIN_BET)}."
    if amt > SOLO_MAX_BET:
        return f"Maximum solo bet is {pfmt(SOLO_MAX_BET)}."
    if amt > POINTS.points(uid):
        return f"You only have {pfmt(POINTS.points(uid))} free to bet."
    return loss_limit_error(uid, amt)


def solo_start(uid: int, stake: int) -> str | None:
    """Take the stake and one of today's plays. Returns an error text, or None. No awaits."""
    if not (POINTS.ready and EXTRAS.ready):
        return _POINTS_UNAVAILABLE
    if GAMBLIN is not None:
        return gamblin_block_text("`/solo`")
    if frozen_block(uid):
        return frozen_block(uid)
    if uid in SOLO_HELD:
        return "⏳ Finish the round you're playing first."
    if solo_left(uid) <= 0:
        return f"🎯 That's all {SOLO_DAILY_LIMIT} solo plays for today. New ones at midnight."
    err = solo_stake_error(uid, stake) or solo_seat(uid)
    if err:
        return err
    r, day = buff_rec(uid), _day_info()[0]
    r["sn"] = (r.get("sn", 0) if r.get("sd") == day else 0) + 1
    r["sd"] = day
    buff_changed(uid)
    POINTS.add_balance(uid, -stake)
    SOLO_HELD[uid] = stake
    return None


def solo_settle(uid: int, game: str, stake: int, payout: int) -> str:
    """Pay the round. `stake` is the total at risk (more than the first bet after a double or split). Returns the result line."""
    held = SOLO_HELD.pop(uid, None)
    if held is None:                                    # already refunded (restart)
        return "The round was cancelled and your bet returned."
    POINTS.add_balance(uid, held)
    full, payout = payout, cap_payout(stake, payout)
    delta = payout - stake
    note_result(uid, delta)
    POINTS.apply_gamble(uid, delta)
    POINTS.add_earned(uid, delta)
    POINTS.record_session(uid, game, delta, max(delta, 0), stake)
    for key in [k for k in SOLO_TABLES if k[0] == uid]:
        del SOLO_TABLES[key]
    extra, note = potion_on_settle(uid, stake, payout)
    if extra:
        POINTS.add_balance(uid, extra)
        EXTRAS.econ_add("in", "potions", extra)
    head = f"✅ **+{delta:,}**" if delta > 0 else "🤝 **Push**, bet returned" if delta == 0 else f"❌ **−{-delta:,}**"
    return head + (" · 🧢 capped" if payout < full else "") + (f"\n{note}" if note else "") + f"\nBalance: **{_bal_show(uid)}** · solo plays left: **{solo_left(uid)}**"


def solo_refund_all() -> None:
    """On shutdown, before the final save: give back every stake still in play."""
    for uid, held in list(SOLO_HELD.items()):
        POINTS.add_balance(uid, held)
        del SOLO_HELD[uid]


async def _solo_edit(interaction: discord.Interaction, text: str, view: discord.ui.View | None = None) -> None:
    """Update the solo panel. A failed edit never stops a round from being paid."""
    try:
        if interaction.response.is_done():
            await interaction.edit_original_response(content=text, embed=None, view=view)
        else:
            await interaction.response.edit_message(content=text, embed=None, view=view)
    except Exception:                                   # also network timeouts: the stake must not stay stuck
        logger.warning("Solo: couldn't update a panel", exc_info=True)


class SoloBetModal(discord.ui.Modal):
    def __init__(self, view: "SoloView") -> None:
        super().__init__(title="Custom bet", timeout=300)
        self.view = view
        self.amount = discord.ui.TextInput(label=f"{PTS_CAP} ({GAMBLIN_MIN_BET}–{SOLO_MAX_BET})", min_length=1, max_length=7)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.amount.value).strip().replace(",", "")
        err = solo_stake_error(self.view.owner_id, int(raw)) if raw.isdigit() else "Numbers only please 🐾"
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        self.view.stake = int(raw)
        await self.view.show_choice(interaction)


class SoloNumberModal(discord.ui.Modal):
    def __init__(self, view: "SoloView") -> None:
        super().__init__(title="Bet on one number", timeout=300)
        self.view = view
        self.number = discord.ui.TextInput(label="Number (0–36)", min_length=1, max_length=2)
        self.add_item(self.number)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.number.value).strip()
        if not (raw.isdigit() and int(raw) <= 36):
            await interaction.response.send_message("Type a number from 0 to 36.", ephemeral=True)
            return
        await self.view.play_roulette(interaction, "n" + str(int(raw)))


class SoloView(OwnerView):
    """game menu -> bet -> choice -> one round. At most 3 buttons in a row, for phones."""

    def __init__(self, owner_id: int) -> None:
        super().__init__(owner_id, timeout=600)
        self.game, self.stake, self.picks = "", 0, [None, None, None]
        self.again = None                                   # the last play, for the Repeat button
        self.player: "BJPlayer | None" = None
        self.shoe: list = []
        self.dealer: list = []
        self._menu_buttons()

    def _grid(self, items: list, per_row: int = 3, first_row: int = 0) -> None:
        for k, (label, cb, style, emoji) in enumerate(items):
            self._add(label, cb, first_row + k // per_row, style, emoji)

    # ---- menu and bet ----
    def menu_text(self) -> str:
        return (f"## 🎯 Solo games\nOne round each. Plays left today: **{solo_left(self.owner_id)}/{SOLO_DAILY_LIMIT}**\n"
                f"Balance: **{pfmt(POINTS.points(self.owner_id))}** · bets {GAMBLIN_MIN_BET}–{SOLO_MAX_BET:,}")

    def _menu_buttons(self) -> None:
        self.clear_items()
        items = [(name, self._pick_game(k), discord.ButtonStyle.primary, emoji) for k, (emoji, name, _) in GAMBLIN_GAMES.items()]
        items.append(("Potions", self._potions, discord.ButtonStyle.secondary, "🧪"))
        items.append(("Done", self._done, discord.ButtonStyle.secondary, "👋"))
        self._grid(items)

    async def _menu(self, interaction: discord.Interaction) -> None:
        self._menu_buttons()
        await _solo_edit(interaction, self.menu_text(), self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        err = solo_seat(self.owner_id)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
        return err is None

    async def _done(self, interaction: discord.Interaction) -> None:
        if self.owner_id not in SOLO_HELD:
            SOLO_SEATS.pop(self.owner_id, None)
        self.stop()
        await _solo_edit(interaction, "👋 Thanks for playing. `/solo` to come back.")

    async def _potions(self, interaction: discord.Interaction) -> None:
        await _send_potions(interaction)

    def _pick_game(self, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            self.game = key
            await self.show_bet(interaction)
        return cb

    async def show_bet(self, interaction: discord.Interaction) -> None:
        self.clear_items()
        cap = min(POINTS.points(self.owner_id), SOLO_MAX_BET)
        items = [(label, self._bet(amt), discord.ButtonStyle.danger if colour == "red" else discord.ButtonStyle.secondary, None)
                 for label, amt, colour in _g_bet_options(POINTS.points(self.owner_id), cap, SOLO_MAX_BET)]
        items.append(("Custom", self._custom, discord.ButtonStyle.primary, "✏️"))
        self._grid(items)
        self._add("← Games", self._menu, 4)
        emoji, name, _ = GAMBLIN_GAMES[self.game]
        await _solo_edit(interaction, f"## {emoji} {name}\nHow much? Plays left: **{solo_left(self.owner_id)}**", self)

    def _bet(self, amt: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.stake = amt
            await self.show_choice(interaction)
        return cb

    async def _custom(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(SoloBetModal(self))

    # ---- what to bet on ----
    async def show_choice(self, interaction: discord.Interaction) -> None:
        self.clear_items()
        key, green, grey = (self.owner_id, self.game), discord.ButtonStyle.success, discord.ButtonStyle.secondary
        emoji, name, _ = GAMBLIN_GAMES[self.game]
        text = f"## {emoji} {name} · bet {self.stake:,}\n"
        if self.game == "slots":
            self.picks = [None, None, None]
            text += self._slot_controls()
        elif self.game == "duck":
            if key not in SOLO_TABLES:
                w = random.sample(DUCK_WEIGHTS, len(DUCK_WEIGHTS))
                SOLO_TABLES[key] = tuple(x / sum(w) for x in w)
            probs = SOLO_TABLES[key]
            text += "\n".join(f"{e} **{n}** · pays {_fx(_g_mult(p))} · {p * 100:.0f}%" for (e, n), p in zip(DUCKS, probs))
            self._grid([(n, self._duck(i), grey, e) for i, (e, n) in enumerate(DUCKS)])
        elif self.game == "roulette":
            text += "Pick one bet."
            items = [(f"{label} {_fx(m)}", self._roulette(k), grey, None) for k, (label, _, m, _) in RL_BETS.items()]
            self._grid(items + [("Number x36", self._number, discord.ButtonStyle.primary, "🎯")])
        elif self.game == "dice":
            text += "Two dice. Pick one bet."
            self._grid([(f"{label} {_fx(_g_mult(n / 36, GAMBLIN_MAX_MULT))}", self._dice(k), grey, None) for k, (label, _, n) in LD_BETS.items()])
        elif self.game == "hilo":
            if key not in SOLO_TABLES:
                t = HiLoSession(None, self.owner_id)
                t._new_round()
                SOLO_TABLES[key] = (t,)
            t = SOLO_TABLES[key][0]
            text += t._table() + "Will the next card be…"
            self._grid([(f"{label} {_fx(m)}", self._hilo(k), grey, None) for k, (label, _, m) in t.options.items()])
        elif self.game == "crash":
            text += "Pick your cash-out point."
            self._grid([(f"Auto {_fmt_mult(a / 10)}", self._crash(a / 10), grey, None) for a in CR_AUTO_CHOICES])
        else:
            text += "Blackjack pays 3:2. Ready?"
            self._add("Deal", self._deal, 0, green, "🃏")
        self._add("← Bet", self.show_bet, 4)
        await _solo_edit(interaction, text, self)

    async def _begin(self, interaction: discord.Interaction) -> bool:
        err = solo_start(self.owner_id, self.stake)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
        return err is None

    async def _end(self, interaction: discord.Interaction, game: str, stake: int, payout: int, shown: str) -> None:
        line = solo_settle(self.owner_id, game, stake, payout)
        await self._result(interaction, f"{shown}\n{line}")
        await self._shout(interaction, game, cap_payout(stake, payout) - stake)

    async def _result(self, interaction: discord.Interaction, text: str) -> None:
        self.clear_items()
        out = solo_left(self.owner_id) <= 0
        if self.again is not None:
            self._add(f"Repeat {self.stake}", self.again, 0, discord.ButtonStyle.success, "🔁", disabled=out)
        self._add("New bet", self.show_bet, 0, discord.ButtonStyle.primary, "💰", disabled=out)
        self._add("Games", self._menu, 0, discord.ButtonStyle.secondary, "🎯")
        await _solo_edit(interaction, text, self)

    async def _shout(self, interaction: discord.Interaction, game: str, profit: int) -> None:
        if not (BIG_WIN_SHOUT and profit >= BIG_WIN_SHOUT) or interaction.channel is None:
            return
        try:
            await interaction.channel.send(f"🎉 <@{self.owner_id}> won **+{pfmt(profit)}** on solo {game}!",
                                           allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            logger.warning("Solo: couldn't announce a big win", exc_info=True)

    # ---- slots ----
    def _slot_controls(self) -> str:
        self.clear_items()
        for r in range(3):
            sel = discord.ui.Select(placeholder=f"Reel {r + 1}", row=r, options=[
                discord.SelectOption(label=f"Reel {r + 1}: {s}", value=str(i), default=self.picks[r] == i) for i, s in enumerate(G_SYMS)])
            sel.callback = self._reel(r, sel)
            self.add_item(sel)
        ready = all(p is not None for p in self.picks)
        self._add("Spin", self._spin, 3, discord.ButtonStyle.success, "🎰", disabled=not ready)
        self._add("← Bet", self.show_bet, 3)
        return "Pick a symbol on each reel.\n" + (_g_tier_text(self.picks) if ready else "")

    def _reel(self, r: int, sel: discord.ui.Select):
        async def cb(interaction: discord.Interaction) -> None:
            self.picks[r] = int(sel.values[0])
            text = self._slot_controls()
            await _solo_edit(interaction, f"## 🎰 Slots · bet {self.stake:,}\n{text}", self)
        return cb

    async def _spin(self, interaction: discord.Interaction) -> None:
        if not await self._begin(interaction):
            return
        reels = random.choices(G_SYMS, weights=G_WEIGHTS, k=3)
        k = sum(G_SYMS[self.picks[i]] == reels[i] for i in range(3))
        payout = _pk_payout(self.stake, _g_tiers(self.picks)[k][1]) if k else 0
        picked = " ".join(G_SYMS[i] for i in self.picks)
        self.again = self._spin
        await self._end(interaction, "Gamblin", self.stake, payout, f"## [ {' | '.join(reels)} ]\nYou picked {picked} · {k}/3")

    # ---- duck ----
    def _duck(self, duck: int):
        async def cb(interaction: discord.Interaction) -> None:
            key = (self.owner_id, "duck")
            if key not in SOLO_TABLES:                              # Repeat: same duck, new odds (shown with the result)
                w = random.sample(DUCK_WEIGHTS, len(DUCK_WEIGHTS))
                SOLO_TABLES[key] = tuple(x / sum(w) for x in w)
            probs = SOLO_TABLES[key]
            if not await self._begin(interaction):
                return
            race = DuckRaceSession(None, self.owner_id)
            race.probs = list(probs)
            winner = race._finish_order()[0]
            payout = math.floor(self.stake * _g_mult(probs[duck])) if winner == duck else 0
            self.again = self._duck(duck)
            await self._end(interaction, "Duck Race", self.stake, payout,
                            f"🏆 **{DUCKS[winner][0]} {DUCKS[winner][1]} wins!** You picked {DUCKS[duck][0]} at {_fx(_g_mult(probs[duck]))}")
        return cb

    # ---- roulette ----
    def _roulette(self, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            await self.play_roulette(interaction, key)
        return cb

    async def _number(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(SoloNumberModal(self))

    async def play_roulette(self, interaction: discord.Interaction, key: str) -> None:
        if not await self._begin(interaction):
            return
        label, wins, mult, _ = _rl_target(key)
        n = random.randrange(37)
        self.again = self._roulette(key)
        await self._end(interaction, "Roulette", self.stake, self.stake * mult if wins(n) else 0,
                        f"🎡 **The ball lands on {_rl_label(n)}** · you bet {label}")

    # ---- dice and higher/lower ----
    def _dice(self, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            if not await self._begin(interaction):
                return
            a, b = random.randint(1, 6), random.randint(1, 6)
            label, wins, n = LD_BETS[key]
            payout = _pk_payout(self.stake, _g_mult(n / 36, GAMBLIN_MAX_MULT)) if wins(a, b) else 0
            self.again = self._dice(key)
            await self._end(interaction, "Lucky Dice", self.stake, payout, f"{_dice_art(a, b)}🎲 **{a + b}** · you bet {label}")
        return cb

    def _hilo(self, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            saved = SOLO_TABLES.get((self.owner_id, "hilo"))
            if saved is None or not await self._begin(interaction):
                return
            t = saved[0]
            label, _, mult = t.options[key]
            payout = _pk_payout(self.stake, mult) if t._wins(key, t.nxt) else 0
            self.again = None                                   # a new card must be seen before betting
            await self._end(interaction, "Higher or Lower", self.stake, payout, f"{t._table(t.nxt)}You bet {label}")
        return cb

    # ---- crash ----
    def _crash(self, auto: float):
        async def cb(interaction: discord.Interaction) -> None:
            if not await self._begin(interaction):
                return
            crash_at, capped = _crash_point()
            got = auto if (auto < crash_at or capped) else 0.0
            self.again = self._crash(auto)
            await self._end(interaction, "Crash", self.stake, _crash_payout(self.stake, got) if got else 0,
                            f"🚀 Flew to **{_fmt_mult(crash_at)}** · auto cash-out at {_fmt_mult(auto)}")
        return cb

    # ---- blackjack ----
    async def _deal(self, interaction: discord.Interaction) -> None:
        if not await self._begin(interaction):
            return
        self.again = self._deal
        self.shoe = _bj_shoe()
        self.player = BJPlayer(self.owner_id, pending=self.stake)
        hand = BJHand([self.shoe.pop(), self.shoe.pop()], self.stake)
        if _bj_is_natural(hand.cards):
            hand.status = "bj"
        self.player.hands = [hand]
        self.dealer = [self.shoe.pop(), self.shoe.pop()]
        await self._table(interaction)

    async def _table(self, interaction: discord.Interaction) -> None:
        p = self.player
        if p.done or _bj_is_natural(self.dealer):
            await self._dealer_turn(interaction)
            return
        h, now = p.active, []
        lines = [f"🎩 Dealer: {_bj_fmt(self.dealer, hide_second=True)}"]
        for i, hand in enumerate(p.hands):
            mark = "▶ " if hand is h and len(p.hands) > 1 else ""
            lines.append(f"{mark}🃏 {_bj_fmt(hand.cards)} = **{_bj_total(hand.cards)}** · 💰 {hand.bet:,}")
        free = POINTS.points(self.owner_id)                             # the stakes already left the balance
        now = [("Hit", self._act("hit"), discord.ButtonStyle.success, "🃏"), ("Stand", self._act("stand"), discord.ButtonStyle.secondary, "✋")]
        if len(h.cards) == 2 and free >= h.bet:
            now.append(("Double", self._act("dbl"), discord.ButtonStyle.danger, "⏫"))
        if _bj_can_split(p, free):
            now.append(("Split", self._act("split"), discord.ButtonStyle.primary, "✂️"))
        self.clear_items()
        self._grid(now)
        await _solo_edit(interaction, "\n".join(lines), self)

    def _act(self, move: str):
        async def cb(interaction: discord.Interaction) -> None:
            p = self.player
            h = p.active if p else None
            if h is None or not SOLO_HELD.get(self.owner_id):
                await interaction.response.defer()
                return
            if move in ("dbl", "split"):                    # takes a second stake: check and hold it first
                limit = loss_limit_error(self.owner_id, SOLO_HELD[self.owner_id] + h.bet)
                if limit:
                    await interaction.response.send_message(limit, ephemeral=True)
                    return
                if POINTS.points(self.owner_id) < h.bet:
                    await interaction.response.send_message(f"You need {h.bet:,} more free {PTS_NAME}.", ephemeral=True)
                    return
                POINTS.add_balance(self.owner_id, -h.bet)
                SOLO_HELD[self.owner_id] += h.bet
            if move == "split":
                _bj_do_split(p, self.shoe)
            elif move == "stand":
                h.status = "stand"
            else:
                if move == "dbl":
                    h.bet, h.doubled = h.bet * 2, True
                h.cards.append(self.shoe.pop())
                total = _bj_total(h.cards)
                h.status = "bust" if total > 21 else "stand" if (move == "dbl" or total == 21) else ""
            await self._table(interaction)
        return cb

    async def _dealer_turn(self, interaction: discord.Interaction | None) -> None:
        p, self.player = self.player, None
        if p is None:
            return
        for h in p.hands:
            h.status = h.status or "stand"
        dealer_bj = _bj_is_natural(self.dealer)
        if not dealer_bj and any(h.status == "stand" for h in p.hands):
            while _bj_total(self.dealer) < 17:
                self.dealer.append(self.shoe.pop())
        total = _bj_total(self.dealer)
        stake = sum(h.bet for h in p.hands)
        payout = sum(_bj_payout(h, total, dealer_bj) for h in p.hands)
        shown = f"🎩 Dealer: {_bj_fmt(self.dealer)} = **{total}**\n" + "\n".join(
            f"🃏 {_bj_fmt(h.cards)} = **{_bj_total(h.cards)}**" for h in p.hands)
        if interaction is None:
            solo_settle(self.owner_id, "Blackjack", stake, payout)
        else:
            await self._end(interaction, "Blackjack", stake, payout, shown)

    async def on_timeout(self) -> None:
        await self._dealer_turn(None)                       # a hand left open stands on its own


@bot.tree.command(name="solo", description="Play any Gamblin game alone, one round at a time.")
async def solo_slash(interaction: discord.Interaction):
    if interaction.guild_id is not None and not is_allowed_guild(interaction.guild_id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    if GAMBLIN is not None:
        await interaction.response.send_message(gamblin_block_text("`/solo`"), ephemeral=True)
        return
    if SOLO_CHANNEL_ID and interaction.channel_id != SOLO_CHANNEL_ID:
        await interaction.response.send_message(f"🎯 `/solo` is played in <#{SOLO_CHANNEL_ID}>.", ephemeral=True)
        return
    err = solo_seat(interaction.user.id)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    view = SoloView(interaction.user.id)
    await interaction.response.send_message(view.menu_text(), view=view, ephemeral=True)
