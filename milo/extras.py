# Milo / extras.py: ExtraData: codes, limited shop, seasons, drops, bonus events, quests, tokens, meetings, surprise storage.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🧰 EXTRA DATA: redeem codes, the limited shop, leaderboard seasons, the daily Gamblin schedule.
#
# Same philosophy as the points: Upstash is the source of truth, everything is loaded into memory
# when Milo starts (and re-read after a manager changes something), so commands never hit the
# database. The two things that MUST be exact -- "one redeem per person" and manager edits --
# are written to Upstash immediately and atomically (SADD / HSETNX), not on the 5-minute autosave.
#
#   milo:redeem:codes        HASH   CODE -> JSON {"rewards": ["+50", "tag_zealous"], "expires": unix|0, "by", "created"}
#   milo:redeem:used:<CODE>  SET    user ids that already redeemed that code
#   milo:shop:limited        HASH   item id -> JSON {"price", "start", "end", "by"}
#   milo:gamblin:daily       STRING JSON {"day": "YYYY-MM-DD", "games": [{"id", "ts", "kind", "fixed", "status"}]}
#   milo:season:state        STRING JSON {"name", "num", "started", "baseline": {uid: lifetime earned at season start}}
#   milo:season:history      STRING JSON [{"label", "name", "num", "started", "ended", "top": [[uid, earned]...]}]
# ---------------------------------------------------------------------------
EXTRA_KEY_CODES = "milo:redeem:codes"
EXTRA_KEY_USED = "milo:redeem:used:"
EXTRA_KEY_LIMITED = "milo:shop:limited"
EXTRA_KEY_DAILYG = "milo:gamblin:daily"
EXTRA_KEY_SEASON = "milo:season:state"
EXTRA_KEY_SEASON_HIST = "milo:season:history"
EXTRA_KEY_COLOR = "milo:profile:color"        # HASH user id -> colour key from PROFILE_COLORS; absent = default blurple
EXTRA_KEY_BUFFS = "milo:buffs"                # HASH user id -> JSON {"inv","on","until","lp"} (potions and lottery pity)
EXTRA_KEY_PACKS = "milo:slots:packs"          # STRING JSON {"day": "YYYY-MM-DD", "bought": {user id: bonus spins bought today}}
EXTRA_KEY_FAV = "milo:profile:fav"            # HASH user id -> game kind (slots / bj / duck / roulette); absent = auto (most played)
EXTRA_KEY_ECON = "milo:economy"               # HASH "a|<in/out>|<cat>" = all-time total, "d|<day>|<in/out>|<cat>" = that day (last ~15 days), "since" = first tracked
EXTRA_KEY_QUESTS = "milo:quests"              # HASH user id -> JSON quest progress of today / this week (stale ones are deleted)
EXTRA_KEY_BONUS = "milo:bonusevents"          # HASH event id -> JSON of a running bonus event (deleted when it ends)
EXTRA_KEY_DROPS = "milo:drops"                 # HASH drop id -> JSON of a running Present Drop (deleted when it ends)
EXTRA_KEY_DROP_CLAIMED = "milo:drop:claimed:"  # SET <drop id>: user ids that already grabbed it (deleted when it ends)
EXTRA_KEY_SURPRISE = "milo:surprise"          # HASH "g:<user id>" = JSON of a person allowed to use ?surprise, "event" = JSON of the ONE waiting/running surprise (deleted when it is over)
EXTRA_KEY_HOST = "milo:host"                  # HASH "t:<user id>" = game token record, "q:<id>" = a booked hosted game, "meta" = last start + games per day
EXTRA_KEY_MEETINGS = "milo:meetings"          # HASH "m:<code>" = JSON of a meeting that is scheduled or running (deleted when it is over)
EXTRA_KEY_OPTS = "milo:profile:opts"          # HASH user id -> JSON {"bio","hide","av","hex","feat","div","emo","seasons"} (see _clean_profile_opts); absent = defaults

# Permanent default codes. They live in code (so they can never be lost or expire) and
# their rewards point at the catalog / a Yarns amount -- no duplicate definitions.
DEFAULT_REDEEM_CODES: dict[str, list[str]] = {
    "MILO_GIFTS": ["+50"],
    "MILO_TAG": ["tag_zealous"],
}
_CODE_RE = re.compile(r"^[A-Z0-9_\-]{3,32}$")
_YARNS_RE = re.compile(r"^\+?(\d{1,7})(?:\s*(?:y|yarns?|pts?|points?))?$", re.I)
REDEEM_MAX_YARNS = 1_000_000
SEASON_DEFAULT_NUM = "SEASON 0"


def parse_reward(token: str) -> tuple[str, object] | None:
    """'+50' -> ('yarns', 50) · 'daily_christmas' -> ('item', 'daily_christmas') · anything else -> None."""
    token = (token or "").strip()
    m = _YARNS_RE.match(token)
    if m:
        n = int(m.group(1))
        return ("yarns", n) if 1 <= n <= REDEEM_MAX_YARNS else None
    rid = resolve_item_id(token)
    return ("item", rid) if rid else None


def normalize_reward(token: str) -> str | None:
    """The canonical text stored for a reward ('+50' or the catalog id), or None if it's invalid."""
    p = parse_reward(token)
    if p is None:
        return None
    return f"+{p[1]}" if p[0] == "yarns" else str(p[1])


def reward_text(token: str) -> str:
    p = parse_reward(token)
    if p is None:
        return token
    return f"+{pamt(int(p[1]))}" if p[0] == "yarns" else item_label(str(p[1]))


def _parse_local_dt(text: str, *, end_of_day: bool = False) -> int | None:
    """'2026-12-01' or '2026-12-01 18:30' (24h) in the configured timezone -> unix time.
    A date with no time means 00:00, or 23:59:59 when end_of_day=True (so an end date is inclusive)."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{1,2}):(\d{2}))?", text.strip())
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        if m.group(4) is None:
            h, mi, s = (23, 59, 59) if end_of_day else (0, 0, 0)
        else:
            h, mi, s = int(m.group(4)), int(m.group(5)), 0
        return int(datetime(y, mo, d, h, mi, s, tzinfo=_LIMIT_TZ).timestamp())
    except ValueError:
        return None


def _bonus_running(event: dict, now: float) -> bool:
    """A bonus event adds its extras only between its start (a scheduled one has not started yet) and its end (0 = until stopped)."""
    return event.get("s", 0) <= now and (event["end"] == 0 or event["end"] > now)


def _econ_field_ok(name: str) -> bool:
    """A field of the economy ledger: "since" (first tracked), "wk" (the last week the weekly report was posted), "a|in|cat" or "d|day|in|cat"."""
    parts = name.split("|")
    return name in ("since", "wk") or (parts[0] in ("a", "d") and len(parts) in (3, 4))


class ExtraData:
    def __init__(self) -> None:
        self.ready = False
        self.codes: dict[str, dict] = {}                 # custom codes only (defaults live in DEFAULT_REDEEM_CODES)
        self.used: dict[str, set[int]] = {}              # CODE -> user ids who redeemed it
        self.limited: dict[str, dict] = {}               # item id -> {"price", "start", "end", "by"}
        self.daily: dict = {}                            # today's Gamblin schedule
        self.season: dict = {"name": "", "num": SEASON_DEFAULT_NUM, "started": 0, "baseline": {}}
        self.history: list[dict] = []
        self.fav: dict[int, str] = {}                    # /customize: favourite game shown on /inspect
        self.color: dict[int, str] = {}                  # /customize: sidebar colour of the /inspect card
        self.opts: dict[int, dict] = {}                  # /customize: about-me text, hidden sections, avatar size of the /inspect card
        self.packs: dict = {"day": "", "bought": {}}     # bonus spins bought today (see _packs_bought)
        self.bonus_events: dict[str, dict] = {}          # running bonus events: id -> {"n","b":{kind: amount},"end","g","ch","msg","by"}
        self.econ: dict[str, int] = {}                   # economy ledger (see econ_add)
        self._econ_pending: dict[str, int] = {}          # increments not saved yet (HINCRBY at the next flush)
        self._econ_since_new = False
        self.quests: dict[int, dict] = {}                # user id -> quest progress (see quest_progress)
        self._quest_dirty: set[int] = set()
        self.quest_news: dict[int, list] = {}            # auto-claimed quests not told to the player yet: user id -> [(points, line)]
        self.buffs: dict[int, dict] = {}                 # potions and the lottery pity counter (see buffs.py)
        self._buff_dirty: set[int] = set()
        self.drops: dict[str, dict] = {}                 # running Present Drops: id -> {"g","ch","msg","amt","end","theme","text","by"}
        self.drop_claimed: dict[str, set[int]] = {}      # drop id -> user ids that grabbed it
        self._drop_lock = asyncio.Lock()
        self.tokens: dict[int, dict] = {}                # game tokens (see "🐾 HOST"): user id -> {"w": ISO week, "f": free left, "q": weekly-quest bonus given 0/1, "p": bought}
        self.hosts: dict[str, dict] = {}                 # booked player-hosted games that have not started yet: id -> {"id","by","kind","ts","at","src","wk","tries"}
        self.host_meta: dict = {"last": 0, "days": {}}   # when the last hosted game started, and how many started per day
        self._hp_lock = asyncio.Lock()
        self.meetings: dict[str, dict] = {}              # scheduled / running private voice meetings (see "📅 MEETING"), by their short code
        self._mt_lock = asyncio.Lock()
        self.sg_givers: dict[int, dict] = {}             # people a manager allowed to use ?surprise: user id -> {"by", "t"}
        self.surprise: dict | None = None                # the ONE surprise that is waiting (scheduled) or running (see _clean_surprise)
        self._sg_lock = asyncio.Lock()
        self._dirty: dict[str, str] = {}                 # key -> value that still has to be SET in Upstash
        self._lock = asyncio.Lock()                      # serialises redeems and manager edits
        self._daily_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None

    @property
    def store(self) -> "UpstashStore | None":
        return POINTS.store

    # ---- loading -----------------------------------------------------------------------------
    def all_codes(self) -> dict[str, dict]:
        out = {c: {"rewards": list(r), "expires": 0, "default": True} for c, r in DEFAULT_REDEEM_CODES.items()}
        out.update({c: dict(v, default=False) for c, v in self.codes.items()})
        return out

    @staticmethod
    def _clean_code(raw) -> dict | None:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("rewards"), list):
            return None
        rewards = [r for r in (normalize_reward(str(x)) for x in data["rewards"]) if r]
        if not rewards or len(rewards) != len(data["rewards"]):
            return None            # a reward points at something that no longer exists (e.g. retired seasonal content)
        return {"rewards": rewards, "expires": int(data.get("expires") or 0),
                "by": int(data.get("by") or 0), "created": int(data.get("created") or 0)}

    @staticmethod
    def _clean_limited(raw) -> dict | None:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            price, start, end = int(data["price"]), int(data["start"]), int(data["end"])
        except (TypeError, ValueError, KeyError):
            return None
        if price < 1 or end <= start:
            return None
        return {"price": price, "start": start, "end": end, "by": int(data.get("by") or 0)}

    async def hydrate(self) -> None:
        store = self.store
        if store is None:
            self.ready = True
            return
        res = await store.pipeline([
            ["HGETALL", EXTRA_KEY_CODES], ["HGETALL", EXTRA_KEY_LIMITED], ["GET", EXTRA_KEY_DAILYG],
            ["GET", EXTRA_KEY_SEASON], ["GET", EXTRA_KEY_SEASON_HIST], ["HGETALL", EXTRA_KEY_FAV],
            ["HGETALL", EXTRA_KEY_COLOR], ["GET", EXTRA_KEY_PACKS], ["HGETALL", EXTRA_KEY_OPTS],
        ])
        for item in res:
            if not isinstance(item, dict) or "error" in item:
                raise StoreError(f"Upstash refused the extras load: {str(item)[:200]}")
        retire: list[list] = []
        codes: dict[str, dict] = {}
        for code, raw in _flat_pairs(res[0].get("result")):
            clean = self._clean_code(raw)
            if clean and code not in DEFAULT_REDEEM_CODES:
                codes[code] = clean
            else:
                logger.warning("Retiring redeem code %r (broken, or it pointed at removed content).", code)
                retire += [["HDEL", EXTRA_KEY_CODES, code], ["DEL", EXTRA_KEY_USED + code]]
        limited: dict[str, dict] = {}
        for item_id, raw in _flat_pairs(res[1].get("result")):
            clean = self._clean_limited(raw)
            if clean and item_id in CATALOG:
                limited[item_id] = clean
            else:
                logger.warning("Retiring limited-shop listing %r (unknown item or bad data).", item_id)
                retire.append(["HDEL", EXTRA_KEY_LIMITED, item_id])
        if EXTRA_KEY_DAILYG not in self._dirty and res[2].get("result"):
            try:
                parsed = json.loads(res[2]["result"])
                if isinstance(parsed, dict) and isinstance(parsed.get("games"), list):
                    self.daily = parsed
            except (TypeError, ValueError):
                logger.warning("Ignoring an unreadable daily Gamblin schedule in the database")
        if EXTRA_KEY_SEASON not in self._dirty and res[3].get("result"):
            try:
                parsed = json.loads(res[3]["result"])
                if isinstance(parsed, dict) and isinstance(parsed.get("baseline"), dict):
                    self.season = {"name": str(parsed.get("name", ""))[:40], "num": str(parsed.get("num") or SEASON_DEFAULT_NUM)[:40],
                                   "started": int(parsed.get("started") or 0),
                                   "baseline": {str(k): int(v) for k, v in parsed["baseline"].items() if str(k).isdigit()}}
            except (TypeError, ValueError):
                logger.warning("Ignoring an unreadable leaderboard season in the database")
        if EXTRA_KEY_SEASON_HIST not in self._dirty and res[4].get("result"):
            try:
                parsed = json.loads(res[4]["result"])
                if isinstance(parsed, list):
                    self.history = [h for h in parsed if isinstance(h, dict) and "label" in h][-24:]
            except (TypeError, ValueError):
                logger.warning("Ignoring an unreadable season history in the database")
        self.fav = {int(u): k for u, k in _flat_pairs(res[5].get("result")) if str(u).isdigit() and k in GAMBLIN_GAMES}
        self.color = {int(u): k for u, k in _flat_pairs(res[6].get("result")) if str(u).isdigit() and k in PROFILE_COLORS}
        self.opts = {}
        for u, raw in _flat_pairs(res[8].get("result")):
            clean = _clean_profile_opts(raw) if str(u).isdigit() else None
            if clean:
                self.opts[int(u)] = clean
        if EXTRA_KEY_PACKS not in self._dirty and res[7].get("result"):
            try:
                parsed = json.loads(res[7]["result"])
                if isinstance(parsed, dict) and isinstance(parsed.get("bought"), dict):
                    self.packs = {"day": str(parsed.get("day", "")), "bought": {str(k): int(v) for k, v in parsed["bought"].items()}}
            except (TypeError, ValueError):
                logger.warning("Ignoring unreadable bonus-pack data in the database")
        names = list(DEFAULT_REDEEM_CODES) + list(codes)
        used_res = await store.pipeline([["SMEMBERS", EXTRA_KEY_USED + n] for n in names])
        used: dict[str, set[int]] = {}
        for n, item in zip(names, used_res):
            if isinstance(item, dict) and "error" not in item:
                used[n] = {int(x) for x in (item.get("result") or []) if str(x).isdigit()}
            else:
                raise StoreError(f"Upstash refused the redeem-history load for {n}")
        for n, uids in self.used.items():              # keep anything redeemed in memory but not yet visible there
            used.setdefault(n, set()).update(uids)
        self.codes, self.limited, self.used = codes, limited, used
        if retire:
            try:
                await store.pipeline(retire)
            except StoreError:
                logger.warning("Couldn't delete retired entries from the database (they stay ignored).")
        await self._load_drops(store)
        await self._load_bonus_events(store)
        await self._load_surprise(store)
        await self._load_host(store)
        await self._load_meetings(store)
        await self._load_econ_and_quests(store)
        await self._load_buffs(store)
        self.ready = True

    async def _load_econ_and_quests(self, store) -> None:
        """The economy ledger and quest progress. Old days / old weeks are deleted so the database stays small."""
        day = _day_info()[0]
        cutoff = _days_ago(day, ECON_KEEP_DAYS)
        loaded: dict[str, int] = {}
        stale: list[list] = []
        for field_name, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_ECON)):
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            parts = str(field_name).split("|")
            if parts[0] == "d" and len(parts) == 4 and parts[1] < cutoff:
                stale.append(["HDEL", EXTRA_KEY_ECON, field_name])
            elif _econ_field_ok(str(field_name)):
                loaded[str(field_name)] = value
        for field_name, n in self._econ_pending.items():
            loaded[field_name] = loaded.get(field_name, 0) + n
        self.econ = loaded
        week, prev_week = _week_id(day), _week_id(_days_ago(day, 7))
        quests: dict[int, dict] = {}
        for uid, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_QUESTS)):
            rec = _clean_quest_record(raw)
            if not str(uid).isdigit():
                continue
            if rec is None or rec.get("w") not in (week, prev_week) and rec.get("d") != day:
                stale.append(["HDEL", EXTRA_KEY_QUESTS, uid])
            else:
                quests[int(uid)] = rec
        for uid, rec in self.quests.items():                              # progress made in memory before this load finished wins
            quests[uid] = rec
        self.quests = quests
        if stale:
            try:
                await store.pipeline(stale[:500])
            except StoreError:
                logger.warning("Couldn't delete old economy/quest entries from the database (they stay ignored).")

    async def _pipe(self, cmds: list[list]) -> None:
        """Run commands in one round trip and raise StoreError if ANY of them failed (the pipeline reports errors per command)."""
        for item in await self.store.pipeline(cmds):
            if not isinstance(item, dict) or "error" in item:
                raise StoreError(f"Upstash refused a command: {str(item)[:160]}")

    # ---- economy ledger ----------------------------------------------------------------------
    def econ_add(self, flow: str, cat: str, n: int) -> None:
        """Count points created ('in') or removed ('out') under a category. Memory first; saved with HINCRBY at the next flush.
        It is only bookkeeping, so it can never raise into the spin, bet or purchase that called it."""
        try:
            self._econ_add(flow, cat, n)
        except Exception:
            logger.exception("economy ledger bookkeeping failed (ignored)")

    def _econ_add(self, flow: str, cat: str, n: int) -> None:
        n = int(n)
        if n <= 0 or cat not in (ECON_IN if flow == "in" else ECON_OUT):
            return
        day = _day_info()[0]
        for field_name in (f"a|{flow}|{cat}", f"d|{day}|{flow}|{cat}"):
            self.econ[field_name] = self.econ.get(field_name, 0) + n
            self._econ_pending[field_name] = self._econ_pending.get(field_name, 0) + n
        if "since" not in self.econ:
            self.econ["since"] = int(time.time())
            self._econ_since_new = True

    async def econ_mark_week(self, code: int) -> None:
        """Remember the week (year*100 + ISO week) the weekly economy report was last handled for."""
        self.econ["wk"] = code
        err = await self._hp_cmd("HSET", EXTRA_KEY_ECON, "wk", str(code))
        if err:
            logger.warning("Couldn't save the weekly-report marker: %s", err)

    def econ_sum(self, flow: str, cat: str, days: list[str] | None = None) -> int:
        """All-time total (days=None) or the total over the given days."""
        if days is None:
            return self.econ.get(f"a|{flow}|{cat}", 0)
        return sum(self.econ.get(f"d|{d}|{flow}|{cat}", 0) for d in days)

    async def _flush_econ_and_quests(self) -> None:
        store = self.store
        if store is None:
            return
        if self._econ_pending or self._econ_since_new:
            sent = dict(self._econ_pending)
            cmds = [["HINCRBY", EXTRA_KEY_ECON, f, str(n)] for f, n in sent.items()]
            if self._econ_since_new:
                cmds.append(["HSETNX", EXTRA_KEY_ECON, "since", str(self.econ["since"])])
            try:
                await self._pipe(cmds)
                for f, n in sent.items():
                    left = self._econ_pending.get(f, 0) - n
                    if left > 0:
                        self._econ_pending[f] = left
                    else:
                        self._econ_pending.pop(f, None)
                self._econ_since_new = False
            except StoreError as exc:
                logger.warning("Couldn't save the economy ledger (it stays in memory and is retried): %s", exc)
        for uid in list(self._quest_dirty):
            await self._save_quest(uid)

    async def _save_quest(self, uid: int) -> bool:
        store = self.store
        if store is None:
            return True
        rec = self.quests.get(uid)
        try:
            if rec:
                await store._cmd("HSET", EXTRA_KEY_QUESTS, str(uid), json.dumps(rec, separators=(",", ":")))
            else:
                await store._cmd("HDEL", EXTRA_KEY_QUESTS, str(uid))
            self._quest_dirty.discard(uid)
            return True
        except StoreError as exc:
            logger.warning("Couldn't save quest progress of %s (retried at the next save): %s", uid, exc)
            return False

    # ---- quests ----------------------------------------------------------------------------
    def _quest_rec(self, uid: int, day: str) -> dict:
        week = _week_id(day)
        rec = self.quests.setdefault(uid, {})
        if rec.get("d") != day:
            rec["d"], rec["dp"], rec["dc"] = day, {}, []
            rec.pop("db", None)
        if rec.get("w") != week:
            rec["w"], rec["wp"], rec["wc"] = week, {}, []
            rec.pop("wb", None)
        return rec

    def quest_progress(self, uid: int, event: str, n: int = 1, kind: str | None = None) -> None:
        """Count an action towards today's and this week's quests (events are listed above QUEST_DAILY_BASE). Quests are only a bonus
        on top of the game, so this can never raise into the spin, bet, purchase or payment that called it."""
        try:
            self._quest_progress(uid, event, n, kind)
        except Exception:
            logger.exception("quest bookkeeping failed (ignored)")

    def _quest_progress(self, uid: int, event: str, n: int, kind: str | None) -> None:
        if n <= 0:
            return
        day = _day_info()[0]
        rec = None
        for scope, quests in (("d", _daily_quests(day)), ("w", _weekly_quests(day))):
            for q in quests:
                if q["event"] != event and not (kind and q["event"] == f"{event}:{kind}"):
                    continue
                rec = rec if rec is not None else self._quest_rec(uid, day)
                prog = rec[scope + "p"]
                cur = prog.get(q["id"], 0)
                if cur < q["goal"]:
                    prog[q["id"]] = min(q["goal"], cur + n)
                    self._quest_dirty.add(uid)
        if rec is not None and QUEST_AUTO_CLAIM and self.ready and POINTS.ready and not frozen_block(uid):
            total, lines = self._quest_pay(uid)
            if total:
                self.quest_news.setdefault(uid, []).extend([(total, line) if i == 0 else (0, line) for i, line in enumerate(lines)])
                if len(rec.get("wc") or []) >= HOST_TOKEN_QUEST_NEED:
                    self._spawn_token_bonus(uid)

    def _spawn_token_bonus(self, uid: int) -> None:
        try:
            task = asyncio.get_running_loop().create_task(self.tok_quest_bonus(uid))
        except RuntimeError:
            return
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

    def quest_news_text(self, uid: int) -> str:
        """Tell (once) what was paid automatically."""
        news = self.quest_news.pop(uid, [])
        if not news:
            return ""
        return f"📜 **Quests done: +{pfmt(sum(n for n, _ in news))}**, paid automatically\n" + "\n".join(line for _, line in news)[:1500]

    def quest_status(self, uid: int) -> dict:
        """Everything /quest shows: for each scope the quests with progress, claimed flags and the all-done bonus."""
        day = _day_info()[0]
        rec = self._quest_rec(uid, day) if uid in self.quests else {"dp": {}, "dc": [], "wp": {}, "wc": []}
        out = {}
        for scope, quests, bonus in (("d", _daily_quests(day), _qr(QUEST_DAILY_BONUS)), ("w", _weekly_quests(day), _qr(QUEST_WEEKLY_BONUS))):
            prog, claimed = rec.get(scope + "p", {}), rec.get(scope + "c", [])
            rows = [dict(q, progress=min(q["goal"], prog.get(q["id"], 0)), claimed=q["id"] in claimed) for q in quests]
            out[scope] = {"rows": rows, "bonus": bonus, "bonus_claimed": bool(rec.get(scope + "b")),
                          "all_claimed": bool(rows) and all(r["claimed"] for r in rows)}
        return out

    async def quest_claim(self, uid: int) -> tuple[int, list[str]]:
        """Pay every finished, unclaimed quest (and the all-done bonus of a scope). The check and the payment have no awaits
        in between, so a double press can't pay twice. Returns (points, lines)."""
        rec = self._quest_rec(uid, _day_info()[0])
        total, lines = self._quest_pay(uid)
        if total:
            await self._save_quest(uid)
        if len(rec.get("wc") or []) >= HOST_TOKEN_QUEST_NEED and await self.tok_quest_bonus(uid):       # claimed enough weekly quests: one more token
            lines.append(f"{HOST_TOKEN_EMOJI} **+1 {HOST_TOKEN_NAME}** — host your own game with `/host`!")
        return total, lines

    def _quest_pay(self, uid: int) -> tuple[int, list[str]]:
        """Mark and pay everything that is ready. No awaits."""
        day = _day_info()[0]
        rec = self._quest_rec(uid, day)
        total, lines = 0, []
        for scope, quests, bonus, label in (("d", _daily_quests(day), _qr(QUEST_DAILY_BONUS), "daily"), ("w", _weekly_quests(day), _qr(QUEST_WEEKLY_BONUS), "weekly")):
            prog, claimed = rec[scope + "p"], rec[scope + "c"]
            for q in quests:
                if prog.get(q["id"], 0) >= q["goal"] and q["id"] not in claimed:
                    claimed.append(q["id"])
                    total += q["reward"]
                    lines.append(f"✅ {q['text']} · **+{q['reward']:,}**")
            if quests and all(q["id"] in claimed for q in quests) and not rec.get(scope + "b"):
                rec[scope + "b"] = 1
                total += bonus
                lines.append(f"🏆 All {label} quests done · **+{bonus:,}**")
        if total:
            POINTS.add_balance(uid, total)
            self.econ_add("in", "quests", total)
            self._quest_dirty.add(uid)
        return total, lines

    async def _load_bonus_events(self, store) -> None:
        for event_id, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_BONUS)):
            event = _clean_bonus_event(raw)
            if event is None:
                logger.warning("Ignoring an unreadable bonus event %r in the database", event_id)
            else:
                self.bonus_events[str(event_id)] = event

    # ---- bonus events (see "🎉 BONUS EVENTS" below) ----------------------------------------------
    def event_bonus(self, kind: str) -> int:
        """The extra amount of one kind (daily / slots / lottery) that running events add right now (an expired event adds nothing)."""
        now = time.time()
        return sum(e["b"].get(kind, 0) for e in self.bonus_events.values() if _bonus_running(e, now))

    def event_names(self, kind: str) -> list[str]:
        now = time.time()
        return [e["n"] for e in self.bonus_events.values() if e["b"].get(kind) and _bonus_running(e, now)]

    async def bonus_create(self, event_id: str, event: dict) -> str | None:
        async with self._lock:
            if self.store is not None:
                try:
                    await self.store._cmd("HSET", EXTRA_KEY_BONUS, event_id, json.dumps(event, separators=(",", ":")))
                except StoreError as exc:
                    return f"I couldn't save that to the database ({exc}). The bonus was not started."
            self.bonus_events[event_id] = event
        return None

    # ---- backup / restore of everything in the extras (see _full_backup) --------------------------
    def backup_data(self) -> dict:
        return {
            "codes": {c: dict(v) for c, v in self.codes.items()},
            "used": {c: sorted(u) for c, u in self.used.items() if u},
            "limited": {i: dict(v) for i, v in self.limited.items()},
            "daily_games": json.loads(json.dumps(self.daily)),
            "season": json.loads(json.dumps(self.season)),
            "history": json.loads(json.dumps(self.history)),
            "fav": {str(u): k for u, k in self.fav.items()},
            "color": {str(u): k for u, k in self.color.items()},
            "opts": {str(u): dict(v) for u, v in self.opts.items()},
            "packs": json.loads(json.dumps(self.packs)),
            "bonus_events": {i: dict(e) for i, e in self.bonus_events.items()},
            "drops": {i: dict(d, claimed=sorted(self.drop_claimed.get(i, ()))) for i, d in self.drops.items()},
            "meetings": json.loads(json.dumps(self.meetings)),
            "host": {"tokens": {str(u): dict(r) for u, r in self.tokens.items()}, "queue": json.loads(json.dumps(self.hosts)), "meta": json.loads(json.dumps(self.host_meta))},
            "surprise": {"givers": {str(u): dict(v) for u, v in self.sg_givers.items()}, "event": json.loads(json.dumps(self.surprise)) if self.surprise else None},
            "quests": {str(u): json.loads(json.dumps(r)) for u, r in self.quests.items()},
            "econ": dict(self.econ),
            "buffs": {str(u): json.loads(json.dumps(r)) for u, r in self.buffs.items()},
        }

    async def restore_data(self, data: dict) -> dict[str, int]:
        """Apply the (validated) extras of a backup. Codes, limited items, profile options, quests, running drops and bonus events
        are ADDED or overwritten (nothing newer is deleted); the season, its history, today's game schedule and today's slot packs
        are REPLACED; economy counters only ever go UP. Returns counts."""
        counts: dict[str, int] = {}
        cmds: list[list] = []
        now = time.time()
        async with self._lock:
            for code, entry in (data.get("codes") or {}).items():
                if code not in DEFAULT_REDEEM_CODES:
                    self.codes[code] = entry
                    cmds.append(["HSET", EXTRA_KEY_CODES, code, json.dumps(entry, separators=(",", ":"))])
            counts["codes"] = len(data.get("codes") or {})
            for code, uids in (data.get("used") or {}).items():
                self.used.setdefault(code, set()).update(uids)
                for i in range(0, len(uids), 500):
                    cmds.append(["SADD", EXTRA_KEY_USED + code, *[str(u) for u in uids[i:i + 500]]])
            for item_id, entry in (data.get("limited") or {}).items():
                self.limited[item_id] = entry
                cmds.append(["HSET", EXTRA_KEY_LIMITED, item_id, json.dumps(entry, separators=(",", ":"))])
            counts["limited items"] = len(data.get("limited") or {})
            for field_name, key, mem in (("fav", EXTRA_KEY_FAV, self.fav), ("color", EXTRA_KEY_COLOR, self.color)):
                for uid_s, value in (data.get(field_name) or {}).items():
                    mem[int(uid_s)] = value
                    cmds.append(["HSET", key, uid_s, value])
            for uid_s, value in (data.get("opts") or {}).items():
                self.opts[int(uid_s)] = value
                cmds.append(["HSET", EXTRA_KEY_OPTS, uid_s, json.dumps(value, separators=(",", ":"))])
            counts["profiles"] = len(set(data.get("fav") or {}) | set(data.get("color") or {}) | set(data.get("opts") or {}))
            for uid_s, rec in (data.get("quests") or {}).items():
                self.quests[int(uid_s)] = rec
                cmds.append(["HSET", EXTRA_KEY_QUESTS, uid_s, json.dumps(rec, separators=(",", ":"))])
                self._quest_dirty.discard(int(uid_s))
            counts["quest records"] = len(data.get("quests") or {})
            for event_id, event in (data.get("bonus_events") or {}).items():
                if event_id not in self.bonus_events and (event["end"] == 0 or event["end"] > now):       # only events that are still running
                    self.bonus_events[event_id] = event
                    cmds.append(["HSET", EXTRA_KEY_BONUS, event_id, json.dumps(event, separators=(",", ":"))])
                    counts["bonus events"] = counts.get("bonus events", 0) + 1
            for drop_id, drop in (data.get("drops") or {}).items():
                claimed = set(drop.pop("claimed", []))
                if drop["end"] > now:                                                                      # a drop that already ended stays ended
                    if drop_id not in self.drops:
                        self.drops[drop_id] = drop
                        cmds.append(["HSET", EXTRA_KEY_DROPS, drop_id, json.dumps(drop, separators=(",", ":"))])
                        counts["present drops"] = counts.get("present drops", 0) + 1
                    self.drop_claimed.setdefault(drop_id, set()).update(claimed)
                    for i in range(0, len(claimed), 500):
                        cmds.append(["SADD", EXTRA_KEY_DROP_CLAIMED + drop_id, *[str(u) for u in sorted(claimed)[i:i + 500]]])
            for mid, meeting in (data.get("meetings") or {}).items():                                    # a meeting is restored only if it is still going to happen
                if mid not in self.meetings and meeting["end"] > now:
                    self.meetings[mid] = meeting
                    cmds.append(["HSET", EXTRA_KEY_MEETINGS, f"m:{mid}", json.dumps(meeting, separators=(",", ":"))])
                    counts["meetings"] = counts.get("meetings", 0) + 1
            hp = data.get("host") or {}
            for uid_s, rec in (hp.get("tokens") or {}).items():                                       # tokens: a bought one is never lost; spent free ones stay spent
                uid = int(uid_s)
                mine = self.tokens.get(uid)
                if mine is None:
                    self.tokens[uid] = rec
                elif rec["p"] > mine["p"] or rec.get("h", 0) > mine.get("h", 0):
                    mine["p"], mine["h"] = max(mine["p"], rec["p"]), max(mine.get("h", 0), rec.get("h", 0))
                    if rec["w"] == mine["w"]:
                        mine["hw"] = max(mine.get("hw", 0), rec.get("hw", 0))
                else:
                    continue
                cmds.append(["HSET", EXTRA_KEY_HOST, f"t:{uid}", json.dumps(self.tokens[uid], separators=(",", ":"))])
                counts["game tokens"] = counts.get("game tokens", 0) + 1
            for hid, entry in (hp.get("queue") or {}).items():
                if hid not in self.hosts and entry["ts"] > now - HOST_LATE_SECONDS:
                    self.hosts[hid] = entry
                    cmds.append(["HSET", EXTRA_KEY_HOST, f"q:{hid}", json.dumps(entry, separators=(",", ":"))])
                    counts["hosted games waiting"] = counts.get("hosted games waiting", 0) + 1
            meta = hp.get("meta")
            if isinstance(meta, dict):
                self.host_meta["last"] = max(self.host_meta["last"], meta["last"])
                for day, n in meta["days"].items():
                    self.host_meta["days"][day] = max(self.host_meta["days"].get(day, 0), n)
                cmds.append(["HSET", EXTRA_KEY_HOST, "meta", json.dumps(self.host_meta, separators=(",", ":"))])
            sg = data.get("surprise") or {}
            for uid_s, info in (sg.get("givers") or {}).items():                                       # people allowed to use ?surprise are added, never removed
                if int(uid_s) not in self.sg_givers:
                    self.sg_givers[int(uid_s)] = info
                    cmds.append(["HSET", EXTRA_KEY_SURPRISE, f"g:{uid_s}", json.dumps(info, separators=(",", ":"))])
                    counts["surprise givers"] = counts.get("surprise givers", 0) + 1
            ev = sg.get("event")
            if ev and self.surprise is None and (ev["phase"] == "scheduled" or ev["hard"] > now):                  # only one that is still going, and only if none is
                self.surprise = ev
                cmds.append(["HSET", EXTRA_KEY_SURPRISE, "event", json.dumps(ev, separators=(",", ":"))])
                counts["surprise event"] = 1
            for uid_s, rec in (data.get("buffs") or {}).items():                                         # only players with no record now: a used potion never comes back
                if int(uid_s) not in self.buffs:
                    self.buffs[int(uid_s)] = rec
                    cmds.append(["HSET", EXTRA_KEY_BUFFS, uid_s, json.dumps(rec, separators=(",", ":"))])
                    counts["potion records"] = counts.get("potion records", 0) + 1
            for field_name, value in (data.get("econ") or {}).items():
                new = max(self.econ.get(field_name, 0), value)
                if new != self.econ.get(field_name, 0) or field_name not in self.econ:
                    self.econ[field_name] = new
                    self._econ_pending.pop(field_name, None)                                               # the absolute value below already includes it
                    cmds.append(["HSET", EXTRA_KEY_ECON, field_name, str(new)])
            counts["economy counters"] = len(data.get("econ") or {})
            self._econ_since_new = False if "since" in self.econ else self._econ_since_new
        if self.store is not None:
            for i in range(0, len(cmds), 200):
                await self._pipe(cmds[i:i + 200])
        for key, mem_name, value in ((EXTRA_KEY_SEASON, "season", data.get("season")), (EXTRA_KEY_SEASON_HIST, "history", data.get("history")),
                                     (EXTRA_KEY_DAILYG, "daily", data.get("daily_games")), (EXTRA_KEY_PACKS, "packs", data.get("packs"))):
            if value is not None:
                setattr(self, mem_name, value)
                await self.save_key(key, json.dumps(value, separators=(",", ":")))
                counts[{"season": "season", "history": "past seasons", "daily": "daily game schedule", "packs": "slot pack counters"}[mem_name]] = len(value) if isinstance(value, list) else 1
        return {k: v for k, v in counts.items() if v}

    async def bonus_finish(self, event_id: str) -> dict | None:
        async with self._lock:
            event = self.bonus_events.pop(event_id, None)
            if event is None:
                return None
            if self.store is not None:
                try:
                    await self.store._cmd("HDEL", EXTRA_KEY_BONUS, event_id)
                except StoreError:
                    logger.warning("Couldn't delete bonus event %s from the database (it is stopped anyway).", event_id)
            return dict(event, id=event_id)

    # ---- 🐾 Game tokens and hosted games (see "🐾 HOST" below) ---------------------------------------------
    async def _load_host(self, store) -> None:
        tokens, queue, meta = {}, {}, None
        for field_name, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_HOST)):
            field_name = str(field_name)
            if field_name.startswith("t:") and field_name[2:].isdigit():
                if (rec := _clean_hp_tok(raw)) is not None:
                    tokens[int(field_name[2:])] = rec
            elif field_name.startswith("q:"):
                if (entry := _clean_hp_entry(raw)) is not None:
                    queue[field_name[2:]] = entry
            elif field_name == "meta":
                meta = _clean_hp_meta(raw)
        self.tokens.update(tokens)
        for hid, entry in queue.items():
            self.hosts.setdefault(hid, entry)
        if meta:
            self.host_meta = meta

    async def _load_meetings(self, store) -> None:
        for field_name, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_MEETINGS)):
            field_name = str(field_name)
            if field_name.startswith("m:"):
                if (m := _clean_meeting(raw)) is not None:
                    self.meetings.setdefault(m["id"], m)
                else:
                    logger.warning("Ignoring an unreadable meeting in the database")

    async def mt_put(self, m: dict) -> str | None:
        err = await self._hp_cmd("HSET", EXTRA_KEY_MEETINGS, f"m:{m['id']}", json.dumps(m, separators=(",", ":")))
        if not err:
            self.meetings[m["id"]] = m
        return err

    async def mt_drop(self, code: str) -> None:
        self.meetings.pop(code, None)
        err = await self._hp_cmd("HDEL", EXTRA_KEY_MEETINGS, f"m:{code}")
        if err:
            logger.warning("Couldn't delete a finished meeting from the database: %s", err)

    async def _hp_cmd(self, *args) -> str | None:
        if self.store is None:
            return None
        try:
            await self.store._cmd(*args)
        except StoreError as exc:
            return str(exc)
        return None

    def tok_counts(self, uid: int) -> tuple[int, int]:
        """(free tokens left this week, bought tokens). Free ones come back every ISO week and do not pile up; bought ones never expire."""
        r = self.tokens.get(uid)
        if r is None:
            return HOST_TOKEN_FREE, 0
        return (r["f"] if r["w"] == _week_id(_day_info()[0]) else HOST_TOKEN_FREE), r["p"]

    def _tok_edit(self, uid: int) -> dict:
        wk = _week_id(_day_info()[0])
        r = self.tokens.get(uid)
        if r is None or r["w"] != wk:
            r = {"w": wk, "f": HOST_TOKEN_FREE, "q": 0, "p": r["p"] if r else 0, "h": r["h"] if r else 0, "hw": 0}     # a new week: free token back, hosted-this-week back to 0
            self.tokens[uid] = r
        return r

    async def _tok_save(self, uid: int) -> str | None:
        return await self._hp_cmd("HSET", EXTRA_KEY_HOST, f"t:{uid}", json.dumps(self.tokens[uid], separators=(",", ":")))

    async def tok_spend(self, uid: int) -> tuple[str, str] | None:
        """Takes one token (a free one first, since it expires on Sunday). Returns (source, week), None when there is none.
        Raises StoreError when it could not be saved (then nothing was taken)."""
        async with self._hp_lock:
            free, paid = self.tok_counts(uid)
            if free <= 0 and paid <= 0:
                return None
            r = self._tok_edit(uid)
            src = "free" if r["f"] > 0 else "paid"
            r["f" if src == "free" else "p"] -= 1
            err = await self._tok_save(uid)
            if err:
                r["f" if src == "free" else "p"] += 1
                raise StoreError(err)
            return src, r["w"]

    async def tok_refund(self, uid: int, src: str, week: str) -> None:
        """Gives a token back (a cancelled booking). A free one only counts in the week it was taken; later it becomes a bought one."""
        async with self._hp_lock:
            r = self._tok_edit(uid)
            if src == "free" and week == r["w"]:
                r["f"] += 1
            else:
                r["p"] += 1
            err = await self._tok_save(uid)
            if err:
                logger.warning("Couldn't save a refunded game token: %s", err)

    async def tok_add_paid(self, uid: int, n: int = 1) -> None:
        async with self._hp_lock:
            r = self._tok_edit(uid)
            r["p"] += n
            err = await self._tok_save(uid)
            if err:
                r["p"] -= n
                raise StoreError(err)

    async def tok_quest_bonus(self, uid: int) -> bool:
        """The one extra free token of a week (for claiming weekly quests). False when it was already given."""
        async with self._hp_lock:
            r = self._tok_edit(uid)
            if r["q"]:
                return False
            r["q"], r["f"] = 1, r["f"] + 1
            err = await self._tok_save(uid)
            if err:
                r["q"], r["f"] = 0, r["f"] - 1
                logger.warning("Couldn't save the weekly game token: %s", err)
                return False
            return True

    async def host_count(self, uid: int) -> None:
        """A player's hosted game started: count it (all time and this week)."""
        async with self._hp_lock:
            r = self._tok_edit(uid)
            r["h"] += 1
            r["hw"] += 1
            err = await self._tok_save(uid)
            if err:
                logger.warning("Couldn't save a hosted-games counter: %s", err)

    def hosted_total(self, uid: int) -> int:
        r = self.tokens.get(uid)
        return r["h"] if r else 0

    def top_host_week(self) -> tuple[int, int] | None:
        """(user id, games) of whoever hosted the most games this ISO week, None if nobody did. Ties: the lowest user id."""
        wk = _week_id(_day_info()[0])
        best = [(-r["hw"], uid) for uid, r in self.tokens.items() if r["w"] == wk and r["hw"] > 0]
        return (min(best)[1], -min(best)[0]) if best else None

    async def host_put(self, entry: dict) -> str | None:
        err = await self._hp_cmd("HSET", EXTRA_KEY_HOST, f"q:{entry['id']}", json.dumps(entry, separators=(",", ":")))
        if not err:
            self.hosts[entry["id"]] = entry
        return err

    async def host_drop(self, hid: str) -> None:
        self.hosts.pop(hid, None)
        err = await self._hp_cmd("HDEL", EXTRA_KEY_HOST, f"q:{hid}")
        if err:
            logger.warning("Couldn't delete a hosted-game booking from the database: %s", err)

    async def host_meta_save(self) -> None:
        days = self.host_meta["days"]
        for old in sorted(days)[:-10]:
            days.pop(old, None)
        err = await self._hp_cmd("HSET", EXTRA_KEY_HOST, "meta", json.dumps(self.host_meta, separators=(",", ":")))
        if err:
            logger.warning("Couldn't save the hosted-game counters: %s", err)

    # ---- 🎅 Surprise (see "🎅 SURPRISE" below) ------------------------------------------------------
    async def _load_surprise(self, store) -> None:
        """People allowed to use ?surprise, and the one surprise that was waiting or running before a restart."""
        givers: dict[int, dict] = {}
        event = None
        for field_name, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_SURPRISE)):
            field_name = str(field_name)
            if field_name.startswith("g:") and field_name[2:].isdigit():
                try:
                    d = json.loads(raw)
                    givers[int(field_name[2:])] = {"by": int(d.get("by") or 0), "t": int(d.get("t") or 0)}
                except (TypeError, ValueError, AttributeError):
                    givers[int(field_name[2:])] = {"by": 0, "t": 0}
            elif field_name == "event":
                event = _clean_surprise(raw)
                if event is None:
                    logger.warning("Ignoring an unreadable surprise event in the database")
        self.sg_givers.update(givers)
        if event is not None and self.surprise is None:
            self.surprise = event

    async def sg_save(self, ev: dict) -> str | None:
        """Save the surprise (all of it, it is small). Returns an error text, or None when saved."""
        if self.store is not None:
            try:
                await self.store._cmd("HSET", EXTRA_KEY_SURPRISE, "event", json.dumps(ev, separators=(",", ":")))
            except StoreError as exc:
                return f"I couldn't save the surprise to the database ({exc})."
        self.surprise = ev
        return None

    async def sg_clear(self) -> None:
        """The surprise is over (or cancelled): forget it, which also ends the points blackout."""
        self.surprise = None
        if self.store is not None:
            try:
                await self.store._cmd("HDEL", EXTRA_KEY_SURPRISE, "event")
            except StoreError:
                logger.warning("Couldn't delete the finished surprise from the database (it is over anyway).")

    async def sg_set_giver(self, uid: int, by: int, allowed: bool) -> str | None:
        async with self._sg_lock:
            if self.store is not None:
                try:
                    if allowed:
                        await self.store._cmd("HSET", EXTRA_KEY_SURPRISE, f"g:{uid}", json.dumps({"by": by, "t": int(time.time())}, separators=(",", ":")))
                    else:
                        await self.store._cmd("HDEL", EXTRA_KEY_SURPRISE, f"g:{uid}")
                except StoreError as exc:
                    return f"I couldn't save that to the database ({exc})."
            if allowed:
                self.sg_givers[uid] = {"by": by, "t": int(time.time())}
            else:
                self.sg_givers.pop(uid, None)
        return None

    def surprise_blackout(self) -> bool:
        """True while a find-the-giver surprise is running: other people's points are hidden. A hard time limit (saved with the
        event) means a crash can never leave them hidden for good."""
        ev = self.surprise
        return bool(ev and ev.get("find") and ev.get("phase") in ("live", "revealing") and time.time() < ev.get("hard", 0))

    async def sg_vote(self, eid: str, voter: int, target: int) -> str:
        """ok | over | no (not allowed to vote) | used | error. One vote each; a vote is saved before it counts."""
        async with self._sg_lock:
            ev = self.surprise
            if ev is None or ev["id"] != eid or ev["phase"] != "live" or not ev.get("open", True) or time.time() >= ev["end"]:
                return "over"
            if voter not in ev["voters"]:
                return "no"
            if str(voter) in ev["votes"]:
                return "used"
            ev["votes"][str(voter)] = target
            err = await self.sg_save(ev)
            if err:
                ev["votes"].pop(str(voter), None)
                return "error"
            return "ok"

    async def _load_drops(self, store) -> None:
        """Running Present Drops survive a restart: the timer is started again from the saved end time."""
        res = await store._cmd("HGETALL", EXTRA_KEY_DROPS)
        drops: dict[str, dict] = {}
        for drop_id, raw in _flat_pairs(res):
            try:
                d = json.loads(raw)
                drops[str(drop_id)] = {"g": int(d["g"]), "ch": int(d["ch"]), "msg": int(d["msg"]), "amt": int(d["amt"]), "end": int(d["end"]),
                                       "theme": str(d.get("theme") or "gift"), "text": str(d.get("text") or "")[:300], "by": int(d.get("by") or 0)}
            except (KeyError, TypeError, ValueError):
                logger.warning("Ignoring an unreadable Present Drop %r in the database", drop_id)
        claimed: dict[str, set[int]] = {}
        if drops:
            got = await store.pipeline([["SMEMBERS", EXTRA_KEY_DROP_CLAIMED + d] for d in drops])
            for drop_id, item in zip(drops, got):
                claimed[drop_id] = {int(x) for x in (item.get("result") or []) if str(x).isdigit()} if isinstance(item, dict) else set()
        for drop_id, uids in self.drop_claimed.items():             # keep claims made in memory that are not visible there yet
            claimed.setdefault(drop_id, set()).update(uids)
        self.drops.update(drops)
        self.drop_claimed = claimed

    # ---- Present Drops (see "🎁 PRESENT DROP" below) ---------------------------------------------
    async def drop_create(self, drop_id: str, drop: dict) -> str | None:
        async with self._drop_lock:
            if self.store is not None:
                try:
                    await self.store._cmd("HSET", EXTRA_KEY_DROPS, drop_id, json.dumps(drop, separators=(",", ":")))
                except StoreError as exc:
                    return f"I couldn't save that drop to the database ({exc}). It was not started."
            self.drops[drop_id] = drop
            self.drop_claimed[drop_id] = set()
        return None

    async def drop_claim(self, drop_id: str, uid: int) -> tuple[str, dict]:
        """(status, drop): ok | over | used | error. One claim per person, enforced by the database (SADD only succeeds once)."""
        async with self._drop_lock:
            drop = self.drops.get(drop_id)
            if drop is None or time.time() >= drop["end"]:
                return "over", {}
            claimed = self.drop_claimed.setdefault(drop_id, set())
            if uid in claimed:
                return "used", drop
            if self.store is not None:
                try:
                    added = await self.store._cmd("SADD", EXTRA_KEY_DROP_CLAIMED + drop_id, str(uid))
                except StoreError as exc:
                    logger.warning("Present Drop %s claim by %s failed to record: %s", drop_id, uid, exc)
                    return "error", {}
                if int(added) == 0:
                    claimed.add(uid)
                    return "used", drop
            claimed.add(uid)
            POINTS.add_balance(uid, drop["amt"])
            self.econ_add("in", "drops", drop["amt"])
            return "ok", drop

    async def drop_finish(self, drop_id: str) -> dict | None:
        """Close a drop for good and wipe it from the database. Returns the drop plus how many people grabbed it."""
        async with self._drop_lock:
            drop = self.drops.pop(drop_id, None)
            if drop is None:
                return None
            count = len(self.drop_claimed.pop(drop_id, set()))
            if self.store is not None:
                try:
                    await self.store.pipeline([["HDEL", EXTRA_KEY_DROPS, drop_id], ["DEL", EXTRA_KEY_DROP_CLAIMED + drop_id]])
                except StoreError:
                    logger.warning("Couldn't delete Present Drop %s from the database (it is closed anyway).", drop_id)
            return dict(drop, id=drop_id, count=count)

    async def run(self) -> None:
        """Load once (retrying until Upstash answers). Started once, from setup_hook."""
        while not self.ready:
            try:
                await self.hydrate()
                logger.info("Extras loaded: %d custom redeem codes, %d limited listings, season %r, daily schedule for %s.",
                            len(self.codes), len(self.limited), self.season_label(), self.daily.get("day", "-"))
            except Exception as exc:                      # StoreError, or anything odd in the stored data: never let this task die
                logger.warning("Extras not loaded yet (%s) -- retrying in 60s", exc)
                await asyncio.sleep(60)

    def start(self) -> None:
        if self.store is None:
            self.ready = True
            logger.warning("No Upstash configured: redeem codes, the limited shop, seasons and the daily schedule are memory-only.")
            return
        self._task = asyncio.create_task(self.run())
        _background_tasks.add(self._task)
        self._task.add_done_callback(_background_tasks.discard)

    # ---- generic persistence -----------------------------------------------------------------
    async def save_key(self, key: str, value: str) -> bool:
        """SET a key now; if Upstash is unreachable keep it queued (flush() retries) and return False."""
        store = self.store
        if store is None:
            return True
        self._dirty[key] = value
        try:
            await store._cmd("SET", key, value)
        except StoreError as exc:
            logger.warning("Couldn't save %s yet (%s) -- will retry.", key, exc)
            return False
        if self._dirty.get(key) == value:
            self._dirty.pop(key, None)
        return True

    async def flush(self) -> None:
        for key, value in list(self._dirty.items()):
            await self.save_key(key, value)
        await self._flush_econ_and_quests()
        await self._flush_buffs()

    async def _load_buffs(self, store) -> None:
        loaded = {}
        for uid, raw in _flat_pairs(await store._cmd("HGETALL", EXTRA_KEY_BUFFS)):
            if str(uid).isdigit() and (rec := _clean_buff(raw)) is not None:
                loaded[int(uid)] = rec
        loaded.update({u: r for u, r in self.buffs.items() if u in self._buff_dirty})
        self.buffs = loaded

    async def _flush_buffs(self) -> None:
        store = self.store
        if store is None:
            return
        for uid in list(self._buff_dirty):
            value = json.dumps(self.buffs[uid], separators=(",", ":"))
            try:
                await store._cmd("HSET", EXTRA_KEY_BUFFS, str(uid), value)
            except StoreError as exc:
                logger.warning("Couldn't save potions of %s (retried at the next save): %s", uid, exc)
                continue
            if json.dumps(self.buffs[uid], separators=(",", ":")) == value:
                self._buff_dirty.discard(uid)

    async def _refresh_codes(self) -> None:
        store = self.store
        if store is None:
            return
        res = await store._cmd("HGETALL", EXTRA_KEY_CODES)
        codes = {}
        for code, raw in _flat_pairs(res):
            clean = self._clean_code(raw)
            if clean and code not in DEFAULT_REDEEM_CODES:
                codes[code] = clean
        self.codes = codes

    async def _refresh_limited(self) -> None:
        store = self.store
        if store is None:
            return
        res = await store._cmd("HGETALL", EXTRA_KEY_LIMITED)
        limited = {}
        for item_id, raw in _flat_pairs(res):
            clean = self._clean_limited(raw)
            if clean and item_id in CATALOG:
                limited[item_id] = clean
        self.limited = limited

    async def set_fav(self, uid: int, kind: str | None) -> str | None:
        """Save (or clear, with None = automatic) someone's favourite game. Returns an error text or None."""
        async with self._lock:
            if self.store is not None:
                try:
                    if kind is None:
                        await self.store._cmd("HDEL", EXTRA_KEY_FAV, str(uid))
                    else:
                        await self.store._cmd("HSET", EXTRA_KEY_FAV, str(uid), kind)
                except StoreError as exc:
                    return f"I couldn't save that right now ({exc}). Nothing changed."
            if kind is None:
                self.fav.pop(uid, None)
            else:
                self.fav[uid] = kind
        return None

    async def set_color(self, uid: int, key: str | None) -> str | None:
        """Save (or clear, with None = default) the /inspect card colour. Returns an error text or None."""
        async with self._lock:
            if self.store is not None:
                try:
                    if key is None:
                        await self.store._cmd("HDEL", EXTRA_KEY_COLOR, str(uid))
                    else:
                        await self.store._cmd("HSET", EXTRA_KEY_COLOR, str(uid), key)
                except StoreError as exc:
                    return f"I couldn't save that right now ({exc}). Nothing changed."
            if key is None:
                self.color.pop(uid, None)
            else:
                self.color[uid] = key
        return None

    async def set_opts(self, uid: int, **changes) -> str | None:
        """Change /customize options (bio / hide / av). A value of None (or empty) puts that option back to its default.
        Saved at once. Returns an error text or None."""
        async with self._lock:
            new = dict(self.opts.get(uid, {}))
            for key, value in changes.items():
                if value in (None, "", []):
                    new.pop(key, None)
                else:
                    new[key] = value
            new = _clean_profile_opts(new) or {}
            if self.store is not None:
                try:
                    if new:
                        await self.store._cmd("HSET", EXTRA_KEY_OPTS, str(uid), json.dumps(new, separators=(",", ":")))
                    else:
                        await self.store._cmd("HDEL", EXTRA_KEY_OPTS, str(uid))
                except StoreError as exc:
                    return f"I couldn't save that right now ({exc}). Nothing changed."
            if new:
                self.opts[uid] = new
            else:
                self.opts.pop(uid, None)
        return None

    def set_bought(self, uid: int, day: str, total: int) -> None:
        """Record how many bonus spins this person has bought today. Memory now; saved with the next autosave
        (together with the balance change that paid for it, so the two can't drift apart)."""
        if self.packs.get("day") != day:
            self.packs = {"day": day, "bought": {}}
        self.packs["bought"][str(uid)] = total
        self._dirty[EXTRA_KEY_PACKS] = json.dumps(self.packs, separators=(",", ":"))

    # ---- redeem codes ---------------------------------------------------------------------------
    async def add_code(self, code: str, rewards: list[str], expires: int, by: int) -> str | None:
        """Create a custom code. Returns an error text, or None on success. All-or-nothing."""
        async with self._lock:
            if code in DEFAULT_REDEEM_CODES or code in self.codes:
                return f"`{code}` already exists."
            entry = {"rewards": rewards, "expires": expires, "by": by, "created": int(time.time())}
            if self.store is None:
                self.codes[code] = entry
            else:
                try:
                    created = await self.store._cmd("HSETNX", EXTRA_KEY_CODES, code, json.dumps(entry, separators=(",", ":")))
                    if int(created) == 0:
                        await self._refresh_codes()
                        return f"`{code}` already exists."
                    await self._refresh_codes()                       # re-read: the cache now matches the database
                except StoreError as exc:
                    return f"I couldn't save that to the database ({exc}). Nothing was created."
            self.used.setdefault(code, set())
        return None

    async def remove_code(self, code: str) -> str | None:
        async with self._lock:
            if code in DEFAULT_REDEEM_CODES:
                return f"`{code}` is a permanent default code and can't be removed."
            if code not in self.codes:
                return f"There's no custom code called `{code}`."
            if self.store is None:
                self.codes.pop(code, None)
            else:
                try:
                    await self.store.pipeline([["HDEL", EXTRA_KEY_CODES, code], ["DEL", EXTRA_KEY_USED + code]])
                    await self._refresh_codes()
                except StoreError as exc:
                    return f"I couldn't delete that from the database ({exc}). Nothing was removed."
            self.used.pop(code, None)
        return None

    async def redeem(self, uid: int, raw_code: str) -> tuple[str, dict]:
        """Returns (status, info). status: ok | invalid | expired | used | error. One redeem per person per
        code, guaranteed by the database (SADD only succeeds once), not just by the in-memory copy."""
        code = (raw_code or "").strip().upper()
        async with self._lock:
            entry = self.all_codes().get(code)
            if entry is None:
                return "invalid", {}
            if entry["expires"] and time.time() >= entry["expires"]:
                return "expired", {"code": code}
            if uid in self.used.get(code, ()):
                return "used", {"code": code}
            if self.store is not None:
                try:
                    added = await self.store._cmd("SADD", EXTRA_KEY_USED + code, str(uid))
                except StoreError as exc:
                    logger.warning("Redeem of %s by %s failed to record: %s", code, uid, exc)
                    return "error", {"code": code}
                if int(added) == 0:                                    # another Milo instance already recorded it
                    self.used.setdefault(code, set()).add(uid)
                    return "used", {"code": code}
            self.used.setdefault(code, set()).add(uid)
            lines = []
            for tok in entry["rewards"]:
                p = parse_reward(tok)
                if p is None:
                    continue
                if p[0] == "yarns":
                    POINTS.add_balance(uid, int(p[1]))
                    self.econ_add("in", "codes", int(p[1]))
                    lines.append(f"+{pfmt(int(p[1]))}")
                else:
                    item = str(p[1])
                    if POINTS.owns(uid, item):
                        lines.append(f"{item_name(item)} *(you already had this)*")
                    else:
                        POINTS.grant_item(uid, item, equip=False)
                        lines.append(f"{item_name(item)} — {SHOP_CATEGORIES[CATALOG[item]['cat']][1]}")
            return "ok", {"code": code, "lines": lines}

    # ---- limited shop ------------------------------------------------------------------------------
    async def limited_add(self, item_id: str, price: int, start: int, end: int, by: int) -> str | None:
        async with self._lock:
            if item_id in self.limited:
                return f"`{item_id}` is already in the limited shop. Use `?limitedshop price` / `time` to change it."
            entry = {"price": price, "start": start, "end": end, "by": by}
            if self.store is None:
                self.limited[item_id] = entry
                return None
            try:
                created = await self.store._cmd("HSETNX", EXTRA_KEY_LIMITED, item_id, json.dumps(entry, separators=(",", ":")))
                await self._refresh_limited()
            except StoreError as exc:
                return f"I couldn't save that to the database ({exc}). Nothing was changed."
            if int(created) == 0:
                return f"`{item_id}` is already in the limited shop."
        return None

    async def limited_update(self, item_id: str, **changes) -> str | None:
        async with self._lock:
            cur = self.limited.get(item_id)
            if cur is None:
                return f"`{item_id}` isn't in the limited shop."
            entry = dict(cur, **changes)
            if self.store is None:
                self.limited[item_id] = entry
                return None
            try:
                await self.store._cmd("HSET", EXTRA_KEY_LIMITED, item_id, json.dumps(entry, separators=(",", ":")))
                await self._refresh_limited()
            except StoreError as exc:
                return f"I couldn't save that to the database ({exc}). Nothing was changed."
        return None

    async def limited_remove(self, item_id: str) -> str | None:
        async with self._lock:
            if item_id not in self.limited:
                return f"`{item_id}` isn't in the limited shop."
            if self.store is None:
                self.limited.pop(item_id, None)
                return None
            try:
                await self.store._cmd("HDEL", EXTRA_KEY_LIMITED, item_id)
                await self._refresh_limited()
            except StoreError as exc:
                return f"I couldn't update the database ({exc}). Nothing was changed."
        return None

    # ---- leaderboard seasons -----------------------------------------------------------------------
    def season_label(self) -> str:
        name, num = self.season.get("name", ""), self.season.get("num", SEASON_DEFAULT_NUM)
        return f"{name} · {num}" if name else num

    def season_earned(self, uid: int) -> int:
        """What this person has earned THIS season (lifetime earned minus what they had when it started)."""
        return max(0, POINTS.earned.get(uid, 0) - int(self.season.get("baseline", {}).get(str(uid), 0)))

    def season_board(self) -> list[tuple[int, int]]:
        board = [(u, self.season_earned(u)) for u in POINTS.earned]
        board = [(u, e) for u, e in board if e >= LEADERBOARD_MIN_POINTS]
        return sorted(board, key=lambda t: (-t[1], t[0]))

    async def reset_season(self, name: str, num: str) -> tuple[bool, str, dict]:
        """Archive the current season and start a new one. Balances, lifetime earned and stats are NOT touched."""
        async with self._lock:
            now = int(time.time())
            top = [[u, e] for u, e in self.season_board()[:25]]
            old = {"label": self.season_label(), "name": self.season.get("name", ""), "num": self.season.get("num", SEASON_DEFAULT_NUM),
                   "started": int(self.season.get("started") or 0), "ended": now, "top": top, "players": len(self.season_board())}
            new_season = {"name": name, "num": num, "started": now,
                          "baseline": {str(u): e for u, e in POINTS.earned.items() if e > 0}}
            new_hist = (self.history + [old])[-24:]
            store = self.store
            if store is not None:
                try:
                    res = await store.pipeline([
                        ["SET", EXTRA_KEY_SEASON, json.dumps(new_season, separators=(",", ":"))],
                        ["SET", EXTRA_KEY_SEASON_HIST, json.dumps(new_hist, separators=(",", ":"))],
                    ])
                    if any((not isinstance(r, dict)) or "error" in r for r in res):
                        raise StoreError("Upstash rejected the write")
                except StoreError as exc:
                    return False, f"I couldn't save the new season to the database ({exc}). Nothing was changed.", old
            self.season, self.history = new_season, new_hist
            return True, "ok", old

    # ---- the daily Gamblin schedule ----------------------------------------------------------------
    async def ensure_daily(self) -> bool:
        """Make sure there is a schedule for today (in DAILY_GAMES_TZ). Safe to call from anywhere, any number of
        times: it only ever generates one per day, and a restart re-uses the saved one. Returns True if one exists."""
        if not self.ready:
            return False
        async with self._daily_lock:
            today = _games_day()
            if self.daily.get("day") == today:
                return True
            self.daily = _build_daily_schedule(today, time.time(), bag=self.daily.get("bag"))
            await self.save_key(EXTRA_KEY_DAILYG, json.dumps(self.daily, separators=(",", ":")))
            logger.info("Daily Gamblin schedule for %s: %s", today,
                        ", ".join(f"{_games_hhmm(g['ts'])} {g['kind']}" for g in self.daily["games"]) or "(none left today)")
            return True

    async def save_daily(self) -> None:
        await self.save_key(EXTRA_KEY_DAILYG, json.dumps(self.daily, separators=(",", ":")))


EXTRAS = ExtraData()


# ---- /slots (single spin) ----------------------------------------------------------------
def _render_spin(style: str, reels: list[str], headline: str, spin_line: str, footer: str,
                 color: discord.Color, won: bool) -> discord.Embed:
    r0, r1, r2 = reels
    milo_pic = _milo_emoji_url()
    if style == "slots_neon":
        sign = "★  H I G H   S C O R E  ★" if won else "◉  I N S E R T   C O I N  ◉"
        cabinet = (f"┏━━━━━━━━━━━━━━┓\n┃ ░▒▓ NEON ▓▒░ ┃\n┣━━━━┳━━━━┳━━━━┫\n┃ {r0} ┃ {r1} ┃ {r2} ┃\n┗━━━━┻━━━━┻━━━━┛")
        e = discord.Embed(title="N E O N   A R C A D E",
                          description=f"```\n{cabinet}\n```\n**{sign}**\n\n{headline}\n{spin_line}",
                          color=_rgb(0, 240, 255) if won else _rgb(255, 43, 214))
    elif style == "slots_royal":
        cabinet = (f"╔══════════════╗\n║ ROYAL CASINO ║\n╠════╦════╦════╣\n║ {r0} ║ {r1} ║ {r2} ║\n╚════╩════╩════╝")
        crown = "♛ THE HOUSE BOWS TO YOU ♛" if won else "♚ THE HOUSE KEEPS THE CROWN ♚"
        e = discord.Embed(title="♛  Royal Casino  ♛",
                          description=f"```\n{cabinet}\n```\n**{crown}**\n\n{headline}\n{spin_line}",
                          color=_rgb(255, 200, 0) if won else _rgb(120, 20, 40))
    elif style == "slots_cosmic":
        sky_top = "· ˚ ✦ · ˚ ⋆ · ✧ · ˚ ✦ · ˚ ⋆ ·"
        sky_bot = "· ✧ ˚ · ⋆ ✦ · ˚ · ✧ ˚ · ⋆ ✦ ·"
        story = "*Milo's tail lights up the whole nebula!*" if won else "*Milo drifts past a sleepy comet…*"
        e = discord.Embed(title="✦ Cosmic Milo ✦",
                          description=f"{sky_top}\n{MILO_EMOJI}  **⟦ {r0} ⟧ ⟦ {r1} ⟧ ⟦ {r2} ⟧**  {MILO_EMOJI}\n{sky_bot}\n{story}\n\n{headline}\n{spin_line}",
                          color=_rgb(150, 80, 255) if won else _rgb(60, 40, 120))
        if milo_pic:
            e.set_thumbnail(url=milo_pic)
    elif style == "slots_christmas":
        cabinet = f"┌────┬────┬────┐\n│ {r0} │ {r1} │ {r2} │\n└────┴────┴────┘"
        story = "*Ho ho ho — the elves are cheering!*" if won else "*Santa is still checking his list…*"
        e = discord.Embed(title="❄  Christmas Slots  ❄",
                          description=f"`❄ · ˚ ❄ · ˚ ❄ · ˚ ❄ · ˚ ❄`\n```\n{cabinet}\n```\n{story}\n\n{headline}\n{spin_line}",
                          color=_rgb(30, 150, 70) if won else _rgb(190, 30, 50))
    elif style == "slots_newyear":
        cabinet = f"╔════╦════╦════╗\n║ {r0} ║ {r1} ║ {r2} ║\n╚════╩════╩════╝"
        story = "*Fireworks over the whole table!*" if won else "*Counting down to the next spin…*"
        e = discord.Embed(title="✦  Happy New Year · 2027  ✦",
                          description=f"`✦ ˚  2  0  2  7  ˚ ✦`\n```\n{cabinet}\n```\n{story}\n\n{headline}\n{spin_line}",
                          color=_rgb(255, 200, 60) if won else _rgb(25, 35, 90))
    else:
        e = discord.Embed(title="🎰 Slots", description=f"**[ {' | '.join(reels)} ]**\n{headline}\n{spin_line}", color=color)
    e.set_footer(text=footer)
    return e


# ---- /slots (spin all) -------------------------------------------------------------------
def _spin_mark(sp: dict) -> str:
    """Pity wins are always called out, in every design."""
    if sp["pity"] == "soft":
        return f" 🍀 pity win (Milo felt bad after {SLOTS_PITY_AT - 1} misses)"
    if sp["pity"] == "jackpot":
        return f" 🎯 {SLOTS_JACKPOT_PITY_AT}-spin guarantee"
    return ""


def _u16(text: str) -> int:
    """Length the way Discord counts it for limits: emoji outside the basic plane (🍒 🎰 ✅ ...) count as TWO characters."""
    return len(text.encode("utf-16-le")) // 2


def _embed_units(e: discord.Embed) -> int:
    total = _u16(e.title or "") + _u16(e.description or "") + _u16(e.footer.text or "") + _u16(e.author.name or "")
    return total + sum(_u16(f.name) + _u16(f.value) for f in e.fields)


def _clip_lines(lines: list[str], limit: int) -> list[str]:
    """Keep whole lines while they fit in `limit` units (a safety net: the paging below should already keep every page small)."""
    out, used = [], 0
    for i, line in enumerate(lines):
        if used + _u16(line) + 1 > limit:
            out.append(f"… +{len(lines) - i} more")
            break
        out.append(line)
        used += _u16(line) + 1
    return out


def _render_batch(style: str, spins: list[dict], result: str, footer: str,
                  page: tuple[int, int, int] | None = None, all_spins: list[dict] | None = None, highlights: str = "") -> discord.Embed:
    """One 'spin all' result message in the player's design. `page` = (this page, pages, total spins) when a big batch is split over
    several messages; only the LAST page carries the totals ('Result') and the highlights (every win, with its spin number)."""
    idx, pages, total_n = page if page else (1, 1, len(spins))
    multi, final = pages > 1, idx == pages
    src = all_spins if (final and all_spins) else spins                    # the last page shows the totals of the whole batch
    total = sum(sp["payout"] for sp in src)
    wins = [sp for sp in src if sp["payout"]]
    n = len(spins)
    big = any(sp["payout"] >= SLOT_PAYOUTS[SLOT_JACKPOT] for sp in src)
    span = f"spins {spins[0]['n']}–{spins[-1]['n']} of {total_n}"
    if style == "quick_receipt":
        rows = _clip_lines([f"#{sp['n']:02d}  {' '.join(sp['reels'])}" + (f"  +{sp['payout']}" if sp["payout"] else "") + (" *" if sp["pity"] else "")
                            for sp in spins], 3200)
        head = f"═══ MILO SLOTS {idx}/{pages} ═══" if multi else "═══ MILO SLOTS ═══"
        tail = (f"──────────────────\nSPINS {len(src)}   WINS {len(wins)}\nTOTAL +{total}\n═══════════════════" if final
                else "───── continued ─────")
        body = head + "\n" + "\n".join(rows) + "\n" + tail
        if any(sp["pity"] for sp in spins):
            body += "\n* = pity win"
        e = discord.Embed(title="🧾 Milo Slots receipt" + (f" ({idx}/{pages})" if multi else ""), description=f"```\n{body}\n```", color=_rgb(235, 232, 210))
    elif style == "quick_score":
        rows = _clip_lines([f"{'🟩' if sp['payout'] else '⬛'} `{sp['n']:>2}` {' '.join(sp['reels'])}"
                            + (f" **+{sp['payout']}**" if sp["payout"] else "") + _spin_mark(sp) for sp in spins], 3600)
        e = discord.Embed(title=f"📊 Scoreboard — {span if multi else f'{n} spins'}", description="\n".join(rows), color=_rgb(0, 200, 150))
    elif style == "quick_christmas":
        rows = _clip_lines([f"{'🎁' if sp['payout'] else '🎄'} `{sp['n']:>2}` {' '.join(sp['reels'])}"
                            + (f" ❄️ **+{sp['payout']}**" if sp["payout"] else "") + _spin_mark(sp) for sp in spins], 3600)
        e = discord.Embed(title=f"🎁 Wrapping Paper — {span if multi else f'{n} spins'}", description="\n".join(rows), color=_rgb(200, 30, 45))
    elif style == "quick_newyear":
        rows = _clip_lines([f"{'🎆' if sp['payout'] else '🕛'} `{sp['n']:>2}` {' '.join(sp['reels'])}"
                            + (f" ✨ **+{sp['payout']}**" if sp["payout"] else "") + _spin_mark(sp) for sp in spins], 3600)
        e = discord.Embed(title=f"🎇 Midnight Countdown — {span if multi else f'{n} spins'}", description="\n".join(rows), color=_rgb(40, 50, 120))
    elif style == "quick_galaxy":
        cells = [(f"✨[{''.join(sp['reels'])}]✨" if sp["payout"] else f"[{''.join(sp['reels'])}]") + ("🍀" if sp["pity"] == "soft" else "🎯" if sp["pity"] == "jackpot" else "")
                 for sp in spins]
        rows = _clip_lines([f"`{spins[i]['n']:02d}-{spins[min(i + 3, n) - 1]['n']:02d}` " + "  ".join(cells[i:i + 3]) for i in range(0, n, 3)], 3600)
        e = discord.Embed(title=f"🌌 Galaxy spin — {span if multi else f'{n} spins'}", description="\n".join(rows), color=_rgb(120, 60, 220))
    else:
        rows = _clip_lines([f"**{sp['n']}.** {' '.join(sp['reels'])}" + (f"  ✅ **+{sp['payout']}**" if sp["payout"] else "") + _spin_mark(sp) for sp in spins], 3600)
        e = discord.Embed(title=f"🎰 Slots — {span if multi else f'{n} spins at once'}", description="\n".join(rows),
                          color=discord.Color.gold() if big else (discord.Color.green() if wins else discord.Color.dark_grey()))
    if final:
        e.add_field(name="Result", value=result, inline=False)
        if highlights:
            e.add_field(name="Highlights", value=highlights[:1024], inline=False)
        e.set_footer(text=footer)
    else:
        e.set_footer(text=f"Page {idx}/{pages} · the rest of your spins are in the next message")
    return e


# ---- /daily -------------------------------------------------------------------------------
def _daily_numbers(streak: int) -> dict:
    """Everything a daily card needs to show, worked out in one place."""
    bonus_in = 7 - (streak % 7)                       # days until the next weekly bonus day (7 when today IS one)
    return {"reward": _daily_reward(streak), "tomorrow": _daily_reward(streak + 1),
            "bonus_in": bonus_in, "bonus_day": streak + bonus_in, "today_is_bonus": streak % 7 == 0}


def _daily_fields(e: discord.Embed, streak: int) -> None:
    n = _daily_numbers(streak)
    e.add_field(name="Streak", value=f"**{streak}** day{'s' if streak != 1 else ''}")
    e.add_field(name="Tomorrow", value=f"**+{pfmt(n['tomorrow'])}**")
    if n["today_is_bonus"]:
        milestone = f"Weekly bonus claimed\n(+{DAILY_WEEK_BONUS} included today)"
    elif n["bonus_in"] == 1:
        milestone = f"**+{DAILY_WEEK_BONUS}** bonus tomorrow\n(day {n['bonus_day']})"
    else:
        milestone = f"**+{DAILY_WEEK_BONUS}** bonus on day {n['bonus_day']}\n(in {n['bonus_in']} days)"
    e.add_field(name="Next milestone", value=milestone)


def _render_daily(style: str, mention: str, reward: int, streak: int, lost: bool, old_streak: int,
                  restored_fee: int, footer: str) -> discord.Embed:
    day_in_week = ((streak - 1) % 7) + 1
    bar = "▰" * day_in_week + "▱" * (7 - day_in_week)
    notes = []
    if restored_fee:
        notes.append(f"Streak restored for {pamt(restored_fee)} — back to **{old_streak}** days, and today makes **{streak}**.")
    elif lost:
        notes.append(f"Your {old_streak}-day streak ended — fresh start.")
    note = ("\n*" + " ".join(notes) + "*") if notes else ""
    if style == "daily_sunrise":                      # the visual reference: kept as it was
        sbar = "🟧" * day_in_week + "⬜" * (7 - day_in_week) + f"  day {day_in_week}/7"
        streak_line = f"🔥 Streak: **{streak}** day{'s' if streak != 1 else ''}" + (f" *(your {old_streak}-day streak ended — fresh start!)*" if lost and not restored_fee else "")
        if restored_fee:
            streak_line += f" *(restored for {pamt(restored_fee)})*"
        e = discord.Embed(title="🌅 Good morning!", description=f"{mention} claimed **+{pfmt(reward)}**\n{sbar}\n{streak_line}", color=_rgb(255, 150, 60))
        n = _daily_numbers(streak)
        e.add_field(name="Tomorrow", value=f"**+{pfmt(n['tomorrow'])}**")
        e.add_field(name="Next milestone", value=(f"Weekly bonus claimed (+{DAILY_WEEK_BONUS})" if n["today_is_bonus"] else
                                                  f"**+{DAILY_WEEK_BONUS}** on day {n['bonus_day']} · in {n['bonus_in']} day{'s' if n['bonus_in'] != 1 else ''}"))
        e.set_footer(text=footer)
        return e
    if style == "daily_treasure":
        e = discord.Embed(title="🪙 Daily Treasure", color=_rgb(255, 200, 0),
                          description=f"{mention} opened the chest\n## +{pfmt(reward)}\n`{bar}`  day {day_in_week} of 7{note}")
    elif style == "daily_gift":
        e = discord.Embed(title="Milo's Gift Box", color=_rgb(255, 120, 190),
                          description=f"{MILO_EMOJI} {mention} unwrapped today's box\n## +{pfmt(reward)}{note}")
        pic = _milo_emoji_url()
        if pic:
            e.set_thumbnail(url=pic)
    elif style == "daily_christmas":
        e = discord.Embed(title="❄  Christmas Morning", color=_rgb(196, 30, 58),
                          description=f"{mention} found a gift under the tree\n## +{pfmt(reward)}\n`{bar}`  day {day_in_week} of 7{note}\n*Season's greetings from Milo.*")
    elif style == "daily_newyear":
        e = discord.Embed(title="✦  Happy New Year · 2027", color=_rgb(255, 200, 60),
                          description=f"{mention} rang in the new year\n## +{pfmt(reward)}\n`✦ 2 0 2 7 ✦`  `{bar}`{note}")
    else:
        e = discord.Embed(title="Daily reward", color=discord.Color.green(),
                          description=f"{mention} claimed today's reward\n## +{pfmt(reward)}{note}")
    _daily_fields(e, streak)
    e.set_footer(text=footer)
    return e


# ---- Gamblin win card ------------------------------------------------------------------------
def _render_win_card(style: str, uid: int, game: str, net: int, best_win: int, record: bool, games: int) -> discord.Embed:
    """The card Milo posts for the biggest win of a Gamblin game. The three bought designs show the win big,
    plus the winner's best win ever, games played and a personal-best flag; the default is a one-liner."""
    who = f"<@{uid}>"

    def stats(e: discord.Embed, best_label: str = "Best win ever", games_label: str = "Games played") -> discord.Embed:
        e.add_field(name=best_label, value=f"**+{best_win:,}**")
        e.add_field(name=games_label, value=f"**{games:,}**")
        if record:
            e.add_field(name="Record", value="**New personal best!**")
        return e

    if style == "win_champion":
        e = discord.Embed(title="👑  C H A M P I O N  👑", color=_rgb(255, 200, 0),
                          description=f"`━━━━━━━━━  🏆  ━━━━━━━━━`\n{who} takes the crown in **{game}**\n\n## +{pfmt(net)}\n`━━━━━━━━━━━━━━━━━━━━━━━`")
        stats(e)
        e.set_footer(text="Milo salutes you 🐾")
    elif style == "win_fireworks":
        e = discord.Embed(title="🎆  THE TABLE IS ON FIRE  🎆", color=_rgb(255, 90, 60),
                          description=f"`✦ ✧ ✦ ✧ ✦ ✧ ✦ ✧ ✦ ✧ ✦`\n🔥 {who} set **{game}** ablaze\n\n## +{pfmt(net)}\n`✧ ✦ ✧ ✦ ✧ ✦ ✧ ✦ ✧ ✦ ✧`")
        stats(e)
        e.set_footer(text="Somebody call the fire brigade 🧯")
    elif style == "win_christmas":
        e = discord.Embed(title="🎅  H O  H O  H O  🎅", color=_rgb(200, 30, 45),
                          description=f"`❄ ✦ ❄ ✦ ❄ ✦ ❄ ✦ ❄ ✦ ❄`\n🛷 Santa's sleigh stopped at {who} after **{game}**\n\n## +{pfmt(net)}\n`✦ ❄ ✦ ❄ ✦ ❄ ✦ ❄ ✦ ❄ ✦`")
        stats(e)
        e.set_footer(text="Merry Christmas from Milo 🎄")
    elif style == "win_newyear":
        e = discord.Embed(title="🎇  F I R E W O R K S   F I N A L E  🎇", color=_rgb(255, 200, 60),
                          description=f"`✦ ˚ 2 0 2 7 ˚ ✦ ˚ 2 0 2 7 ˚ ✦`\n🥂 {who} closed **{game}** with a bang\n\n## +{pfmt(net)}\n`˚ ✦ ˚ ✦ ˚ ✦ ˚ ✦ ˚ ✦ ˚ ✦ ˚`")
        stats(e)
        e.set_footer(text="Happy New Year from Milo 🎆")
    elif style == "win_legend":
        e = discord.Embed(title="✨  LEGENDARY WIN  ✨", color=_rgb(212, 175, 55),
                          description=f"```\n   ♛   L E G E N D   ♛\n```\n> {who} conquered **{game}**\n> \n> ## +{pfmt(net)}")
        stats(e)
        pic = _milo_emoji_url()
        if pic:
            e.set_thumbnail(url=pic)
        e.set_footer(text="Told in the tales of the table")
    else:
        e = discord.Embed(title=f"🏆 {game} — biggest win", description=f"{who} won the most this game: **+{pfmt(net)}**", color=discord.Color.gold())
    return e


# ---- 777 announcement ------------------------------------------------------------------------
def _render_jackpot(style: str, uid: int, payout: int, pity: str) -> tuple[str | None, discord.Embed | None]:
    """(plain text, embed) for a 777 in /slots. The default style is plain text; bought styles are embeds."""
    who = f"<@{uid}>"
    note = f"\n*The {SLOTS_JACKPOT_PITY_AT}-spin guarantee kicked in.*" if pity == "jackpot" else ""
    if style == "jp777_neon":
        e = discord.Embed(title="◤  NEON OVERLOAD  ◢", color=_rgb(0, 240, 255),
                          description=f"{who} just lit up the arcade\n```\n┃ 7️⃣ ┃ 7️⃣ ┃ 7️⃣ ┃\n```\n## +{pfmt(payout)}\n**★ NEW HIGH SCORE ★**{note}")
    elif style == "jp777_vault":
        e = discord.Embed(title="VAULT CRACKED", color=_rgb(120, 135, 150),
                          description=f"{who} found the combination\n```\n[ 7 ] [ 7 ] [ 7 ]\n  ── VAULT OPEN ──\n```\n## +{pfmt(payout)}{note}")
    elif style == "jp777_royal":
        e = discord.Embed(title="♛  ROYAL DECREE  ♛", color=_rgb(255, 200, 0),
                          description=f"*By order of the House, {who} is awarded*\n## +{pfmt(payout)}\n*for the triple seven — 7️⃣7️⃣7️⃣*{note}")
    elif style == "jp777_christmas":
        e = discord.Embed(title="🎄  HO HO 777  🎄", color=_rgb(0, 140, 70),
                          description=f"{who} found the best present under the tree\n```\n🎁 7️⃣ 🎁 7️⃣ 🎁 7️⃣ 🎁\n```\n## +{pfmt(payout)}\n*Santa checked his list twice.* 🎅{note}")
    elif style == "jp777_newyear":
        e = discord.Embed(title="🕛  MIDNIGHT 777  🕛", color=_rgb(255, 200, 60),
                          description=f"{who} struck twelve\n```\n✦ 7️⃣ ✦ 7️⃣ ✦ 7️⃣ ✦\n```\n## +{pfmt(payout)}\n*3… 2… 1… Happy New Year!* 🎆{note}")
    elif style == "jp777_cosmic":
        e = discord.Embed(title="✦  SUPERNOVA  ✦", color=_rgb(150, 80, 255),
                          description=f"`· ˚ ✦ · ⋆ · ✧ · ˚ ✦ ·`\n{who} hit **7️⃣7️⃣7️⃣** and a star exploded\n## +{pfmt(payout)}\n`· ✧ ˚ · ⋆ ✦ · ˚ · ✧ ·`\n*Milo watches from the nebula.*{note}")
        pic = _milo_emoji_url()
        if pic:
            e.set_thumbnail(url=pic)
    else:
        text = f"💥 **JACKPOT!** {who} just hit **7️⃣7️⃣7️⃣** in `/slots` and won **{pfmt(payout)}**"
        text += f" — the {SLOTS_JACKPOT_PITY_AT}-spin guarantee kicked in!" if pity == "jackpot" else ""
        return text + " 🎉", None
    return None, e


# ---- previews (free, sample data) -------------------------------------------------------------
def _profile_style_preview(uid: int, item_id: str) -> discord.Embed:
    """Sample for a Player tag (or an Inspect Card when there is no member to show)."""
    if item_id in CATALOG and CATALOG[item_id]["cat"] == "tag":
        tag = f"{CATALOG[item_id].get('emoji', '')} {CATALOG[item_id]['name']}".strip()
        e = discord.Embed(title="Your name", description=f"@you  ·  {tag}", color=discord.Color.blurple())
        e.add_field(name="Leaderboard", value=f"`#1` @you  ·  {tag}", inline=False)
    else:
        e = discord.Embed(title="Your name", description="@you\nSample card", color=discord.Color.blurple())
    e.set_footer(text="This is how it appears on your /inspect profile")
    return e


def _shop_preview(uid: int, style: str, target: discord.Member | discord.User | None = None) -> discord.Embed:
    """What this design looks like, using sample data (an Inspect Card shows your own profile). Nothing is spent or changed."""
    cat = CATALOG[style]["cat"] if style in CATALOG else None
    note = "👀 Demo — sample data, nothing was spent"
    if cat == "slots" or style == "classic_slots":
        reels = ["7️⃣"] * 3
        return _render_spin(style, reels, f"💥 **JACKPOT!!!** Triple 7️⃣ — **+{pfmt(100)}!**", "🆓 Free spin", note, discord.Color.gold(), True)
    if cat == "quick" or style == "classic_quick":
        spins = [{"n": i + 1, "reels": r, "payout": p, "pity": pt, "paid": False} for i, (r, p, pt) in enumerate([
            (["🍒", "🍋", "🍇"], 0, ""), (["⭐", "⭐", "🍉"], 0, ""), (["🍇", "🍇", "🍇"], 12, ""), (["🍋", "🍒", "🍋"], 0, ""),
            (["🍉", "🍋", "🍒"], 0, ""), (["⭐", "⭐", "⭐"], 25, ""), (["🍒", "🍒", "🍒"], 4, "soft"), (["🍇", "🍋", "🍉"], 0, ""), (["🍒", "⭐", "🍇"], 0, "")])]
        result = f"**3** wins · total **{pfmt(41)}** · best: spin 6 (+25)"
        return _render_batch(style, spins, result, note)
    if cat == "daily" or style == "classic_daily":
        return _render_daily(style, "@you", _daily_reward(5), 5, False, 0, 0, note)
    if cat == "jackpot" or style == "classic_jackpot":
        text, e = _render_jackpot(style, uid, 100, "")
        return e or discord.Embed(description=text, color=discord.Color.gold())
    if cat == "inspect" or style == "classic_inspect":
        if target is not None:                                          # your own real card in that design
            return _profile_embed(target, "classic" if style == "classic_inspect" else style)
        return _profile_style_preview(uid, style)
    if cat == "tag" or style == "classic_tag":
        return _profile_style_preview(uid, style)
    return _render_win_card(style, uid, "Roulette", 2400, 1800, True, 12)


_CLASSIC_PREVIEW = {"slots": "classic_slots", "quick": "classic_quick", "daily": "classic_daily", "win": "classic_win",
                    "jackpot": "classic_jackpot", "inspect": "classic_inspect", "tag": "classic_tag"}


def _price_plain(item_id: str) -> str:
    orig, final, _ = shop_price_info(item_id)
    return f"{pamt(final)} (was {orig:,})" if final < orig else pamt(final)


def _status_text(uid: int, item_id: str) -> str:
    if item_id == "classic":
        return "free"
    if style_of(uid, CATALOG[item_id]["cat"]) == item_id:
        return "✅ equipped"
    if POINTS.owns(uid, item_id):
        return "🔓 owned"
    return f"🔒 {_price_plain(item_id)}" if shop_available(item_id) else "not for sale"


def _cat_items(uid: int, cat: str) -> list[str]:
    """What shows up in a category for this person: everything on sale right now, plus anything they own."""
    owned = set(POINTS.shop_state(uid)["own"])
    return [i for i, v in CATALOG.items() if v["cat"] == cat and (shop_available(i) or i in owned)]


def _shop_home_embed(uid: int) -> discord.Embed:
    desc = (f"Change how Milo's messages look. Pick a category, **preview any design for free**, then buy it with your {PTS_NAME}.\n"
            f"Your balance: **{pfmt(POINTS.points(uid))}**")
    if SHOP_DISCOUNT_PCT:
        desc += f"\n**{SHOP_DISCOUNT_PCT}% off — {SHOP_DISCOUNT_REASON}**" + ("" if SHOP_DISCOUNT_ITEMS is None else " (selected items)")
    e = discord.Embed(title="🛍️ Milo Shop", description=desc, color=discord.Color.gold())
    owned = POINTS.shop_state(uid)["own"]
    for cat, (emoji, label, blurb) in SHOP_CATEGORIES.items():
        eq = style_of(uid, cat)
        name = _CAT_NONE_LABEL[cat] if eq == "classic" else CATALOG[eq]["name"]
        mine = sum(1 for i in owned if CATALOG[i]["cat"] == cat)
        e.add_field(name=f"{emoji} {label}", inline=False, value=f"{blurb}\nEquipped: **{name}** · you own {mine}")
    e.add_field(name="🧪 Buffs", inline=False, value="Potions for Gamblin games: lucky refunds and bigger wins.")
    free, paid = EXTRAS.tok_counts(uid)
    e.add_field(name="🧰 Misc", inline=False, value=f"{HOST_TOKEN_EMOJI} {HOST_TOKEN_NAME} — host your own Gamblin game · {pamt(HOST_TOKEN_PRICE)}\nYou have {free} free + {paid} bought")
    e.set_footer(text="Designs are cosmetic only. Potions are under Buffs.")
    return e


def _shop_cat_embed(uid: int, cat: str, sel: str | None) -> discord.Embed:
    emoji, label, blurb = SHOP_CATEGORIES[cat]
    e = discord.Embed(title=f"{emoji} {label}", description=f"{blurb}\nYour balance: **{pfmt(POINTS.points(uid))}**", color=discord.Color.gold())
    eq = style_of(uid, cat)
    for i in ["classic"] + _cat_items(uid, cat):
        if i == "classic":
            name, desc = _CAT_NONE_LABEL[cat], "The normal Milo look." if cat != "tag" else "Show nothing."
            if cat == "jackpot":
                desc = "Milo's standard 777 message."
        else:
            name, desc = item_name(i), CATALOG[i]["blurb"]
        status = "✅ equipped" if i == eq else _status_text(uid, i)
        if i != "classic" and not POINTS.owns(uid, i) and shop_available(i):
            orig, final, label_ = shop_price_info(i)
            status = f"🔒 {pamt(final)}"
            if final < orig:
                desc += f"\n~~{pamt(orig)}~~\n**{pamt(final)}** — {label_} Discount"
            lst = EXTRAS.limited.get(i)
            if lst and not CATALOG[i].get("listed"):
                desc += f"\n⏳ Limited time — ends <t:{lst['end']}:R>"
        e.add_field(name=f"{'▶ ' if i == sel else ''}{name} — {status}", value=desc, inline=False)
    e.set_footer(text="Pick a design below, press Preview to see it, then Buy / Equip.")
    return e


def _shop_buy_error(uid: int, item_id: str) -> str | None:
    if not POINTS.ready:
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/shop`")
    if blocked:
        return blocked
    if item_id not in CATALOG:
        return "That design doesn't exist anymore."
    if POINTS.owns(uid, item_id):
        return "You already own that one! Equip it from the shop."
    if not shop_available(item_id):
        return "That one isn't on sale right now."
    price = shop_price(item_id)
    if POINTS.points(uid) < price:
        return f"🛍️ **{CATALOG[item_id]['name']}** costs {pfmt(price)} and you have {pfmt(POINTS.points(uid))}. Keep grinding! 💪"
    return None


class ShopHomeView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        for cat, (emoji, label, _) in SHOP_CATEGORIES.items():
            b = discord.ui.Button(label=label[:40], emoji=emoji, style=discord.ButtonStyle.primary)
            b.callback = self._open(cat)
            self.add_item(b)
        buffs = discord.ui.Button(label="Buffs", emoji="🧪", style=discord.ButtonStyle.success)
        buffs.callback = self._buffs
        self.add_item(buffs)
        misc = discord.ui.Button(label="Misc", emoji="🧰", style=discord.ButtonStyle.primary)
        misc.callback = self._misc
        self.add_item(misc)

    async def _buffs(self, interaction: discord.Interaction) -> None:
        view = PotionView(self.owner_id)
        await interaction.response.edit_message(embed=view.current_embed(), view=view)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/shop` 🐾", ephemeral=True)
            return False
        return True

    async def _misc(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(embed=_shop_misc_embed(self.owner_id), view=ShopMiscView(self.owner_id))

    def _open(self, cat: str):
        async def callback(interaction: discord.Interaction) -> None:
            view = ShopCategoryView(self.owner_id, cat)
            await interaction.response.edit_message(embed=_shop_cat_embed(self.owner_id, cat, view.sel), view=view)
        return callback


class ShopCategoryView(discord.ui.View):
    def __init__(self, owner_id: int, cat: str, sel: str | None = None) -> None:
        super().__init__(timeout=300)
        self.owner_id, self.cat, self.sel = owner_id, cat, sel
        self.select = discord.ui.Select(placeholder="Pick a design…", options=self._options())
        self.select.callback = self._picked
        self.add_item(self.select)
        self.preview_btn = discord.ui.Button(label="Preview", emoji="👀", style=discord.ButtonStyle.secondary)
        self.preview_btn.callback = self._preview
        self.action_btn = discord.ui.Button(label="Pick a design", style=discord.ButtonStyle.success, disabled=True)
        self.action_btn.callback = self._action
        self.back_btn = discord.ui.Button(label="Back", emoji="↩️", style=discord.ButtonStyle.secondary)
        self.back_btn.callback = self._back
        for b in (self.preview_btn, self.action_btn, self.back_btn):
            self.add_item(b)
        self._sync()

    def _options(self) -> list[discord.SelectOption]:
        opts = [discord.SelectOption(label=_CAT_NONE_LABEL[self.cat], value="classic", description="Free", default=self.sel == "classic")]
        for i in _cat_items(self.owner_id, self.cat)[:24]:
            opts.append(discord.SelectOption(label=CATALOG[i]["name"][:100], value=i, default=self.sel == i,
                                             description=_status_text(self.owner_id, i)[:100]))
        return opts

    def _sync(self) -> None:
        for o in self.select.options:
            o.default = o.value == self.sel
        b, uid = self.action_btn, self.owner_id
        if self.sel is None:
            b.label, b.disabled, b.style = "Pick a design", True, discord.ButtonStyle.secondary
        elif style_of(uid, self.cat) == self.sel:
            b.label, b.disabled, b.style = "Equipped ✓", True, discord.ButtonStyle.secondary
        elif self.sel == "classic" and style_of(uid, self.cat) == "classic":
            b.label, b.disabled, b.style = "Equipped ✓", True, discord.ButtonStyle.secondary
        elif self.sel == "classic" or POINTS.owns(uid, self.sel):
            b.label, b.disabled, b.style = ("Unequip" if self.sel == "classic" else "Equip"), False, discord.ButtonStyle.success
        elif shop_available(self.sel):
            b.label, b.disabled, b.style = f"Buy · {pamt(shop_price(self.sel))}", False, discord.ButtonStyle.success
        else:
            b.label, b.disabled, b.style = "Not for sale", True, discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/shop` 🐾", ephemeral=True)
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction, content: str | None = None) -> None:
        self.select.options = self._options()
        self._sync()
        await interaction.response.edit_message(content=content, embed=_shop_cat_embed(self.owner_id, self.cat, self.sel), view=self)

    async def _picked(self, interaction: discord.Interaction) -> None:
        self.sel = self.select.values[0]
        await self._refresh(interaction)

    async def _preview(self, interaction: discord.Interaction) -> None:
        if self.sel is None:
            await interaction.response.send_message("Pick a design from the dropdown first.", ephemeral=True)
            return
        style = _CLASSIC_PREVIEW[self.cat] if self.sel == "classic" else self.sel
        label = _CAT_NONE_LABEL[self.cat] if self.sel == "classic" else CATALOG[self.sel]["name"]
        await interaction.response.send_message(f"👀 **{label}** — this is how it looks:",
                                                embed=_shop_preview(self.owner_id, style, interaction.user), ephemeral=True)

    async def _action(self, interaction: discord.Interaction) -> None:
        uid = self.owner_id
        if self.sel is None:
            return
        if self.sel == "classic":
            POINTS.equip(uid, self.cat, None)
            await self._refresh(interaction, f"✅ Back to: {_CAT_NONE_LABEL[self.cat]}.")
        elif POINTS.owns(uid, self.sel):
            if not POINTS.equip(uid, self.cat, self.sel):
                await interaction.response.send_message("You can't equip that.", ephemeral=True)
                return
            await self._refresh(interaction, f"✅ **{CATALOG[self.sel]['name']}** equipped.")
        else:
            err = _shop_buy_error(uid, self.sel)
            if err:
                await interaction.response.send_message(err, ephemeral=True)
                return
            orig, price, label_ = shop_price_info(self.sel)
            deal = f" (was ~~{orig:,}~~ — {label_} Discount)" if price < orig else ""
            await interaction.response.edit_message(
                content=(f"🛍️ Buy **{CATALOG[self.sel]['name']}** for **{pfmt(price)}**{deal}?\n"
                         f"You have {pfmt(POINTS.points(uid))}. It's yours forever and gets equipped right away."),
                embed=None, view=ShopConfirmView(uid, self.cat, self.sel))

    async def _back(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content=None, embed=_shop_home_embed(self.owner_id), view=ShopHomeView(self.owner_id))


class ShopConfirmView(discord.ui.View):
    def __init__(self, owner_id: int, cat: str, item_id: str) -> None:
        super().__init__(timeout=60)
        self.owner_id, self.cat, self.item_id, self.used = owner_id, cat, item_id, False
        try:
            self.confirm_btn.label = f"Buy ({pamt(shop_price(item_id))})"
        except KeyError:
            pass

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
        err = _shop_buy_error(self.owner_id, self.item_id)           # re-check: price, sale window, balance may have changed
        if err:
            back = ShopCategoryView(self.owner_id, self.cat, self.item_id)
            await interaction.response.edit_message(content=err, embed=_shop_cat_embed(self.owner_id, self.cat, self.item_id), view=back)
            return
        price = shop_price(self.item_id)                              # no awaits between the check above and the purchase below
        POINTS.buy_item(self.owner_id, self.item_id, price)
        name = CATALOG[self.item_id]["name"]
        back = ShopCategoryView(self.owner_id, self.cat, self.item_id)
        await interaction.response.edit_message(content=f"🎉 You bought **{name}** for {pfmt(price)} and it's equipped!",
                                                embed=_shop_cat_embed(self.owner_id, self.cat, self.item_id), view=back)
        await log_event(f"🛍️ `/shop` <@{self.owner_id}> bought **{name}** (`{self.item_id}`) for {price:,}")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        back = ShopCategoryView(self.owner_id, self.cat, self.item_id)
        await interaction.response.edit_message(content="Cancelled — nothing bought. 🐾", embed=_shop_cat_embed(self.owner_id, self.cat, self.item_id), view=back)


@bot.tree.command(name="shop", description=f"Buy designs, inspect cards, player tags and 777 styles with your {PTS_NAME} (preview first!).")
async def shop_slash(interaction: discord.Interaction):
    await _send_shop(interaction)


async def _send_shop(interaction: discord.Interaction) -> None:
    """The shop home screen (the /shop command, and the Shop button under /points)."""
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    await interaction.response.send_message(embed=_shop_home_embed(interaction.user.id), view=ShopHomeView(interaction.user.id), ephemeral=True)

