# Milo / points.py: the points economy: PointsManager, /slots, /points, /leaderboard, ?updateDB.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# Points economy: /slots, /points, /leaderboard, and the hidden ?updateDB
#
# HOW SAVING WORKS ("memory first, saved in the background")
#   * Everything people do (spins, points, rank) is read and changed in Milo's
#     memory, so commands are instant and cost ZERO Upstash commands -- spam
#     can't touch the database budget.
#   * Changes are saved to Upstash as DELTAS ("+40 since last save"), never as
#     totals ("balance = 140"). Deltas can't overwrite someone's points with a
#     stale number -- important because Render runs the old and new Milo side
#     by side for ~60 seconds during a deploy.
#   * Saves happen: every POINTS_SAVE_MINUTES (default 5), when Render shuts
#     Milo down (SIGTERM, ~30 s grace), and on demand with ?updateDB.
#   * On startup Milo LOADS everyone's points before /slots works. If loading
#     fails, points switch off with a friendly message (they never start from
#     zero and then overwrite the real data), and loading retries every minute.
#   * Daily counters reset at midnight in LIMIT_RESET_TZ (default IST).
#   * Things that are fine to lose stay memory-only: the pity counter and the
#     spin cooldown.
# ---------------------------------------------------------------------------
def _parse_id_set(env_name: str) -> set[int]:
    ids: set[int] = set()
    for tok in re.split(r"[,\s]+", os.getenv(env_name, "").strip()):
        if not tok:
            continue
        if tok.isdigit():
            ids.add(int(tok))
        else:
            logger.warning("Ignoring invalid %s entry: %r", env_name, tok)
    return ids


# Channels where /slots works (blank = anywhere). Keeps spins out of #general.
SLOTS_CHANNEL_IDS: set[int] = _parse_id_set("SLOTS_CHANNEL_IDS")
SLOTS_FREE_SPINS = _env_int("SLOTS_FREE_SPINS", 25)    # free spins per person per day
# Bonus spins come in PACKS: pay SLOTS_PACK_COST points once, get SLOTS_PACK_SPINS spins.
SLOTS_PACK_COST = _env_int("SLOTS_PACK_COST", 5)
SLOTS_PACK_SPINS = _env_int("SLOTS_PACK_SPINS", 10)
# Most bonus spins per person per day (rounded down to whole packs; default 2 packs).
SLOTS_PAID_SPINS = max(SLOTS_PACK_SPINS, (_env_int("SLOTS_PAID_SPINS", 2 * SLOTS_PACK_SPINS) // SLOTS_PACK_SPINS) * SLOTS_PACK_SPINS)
SLOTS_COOLDOWN_SECONDS = 5                             # between one person's spins
SLOTS_PITY_AT = 20                                     # the 20th spin without ANY win always wins small (0 = off)
SLOTS_JACKPOT_PITY_AT = _env_int("SLOTS_JACKPOT_PITY_AT", 200)   # the 200th spin since your last 777 IS a 777 (saved, survives restarts)
SLOT_JACKPOT = "7️⃣"
LEADERBOARD_MIN_POINTS = _env_int("LEADERBOARD_MIN_POINTS", 1000)
POINTS_SAVE_SECONDS = _env_int("POINTS_SAVE_MINUTES", 5) * 60
POINTS_RESYNC_DELAY = 120   # one re-load after startup, once Render's old/new overlap is over
_PIPELINE_CHUNK = 200

# Pays only when all three reels match. Each triple is a 1-in-216 chance.
# Mid tiers were trimmed when the 200-spin jackpot guarantee was added, so the average
# income per spin stays about the same (~1.18 points) instead of jumping by a quarter.
SLOT_PAYOUTS = {"7️⃣": 100, "⭐": 25, "🍇": 12, "🍉": 8, "🍋": 6, "🍒": 4}
SLOT_SYMBOLS = list(SLOT_PAYOUTS)
SLOT_PITY_SYMBOLS = ["🍒", "🍋"]   # pity only ever pays the LOW tier, so jackpots stay rare

POINTS_KEY_BALANCE = "milo:points:balance"   # HASH  user id -> current balance
POINTS_KEY_EARNED = "milo:points:earned"     # ZSET  user id -> lifetime points earned (the leaderboard)
POINTS_KEY_DAY = "milo:points:day:"          # + YYYY-MM-DD, HASH "<id>:f"/"<id>:p" -> spins used, "<id>:s" -> points /pay'd that day
POINTS_KEY_DAILY = "milo:points:daily"       # HASH  user id -> "YYYY-MM-DD:streak" (last /daily claim)
POINTS_KEY_STATS = "milo:points:stats"       # HASH  user id -> JSON of Gamblin stats
POINTS_KEY_JP = "milo:points:jackpot"        # HASH  user id -> spins since their last 777 (the 200-spin guarantee)
POINTS_KEY_FROZEN = "milo:points:frozen"     # SET   user ids a manager has frozen
POINTS_KEY_SHOP = "milo:points:shop"         # HASH  user id -> JSON {"own": [item ids], "eq": {category: item id}}
POINTS_KEY_SCHED = "milo:gamblin:schedule"   # STRING JSON list of scheduled Gamblin games
LOTTERY_KEY_STATE = "milo:lottery:state"     # STRING JSON {"carry": jackpot, "drawn": last drawn day, "last": last result}
LOTTERY_KEY_TICKETS = "milo:lottery:t:"      # + YYYY-MM-DD, HASH "<id>:<n>" -> "a,b,c" (that day's tickets)
LOTTERY_PICKS = 3                             # only the saved ticket format: a ticket is stored as 3 numbers (0,0,0 now; old tickets keep theirs)
LOTTERY_COST = _env_int("LOTTERY_TICKET_COST", 10)
LOTTERY_MAX_TICKETS = _env_int("LOTTERY_MAX_TICKETS", 5)
LOTTERY_SEED = _env_int("LOTTERY_JACKPOT_SEED", 0)       # the rolled-over pot restarts here after a win
_raw_lottery_channel = os.getenv("LOTTERY_CHANNEL_ID", "").strip()
LOTTERY_CHANNEL_ID = int(_raw_lottery_channel) if _raw_lottery_channel.isdigit() else None

_POINTS_UNAVAILABLE = (
    f"{MILO_EMOJI} My {PTS_NAME} book isn't open right now (I'm having trouble reaching "
    "my storage). Give me a minute and try again!"
)


def _to_int(value) -> int:
    return int(float(value))


def frozen_block(uid: int) -> str | None:
    """A friendly note if a manager froze this person (no earning or gambling), else None."""
    if uid in POINTS.frozen:
        return f"🧊 Your {PTS_NAME} are frozen, so you can't earn, gamble or trade right now. Ask a manager if you think that's a mistake. {MILO_EMOJI}"
    return None


def _flat_pairs(result) -> list[tuple[str, object]]:
    """Redis replies for hashes/sorted sets arrive as a flat [k, v, k, v...]
    list (or, in some modes, pairs or a dict). Normalise to (key, value)."""
    if not result:
        return []
    if isinstance(result, dict):
        return [(str(k), v) for k, v in result.items()]
    if isinstance(result, list):
        if isinstance(result[0], (list, tuple)):
            return [(str(p[0]), p[1]) for p in result]
        return [(str(result[i]), result[i + 1]) for i in range(0, len(result) - 1, 2)]
    return []


class PointsManager:
    def __init__(self) -> None:
        self.ready = False
        self.balance: dict[int, int] = {}
        self.earned: dict[int, int] = {}
        self.spins: dict[tuple[str, int], list[int]] = {}      # (day, user) -> [free used, bonus used]
        # Changes made since the last successful save (what gets sent to Upstash):
        self._p_bal: dict[int, int] = {}
        self._p_earn: dict[int, int] = {}
        self._p_spins: dict[tuple[str, int], list[int]] = {}
        self._expire_sent: set[str] = set()
        # Saved state added with /daily, /pay, the 200-spin guarantee, stats, freeze and scheduling:
        self.daily: dict[int, str] = {}                        # user -> "YYYY-MM-DD:streak"
        self.stats: dict[int, dict] = {}                       # user -> Gamblin stats
        self.jp: dict[int, int] = {}                           # user -> spins since their last 777
        self.frozen: set[int] = set()
        self.sent: dict[tuple[str, int], int] = {}             # (day, user) -> points /pay'd that day
        self.schedule: list[dict] = []                         # [{"ts": unix, "kind": "duck", "by": user id}]
        self._p_daily: dict[int, str] = {}
        self._p_stats: set[int] = set()
        self._p_jp: dict[int, int] = {}
        self._p_frozen: dict[int, bool] = {}
        self._p_sent: dict[tuple[str, int], int] = {}
        self._p_sched: str | None = None
        self.tickets: dict[str, dict[int, dict[int, tuple]]] = {}   # lottery: day -> user -> {n: (a, b, c)}
        self._p_tickets: dict[tuple[str, int, int], str] = {}
        self._expire_tk: set[str] = set()
        self.lottery: dict = {"carry": LOTTERY_SEED, "drawn": "", "last": None}
        self._p_lstate: str | None = None
        self.jp_wins: dict[tuple[str, int], int] = {}              # (day, user) -> 777s hit that day (for the midnight shout-out)
        self._p_jpw: dict[tuple[str, int], int] = {}
        self.shop: dict[int, dict] = {}                            # user -> {"own": [ids], "eq": {category: id}} (cosmetics they bought)
        self._p_shop: set[int] = set()
        # Memory-only, fine to lose:
        self.pity: dict[int, int] = {}
        self.last_spin: dict[int, float] = {}
        self._io_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.last_saved: float | None = None
        self.last_error: str | None = None
        self._save_fails = 0

    @property
    def store(self) -> "UpstashStore | None":
        return LIMIT_STORE if isinstance(LIMIT_STORE, UpstashStore) else None

    # ---- reading / changing (instant, no database calls) --------------------
    def used(self, uid: int, day: str | None = None) -> tuple[int, int]:
        free, bonus = self.spins.get((day or _day_info()[0], uid), (0, 0))
        return free, bonus

    def points(self, uid: int) -> int:
        return self.balance.get(uid, 0)

    def total_earned(self, uid: int) -> int:
        return self.earned.get(uid, 0)

    def record_spin(self, uid: int, *, paid: bool, cost: int, payout: int, day: str | None = None,
                    hit_777: bool = False) -> None:
        key = (day or _day_info()[0], uid)
        idx = 1 if paid else 0
        self.spins.setdefault(key, [0, 0])[idx] += 1
        self._p_spins.setdefault(key, [0, 0])[idx] += 1
        self.add_balance(uid, payout - (cost if paid else 0))
        if payout:
            self.earned[uid] = self.earned.get(uid, 0) + payout
            self._p_earn[uid] = self._p_earn.get(uid, 0) + payout
            EXTRAS.econ_add("in", "slots", payout)
            EXTRAS.quest_progress(uid, "slots_won", payout)
        if paid and cost:
            EXTRAS.econ_add("out", "slots", cost)
        EXTRAS.quest_progress(uid, "spin")
        if payout:
            EXTRAS.quest_progress(uid, "spin_win")
        # the 200-spin guarantee counter: +1 per spin, back to 0 on any 777
        if hit_777:
            self.jp_wins[key] = self.jp_wins.get(key, 0) + 1
            self._p_jpw[key] = self._p_jpw.get(key, 0) + 1
        live = self.jp.get(uid, 0)
        change = -live if hit_777 else 1
        if change:
            self.jp[uid] = live + change
            self._p_jp[uid] = self._p_jp.get(uid, 0) + change

    # ---- /daily, /pay, stats, freeze, schedule, backup ----------------------
    def daily_state(self, uid: int) -> tuple[str, int]:
        """(last claim day, current streak) -- ("", 0) if they've never claimed."""
        day, _, streak = self.daily.get(uid, "").partition(":")
        return (day, int(streak)) if streak.isdigit() else ("", 0)

    def claim_daily(self, uid: int, day: str, streak: int, reward: int) -> None:
        value = f"{day}:{streak}"
        self.daily[uid] = value
        self._p_daily[uid] = value
        self.add_balance(uid, reward)
        self.add_earned(uid, reward)
        extra = min(reward, EXTRAS.event_bonus("daily"))                 # the part of the reward a bonus event added
        EXTRAS.econ_add("in", "daily", reward - extra)
        EXTRAS.econ_add("in", "bonus", extra)
        EXTRAS.quest_progress(uid, "daily")

    def insure_daily(self, uid: int, day: str, streak: int, reward: int, fee: int) -> None:
        """Streak insurance accepted: take the fee and claim today at the restored streak, in one step
        (no awaits), so it can't be repeated or half-applied."""
        self.add_balance(uid, -fee)
        EXTRAS.econ_add("out", "insurance", fee)
        EXTRAS.quest_progress(uid, "spend", fee)
        self.claim_daily(uid, day, streak, reward)

    def add_balance(self, uid: int, delta: int) -> None:
        if delta:
            self.balance[uid] = self.balance.get(uid, 0) + delta
            self._p_bal[uid] = self._p_bal.get(uid, 0) + delta

    def sent_today(self, uid: int, day: str | None = None) -> int:
        return self.sent.get((day or _day_info()[0], uid), 0)

    def record_pay(self, sender: int, recipient: int, amount: int, day: str, fee: int = 0) -> dict:
        """Move the Yarns and return exactly what happened: what left the sender, what the receiver got, what burned."""
        before_s, before_r = self.points(sender), self.points(recipient)
        self.add_balance(sender, -(amount + fee))          # the fee is burned: nobody receives it
        self.add_balance(recipient, amount)
        EXTRAS.econ_add("out", "fees", fee)
        EXTRAS.quest_progress(sender, "pay")
        self.sent[(day, sender)] = self.sent.get((day, sender), 0) + amount
        self._p_sent[(day, sender)] = self._p_sent.get((day, sender), 0) + amount
        return {"sent": amount, "received": self.points(recipient) - before_r, "burned": fee,
                "deducted": before_s - self.points(sender)}

    def jackpot_winners(self, day: str) -> dict[int, int]:
        """Who hit 777 on that day, and how many times."""
        return {u: n for (d, u), n in self.jp_wins.items() if d == day and n > 0}

    def jp_count(self, uid: int) -> int:
        return self.jp.get(uid, 0)

    def record_session(self, uid: int, game: str, net: int, best_win: int, wagered: int) -> None:
        st = self.stats.setdefault(uid, {"s": 0, "net": 0, "bw": 0, "bs": 0, "wg": 0, "gm": {}})
        st["s"] += 1
        st["net"] += net
        st["wg"] += wagered
        st["bw"] = max(st["bw"], best_win)
        st["bs"] = max(st["bs"], net)
        st["gm"][game] = st["gm"].get(game, 0) + 1
        self._p_stats.add(uid)

    def ticket_count(self, uid: int, day: str) -> int:
        return len(self.tickets.get(day, {}).get(uid, {}))

    def tickets_sold(self, day: str) -> int:
        return sum(len(v) for v in self.tickets.get(day, {}).values())

    def _mark_lottery(self) -> None:
        self._p_lstate = json.dumps(self.lottery, separators=(",", ":"))

    def buy_ticket(self, uid: int, day: str, picks: tuple, cost: int, cut: int) -> None:
        """Take the cost, record the ticket (saved), and feed the jackpot."""
        self.add_balance(uid, -cost)
        EXTRAS.econ_add("out", "lottery", cost)
        EXTRAS.quest_progress(uid, "ticket")
        EXTRAS.quest_progress(uid, "spend", cost)
        mine = self.tickets.setdefault(day, {}).setdefault(uid, {})
        n = max(mine, default=-1) + 1
        mine[n] = tuple(picks)
        self._p_tickets[(day, uid, n)] = ",".join(str(x) for x in picks)
        self.lottery["carry"] += cut
        self._mark_lottery()

    def finish_lottery(self, day: str, carry: int, last: dict | None) -> None:
        self.lottery["drawn"], self.lottery["carry"] = day, carry
        if last is not None:
            self.lottery["last"] = last
        self._mark_lottery()

    def lottery_backup(self) -> dict:
        """The lottery pot state and every ticket still waiting for a draw (for ?backup)."""
        return {"state": json.loads(json.dumps(self.lottery)),
                "tickets": {day: {str(u): {str(n): list(p) for n, p in t.items()} for u, t in users.items() if t} for day, users in self.tickets.items()}}

    def lottery_restore(self, data: dict) -> dict[str, int]:
        """Put the pot state back and add/overwrite the tickets in the file (tickets not in the file are kept). Saved as normal changes."""
        counts = {"lottery tickets": 0}
        state = data.get("state")
        if isinstance(state, dict):
            self.lottery["carry"] = max(0, int(state.get("carry", 0)))
            self.lottery["drawn"] = str(state.get("drawn", ""))
            if isinstance(state.get("last"), dict):
                self.lottery["last"] = state["last"]
            self._mark_lottery()
        for day, users in (data.get("tickets") or {}).items():
            for uid_s, mine in users.items():
                for n_s, picks in mine.items():
                    uid, n = int(uid_s), int(n_s)
                    if self.tickets.get(day, {}).get(uid, {}).get(n) != tuple(picks):
                        self.tickets.setdefault(day, {}).setdefault(uid, {})[n] = tuple(picks)
                        self._p_tickets[(day, uid, n)] = ",".join(str(x) for x in picks)
                        counts["lottery tickets"] += 1
        return counts

    # ---- shop (cosmetic designs) ----------------------------------------------
    def shop_state(self, uid: int) -> dict:
        return self.shop.get(uid) or {"own": [], "eq": {}}

    def owns(self, uid: int, item_id: str) -> bool:
        return item_id in self.shop_state(uid)["own"]

    def _shop_edit(self, uid: int) -> dict:
        st = self.shop.setdefault(uid, {"own": [], "eq": {}})
        self._p_shop.add(uid)
        return st

    def buy_item(self, uid: int, item_id: str, price: int) -> None:
        """Take the price, add the item, and equip it. Saved with the normal autosave."""
        self.add_balance(uid, -price)
        EXTRAS.econ_add("out", "shop", price)
        EXTRAS.quest_progress(uid, "spend", price)
        self.grant_item(uid, item_id, equip=True)

    def grant_item(self, uid: int, item_id: str, equip: bool = False) -> None:
        st = self._shop_edit(uid)
        if item_id not in st["own"]:
            st["own"] = sorted(st["own"] + [item_id])
        if equip:
            st["eq"][CATALOG[item_id]["cat"]] = item_id

    def grant_custom_tag(self, uid: int, label: str) -> str:
        """Give someone a custom tag (the text must already be cleaned with clean_tag_label). Returns its id.
        The same text given to another person reuses the same id."""
        item_id = custom_tag_id(label)
        _register_custom_tag(item_id, label)
        st = self._shop_edit(uid)
        st.setdefault("ct", {})[item_id] = CATALOG[item_id]["name"]
        self.grant_item(uid, item_id, equip=False)
        return item_id

    def custom_tag_owners(self, item_id: str) -> list[int]:
        return [u for u, st in self.shop.items() if item_id in st.get("own", [])]

    def revoke_item(self, uid: int, item_id: str) -> bool:
        st = self.shop_state(uid)
        if item_id not in st["own"]:
            return False
        st = self._shop_edit(uid)
        st["own"] = [i for i in st["own"] if i != item_id]
        st["eq"] = {c: i for c, i in st["eq"].items() if i != item_id}
        if item_id in st.get("ct", {}):
            del st["ct"][item_id]
            if not st["ct"]:
                del st["ct"]
            if not self.custom_tag_owners(item_id):            # last owner: the tag stops existing everywhere
                CATALOG.pop(item_id, None)
        return True

    def equip(self, uid: int, cat: str, item_id: str | None) -> bool:
        """Equip a design you own, or None to go back to Classic. Refuses (False) anything not owned
        or from another category -- the check lives here, not just in the buttons."""
        if item_id is not None and (item_id not in CATALOG or CATALOG[item_id]["cat"] != cat or not self.owns(uid, item_id)):
            return False
        st = self._shop_edit(uid)
        if item_id is None:
            st["eq"].pop(cat, None)
        else:
            st["eq"][cat] = item_id
        return True

    def set_frozen(self, uid: int, flag: bool) -> bool:
        """Returns False if nothing changed."""
        if (uid in self.frozen) == flag:
            return False
        (self.frozen.add if flag else self.frozen.discard)(uid)
        self._p_frozen[uid] = flag
        return True

    def set_schedule(self, items: list[dict]) -> None:
        self.schedule = items
        self._p_sched = json.dumps(items, separators=(",", ":"))

    def backup_data(self) -> dict:
        return {
            "version": 1, "created": int(time.time()), "day": _day_info()[0],
            "balance": {str(u): b for u, b in self.balance.items() if b > 0},
            "earned": {str(u): e for u, e in self.earned.items() if e > 0},
            "jackpot": {str(u): n for u, n in self.jp.items() if n > 0},
            "daily": dict((str(u), v) for u, v in self.daily.items()),
            "stats": {str(u): st for u, st in self.stats.items()},
            "frozen": sorted(self.frozen),
            "shop": {str(u): st for u, st in self.shop.items() if st.get("own")},
        }

    def restore_data(self, data: dict) -> dict[str, int]:
        """Apply a (validated) backup. Only people IN the file are touched, except the
        frozen list, which is set exactly. Saved as ordinary deltas. Returns counts."""
        counts = {"balance": 0, "earned": 0, "jackpot": 0, "daily": 0, "stats": 0, "frozen": 0, "shop": 0}
        for uid_s, value in data.get("balance", {}).items():
            uid, target = int(uid_s), max(0, int(value))
            d = target - self.balance.get(uid, 0)
            if d:
                self.add_balance(uid, d)
                counts["balance"] += 1
        for uid_s, value in data.get("earned", {}).items():
            uid, target = int(uid_s), max(0, int(value))
            d = target - self.earned.get(uid, 0)
            if d:
                self.earned[uid] = target
                self._p_earn[uid] = self._p_earn.get(uid, 0) + d
                counts["earned"] += 1
        for uid_s, value in data.get("jackpot", {}).items():
            uid, target = int(uid_s), max(0, int(value))
            d = target - self.jp.get(uid, 0)
            if d:
                self.jp[uid] = target
                self._p_jp[uid] = self._p_jp.get(uid, 0) + d
                counts["jackpot"] += 1
        for uid_s, value in data.get("daily", {}).items():
            uid = int(uid_s)
            if self.daily.get(uid) != value:
                self.daily[uid] = value
                self._p_daily[uid] = value
                counts["daily"] += 1
        for uid_s, st in data.get("stats", {}).items():
            uid = int(uid_s)
            if self.stats.get(uid) != st:
                self.stats[uid] = st
                self._p_stats.add(uid)
                counts["stats"] += 1
        for uid_s, st in data.get("shop", {}).items():
            uid = int(uid_s)
            if self.shop.get(uid) != st:
                _register_state_tags(st)
                self.shop[uid] = st
                self._p_shop.add(uid)
                counts["shop"] += 1
        wanted = {int(x) for x in data.get("frozen", [])}
        for uid in wanted - self.frozen:
            counts["frozen"] += self.set_frozen(uid, True)
        for uid in self.frozen - wanted:
            counts["frozen"] += self.set_frozen(uid, False)
        return counts

    def reset_earned_to_balance(self) -> int:
        """?resetleaderboard: everyone's all-time 'earned' becomes their current
        balance. Saved as ordinary deltas (ZINCRBY handles negatives). Returns how
        many people changed."""
        changed = 0
        for uid in set(self.earned) | set(self.balance):
            target = max(0, self.balance.get(uid, 0))
            d = target - self.earned.get(uid, 0)
            if d:
                self.earned[uid] = target
                self._p_earn[uid] = self._p_earn.get(uid, 0) + d
                changed += 1
        return changed

    def add_earned(self, uid: int, n: int) -> None:
        """Count winnings towards the all-time leaderboard (balance is untouched)."""
        if n > 0:
            self.earned[uid] = self.earned.get(uid, 0) + n
            self._p_earn[uid] = self._p_earn.get(uid, 0) + n

    def adjust_balance(self, uid: int, delta: int) -> None:
        """Manager change (?give / ?set / ?undo): balance only, never 'earned'."""
        self.add_balance(uid, delta)
        EXTRAS.econ_add("in" if delta > 0 else "out", "manager", abs(delta))

    def apply_gamble(self, uid: int, delta: int) -> None:
        """Gamblin result: moves the balance only (the leaderboard credit comes when the game ends)."""
        self.add_balance(uid, delta)
        EXTRAS.econ_add("in" if delta > 0 else "out", "gamblin", abs(delta))

    # ---- leaderboard ----------------------------------------------------------
    def qualified(self) -> list[tuple[int, int]]:
        """The CURRENT season's leaderboard (lifetime 'earned' minus what each person had when the season began)."""
        return EXTRAS.season_board()

    def rank_of(self, uid: int) -> int | None:
        for i, (u, _) in enumerate(self.qualified(), 1):
            if u == uid:
                return i
        return None

    def richest(self, n: int = 5) -> list[tuple[int, int]]:
        """Top current balances (what people are holding right now)."""
        board = [(u, b) for u, b in self.balance.items() if b > 0]
        return sorted(board, key=lambda t: (-t[1], t[0]))[:n]

    def closest(self, n: int = 3) -> list[tuple[int, int]]:
        near = [(u, EXTRAS.season_earned(u)) for u in self.earned]
        near = [(u, e) for u, e in near if 0 < e < LEADERBOARD_MIN_POINTS]
        return sorted(near, key=lambda t: (-t[1], t[0]))[:n]

    # ---- saving ------------------------------------------------------------------
    def unsaved_users(self) -> set[int]:
        users = {u for u, d in self._p_bal.items() if d} | {u for u, d in self._p_earn.items() if d}
        users |= {u for (_, u), c in self._p_spins.items() if any(c)}
        users |= set(self._p_daily) | set(self._p_stats) | {u for u, d in self._p_jp.items() if d}
        users |= {u for (_, u), d in self._p_sent.items() if d}
        users |= {u for (_, u, _n) in self._p_tickets}
        users |= {u for (_, u), n in self._p_jpw.items() if n}
        users |= set(self._p_shop)
        return users

    def _build_flush(self) -> tuple[list[list], list[tuple]]:
        cmds: list[list] = []
        meta: list[tuple] = []
        for uid, d in self._p_bal.items():
            if d:
                cmds.append(["HINCRBY", POINTS_KEY_BALANCE, str(uid), d])
                meta.append(("bal", uid, d))
        for uid, d in self._p_earn.items():
            if d:
                cmds.append(["ZINCRBY", POINTS_KEY_EARNED, d, str(uid)])
                meta.append(("earn", uid, d))
        expire_queued: set[str] = set()
        for (day, uid), (free, bonus) in self._p_spins.items():
            key = POINTS_KEY_DAY + day
            if free:
                cmds.append(["HINCRBY", key, f"{uid}:f", free])
                meta.append(("free", (day, uid), free))
            if bonus:
                cmds.append(["HINCRBY", key, f"{uid}:p", bonus])
                meta.append(("paid", (day, uid), bonus))
            if (free or bonus) and day not in self._expire_sent and day not in expire_queued:
                cmds.append(["EXPIRE", key, 172800])   # day hashes tidy themselves up after 2 days
                meta.append(("expire", day, 0))
                expire_queued.add(day)
        for (day, uid), sent in self._p_sent.items():
            key = POINTS_KEY_DAY + day
            if sent:
                cmds.append(["HINCRBY", key, f"{uid}:s", sent])
                meta.append(("sent", (day, uid), sent))
                if day not in self._expire_sent and day not in expire_queued:
                    cmds.append(["EXPIRE", key, 172800])
                    meta.append(("expire", day, 0))
                    expire_queued.add(day)
        for (day, uid), n in self._p_jpw.items():
            key = POINTS_KEY_DAY + day
            if n:
                cmds.append(["HINCRBY", key, f"{uid}:j", n])
                meta.append(("jpw", (day, uid), n))
                if day not in self._expire_sent and day not in expire_queued:
                    cmds.append(["EXPIRE", key, 172800])
                    meta.append(("expire", day, 0))
                    expire_queued.add(day)
        for uid, d in self._p_jp.items():
            if d:
                cmds.append(["HINCRBY", POINTS_KEY_JP, str(uid), d])
                meta.append(("jp", uid, d))
        for uid, value in self._p_daily.items():
            cmds.append(["HSET", POINTS_KEY_DAILY, str(uid), value])
            meta.append(("daily", uid, value))
        for uid in self._p_stats:
            blob = json.dumps(self.stats.get(uid, {}), separators=(",", ":"))
            cmds.append(["HSET", POINTS_KEY_STATS, str(uid), blob])
            meta.append(("stats", uid, blob))
        for uid, flag in self._p_frozen.items():
            cmds.append(["SADD" if flag else "SREM", POINTS_KEY_FROZEN, str(uid)])
            meta.append(("frozen", uid, flag))
        for uid in self._p_shop:
            blob = json.dumps(self.shop.get(uid, {}), separators=(",", ":"))
            cmds.append(["HSET", POINTS_KEY_SHOP, str(uid), blob])
            meta.append(("shop", uid, blob))
        if self._p_sched is not None:
            cmds.append(["SET", POINTS_KEY_SCHED, self._p_sched])
            meta.append(("sched", None, self._p_sched))
        tk_queued: set[str] = set()
        for (day, uid, n), val in self._p_tickets.items():
            key = LOTTERY_KEY_TICKETS + day
            cmds.append(["HSET", key, f"{uid}:{n}", val])
            meta.append(("ticket", (day, uid, n), val))
            if day not in self._expire_tk and day not in tk_queued:
                cmds.append(["EXPIRE", key, 259200])           # a day's tickets tidy themselves up after 3 days
                meta.append(("expire_t", day, 0))
                tk_queued.add(day)
        if self._p_lstate is not None:
            cmds.append(["SET", LOTTERY_KEY_STATE, self._p_lstate])
            meta.append(("lstate", None, self._p_lstate))
        return cmds, meta

    def _apply_saved(self, kind: str, ref, delta: int, result) -> None:
        """A change reached the database: stop counting it as unsaved, and
        re-base the live number on the database's own total (which also
        quietly picks up anything another Milo instance saved meanwhile)."""
        if kind in ("bal", "earn"):
            pending = self._p_bal if kind == "bal" else self._p_earn
            live = self.balance if kind == "bal" else self.earned
            left = pending.get(ref, 0) - delta
            if left:
                pending[ref] = left
            else:
                pending.pop(ref, None)
            live[ref] = _to_int(result) + left
        elif kind in ("free", "paid"):
            idx = 0 if kind == "free" else 1
            pend = self._p_spins.get(ref)
            left = 0
            if pend is not None:
                pend[idx] -= delta
                left = pend[idx]
                if not any(pend):
                    del self._p_spins[ref]
            self.spins.setdefault(ref, [0, 0])[idx] = _to_int(result) + left
        elif kind == "expire":
            self._expire_sent.add(ref)
        elif kind == "jp":
            left = self._p_jp.get(ref, 0) - delta
            if left:
                self._p_jp[ref] = left
            else:
                self._p_jp.pop(ref, None)
            self.jp[ref] = max(0, _to_int(result) + left)
        elif kind == "sent":
            left = self._p_sent.get(ref, 0) - delta
            if left:
                self._p_sent[ref] = left
            else:
                self._p_sent.pop(ref, None)
            self.sent[ref] = _to_int(result) + left
        elif kind == "jpw":
            left = self._p_jpw.get(ref, 0) - delta
            if left:
                self._p_jpw[ref] = left
            else:
                self._p_jpw.pop(ref, None)
            self.jp_wins[ref] = _to_int(result) + left
        elif kind == "daily":
            if self._p_daily.get(ref) == delta:          # unchanged since we sent it
                del self._p_daily[ref]
        elif kind == "stats":
            if json.dumps(self.stats.get(ref, {}), separators=(",", ":")) == delta:
                self._p_stats.discard(ref)
        elif kind == "frozen":
            if self._p_frozen.get(ref) == delta:
                del self._p_frozen[ref]
        elif kind == "shop":
            if json.dumps(self.shop.get(ref, {}), separators=(",", ":")) == delta:
                self._p_shop.discard(ref)
        elif kind == "sched":
            if self._p_sched == delta:
                self._p_sched = None
        elif kind == "ticket":
            if self._p_tickets.get(ref) == delta:
                del self._p_tickets[ref]
        elif kind == "expire_t":
            self._expire_tk.add(ref)
        elif kind == "lstate":
            if self._p_lstate == delta:
                self._p_lstate = None

    def _prune_days(self) -> None:
        yesterday = _day_info(datetime.now(_LIMIT_TZ) - timedelta(days=1))[0]
        for key in [k for k in self.spins if k[0] < yesterday and k not in self._p_spins]:
            del self.spins[key]
        for key in [k for k in self.sent if k[0] < yesterday and k not in self._p_sent]:
            del self.sent[key]
        for key in [k for k in self.jp_wins if k[0] < yesterday and k not in self._p_jpw]:
            del self.jp_wins[key]

    async def flush(self, reason: str) -> tuple[bool, int, str]:
        """Save every unsaved change (points first, then any queued extras). Returns (ok, people_saved, detail)."""
        result = await self._flush_points(reason)
        try:
            await EXTRAS.flush()
        except Exception:
            logger.exception("Saving queued extras failed (will retry)")
        return result

    async def _flush_points(self, reason: str) -> tuple[bool, int, str]:
        store = self.store
        if store is None:
            return False, 0, "no Upstash database is configured"
        if not self.ready:
            return False, 0, f"{PTS_NAME} haven't been loaded from the database yet"
        async with self._io_lock:
            cmds, meta = self._build_flush()
            if not cmds:
                return True, 0, "nothing unsaved"
            saved: set[int] = set()
            failures = 0
            for start in range(0, len(cmds), _PIPELINE_CHUNK):
                chunk = cmds[start:start + _PIPELINE_CHUNK]
                try:
                    results = await store.pipeline(chunk)
                except StoreError as exc:
                    self.last_error = str(exc)
                    logger.warning("Points save (%s) failed, will retry: %s", reason, exc)
                    return False, len(saved), f"couldn't reach the database ({exc})"
                for item, (kind, ref, delta) in zip(results, meta[start:start + _PIPELINE_CHUNK]):
                    if not isinstance(item, dict) or "error" in item:
                        failures += 1
                        continue
                    self._apply_saved(kind, ref, delta, item.get("result"))
                    if kind in ("bal", "earn"):
                        saved.add(ref)
                    elif kind in ("free", "paid"):
                        saved.add(ref[1])
            self._prune_days()
            if failures:
                self.last_error = f"{failures} change(s) rejected"
                logger.warning("Points save (%s): %d change(s) were rejected", reason, failures)
                return False, len(saved), f"{failures} change(s) were rejected by the database"
            self.last_saved, self.last_error = time.time(), None
            logger.info("Points saved (%s): %d change(s) for %d people", reason, len(cmds), len(saved))
            return True, len(saved), "ok"

    async def hydrate(self) -> None:
        """Load everyone's points from Upstash. Safe to run again later: it
        MERGES (database total + our own unsaved changes) instead of replacing."""
        store = self.store
        if store is None:
            return
        async with self._io_lock:
            day = _day_info()[0]
            results = await store.pipeline([
                ["HGETALL", POINTS_KEY_BALANCE],
                ["ZRANGE", POINTS_KEY_EARNED, 0, -1, "WITHSCORES"],
                ["HGETALL", POINTS_KEY_DAY + day],
                ["HGETALL", POINTS_KEY_DAILY],
                ["HGETALL", POINTS_KEY_STATS],
                ["HGETALL", POINTS_KEY_JP],
                ["SMEMBERS", POINTS_KEY_FROZEN],
                ["GET", POINTS_KEY_SCHED],
                ["HGETALL", LOTTERY_KEY_TICKETS + day],
                ["HGETALL", LOTTERY_KEY_TICKETS + _day_before(day)],
                ["HGETALL", LOTTERY_KEY_TICKETS + _day_before(_day_before(day))],
                ["GET", LOTTERY_KEY_STATE],
                ["HGETALL", POINTS_KEY_SHOP],
            ])
            for item in results:
                if not isinstance(item, dict) or "error" in item:
                    raise StoreError(f"Upstash refused the load: {str(item)[:200]}")
            bal = {int(k): _to_int(v) for k, v in _flat_pairs(results[0].get("result")) if k.isdigit()}
            earn = {int(k): _to_int(v) for k, v in _flat_pairs(results[1].get("result")) if k.isdigit()}
            counts: dict[tuple[int, int], int] = {}
            sent_counts: dict[int, int] = {}
            jpw_counts: dict[int, int] = {}
            for fld, v in _flat_pairs(results[2].get("result")):
                uid_s, _, kind = fld.partition(":")
                if uid_s.isdigit() and kind in ("f", "p"):
                    counts[(int(uid_s), 0 if kind == "f" else 1)] = _to_int(v)
                elif uid_s.isdigit() and kind == "s":
                    sent_counts[int(uid_s)] = _to_int(v)
                elif uid_s.isdigit() and kind == "j":
                    jpw_counts[int(uid_s)] = _to_int(v)
            for uid in set(bal) | set(self._p_bal):
                self.balance[uid] = bal.get(uid, 0) + self._p_bal.get(uid, 0)
            for uid in set(earn) | set(self._p_earn):
                self.earned[uid] = earn.get(uid, 0) + self._p_earn.get(uid, 0)
            for uid in {u for (u, _) in counts} | {u for (d, u) in self._p_spins if d == day}:
                live = self.spins.setdefault((day, uid), [0, 0])
                pend = self._p_spins.get((day, uid), [0, 0])
                for idx in (0, 1):
                    live[idx] = counts.get((uid, idx), 0) + pend[idx]
            for uid in set(sent_counts) | {u for (d, u) in self._p_sent if d == day}:
                self.sent[(day, uid)] = sent_counts.get(uid, 0) + self._p_sent.get((day, uid), 0)
            for uid in set(jpw_counts) | {u for (d, u) in self._p_jpw if d == day}:
                self.jp_wins[(day, uid)] = jpw_counts.get(uid, 0) + self._p_jpw.get((day, uid), 0)
            for uid, value in _flat_pairs(results[3].get("result")):
                if uid.isdigit() and int(uid) not in self._p_daily:
                    self.daily[int(uid)] = str(value)
            for uid, blob in _flat_pairs(results[4].get("result")):
                if uid.isdigit() and int(uid) not in self._p_stats:
                    try:
                        parsed = json.loads(blob)
                        if isinstance(parsed, dict):
                            self.stats[int(uid)] = parsed
                    except (TypeError, ValueError):
                        logger.warning("Skipping unreadable Gamblin stats for %s", uid)
            jp_db = {int(k): _to_int(v) for k, v in _flat_pairs(results[5].get("result")) if k.isdigit()}
            for uid in set(jp_db) | set(self._p_jp):
                self.jp[uid] = max(0, jp_db.get(uid, 0) + self._p_jp.get(uid, 0))
            members = results[6].get("result") or []
            frozen = {int(x) for x in members if str(x).isdigit()}
            for uid, flag in self._p_frozen.items():
                (frozen.add if flag else frozen.discard)(uid)
            self.frozen = frozen
            raw_sched = results[7].get("result")
            if self._p_sched is None and raw_sched:
                try:
                    parsed = json.loads(raw_sched)
                    self.schedule = [x for x in parsed if isinstance(x, dict) and str(x.get("ts", "")).lstrip("-").isdigit()][:10]
                except (TypeError, ValueError):
                    logger.warning("Ignoring unreadable Gamblin schedule in the database")
            for n, tday in enumerate((day, _day_before(day), _day_before(_day_before(day)))):
                merged: dict[tuple[int, int], tuple] = {}
                for fld, v in _flat_pairs(results[8 + n].get("result")):
                    u, _, i = fld.partition(":")
                    if u.isdigit() and i.isdigit():
                        merged[(int(u), int(i))] = tuple(int(x) for x in str(v).split(",") if x.isdigit())
                for (pday, u, i), val in self._p_tickets.items():          # unsaved tickets win
                    if pday == tday:
                        merged[(u, i)] = tuple(int(x) for x in val.split(","))
                by_user: dict[int, dict[int, tuple]] = {}
                for (u, i), picks in merged.items():
                    if len(picks) == LOTTERY_PICKS:
                        by_user.setdefault(u, {})[i] = picks
                if by_user or tday in self.tickets:
                    self.tickets[tday] = by_user
            for uid, blob in _flat_pairs(results[12].get("result")):
                if uid.isdigit() and int(uid) not in self._p_shop:
                    try:
                        cleaned = _clean_shop_state(json.loads(blob))
                    except (TypeError, ValueError):
                        cleaned = None
                    if cleaned:
                        _register_state_tags(cleaned)
                        self.shop[int(uid)] = cleaned
            raw_state = results[11].get("result")
            if self._p_lstate is None and raw_state:
                try:
                    parsed = json.loads(raw_state)
                    if isinstance(parsed, dict) and isinstance(parsed.get("carry"), int):
                        self.lottery = {"carry": parsed["carry"], "drawn": str(parsed.get("drawn", "")),
                                        "last": parsed.get("last") if isinstance(parsed.get("last"), dict) else None}
                except (TypeError, ValueError):
                    logger.warning("Ignoring unreadable lottery state in the database")
            self.ready = True
            self.last_error = None

    async def run(self) -> None:
        """Background job: load (retrying), one re-sync after the deploy overlap,
        then save changes every POINTS_SAVE_SECONDS."""
        while not self.ready:
            try:
                await self.hydrate()
                logger.info(
                    "Points loaded from Upstash: %d people, %d on the leaderboard.",
                    len(self.earned), len(self.qualified()),
                )
            except StoreError as exc:
                self.last_error = str(exc)
                logger.warning("Points not loaded yet (%s) -- retrying in 60s", exc)
                await asyncio.sleep(60)
        await asyncio.sleep(POINTS_RESYNC_DELAY)
        try:
            await self.hydrate()
        except StoreError as exc:
            logger.warning("Points re-sync skipped (%s)", exc)
        while True:
            await asyncio.sleep(POINTS_SAVE_SECONDS)
            if GAMBLIN is not None:
                continue  # Gamblin is live: one batched save happens when it ends
            ok, _, detail = await self.flush("autosave")
            if self.store is not None:
                if ok:
                    if self._save_fails >= 2:
                        await log_event("✅ Saving to Upstash works again.")
                    self._save_fails = 0
                else:
                    self._save_fails += 1
                    if self._save_fails == 2:
                        await log_event(
                            f"⚠️ **Saving {PTS_NAME} to Upstash has failed twice in a row** ({detail}). "
                            f"{PTS_CAP} are safe in memory — don't redeploy until this clears; try `?updateDB`."
                        )

    def start(self) -> None:
        if self.store is None:
            self.ready = True
            logger.warning(
                "Points are kept in MEMORY ONLY (no Upstash configured) -- every restart "
                "or redeploy wipes everyone's points. Set UPSTASH_REDIS_REST_URL and "
                "UPSTASH_REDIS_REST_TOKEN to save them."
            )
            return
        self._task = asyncio.create_task(self.run())
        logger.info(
            "Points will be loaded from Upstash and saved every %d min, on shutdown, and on ?updateDB.",
            POINTS_SAVE_SECONDS // 60,
        )

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None


POINTS = PointsManager()


# ---- the slot machine ------------------------------------------------------------
def _roll_slots(since_win: int, since_jp: int) -> tuple[list[str], int, str]:
    """One spin. Returns (reels, payout, pity) where pity is "", "soft" or "jackpot".
    since_jp  = spins since this person's last 777 (saved, survives restarts)
    since_win = spins since their last win of any kind (memory only)."""
    if SLOTS_JACKPOT_PITY_AT and since_jp + 1 >= SLOTS_JACKPOT_PITY_AT:
        return [SLOT_JACKPOT] * 3, SLOT_PAYOUTS[SLOT_JACKPOT], "jackpot"     # the 200th spin IS a 777
    if SLOTS_PITY_AT and since_win + 1 >= SLOTS_PITY_AT:
        sym = random.choice(SLOT_PITY_SYMBOLS)
        return [sym] * 3, SLOT_PAYOUTS[sym], "soft"
    reels = [random.choice(SLOT_SYMBOLS) for _ in range(3)]
    won = reels[0] == reels[1] == reels[2]
    return reels, (SLOT_PAYOUTS[reels[0]] if won else 0), ""


# ---- bonus packs: you BUY spins first (they're banked for the day), then spin when you like ----
def _packs_bought(uid: int, day: str) -> int:
    """Bonus spins bought today. Never less than the spins already used (covers a pack that was part-used before this
    bank existed), so nobody loses a pack they paid for."""
    used = POINTS.used(uid, day)[1]
    stored = EXTRAS.packs.get("bought", {}).get(str(uid), 0) if EXTRAS.packs.get("day") == day else 0
    return max(stored, -(-used // SLOTS_PACK_SPINS) * SLOTS_PACK_SPINS)


def _bonus_banked(uid: int, day: str) -> int:
    return max(0, _packs_bought(uid, day) - POINTS.used(uid, day)[1])


def _packs_left(uid: int, day: str) -> int:
    return max(0, (SLOTS_PAID_SPINS - _packs_bought(uid, day)) // SLOTS_PACK_SPINS)


def _pack_buy_error(uid: int, day: str) -> str | None:
    if not POINTS.ready:
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/slots`")
    if blocked:
        return blocked
    if _packs_left(uid, day) <= 0:
        return f"🎰 You've bought all {SLOTS_PAID_SPINS} bonus spins for today. They come back in {_format_wait(_day_info()[1])}!"
    if POINTS.points(uid) < SLOTS_PACK_COST:
        return f"🎰 A bonus pack ({SLOTS_PACK_SPINS} spins) costs {pfmt(SLOTS_PACK_COST)} and you have {pamt(POINTS.points(uid))}."
    return None


def _buy_pack(uid: int, day: str) -> None:
    """Charge for a pack and bank its spins. Instant memory work (no awaits) -- the caller checks _pack_buy_error first."""
    bought = _packs_bought(uid, day)
    POINTS.add_balance(uid, -SLOTS_PACK_COST)
    EXTRAS.econ_add("out", "packs", SLOTS_PACK_COST)
    EXTRAS.quest_progress(uid, "pack")
    EXTRAS.quest_progress(uid, "spend", SLOTS_PACK_COST)
    EXTRAS.set_bought(uid, day, bought + SLOTS_PACK_SPINS)


def _spin_precheck(uid: int) -> tuple[str, dict]:
    """Instant memory check for a spin. Returns (status, info):
    "frozen" / "cooldown" / "exhausted" -> info["msg"] is the private reply;
    "empty" -> nothing ready, but a bonus pack can still be bought (info["msg"] says so);
    "ok" -> info has paid (a bonus-pack spin), cost (always 0: packs are paid when bought) and day."""
    blocked = frozen_block(uid)
    if blocked:
        return "frozen", {"msg": blocked}
    now = time.time()
    last = POINTS.last_spin.get(uid)
    if last is not None and now - last < SLOTS_COOLDOWN_SECONDS:
        wait = max(1, round(SLOTS_COOLDOWN_SECONDS - (now - last)))
        return "cooldown", {"msg": f"🎰 The reels are still spinning! Try again in {wait}s."}

    day, secs_to_reset = _day_info()
    free_used, _ = POINTS.used(uid, day)
    if free_used < _free_spins():
        return "ok", {"paid": False, "cost": 0, "day": day}
    if _bonus_banked(uid, day) > 0:
        return "ok", {"paid": True, "cost": 0, "day": day}
    if _packs_left(uid, day) > 0:
        return "empty", {"day": day, "msg": f"🎰 You've used all {_free_spins()} free spins today. Buy a bonus pack to get {SLOTS_PACK_SPINS} more."}
    return "exhausted", {"msg": (
        f"🎰 You've used all {_free_spins()} free spins and all {SLOTS_PAID_SPINS} bonus spins "
        f"for today. They come back in {_format_wait(secs_to_reset)}!"
    )}


def _perform_spin(uid: int, *, paid: bool, cost: int, day: str) -> discord.Embed:
    """The actual spin. Instant memory work -- no awaits -- so two quick spins
    can never both sneak under a limit."""
    reels, payout, pity = _spin_core(uid, paid=paid, cost=cost, day=day)

    symbol = reels[0]
    if payout and symbol == SLOT_JACKPOT:
        headline, color = f"💥 **JACKPOT!!!** Triple 7️⃣ — **+{pfmt(payout)}!**", discord.Color.gold()
    elif payout and symbol == "⭐":
        headline, color = f"🌟 **Triple stars!** **+{pfmt(payout)}!**", discord.Color.gold()
    elif payout:
        headline, color = f"🎉 **Triple {symbol}!** **+{pfmt(payout)}!**", discord.Color.green()
    elif len({*reels}) == 2:
        headline, color = "✨ Almost! Two matched.", discord.Color.dark_grey()
    else:
        headline, color = "No match — spin again!", discord.Color.dark_grey()
    if pity == "jackpot":
        headline += f"\n🎯 *Jackpot guarantee! Milo promised a 777 within {SLOTS_JACKPOT_PITY_AT} spins.* {MILO_EMOJI}"
    elif pity == "soft":
        headline += f"\n🍀 *Pity win! Milo felt bad after {SLOTS_PITY_AT - 1} misses.* {MILO_EMOJI}"

    free_used, _ = POINTS.used(uid, day)
    spin_line = "🎁 Bonus pack spin" if paid else "🆓 Free spin"
    footer = (
        f"Balance: {_bal_pamt(uid)} · Free spins left: {_free_spins() - free_used}/{_free_spins()} "
        f"· Bonus spins ready: {_bonus_banked(uid, day)}"
    )
    to_jackpot = SLOTS_JACKPOT_PITY_AT - POINTS.jp_count(uid)
    if SLOTS_JACKPOT_PITY_AT and to_jackpot <= 25:
        footer += f" · 🎯 777 guaranteed in {to_jackpot} spin{'s' if to_jackpot != 1 else ''}"
    else:
        until_pity = SLOTS_PITY_AT - POINTS.pity.get(uid, 0)
        if SLOTS_PITY_AT and not payout and until_pity <= 5:
            footer += f" · 🍀 Win guaranteed within {until_pity} spin{'s' if until_pity != 1 else ''}"
    return _render_spin(style_of(uid, "slots"), reels, headline, spin_line, footer, color, bool(payout))


def _announce_jackpot(uid: int, payout: int, pity: str) -> None:
    """A 777 was just hit: tell RESET_ANNOUNCE_CHANNEL_ID right away (no @everyone). Fire-and-forget, so it
    never slows down or breaks a spin; if there's no channel set or no event loop running, it does nothing."""
    if not RESET_ANNOUNCE_CHANNEL_ID:
        return
    try:
        task = asyncio.get_running_loop().create_task(_post_jackpot_announcement(uid, payout, pity))
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _post_jackpot_announcement(uid: int, payout: int, pity: str) -> None:
    try:
        text, embed = _render_jackpot(style_of(uid, "jackpot"), uid, payout, pity)
    except Exception:
        logger.exception("777 announcement style failed -- using the default")
        text, embed = _render_jackpot("classic", uid, payout, pity)

    async def send() -> None:
        channel = bot.get_channel(RESET_ANNOUNCE_CHANNEL_ID) or await bot.fetch_channel(RESET_ANNOUNCE_CHANNEL_ID)
        await channel.send(content=text, embed=embed, allowed_mentions=discord.AllowedMentions.none())
    await _retry_discord(send, "the 777 announcement")


def _spin_core(uid: int, *, paid: bool, cost: int, day: str) -> tuple[list[str], int, str]:
    """One spin's bookkeeping, no message. Instant memory work (no awaits)."""
    POINTS.last_spin[uid] = time.time()
    since_win = POINTS.pity.get(uid, 0)
    reels, payout, pity = _roll_slots(since_win, POINTS.jp_count(uid))
    POINTS.pity[uid] = 0 if payout else since_win + 1
    POINTS.record_spin(uid, paid=paid, cost=cost, payout=payout, day=day, hit_777=reels == [SLOT_JACKPOT] * 3)
    if reels == [SLOT_JACKPOT] * 3:
        _announce_jackpot(uid, payout, pity)
    return reels, payout, pity


_BATCH_MAX = 60                      # never more than this many spins in one go
_SYMBOL_WORD = {"7️⃣": "777", "⭐": "stars", "🍇": "grapes", "🍉": "melons", "🍋": "lemons", "🍒": "cherries"}


def _next_spin_kind(free_used: int, banked: int) -> str | None:
    """What the next spin would be WITHOUT paying for anything: 'free', 'pack' (a bonus spin already bought), or None."""
    if free_used < _free_spins():
        return "free"
    if banked > 0:
        return "pack"
    return None


def _batch_count(uid: int, day: str) -> int:
    """How many spins could be taken in one go right now (free spins + bonus spins already bought)."""
    free_used, banked = POINTS.used(uid, day)[0], _bonus_banked(uid, day)
    n = 0
    while n < _BATCH_MAX and (kind := _next_spin_kind(free_used, banked)):
        if kind == "free":
            free_used += 1
        else:
            banked -= 1
        n += 1
    return n


def _batch_spin(uid: int, day: str) -> list[dict]:
    """Take every spin that's already available, back to back. Instant memory work, so it can't be
    interleaved with anything else. Never buys a pack by itself."""
    spins: list[dict] = []
    while len(spins) < _BATCH_MAX:
        kind = _next_spin_kind(POINTS.used(uid, day)[0], _bonus_banked(uid, day))
        if kind is None:
            break
        reels, payout, pity = _spin_core(uid, paid=kind == "pack", cost=0, day=day)
        spins.append({"n": len(spins) + 1, "reels": reels, "payout": payout, "pity": pity, "paid": kind == "pack"})
    return spins


BATCH_PAGE_SPINS = 20                    # spins shown per result message; a bigger batch continues in the next message
_BATCH_PAGE_DELAY = 1.0                  # seconds between result messages (gentle on Discord's rate limits)
_EMBED_SAFE_UNITS = 5400                 # Discord's limit for one embed is 6,000 (emoji count double); stay clearly below it
_DESC_SAFE_UNITS = 3700                  # ... and 4,096 for the description


def _batch_result_line(spins: list[dict]) -> str:
    total = sum(sp["payout"] for sp in spins)
    wins = [sp for sp in spins if sp["payout"]]
    best = max(spins, key=lambda sp: sp["payout"])
    return (f"**{len(wins)}** win{'s' if len(wins) != 1 else ''} · total **{pfmt(total)}**"
            + (f" · best: spin {best['n']} (+{best['payout']})" if wins else " · no wins this time — better luck next spins!"))


def _batch_highlights(spins: list[dict], limit: int = 980) -> str:
    """Every win with its spin number (777s first). This used to be a string of separate messages; now it is part of the final result."""
    jackpots, others = [], []
    for sp in spins:
        if not sp["payout"]:
            continue
        if sp["reels"] == [SLOT_JACKPOT] * 3:
            note = f" 🎯 {SLOTS_JACKPOT_PITY_AT}-spin guarantee" if sp["pity"] == "jackpot" else ""
            jackpots.append(f"💥 **JACKPOT!!!** spin #{sp['n']} · 7️⃣7️⃣7️⃣ · **+{sp['payout']:,}**{note}")
        else:
            others.append(f"🎉 spin #{sp['n']} · {' '.join(sp['reels'])} · triple {_SYMBOL_WORD.get(sp['reels'][0], sp['reels'][0])} · **+{sp['payout']:,}**"
                          + (" 🍀 pity win" if sp["pity"] == "soft" else ""))
    lines = jackpots + others
    out, used = [], 0
    for i, line in enumerate(lines):
        if used + _u16(line) + 1 > limit:
            out.append(f"…and {len(lines) - i} more win{'s' if len(lines) - i != 1 else ''} (see the spin list above)")
            break
        out.append(line)
        used += _u16(line) + 1
    return "\n".join(out)


def _batch_footer(uid: int, day: str) -> str:
    free_used, _ = POINTS.used(uid, day)
    footer = (f"Balance: {_bal_pamt(uid)} · Free spins left: {_free_spins() - free_used}/{_free_spins()} "
              f"· Bonus spins ready: {_bonus_banked(uid, day)}")
    to_jackpot = SLOTS_JACKPOT_PITY_AT - POINTS.jp_count(uid)
    if SLOTS_JACKPOT_PITY_AT and to_jackpot <= 25:
        footer += f" · 🎯 777 guaranteed in {to_jackpot} spin{'s' if to_jackpot != 1 else ''}"
    return footer


def _batch_pages_with_slices(uid: int, day: str, spins: list[dict]) -> list[tuple[discord.Embed, list[dict]]]:
    """The result of a 'spin all' as one or more embeds (BATCH_PAGE_SPINS spins each), every one checked against Discord's size limits
    (emoji count double). If a page would still be too big (long designs), the pages get smaller until they fit. Never cuts a spin off."""
    style, result, highlights, footer = style_of(uid, "quick"), _batch_result_line(spins), _batch_highlights(spins), _batch_footer(uid, day)
    built: list[tuple[discord.Embed, list[dict]]] = []
    for per in dict.fromkeys((BATCH_PAGE_SPINS, 15, 10, 5, 1)):
        chunks = [spins[i:i + per] for i in range(0, len(spins), per)]
        built = [(_render_batch(style, chunk, result, footer, page=(i + 1, len(chunks), len(spins)), all_spins=spins, highlights=highlights), chunk)
                 for i, chunk in enumerate(chunks)]
        if all(_embed_units(e) <= _EMBED_SAFE_UNITS and _u16(e.description or "") <= _DESC_SAFE_UNITS for e, _ in built):
            break
    return built


def _batch_pages(uid: int, day: str, spins: list[dict]) -> list[discord.Embed]:
    return [e for e, _ in _batch_pages_with_slices(uid, day, spins)]


def _batch_text_chunks(spins: list[dict], tail: str = "") -> list[str]:
    """Plain-text version of the spin list in messages of at most ~1,800 units: the fallback when Discord refuses an embed."""
    lines = [f"#{sp['n']:02d} {' '.join(sp['reels'])}" + (f" **+{sp['payout']}**" if sp["payout"] else "") + (" 🍀" if sp["pity"] == "soft" else "") for sp in spins]
    if tail:
        lines += ["", tail]
    chunks, cur = [], ""
    for line in lines:
        if cur and _u16(cur) + _u16(line) + 1 > 1800:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def _batch_summary_text(spins: list[dict]) -> str:
    """The totals and every win as plain text (short enough to sit in the private panel message)."""
    return (_batch_result_line(spins) + "\n" + _batch_highlights(spins, 900))[:1500]


async def _post_followup(interaction: discord.Interaction, *args, **kwargs) -> None:
    """interaction.followup.send, tried up to 3 times when the problem looks temporary (a network hiccup, a Discord 5xx or a rate limit).
    A message Discord REJECTS (4xx: too big, bad form) or a Cloudflare block is raised at once: sending it again would not help."""
    last: Exception | None = None
    for attempt in range(3):
        try:
            await interaction.followup.send(*args, **kwargs)
            return
        except discord.HTTPException as exc:
            if _is_discord_block(exc) or (exc.status < 500 and exc.status != 429):
                raise
            last = exc
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            last = exc
        await asyncio.sleep(1.5 * (attempt + 1))
    assert last is not None
    raise last


async def _send_batch_text(interaction: discord.Interaction, spins: list[dict], all_spins: list[dict]) -> bool:
    ok = True
    for i, text in enumerate(_batch_text_chunks(spins, _batch_summary_text(all_spins))):
        if i:
            await asyncio.sleep(_BATCH_PAGE_DELAY)
        try:
            await _post_followup(interaction, text, allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            ok = False
            if _is_discord_block(exc):
                _note_discord_block("a batch spin")
                break
            logger.warning("Couldn't post a plain-text spin result either", exc_info=True)
    return ok


async def _send_batch(interaction: discord.Interaction, uid: int, day: str, spins: list[dict]) -> bool:
    """Post the result of a 'spin all': one message per BATCH_PAGE_SPINS spins, the last one with the totals and every win. The spins are
    already applied (in memory) before any of this, so a Discord hiccup can never lose points. Each message is sent on its own, so one
    failure can't swallow the rest; if an embed is refused the spins are sent as plain text instead. Returns False if the player may
    have missed something (the caller then puts a summary in the private panel)."""
    try:
        pages = _batch_pages_with_slices(uid, day, spins)
    except Exception:                                                  # a bug in a design must never cost the player their result
        logger.exception("Couldn't build the spin result embeds; sending plain text")
        return await _send_batch_text(interaction, spins, spins)
    for i, (embed, _chunk) in enumerate(pages):
        if i:
            await asyncio.sleep(_BATCH_PAGE_DELAY)
        try:
            await _post_followup(interaction, embed=embed)
        except Exception as exc:
            if _is_discord_block(exc):
                _note_discord_block("a batch spin")
                return False
            logger.warning("Couldn't post spin result page %s/%s as an embed; sending the rest as plain text", i + 1, len(pages), exc_info=True)
            rest = [sp for _e, chunk in pages[i:] for sp in chunk]
            return await _send_batch_text(interaction, rest, spins)
    return True


def _slots_panel_text(uid: int, day: str, note: str = "") -> str:
    free_left = _free_spins() - POINTS.used(uid, day)[0]
    banked, left = _bonus_banked(uid, day), _packs_left(uid, day)
    ready = free_left + banked
    lines = [note] if note else []
    lines.append(f"🎰 **{ready} spin{'s' if ready != 1 else ''} ready** — {free_left} free + {banked} bonus")
    if left:
        lines.append(f"💰 Bonus pack: **{SLOTS_PACK_SPINS} spins for {pfmt(SLOTS_PACK_COST)}** · {left} pack{'s' if left != 1 else ''} left today "
                     f"· you have {pcompact(POINTS.points(uid), True)}")
    else:
        lines.append("💰 You've bought all your bonus packs for today.")
    return "\n".join(lines)


class SlotsPanelView(discord.ui.View):
    """Your spins: Spin once · Spin all · Buy a bonus pack. Buying only ADDS spins; nothing spins until you press a spin
    button. The panel refreshes after every action, so a second pack (if one is left) is one tap away."""

    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=180)
        self.owner_id = owner_id
        day = _day_info()[0]
        ready, left = _batch_count(owner_id, day), _packs_left(owner_id, day)
        if ready >= 1:
            b = discord.ui.Button(label="Spin once", emoji="🎰", style=discord.ButtonStyle.primary)
            b.callback = self._spin_once
            self.add_item(b)
        if ready >= 2:
            b = discord.ui.Button(label=f"Spin all {ready}", emoji="⚡", style=discord.ButtonStyle.success)
            b.callback = self._spin_all
            self.add_item(b)
        if left > 0:
            again = _packs_bought(owner_id, day) > 0
            b = discord.ui.Button(label=f"{'Buy another pack' if again else 'Buy bonus pack'} · {pamt(SLOTS_PACK_COST)}", emoji="💰",
                                  style=discord.ButtonStyle.secondary, disabled=POINTS.points(owner_id) < SLOTS_PACK_COST)
            b.callback = self._buy
            self.add_item(b)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This isn't your spin 🐾", ephemeral=True)
            return False
        return True

    def _after(self, note: str) -> tuple[str, "SlotsPanelView | None"]:
        day = _day_info()[0]
        view = SlotsPanelView(self.owner_id)
        return _slots_panel_text(self.owner_id, day, note), (view if view.children else None)

    async def _blocked(self, interaction: discord.Interaction) -> bool:
        blocked = gamblin_block_text("`/slots`")
        if blocked or not POINTS.ready:
            await interaction.response.edit_message(content=blocked or _POINTS_UNAVAILABLE, view=None)
            return True
        return False

    async def _spin_once(self, interaction: discord.Interaction) -> None:
        if await self._blocked(interaction):
            return
        status, info = _spin_precheck(self.owner_id)
        if status != "ok":
            await interaction.response.send_message(info["msg"], ephemeral=True)
            return
        embed = _perform_spin(self.owner_id, paid=info["paid"], cost=0, day=info["day"])
        content, view = self._after("🎰 Spun!")
        await interaction.response.edit_message(content=content, view=view)
        try:
            await interaction.followup.send(embed=embed)
        except discord.HTTPException as exc:
            if _is_discord_block(exc):
                _note_discord_block("a spin result")

    async def _spin_all(self, interaction: discord.Interaction) -> None:
        if await self._blocked(interaction):
            return
        status, info = _spin_precheck(self.owner_id)
        if status != "ok":
            await interaction.response.send_message(info["msg"], ephemeral=True)
            return
        spins = _batch_spin(self.owner_id, info["day"])
        content, view = self._after(f"⚡ Spun {len(spins)} times!")
        await interaction.response.edit_message(content=content, view=view)
        if not await _send_batch(interaction, self.owner_id, info["day"], spins):
            try:                                                        # the public result may be missing: make sure the player still sees it, privately
                await interaction.edit_original_response(content=f"{content}\n\n{_batch_summary_text(spins)}", view=view)
            except Exception:
                logger.warning("Couldn't show the spin summary in the private panel either", exc_info=True)

    async def _buy(self, interaction: discord.Interaction) -> None:
        day = _day_info()[0]
        err = _pack_buy_error(self.owner_id, day)                       # re-checked now: things may have changed since the panel was shown
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        _buy_pack(self.owner_id, day)                                   # adds the spins; nothing is spun yet
        content, view = self._after(f"✅ Bonus pack bought: **+{SLOTS_PACK_SPINS} spins** (−{pfmt(SLOTS_PACK_COST)}).")
        await interaction.response.edit_message(content=content, view=view)


@bot.tree.command(name="slots", description=f"Spin the slot machine and win {PTS_NAME}.")
async def slots_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    blocked = gamblin_block_text("`/slots`")
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return

    if not _channel_allowed(interaction, SLOTS_CHANNEL_IDS):
        channels = ", ".join(f"<#{cid}>" for cid in sorted(SLOTS_CHANNEL_IDS))
        await interaction.response.send_message(
            f"🎰 You can only use `/slots` in {channels} -- hop over there and spin!",
            ephemeral=True,
        )
        return

    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return

    uid = interaction.user.id
    status, info = _spin_precheck(uid)
    if status == "empty":
        # Out of spins but a pack can be bought: show the panel. Buying only adds spins; they spin them when they choose.
        await interaction.response.send_message(_slots_panel_text(uid, info["day"], info["msg"]), view=SlotsPanelView(uid), ephemeral=True)
        await _send_chores(interaction, "slots")
        return
    if status != "ok":
        await interaction.response.send_message(info["msg"], ephemeral=True)
        return

    ready = _batch_count(uid, info["day"])
    if ready >= 2:
        # Several spins are ready: spin once, spin all, or buy another pack.
        await interaction.response.send_message(_slots_panel_text(uid, info["day"]), view=SlotsPanelView(uid), ephemeral=True)
        await _send_chores(interaction, "slots")
        return

    embed = _perform_spin(uid, paid=info["paid"], cost=0, day=info["day"])
    await interaction.response.send_message(embed=embed)
    await _send_chores(interaction, "slots")


class PointsLinksView(OwnerView):
    """The two shortcuts under your own /points: your inventory and the shop."""

    def __init__(self, owner_id: int) -> None:
        super().__init__(owner_id, timeout=300)
        self._add("My inventory", _send_inventory, 0, emoji="🎒")
        self._add("Shop", _send_shop, 0, emoji="🛍️")


@bot.tree.command(name="points", description=f"Check your {PTS_NAME}, rank, and spins left.")
@app_commands.describe(user=f"Whose {PTS_NAME} to check (defaults to you)")
async def points_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return

    target = user or interaction.user
    uid = target.id
    earned = POINTS.total_earned(uid)
    season_earned = EXTRAS.season_earned(uid)
    rank = POINTS.rank_of(uid)
    if rank is not None:
        board_text = f"#{rank} on the leaderboard ({EXTRAS.season_label()})"
    else:
        board_text = (
            f"Not on it yet — **{season_earned:,}/{LEADERBOARD_MIN_POINTS:,}** {PTS_NAME} earned this season. "
            f"Earn {LEADERBOARD_MIN_POINTS - season_earned:,} more to get on the leaderboard!"
        )

    embed = discord.Embed(
        title=f"{MILO_EMOJI} {target.display_name}'s {PTS_NAME}", color=discord.Color.blurple()
    )
    embed.add_field(name="💰 Balance", value=SURPRISE_HIDDEN if (_blackout() and target.id != interaction.user.id) else pcompact(POINTS.points(uid)))
    embed.add_field(name="🏆 Total earned", value=f"{earned:,}" + (f" · {season_earned:,} this season" if season_earned != earned else ""))
    embed.add_field(name="📊 Leaderboard", value=board_text, inline=False)
    if target.id == interaction.user.id:
        free_tok, paid_tok = EXTRAS.tok_counts(uid)
        embed.add_field(name=f"{HOST_TOKEN_EMOJI} {HOST_TOKEN_NAME_PLURAL}", inline=False,
                        value=f"**{free_tok}** free this week + **{paid_tok}** bought · host your own game with `/host`")
        day, secs = _day_info()
        free_used, bonus_used = POINTS.used(uid, day)
        embed.add_field(
            name="🎰 Spins today",
            value=(
                f"Free: **{_free_spins() - free_used}/{_free_spins()}** left · "
                f"Bonus: **{_bonus_banked(uid, day)}** ready · {_packs_left(uid, day)} pack{'s' if _packs_left(uid, day) != 1 else ''} left to buy ({SLOTS_PACK_SPINS} spins for {pfmt(SLOTS_PACK_COST)})\n"
                f"Resets in {_format_wait(secs)}."
            ),
            inline=False,
        )
        embed.add_field(
            name="🎯 777 guarantee",
            value=f"**{POINTS.jp_count(uid)}/{SLOTS_JACKPOT_PITY_AT}** spins since your last 777 — the {SLOTS_JACKPOT_PITY_AT}th is always a 777.",
            inline=False,
        )
    if POINTS.store is None:
        embed.set_footer(text=f"⚠️ {PTS_CAP} aren't being saved yet (no database is set up).")
    own = target.id == interaction.user.id
    await interaction.response.send_message(embed=embed, ephemeral=True, **({"view": PointsLinksView(interaction.user.id)} if own else {}))


async def _season_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    labels = [h["label"] for h in reversed(EXTRAS.history)]
    return [app_commands.Choice(name=l[:100], value=l[:100]) for l in labels if current.lower() in l.lower()][:25]


@bot.tree.command(name="leaderboard", description="See the top earners and the richest players (and past seasons).")
@app_commands.describe(season="Optional: a past season to look at (leave empty for the current one)")
@app_commands.autocomplete(season=_season_autocomplete)
async def leaderboard_slash(interaction: discord.Interaction, season: str | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return

    medals = ["🥇", "🥈", "🥉"]
    if season:
        old = next((h for h in EXTRAS.history if h["label"].lower() == season.strip().lower()), None)
        if old is None:
            await interaction.response.send_message("I don't have a past season with that name. Start typing in the `season` box to see the list.", ephemeral=True)
            return
        embed = discord.Embed(title=f"🏆 Milo Leaderboard — {old['label']}", color=discord.Color.dark_gold())
        top = old.get("top", [])[:10]
        embed.description = ("\n".join(f"{medals[i] if i < 3 else f'`#{i + 1}`'} {_named(int(u))} — {pcompact(int(e), True)}" for i, (u, e) in enumerate(top))
                             or "Nobody finished on the board that season.")
        embed.set_footer(text=f"Archived season · ended {datetime.fromtimestamp(int(old.get('ended', 0)), _LIMIT_TZ):%d %b %Y} · {old.get('players', len(top))} on the board")
        await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        return

    board = POINTS.qualified()
    embed = discord.Embed(title=f"🏆 Milo Leaderboard — {EXTRAS.season_label()}", color=discord.Color.gold())
    if board:
        lines = [
            f"{medals[i] if i < 3 else f'`#{i + 1}`'} {_named(uid)} — {pcompact(earned, True)}"
            for i, (uid, earned) in enumerate(board[:10])
        ]
        embed.description = "**📈 Top earners (this season)**\n" + "\n".join(lines)
        footer = (
            f"Ranked by {PTS_NAME} earned this season · {len(board)} on the board · "
            f"earn {LEADERBOARD_MIN_POINTS:,} to join"
        )
    else:
        near = POINTS.closest()
        text = (
            f"**📈 Top earners (this season)**\nNobody's on this board yet! **Earn your first "
            f"{pfmt(LEADERBOARD_MIN_POINTS)} to reach it.** Win them in `/slots`! 🎰"
        )
        if near:
            text += "\n\n**Closest so far:**\n" + "\n".join(
                f"{_named(uid)} — {earned:,}/{LEADERBOARD_MIN_POINTS:,}" for uid, earned in near
            )
        embed.description = text
        footer = "Ranked by earnings this season"

    rich = [] if _blackout() else POINTS.richest(5)
    if _blackout():
        rich_text = "🙈 Hidden while a surprise is going on! It comes back as soon as the surprise is over."
    elif rich:
        rich_lines = [
            f"{medals[i] if i < 3 else f'`#{i + 1}`'} {_named(uid)} — {pcompact(bal, True)}"
            for i, (uid, bal) in enumerate(rich)
        ]
        rich_text = "\n".join(rich_lines)
    else:
        rich_text = f"Nobody's holding any {PTS_NAME} right now."
    embed.add_field(name="💰 Richest right now (current balance)", value=rich_text, inline=False)
    embed.set_footer(text=footer + " · Balance board has no minimum · /nleaderboard shows the biggest Gamblin losses")
    await interaction.response.send_message(embed=embed)


# ---- hidden Manager-only command: ?updateDB --------------------------------------
async def _handle_updatedb_command(message: discord.Message) -> None:
    if not MANAGER_ROLE_ID:
        return
    if message.guild is None or not isinstance(message.author, discord.Member):
        return
    if MANAGER_ROLE_ID not in {role.id for role in message.author.roles}:
        return  # not authorised -- stay silent, like ?send / ?rolemenu

    try:
        await message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

    if GAMBLIN is not None:
        text = "🎰 Gamblin is running — it saves everything automatically when it ends. Use `?gamblin stop` first if you need to redeploy now."
    elif POINTS.store is None:
        text = (
            f"⚠️ No Upstash database is configured, so {PTS_NAME} only exist in memory and "
            "**WILL be lost on redeploy.** Set `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN` first."
        )
    elif not POINTS.ready:
        text = f"❌ {PTS_CAP} haven't been loaded from the database yet, so there's nothing safe to save. Try again in a minute."
    else:
        try:
            ok, people, detail = await asyncio.wait_for(POINTS.flush("manual"), timeout=25)
        except asyncio.TimeoutError:
            ok, people, detail = False, 0, "the database took too long to answer"
        if ok and detail == "nothing unsaved":
            text = "✅ Everything was already saved — nothing new since the last save. **Safe to redeploy.**"
        elif ok:
            text = f"✅ Saved {people} {'person' if people == 1 else 'people'}'s {PTS_NAME} to Upstash. **Safe to redeploy.**"
        else:
            text = f"❌ **NOT saved:** {detail}. **Don't redeploy yet** — try `?updateDB` again in a minute."
    await message.channel.send(text, delete_after=120)
    await log_event(f"💾 `?updateDB` by <@{message.author.id}>: {text}")


def _channel_allowed(interaction: discord.Interaction, allowed_ids: set[int]) -> bool:
    """True if a command may be used in this channel. Always True when the
    allow-list is empty. A thread counts as allowed when the channel it lives
    in is allowed."""
    if not allowed_ids:
        return True
    if interaction.channel_id in allowed_ids:
        return True
    parent_id = getattr(interaction.channel, "parent_id", None)
    return parent_id is not None and parent_id in allowed_ids


def _ask_channel_allowed(interaction: discord.Interaction) -> bool:
    return _channel_allowed(interaction, ASK_CHANNEL_IDS)


def _reasoning_params(model: str, effort: str) -> dict:
    # Only OpenAI's gpt-oss models accept reasoning_effort; sending it to other
    # models can make Groq reject the whole request with a 400.
    return {"reasoning_effort": effort} if "gpt-oss" in model.lower() else {}


_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


async def _call_groq(
    model: str,
    system_prompt: str,
    question: str,
    *,
    max_tokens: int,
    effort: str,
    timeout_s: int = 10,
) -> tuple[str | None, str | None]:
    """Ask one Groq model. Returns (answer, error_reason); error_reason is one
    of "rate_limited_minute", "rate_limited_day", "model_unavailable",
    "error", or None on success."""
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ],
        # Reasoning models spend hidden "thinking" tokens from this same budget;
        # if it's too small Groq returns a 200 with an EMPTY answer.
        "max_completion_tokens": max_tokens,
        "temperature": 0.8,
        **_reasoning_params(model, effort),
    }
    try:
        async with bot.session.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=timeout_s),
        ) as resp:
            if resp.status != 200:
                # Log Groq's own explanation -- a bare status code hides the
                # real reason (retired model, exhausted daily limit, ...).
                try:
                    body = (await resp.text())[:300]
                except Exception:
                    body = "<unreadable>"
                logger.warning("Groq (%s) returned status %s: %s", model, resp.status, body)
                if resp.status == 429:
                    if "per day" in body.lower():
                        return None, "rate_limited_day"
                    return None, "rate_limited_minute"
                if resp.status == 404:
                    return None, "model_unavailable"
                return None, "error"
            data = await resp.json(content_type=None)
    except asyncio.TimeoutError:
        logger.warning("Timed out waiting for Groq (%s)", model)
        return None, "error"
    except Exception:
        logger.exception("Failed to reach Groq")
        return None, "error"

    try:
        choice = data["choices"][0]
        answer = (choice["message"].get("content") or "").strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        logger.warning("Unexpected Groq response shape: %r", data)
        return None, "error"

    # Some models (e.g. Qwen) put their reasoning inline in <think>...</think>.
    answer = _THINK_TAG_RE.sub("", answer)
    if "<think>" in answer.lower():  # unclosed -> the budget ran out mid-thought
        answer = answer[: answer.lower().index("<think>")]
    answer = answer.strip()

    if not answer:
        logger.warning(
            "Groq (%s) returned no usable content (finish_reason=%s, usage=%s)",
            model, choice.get("finish_reason"), data.get("usage"),
        )
        return None, "error"

    return answer, None


async def _ask_groq(question: str) -> tuple[str | None, str | None]:
    """The quick /ask answer, from the fast model (GROQ_MODEL)."""
    return await _call_groq(
        GROQ_MODEL, MILO_SYSTEM_PROMPT, question, max_tokens=500, effort="low"
    )


@bot.tree.command(name="ask", description="Ask Milo a quick question (AI-powered).")
@app_commands.describe(question="What do you want to ask?")
async def ask_slash(interaction: discord.Interaction, question: app_commands.Range[str, 1, 300]):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    blocked = gamblin_block_text("`/ask`")
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return

    # Channel restriction: if ASK_CHANNEL_IDS is set, /ask only works there.
    if not _ask_channel_allowed(interaction):
        channel_list = ", ".join(f"<#{cid}>" for cid in sorted(ASK_CHANNEL_IDS))
        await interaction.response.send_message(
            f"{MILO_EMOJI} Mrrp! You can only use `/ask` in {channel_list} -- "
            "hop over there and ask me again!",
            ephemeral=True,
        )
        return

    if not GROQ_API_KEY:
        await interaction.response.send_message(
            f"{MILO_EMOJI} `/ask` needs a free Groq API key to work -- ask whoever "
            "runs this bot to grab one at console.groq.com and set `GROQ_API_KEY`.",
            ephemeral=True,
        )
        return

    # Per-person cooldown (in memory). Checked only after the cheap rejections
    # above, and only *started* once we actually call the AI, so a person who
    # gets turned away isn't penalised.
    now = time.time()
    last_used = _ask_cooldowns.get(interaction.user.id)
    if last_used is not None and (now - last_used) < ASK_COOLDOWN_SECONDS:
        remaining = max(1, round(ASK_COOLDOWN_SECONDS - (now - last_used)))
        await interaction.response.send_message(
            f"{MILO_EMOJI} Easy there! Let me catch my breath -- ask again in {remaining}s.",
            ephemeral=True,
        )
        return
    _ask_cooldowns[interaction.user.id] = now

    await interaction.response.defer()
    answer, error = await _ask_groq(question)
    if error:
        # Don't make someone wait out a cooldown for a question that never
        # got answered (API hiccup, rate limit, etc.).
        _ask_cooldowns.pop(interaction.user.id, None)

    if error == "rate_limited_minute":
        await interaction.followup.send(
            f"{MILO_EMOJI} Mrrp! Too many people are asking me things at once -- "
            "give me a minute and try again."
        )
        return
    if error == "rate_limited_day":
        await interaction.followup.send(
            f"{MILO_EMOJI} *yawns* I've used up all my brainpower for today. "
            "Ask me again a bit later!"
        )
        return
    if error or not answer:
        await interaction.followup.send(
            f"{MILO_EMOJI} Mrrp... my brain's napping. Try again in a bit!"
        )
        return

    # Safety net -- the prompt and token budget already keep replies short,
    # but never trust an external API's output length blindly (Discord embed
    # fields cap at 1024 characters).
    if len(answer) > 1000:
        answer = answer[:1000].rstrip() + "…"

    embed = discord.Embed(color=discord.Color.blurple())
    embed.add_field(name="❓ You asked", value=question, inline=False)
    embed.add_field(name=f"{MILO_EMOJI} Milo says", value=answer, inline=False)
    footer = "AI-generated -- Milo can get things wrong, so double-check anything important."
    send_kwargs: dict = {}
    view = _build_think_view(
        interaction.user.id, int(time.time()), [t.key for t in THINK_TIERS]
    )
    if view is not None:
        footer += " Want a deeper answer? Use a button below."
        send_kwargs["view"] = view
    embed.set_footer(text=footer)
    await interaction.followup.send(embed=embed, **send_kwargs)


def _build_think_view(asker_id: int, created_ts: int, tier_keys: list[str]) -> discord.ui.View | None:
    """The buttons under an /ask answer. Everything the handler needs later
    (which tier, who asked, when) rides inside each button's custom_id, so the
    buttons keep working after a restart with no database."""
    view = discord.ui.View(timeout=None)
    for key in tier_keys:
        tier = _TIER_BY_KEY.get(key)
        if tier is None:
            continue
        view.add_item(
            discord.ui.Button(
                label=tier.label,
                emoji=tier.emoji,
                style=tier.style,
                custom_id=f"{THINK_BUTTON_PREFIX}{tier.key}:{asker_id}:{created_ts}",
            )
        )
    return view if view.children else None


def _think_error_text(tier: AskTier, code: str, retry: int) -> str:
    e, name = MILO_EMOJI, f"{tier.emoji} **{tier.label}**"
    if code == "user_limit":
        return (f"{e} You've used all {tier.user_daily} of your {name} tries for today. "
                f"They come back in about {_format_wait(retry)}.")
    if code == "global_limit":
        return (f"{e} The whole server has used up today's {name} budget. "
                f"It refills in about {_format_wait(retry)}. (Your own tries weren't used.)")
    if code == "cooldown":
        return f"{e} Easy there! Wait {_format_wait(retry)} before another {name}."
    if code == "used":
        return f"{e} This answer already got its {name}. Ask a new question with `/ask`!"
    if code == "busy":
        return f"{e} I'm already deep in thought about someone else's question -- try again in a few seconds."
    if code == "rate_limited_minute":
        return f"{e} Groq says too many requests at once. Try again in a minute -- this try wasn't used."
    if code == "rate_limited_day":
        return f"{e} My {name} brain hit Groq's daily cap. Try again later -- this try wasn't used."
    if code == "model_unavailable":
        return (f"{e} That model isn't available right now (Groq may have retired it). "
                "This try wasn't used -- tell whoever runs Milo.")
    if code == "store":
        return (f"{e} My limit tracker is acting up, so {name} is paused for now. "
                "Normal `/ask` still works!")
    return f"{e} Mrrp... my brain napped before I could finish. This try wasn't used -- try again!"


def _think_embed(tier: AskTier, question: str, answer: str, used: int) -> discord.Embed:
    if len(answer) > 3900:
        answer = answer[:3900].rstrip() + "…"
    embed = discord.Embed(
        title=f"{tier.emoji} {tier.label}", description=answer, color=discord.Color.blurple()
    )
    embed.add_field(name="❓ You asked", value=question[:1000], inline=False)
    embed.set_footer(
        text=f"{tier.model} · {used}/{tier.user_daily} used today · AI-generated, can be wrong"
    )
    return embed


async def _remove_think_button(message: discord.Message, clicked_custom_id: str | None) -> None:
    """Drop the pressed button (or all of them when clicked_custom_id is None),
    keeping any other tier's button that's still available. Best effort."""
    keep: list[str] = []
    if clicked_custom_id is not None:
        _, _, asker, ts = clicked_custom_id.split(":")
        for row in getattr(message, "components", []) or []:
            for child in getattr(row, "children", []) or []:
                cid = getattr(child, "custom_id", None)
                if cid and cid.startswith(THINK_BUTTON_PREFIX) and cid != clicked_custom_id:
                    keep.append(cid.split(":")[1])
        new_view = _build_think_view(int(asker), int(ts), keep)
    else:
        new_view = None
    try:
        await message.edit(view=new_view)
    except discord.HTTPException:
        pass


async def _handle_think_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        """A private (ephemeral) note -- works whether or not we've deferred."""
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    blocked = gamblin_block_text("the think buttons")
    if blocked:
        await say(blocked)
        return

    parts = custom_id.split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await say(f"{MILO_EMOJI} That button looks broken -- run `/ask` again.")
        return
    tier = _TIER_BY_KEY.get(parts[1])
    if tier is None:
        await say(f"{MILO_EMOJI} That thinking mode isn't turned on anymore -- run `/ask` again.")
        return
    asker_id, created = int(parts[2]), int(parts[3])
    message = interaction.message

    # Belt and braces: Discord itself records who ran the /ask this message
    # answers. If that disagrees with the button, something is off.
    meta_user = getattr(getattr(message, "interaction_metadata", None), "user", None)
    if meta_user is not None and meta_user.id != asker_id:
        await say(f"{MILO_EMOJI} Nice try -- that button doesn't match this answer.")
        return

    # 1) Only the person who asked.
    if interaction.user.id != asker_id:
        await say(f"{MILO_EMOJI} Only <@{asker_id}> can use this button -- run `/ask` yourself to get your own!")
        return

    # 2) Old answers are dead answers.
    age = time.time() - created
    if age > THINK_BUTTON_WINDOW_SECONDS or age < -60:
        await say(
            f"{MILO_EMOJI} This answer is too old -- these buttons only work for "
            f"{THINK_BUTTON_WINDOW_SECONDS // 60} minutes. Ask again with `/ask`!"
        )
        await _remove_think_button(message, None)
        return

    # 3) The question, read back from the embed Milo posted (users can't edit it).
    question = None
    embeds = getattr(message, "embeds", None) or []
    if embeds and embeds[0].fields and "You asked" in embeds[0].fields[0].name:
        question = embeds[0].fields[0].value
    if not question:
        await say(f"{MILO_EMOJI} I can't read the original question anymore -- run `/ask` again.")
        return

    # 4) One think at a time per tier (keeps Groq's tokens-per-minute happy).
    lock = _think_locks.setdefault(tier.key, asyncio.Lock())
    if lock.locked():
        await say(_think_error_text(tier, "busy", 0))
        return

    # Tell Discord we're working (the limit checks and the model both take a
    # moment), privately, so any errors below are only shown to this person.
    await interaction.response.defer(ephemeral=True, thinking=True)
    if lock.locked():  # someone else slipped in while we were deferring
        await say(_think_error_text(tier, "busy", 0))
        return

    async with lock:
        claim = await _claim_think(tier, asker_id, message.id)
        if claim.error:
            await say(_think_error_text(tier, claim.error, claim.retry))
            return

        answer, error = await _call_groq(
            tier.model, MILO_THINK_PROMPT, question,
            max_tokens=tier.max_tokens, effort=tier.effort, timeout_s=45,
        )
        if error or not answer:
            await claim.release()  # a failed think costs nothing
            await say(_think_error_text(tier, error or "error", 0))
            return

    logger.info("Think (%s) used by user %s (%d/%d today)", tier.key, asker_id, claim.user_used, tier.user_daily)
    embed = _think_embed(tier, question, answer, claim.user_used)

    posted = False
    try:
        await message.reply(embed=embed, mention_author=False)
        posted = True
    except discord.HTTPException:
        try:
            if interaction.channel is not None:
                await interaction.channel.send(embed=embed)
                posted = True
        except discord.HTTPException:
            pass

    if posted:
        try:
            await interaction.delete_original_response()  # remove the private "thinking..." note
        except discord.HTTPException:
            pass
    else:
        # Couldn't post publicly -- at least don't lose a paid-for answer.
        await interaction.followup.send(embed=embed, ephemeral=True)

    await _remove_think_button(message, custom_id)


# How /help groups the commands. The lists of commands come from the bot's own command tree (name and description), so a new command can never be
# missing or out of date: anything not named here lands in "More" automatically.
HELP_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("🎰 Points & Gamblin", ("slots", "points", "daily", "quest", "pay", "leaderboard", "nleaderboard", "gamblinstats", "lottery", "redeem", "queue")),
    ("🛍️ Shop & profile", ("shop", "inventory", "inspect", "customize")),
    ("🐾 Host & meetings", ("host", "meet", "meetjoin")),
    ("🎮 Group & games", ("join", "rps", "trivia", "grouptrivia", "riddle", "coinflip", "roll", "8ball", "poll", "yesno", "throw")),
    ("🐱 Cat corner", ("aboutme", "hi", "purr", "catfact", "meow", "catbreed")),
    ("✨ Party & social", ("react", "reactions", "emojify", "mock", "fortune", "compliment", "icebreaker", "tableflip", "unflip", "joke", "advice", "quote", "comic", "meme")),
    ("🛠️ Utility", ("ask", "avatar", "color", "firstmessage", "ping", "serverinfo", "userinfo", "weather", "help")),
)


def _help_line(cmd) -> str:
    text = " ".join(cmd.description.split())
    if len(text) > 56:
        text = text[:55].rsplit(" ", 1)[0].rstrip(" ,.;:-—") + "…"
    return f"`/{cmd.name}` — {text}"


def _help_fields(lines: list[str]) -> list[str]:
    """Pack lines into chunks that fit one embed field (1024 characters)."""
    out, cur = [], ""
    for line in lines:
        if cur and len(cur) + len(line) + 1 > 1000:
            out.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    return out + ([cur] if cur else [])


def _help_embed() -> discord.Embed:
    cmds = {c.name: c for c in bot.tree.get_commands()}
    embed = discord.Embed(title=f"Milo Commands {MILO_EMOJI}", description="Your friendly cat-themed group-management bot. Start typing a `/command` to see its options.",
                          color=discord.Color.blurple())
    named = {n for _, names in HELP_GROUPS for n in names}
    groups = list(HELP_GROUPS) + [("✨ More", tuple(sorted(n for n in cmds if n not in named)))]
    for title, names in groups:
        chunks = _help_fields([_help_line(cmds[n]) for n in names if n in cmds])
        for k, chunk in enumerate(chunks):
            embed.add_field(name=title if k == 0 else "\u200b", value=chunk, inline=False)
    payout_line = " · ".join(f"{sym} {pts}" for sym, pts in SLOT_PAYOUTS.items())
    good = [f"🎰 `/slots`: **{_free_spins()} free spins a day**, then up to {SLOTS_PACK_SPINS}-spin packs. Every {SLOTS_JACKPOT_PITY_AT}th spin without a 777 **is** a 777! Match 3: {payout_line}",
            f"📅 `/daily`: a streak makes it bigger (+{DAILY_WEEK_BONUS} every 7th day)." + (f" Streak insurance: {STREAK_INSURANCE_PERCENT}% of your balance." if STREAK_INSURANCE_PERCENT else ""),
            f"💸 `/pay`: up to {pamt(PAY_DAILY_CAP)} a day" + (f", {PAY_FEE_PERCENT}% fee." if PAY_FEE_PERCENT else ".") + f" 🎟️ `/lottery`: {pamt(LOTTERY_COST)} a ticket, one winner takes the pot at midnight.",
            f"🏆 `/leaderboard`: earn {LEADERBOARD_MIN_POINTS:,} to join the season board. 🎲 Managers run **Gamblin** nights: watch for the @everyone ping!"]
    if THINK_TIERS:
        good.append("🤖 `/ask` shares one daily limit; under an answer " + " / ".join(f"{t.emoji} **{t.label}**" for t in THINK_TIERS) + " re-ask with a smarter model.")
    embed.add_field(name=f"{HOST_TOKEN_EMOJI} Hosting & meetings", inline=False, value=(
        f"`/host`: spend a **{HOST_TOKEN_NAME}** ({HOST_TOKEN_FREE} free every week, +1 for claiming a weekly quest, or buy one in `/shop` → Misc) to run your own Gamblin game; "
        f"you earn {pamt(HOST_REWARD_PER_PLAYER)} for every other player. `/queue` shows what is next.\n"
        "📅 `/meet` books a private voice room with a password (invited friends get an Accept/Decline message); everyone else joins with `/meetjoin`."))
    embed.add_field(name="💡 Good to know", value="\n".join(good)[:1020], inline=False)
    return embed


@bot.tree.command(name="help", description="Shows all Milo commands.")
async def help_slash(interaction: discord.Interaction):
    await interaction.response.send_message(embed=_help_embed(), ephemeral=True)
