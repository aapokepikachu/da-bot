# Milo / backup_schedule.py: backup and restore, announce, scheduled Gamblin.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 💾 Backup / restore, 📢 announce, 🗓️ scheduled Gamblin
# ---------------------------------------------------------------------------
def _backup_file(title_day: str | None = None) -> discord.File:
    blob = json.dumps(_full_backup(), separators=(",", ":")).encode()
    return discord.File(io.BytesIO(blob), filename=f"milo-backup-{title_day or _day_info()[0]}.json")


async def post_backup(title: str) -> bool:
    """Post a backup file to the log channel. Returns False if there's nowhere to post."""
    if not LOG_CHANNEL_ID:
        return False

    async def send() -> None:
        channel = bot.get_channel(LOG_CHANNEL_ID) or await bot.fetch_channel(LOG_CHANNEL_ID)
        await channel.send(content=title, file=_backup_file(), allowed_mentions=discord.AllowedMentions.none())
    await _retry_discord(send, "the nightly backup")
    return True


_UID_RE = re.compile(r"^\d{1,20}$")
_DAILY_VAL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}:\d{1,5}$")


def _clean_bonus_event(raw) -> dict | None:
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        b = {k: int(v) for k, v in d["b"].items() if k in BONUS_KINDS and int(v) > 0}
        if not b:
            return None
        return {"n": str(d.get("n") or "Bonus event")[:40], "b": b, "end": int(d.get("end") or 0), "g": int(d.get("g") or 0),
                "ch": int(d.get("ch") or 0), "msg": int(d.get("msg") or 0), "by": int(d.get("by") or 0),
                "s": max(0, int(d.get("s") or 0)), "p": bool(d.get("p")), "sil": bool(d.get("sil"))}       # s = a scheduled start (0 = already running), p = ping, sil = no announcement
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _clean_drop(raw) -> dict | None:
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        claimed = [int(x) for x in d.get("claimed", []) if str(x).isdigit()][:50_000]
        return {"g": int(d["g"]), "ch": int(d["ch"]), "msg": int(d["msg"]), "amt": int(d["amt"]), "end": int(d["end"]),
                "theme": str(d.get("theme") or "gift")[:20], "text": str(d.get("text") or "")[:300], "by": int(d.get("by") or 0), "claimed": claimed}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _clean_meeting(raw) -> dict | None:
    """A saved meeting, checked field by field (also used for backups). None when it can't be trusted."""
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        status = str(d["status"])
        if status not in ("scheduled", "live"):
            return None
        ids = lambda key: [int(x) for x in (d.get(key) or []) if str(x).isdigit()][:60]
        m = {"id": str(d["id"])[:12], "g": int(d["g"]), "by": int(d["by"]), "title": str(d.get("title") or "Meeting")[:60], "start": int(d["start"]), "end": int(d["end"]),
             "room": int(d["room"]), "inv": ids("inv"), "acc": ids("acc"), "dec": ids("dec"), "joined": ids("joined"), "granted": ids("granted"),
             "max": max(2, min(25, int(d.get("max") or 10))), "salt": str(d["salt"])[:40], "hash": str(d["hash"])[:128], "status": status,
             "ch": int(d.get("ch") or 0), "msg": int(d.get("msg") or 0), "at": int(d.get("at") or 0),
             "warn": 1 if d.get("warn") else 0, "ext": max(0, min(10, int(d.get("ext") or 0)))}                  # warn = the "5 minutes left" notice was sent, ext = times extended
        if m["end"] <= m["start"] or m["by"] < 1 or m["room"] < 1 or not m["id"]:
            return None
        return m
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _clean_hp_tok(raw) -> dict | None:
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        return {"w": str(d["w"])[:10], "f": max(0, min(99, int(d.get("f") or 0))), "q": 1 if d.get("q") else 0, "p": max(0, min(9999, int(d.get("p") or 0))),
                "h": max(0, min(99999, int(d.get("h") or 0))), "hw": max(0, min(999, int(d.get("hw") or 0)))}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _clean_hp_entry(raw) -> dict | None:
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        if d["kind"] not in GAMBLIN_GAMES or int(d["by"]) < 1:
            return None
        return {"id": str(d["id"])[:20], "by": int(d["by"]), "kind": str(d["kind"]), "ts": int(d["ts"]), "at": int(d.get("at") or 0),
                "src": "paid" if d.get("src") == "paid" else "free", "wk": str(d.get("wk") or "")[:10], "tries": max(0, int(d.get("tries") or 0))}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _clean_hp_meta(raw) -> dict | None:
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        days = d.get("days") if isinstance(d.get("days"), dict) else {}
        return {"last": max(0, int(d.get("last") or 0)),
                "days": {str(k)[:10]: max(0, min(99, int(v))) for k, v in days.items() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(k))}}
    except (TypeError, ValueError, AttributeError):
        return None


def _clean_surprise(raw) -> dict | None:
    """A saved ?surprise event, checked field by field (also used for backups). None when it can't be trusted."""
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
        phase = str(d["phase"])
        if phase not in ("scheduled", "live", "revealing"):
            return None
        ids = lambda key: [int(x) for x in (d.get(key) or []) if str(x).isdigit()][:500]
        votes = d.get("votes") if isinstance(d.get("votes"), dict) else {}
        ev = {"id": str(d["id"])[:20], "g": int(d["g"]), "by": int(d["by"]), "amt": int(d["amt"]), "text": str(d.get("text") or "")[:400],
              "find": bool(d.get("find")), "theme": str(d.get("theme") or "general") if str(d.get("theme") or "general") in SURPRISE_THEMES else "general",
              "aud": "specific" if d.get("aud") == "specific" else "everyone", "uids": ids("uids"), "at": int(d.get("at") or 0),
              "dur": int(d.get("dur") or 86400), "phase": phase, "rec": ids("rec"), "voters": ids("voters"),
              "votes": {str(k): int(v) for k, v in votes.items() if str(k).isdigit() and str(v).isdigit()},
              "ch": int(d.get("ch") or 0), "msg": int(d.get("msg") or 0), "end": int(d.get("end") or 0), "reveal": int(d.get("reveal") or 0),
              "hard": int(d.get("hard") or 0), "bonus": int(d.get("bonus") or 0), "right": ids("right"), "started": int(d.get("started") or 0),
              "gap": max(0, int(d.get("gap") or 0)), "done": ids("done"), "open": bool(d.get("open", True))}
        if ev["amt"] < 1 or ev["by"] < 1 or ev["g"] < 1:
            return None
        return ev
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_extras(raw) -> dict:
    """Check the extras of a backup (codes, seasons, profile options, quests, drops ...). A wrongly shaped block raises ValueError;
    a single bad entry inside a good block is skipped."""
    if not isinstance(raw, dict):
        raise ValueError("'extras' is malformed")

    def block(name: str, kind=dict, limit: int = 50_000):
        b = raw.get(name)
        if b is None:
            return None
        if not isinstance(b, kind) or len(b) > limit:
            raise ValueError(f"'extras.{name}' is malformed or too large")
        return b

    out: dict = {}
    if (b := block("codes", limit=1_000)) is not None:
        out["codes"] = {str(c): e for c, v in b.items() if _CODE_RE.match(str(c)) and (e := ExtraData._clean_code(v))}
    if (b := block("used", limit=1_000)) is not None:
        out["used"] = {str(c): sorted({int(x) for x in u if str(x).isdigit()}) for c, u in b.items() if _CODE_RE.match(str(c)) and isinstance(u, list) and len(u) <= 50_000}
    if (b := block("limited", limit=500)) is not None:
        out["limited"] = {str(i): e for i, v in b.items() if str(i) in CATALOG and (e := ExtraData._clean_limited(v))}
    if (b := block("daily_games")) is not None:
        games = [g for g in b.get("games", []) if isinstance(g, dict) and g.get("kind") in GAMBLIN_GAMES and isinstance(g.get("ts"), int)][:20]
        out["daily_games"] = {"day": str(b.get("day", ""))[:10], "games": games, "created": int(b.get("created") or 0), "bag": [k for k in (b.get("bag") or []) if k in GAMBLIN_GAMES][:20]} if _DAY_RE.match(str(b.get("day", ""))) else {}
    if (b := block("season")) is not None:
        base = b.get("baseline")
        if not isinstance(base, dict) or len(base) > 50_000:
            raise ValueError("'extras.season' is malformed")
        out["season"] = {"name": str(b.get("name", ""))[:40], "num": str(b.get("num") or SEASON_DEFAULT_NUM)[:40], "started": int(b.get("started") or 0),
                         "baseline": {str(k): int(v) for k, v in base.items() if str(k).isdigit()}}
    if (b := block("history", kind=list, limit=200)) is not None:
        out["history"] = [h for h in b if isinstance(h, dict) and isinstance(h.get("label"), str)][-24:]
    if (b := block("fav")) is not None:
        out["fav"] = {str(u): k for u, k in b.items() if str(u).isdigit() and k in GAMBLIN_GAMES}
    if (b := block("color")) is not None:
        out["color"] = {str(u): k for u, k in b.items() if str(u).isdigit() and k in PROFILE_COLORS}
    if (b := block("opts")) is not None:
        out["opts"] = {str(u): o for u, v in b.items() if str(u).isdigit() and (o := _clean_profile_opts(v))}
    if (b := block("packs")) is not None:
        bought = b.get("bought")
        out["packs"] = {"day": str(b.get("day", ""))[:10], "bought": {str(k): int(v) for k, v in bought.items() if str(k).isdigit()} if isinstance(bought, dict) else {}}
    if (b := block("bonus_events", limit=50)) is not None:
        out["bonus_events"] = {str(i)[:20]: e for i, v in b.items() if (e := _clean_bonus_event(v))}
    if (b := block("drops", limit=50)) is not None:
        out["drops"] = {str(i)[:20]: d for i, v in b.items() if (d := _clean_drop(v))}
    if (b := block("meetings", limit=40)) is not None:
        out["meetings"] = {str(i): m for i, v in list(b.items())[:40] if (m := _clean_meeting(v))}
    if (b := block("host", limit=20)) is not None:
        toks = b.get("tokens") if isinstance(b.get("tokens"), dict) else {}
        queue = b.get("queue") if isinstance(b.get("queue"), dict) else {}
        out["host"] = {"tokens": {str(u): r for u, v in list(toks.items())[:5000] if str(u).isdigit() and (r := _clean_hp_tok(v))},
                       "queue": {str(i): e for i, v in list(queue.items())[:20] if (e := _clean_hp_entry(v))},
                       "meta": _clean_hp_meta(b.get("meta"))}
    if (b := block("surprise", limit=10)) is not None:
        gv = b.get("givers") if isinstance(b.get("givers"), dict) else {}
        out["surprise"] = {"givers": {str(u): {"by": int((v or {}).get("by") or 0) if isinstance(v, dict) else 0, "t": int((v or {}).get("t") or 0) if isinstance(v, dict) else 0}
                                      for u, v in list(gv.items())[:200] if str(u).isdigit()},
                           "event": _clean_surprise(b.get("event")) if b.get("event") else None}
    if (b := block("quests")) is not None:
        out["quests"] = {str(u): r for u, v in b.items() if str(u).isdigit() and (r := _clean_quest_record(v))}
    if (b := block("buffs", limit=5_000)) is not None:
        out["buffs"] = {str(u): r for u, v in b.items() if str(u).isdigit() and (r := _clean_buff(v))}
    if (b := block("econ", limit=5_000)) is not None:
        econ = {}
        for f, v in b.items():
            if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10 ** 12 and _econ_field_ok(str(f)):
                econ[str(f)] = v
        out["econ"] = econ
    return out


def _validate_lottery(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("'lottery' is malformed")
    state = raw.get("state")
    out: dict = {"tickets": {}}
    if isinstance(state, dict):
        out["state"] = {"carry": max(0, min(10 ** 9, int(state.get("carry", 0)))), "drawn": str(state.get("drawn", ""))[:10]}
        if isinstance(state.get("last"), dict):
            out["state"]["last"] = json.loads(json.dumps(state["last"]))
    tickets = raw.get("tickets", {})
    if not isinstance(tickets, dict) or len(tickets) > 10:
        raise ValueError("'lottery.tickets' is malformed")
    for day, users in tickets.items():
        if not _DAY_RE.match(str(day)) or not isinstance(users, dict) or len(users) > 50_000:
            raise ValueError("'lottery.tickets' has a bad day")
        for uid_s, mine in users.items():
            if not _UID_RE.match(str(uid_s)) or not isinstance(mine, dict) or len(mine) > 200:
                raise ValueError("'lottery.tickets' has a bad entry")
            for n_s, picks in mine.items():
                if not str(n_s).isdigit() or not isinstance(picks, list) or not 1 <= len(picks) <= 8 or any(isinstance(x, bool) or not isinstance(x, int) or not 0 <= x <= 999 for x in picks):
                    raise ValueError("'lottery.tickets' has a bad ticket")
                out["tickets"].setdefault(str(day), {}).setdefault(str(uid_s), {})[str(n_s)] = picks
    return out


def _extras_summary(data: dict) -> str:
    """One line for the ?restore confirmation about what else is in the file."""
    ex, lot = data.get("extras"), data.get("lottery")
    if ex is None and lot is None:
        return "• (This is an older backup: it has no codes, seasons, profiles, quests or lottery data, so those are left as they are.)\n"
    ex = ex or {}
    bits = [f"{len(ex.get('codes', {}))} redeem codes", f"{len(ex.get('limited', {}))} limited-shop items", f"{len(ex.get('history', []))} past seasons" + (" + the current season" if ex.get("season") else ""),
            f"{len(set(ex.get('fav', {})) | set(ex.get('color', {})) | set(ex.get('opts', {})))} profiles", f"{len(ex.get('quests', {}))} quest records",
            f"{len(ex.get('drops', {}))} drops, {len(ex.get('bonus_events', {}))} bonus events, {len((ex.get('surprise') or {}).get('givers', {}))} surprise givers, {len((ex.get('host') or {}).get('tokens', {}))} game-token records, {len((ex.get('host') or {}).get('queue', {}))} hosted games waiting, {len(ex.get('meetings', {}))} meetings", f"{sum(len(u) for d in (lot or {}).get('tickets', {}).values() for u in d.values())} lottery tickets"]
    return "• Also: " + ", ".join(bits) + ". These are **added or overwritten** (nothing newer is deleted); the season, its history, today's game schedule and slot packs are **replaced**; economy counters only go up.\n"


def _restore_diff(data: dict) -> str:
    """One line for the ?restore confirmation: how the file's balances compare with the ones in memory right now."""
    file_bal, now_bal = data["balance"], {str(u): v for u, v in POINTS.balance.items()}
    new = sum(1 for u in file_bal if u not in now_bal)
    changed = sum(1 for u, v in file_bal.items() if u in now_bal and now_bal[u] != v)
    same = len(file_bal) - new - changed
    only_now = sum(1 for u in now_bal if u not in file_bal)
    return (f"• Compared with now: **{new}** players are new, **{changed}** have a different balance, **{same}** are the same; "
            f"**{only_now}** players that are not in the file are left alone.\n")


def _full_backup() -> dict:
    """Everything that must survive a disaster: the points data plus the extras (codes, seasons, profiles, quests, drops, bonus events,
    the economy ledger ...) and the lottery."""
    data = POINTS.backup_data()
    data["bot"] = BOT_VERSION                                   # which version made it (shown when you restore it)
    data["extras"] = EXTRAS.backup_data()
    data["lottery"] = POINTS.lottery_backup()
    return data


def _validate_backup(raw: bytes) -> tuple[dict | None, str | None]:
    """Parse and sanity-check a backup file. Returns (clean data, None) or (None, why not)."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "That file isn't valid JSON."
    if not isinstance(data, dict) or data.get("version") != 1:
        return None, "That doesn't look like a Milo backup (wrong or missing version)."
    clean: dict = {"version": 1, "created": int(data.get("created", 0)) if str(data.get("created", 0)).isdigit() else 0}

    def ints(name: str, lo: int, hi: int):
        block = data.get(name, {})
        if not isinstance(block, dict) or len(block) > 50_000:
            raise ValueError(f"'{name}' is malformed or too large")
        out = {}
        for k, v in block.items():
            if not _UID_RE.match(str(k)) or isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ValueError(f"'{name}' has a bad entry ({str(k)[:20]})")
            out[str(k)] = v
        return out

    try:
        clean["balance"] = ints("balance", 0, 10 ** 9)
        clean["earned"] = ints("earned", 0, 10 ** 10)
        clean["jackpot"] = ints("jackpot", 0, 10 ** 6)
        daily = data.get("daily", {})
        if not isinstance(daily, dict) or len(daily) > 50_000 or any(
            not _UID_RE.match(str(k)) or not isinstance(v, str) or not _DAILY_VAL_RE.match(v) for k, v in daily.items()
        ):
            raise ValueError("'daily' is malformed")
        clean["daily"] = {str(k): v for k, v in daily.items()}
        stats = data.get("stats", {})
        if not isinstance(stats, dict) or len(stats) > 50_000:
            raise ValueError("'stats' is malformed")
        clean_stats = {}
        for k, st in stats.items():
            if not _UID_RE.match(str(k)) or not isinstance(st, dict):
                raise ValueError("'stats' has a bad entry")
            entry = {f: int(st.get(f, 0)) for f in ("s", "net", "bw", "bs", "wg")}
            gm = st.get("gm", {})
            entry["gm"] = {str(g)[:30]: int(n) for g, n in gm.items()} if isinstance(gm, dict) else {}
            clean_stats[str(k)] = entry
        clean["stats"] = clean_stats
        frozen = data.get("frozen", [])
        if not isinstance(frozen, list) or len(frozen) > 10_000 or any(not _UID_RE.match(str(x)) for x in frozen):
            raise ValueError("'frozen' is malformed")
        clean["frozen"] = [int(x) for x in frozen]
        shop = data.get("shop", {})
        if not isinstance(shop, dict) or len(shop) > 50_000:
            raise ValueError("'shop' is malformed")
        clean["shop"] = {}
        for k, st in shop.items():
            if not _UID_RE.match(str(k)):
                raise ValueError("'shop' has a bad entry")
            cleaned = _clean_shop_state(st)
            if cleaned:
                clean["shop"][str(k)] = cleaned
        clean["bot"] = str(data.get("bot") or "")[:20]
        if "extras" in data:                                  # backups made before v15 have none: that is fine
            clean["extras"] = _validate_extras(data["extras"])
        if "lottery" in data:
            clean["lottery"] = _validate_lottery(data["lottery"])
    except (ValueError, TypeError) as exc:
        return None, f"The backup is damaged: {exc}."
    return clean, None


class RestoreView(discord.ui.View):
    """Confirm / Cancel for ?restore. Only the manager who typed it can press."""

    def __init__(self, owner_id: int, data: dict) -> None:
        super().__init__(timeout=60)
        self.owner_id, self.data = owner_id, data
        self.message: discord.Message | None = None
        self.done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the manager who typed this can press it 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Yes, restore it", emoji="⚠️", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return
        self.done = True
        self.stop()
        if GAMBLIN is not None:
            await interaction.response.edit_message(content="🎰 A Gamblin game started in the meantime — try again when it's over.", view=None)
            return
        if not POINTS.ready:
            await interaction.response.edit_message(content=f"❌ {PTS_CAP} aren't loaded yet — try again in a minute.", view=None)
            return
        counts = POINTS.restore_data(self.data)
        try:
            if "lottery" in self.data:
                counts.update(POINTS.lottery_restore(self.data["lottery"]))
            if "extras" in self.data:
                counts.update(await EXTRAS.restore_data(self.data["extras"]))
        except StoreError as exc:
            logger.warning("Restore of the extras hit a database error: %s", exc)
            counts["extras NOT fully saved (database error)"] = 1
        _restart_timers()
        await interaction.response.edit_message(content="✅ Restored in memory. Saving to the database…", view=None)
        ok, _, detail = await POINTS.flush("restore")
        if POINTS.store is None:
            result = "⚠️ No database is configured, so this only lasts until Milo restarts."
        elif ok:
            result = "💾 Saved. Safe to redeploy."
        else:
            result = f"⚠️ NOT saved yet ({detail}). Run `?updateDB` before redeploying."
        summary = ", ".join(f"{n} {k}" for k, n in counts.items() if n) or "nothing needed changing"
        await interaction.edit_original_response(content=f"✅ **Backup restored** — {summary}. {result}")
        await log_event(f"♻️ `?restore` by <@{interaction.user.id}> — {summary}. {result}")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="Cancelled — nothing changed. 🐾", view=None)

    async def on_timeout(self) -> None:
        if self.message is not None and not self.done:
            try:
                await self.message.edit(content="Timed out — nothing changed.", view=None)
            except discord.HTTPException:
                pass


_ANNOUNCE_RE = re.compile(r"^\?announce\s+(?:(--ping)\s+)?(?:<#(\d+)>\s+)?(?:(--ping)\s+)?(.+)$", re.I | re.S)


async def _do_announce(message: discord.Message, reply) -> None:
    m = _ANNOUNCE_RE.match(message.content.strip())
    if not m:
        await reply("Usage: `?announce Title | your message` · optional: `#channel` and `--ping` (pings @everyone), e.g. `?announce --ping #general Movie night | 8pm in voice!`")
        return
    ping = bool(m.group(1) or m.group(3))
    channel = message.channel
    if m.group(2):
        channel = message.guild.get_channel(int(m.group(2)))
    if not isinstance(channel, discord.TextChannel):
        await reply("❌ I can't post in that channel.")
        return
    body = m.group(4).strip()
    title, _, rest = body.partition("|")
    if rest.strip():
        title, body = title.strip()[:250], rest.strip()
    else:
        title = "📢 Announcement"
    if len(body) > 4000:
        await reply("❌ That's too long for one announcement (4000 characters max).")
        return
    embed = discord.Embed(title=title, description=body, color=discord.Color.blurple())
    embed.set_footer(text=f"Announced by {message.author.display_name}")
    try:
        await channel.send(
            content="@everyone" if ping else None, embed=embed,
            allowed_mentions=discord.AllowedMentions(everyone=ping),
        )
    except discord.HTTPException:
        await reply("❌ I couldn't post there — check my permissions in that channel.")
        return
    if channel.id != message.channel.id:
        await reply(f"📢 Posted in {channel.mention}.")
    await log_event(f"📢 `?announce` by <@{message.author.id}> in {channel.mention}: **{title}**")


def _parse_when(text: str, now: datetime | None = None) -> tuple[int | None, str | None]:
    """'in 30m', 'in 1h30m', '8pm', '8:30pm', '20:00' -> (unix timestamp, None) or (None, why not).
    Clock times are in the reset timezone (LIMIT_RESET_TZ) and mean the NEXT time that clock shows."""
    text = text.strip().lower()
    now = (now or datetime.now(_LIMIT_TZ)).astimezone(_LIMIT_TZ)
    hint = "Try `in 30m`, `in 2h`, `8pm`, `8:30pm` or `20:00`."
    rel = re.fullmatch(r"in\s+((?:\d+\s*(?:h|hr|hrs|hours?|m|min|mins|minutes?)\s*)+)", text)
    if rel:
        total = sum(int(n) * (3600 if u == "h" else 60) for n, u in re.findall(r"(\d+)\s*([hm])", rel.group(1)))
        target = now + timedelta(seconds=total)
    else:
        clock = re.fullmatch(r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text)
        if not clock or not (clock.group(2) or clock.group(3)):
            return None, f"I couldn't read that time. {hint}"
        hour, minute, ampm = int(clock.group(1)), int(clock.group(2) or 0), clock.group(3)
        if ampm:
            if not 1 <= hour <= 12:
                return None, f"That hour doesn't work with am/pm. {hint}"
            hour = hour % 12 + (12 if ampm == "pm" else 0)
        if hour > 23 or minute > 59:
            return None, f"That isn't a real time. {hint}"
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now + timedelta(seconds=60):
            target += timedelta(days=1)
    delta = (target - now).total_seconds()
    if delta < 60:
        return None, "Schedule at least a minute ahead."
    if delta > 24 * 3600:
        return None, "I can only schedule up to 24 hours ahead."
    return int(target.timestamp()), None


async def _gamblin_channel() -> discord.TextChannel | None:
    if not GAMBLIN_CHANNEL_ID:
        return None
    channel = bot.get_channel(GAMBLIN_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(GAMBLIN_CHANNEL_ID)
        except discord.HTTPException:
            return None
    return channel if isinstance(channel, discord.TextChannel) else None


async def _schedule_gamblin(kind: str, ts: int, manager_id: int) -> str:
    """Add a scheduled game and announce it. Returns the reply text for the manager."""
    emoji, name, _ = GAMBLIN_GAMES[kind]
    if not POINTS.ready:
        return f"❌ {PTS_CAP} haven't loaded from the database yet. Try again in a minute."
    channel = await _gamblin_channel()
    if channel is None:
        return "❌ I can't find the Gamblin channel — check `GAMBLIN_CHANNEL_ID` and my permissions there."
    if len(POINTS.schedule) >= 5:
        return "❌ There are already 5 games scheduled. Use `?gamblin schedule cancel` to clear them."
    POINTS.set_schedule(sorted(POINTS.schedule + [{"ts": ts, "kind": kind, "by": manager_id}], key=lambda x: x["ts"]))
    embed = discord.Embed(
        title=f"{emoji} {name} Gamblin is coming!",
        description=f"Starts <t:{ts}:F> (<t:{ts}:R>) in this channel.\nBring your {PTS_NAME} — everything is buttons!",
        color=discord.Color.gold(),
    )
    try:
        await channel.send(content="@everyone", embed=embed, allowed_mentions=discord.AllowedMentions(everyone=True))
    except discord.HTTPException:
        logger.warning("Couldn't post the schedule announcement", exc_info=True)
    await log_event(f"🗓️ {emoji} {name} scheduled for <t:{ts}:F> by <@{manager_id}>.")
    return f"🗓️ {emoji} **{name}** scheduled for <t:{ts}:F> (<t:{ts}:R>) and announced in {channel.mention}."


async def _handle_schedule(message: discord.Message, rest: list[str], reply) -> None:
    if not rest:
        await reply(f"Usage: `?gamblin schedule duck 8pm` · `?gamblin schedule 8pm` (pick the game with buttons) · "
                    f"`?gamblin schedule list` · `?gamblin schedule cancel`. Times are in {LIMIT_RESET_TZ}.")
        return
    if rest[0] in ("list", "ls"):                      # read-only; MILO_ROLE_ID may use this one
        daily = _daily_lines()
        manual = [f"{GAMBLIN_GAMES[x['kind']][0]} {GAMBLIN_GAMES[x['kind']][1]} — <t:{x['ts']}:F> (<t:{x['ts']}:R>)"
                  for x in POINTS.schedule if x.get("kind") in GAMBLIN_GAMES]
        if not daily and not manual:
            await reply("🗓️ Nothing is scheduled.")
        else:
            text = ""
            if daily:
                text += f"🗓️ **Today's daily games** ({EXTRAS.daily.get('day', '')}):\n" + "\n".join(daily) + "\n"
            if manual:
                text += "\n🗓️ **Scheduled by a manager:**\n" + "\n".join(manual)
            await reply(text.strip())
        return
    if rest[0] in ("cancel", "clear"):
        n = len(POINTS.schedule)
        if n:
            POINTS.set_schedule([])
            await log_event(f"🗓️ Schedule cleared ({n} game{'s' if n != 1 else ''}) by <@{message.author.id}>.")
        await reply(f"🗓️ Cleared {n} scheduled game{'s' if n != 1 else ''}.")
        return
    kind = _GAMBLIN_ALIASES.get(rest[0])
    ts, err = _parse_when(" ".join(rest[1:] if kind else rest))
    if err:
        await reply(f"⚠️ {err}")
        return
    if kind:
        await reply(await _schedule_gamblin(kind, ts, message.author.id))
        return
    view = GamblinPicker(message.author.id, when_ts=ts)
    view.message = await message.channel.send(
        f"🗓️ **Which game at <t:{ts}:t>?** (pick one — I'll announce it and start it on time)", view=view
    )


async def _run_due_schedule() -> None:
    if not POINTS.schedule:
        return
    now = time.time()
    remaining, changed = [], False
    for item in sorted(POINTS.schedule, key=lambda x: x["ts"]):
        if item["ts"] > now:
            remaining.append(item)
            continue
        kind = item.get("kind")
        if kind not in GAMBLIN_GAMES:
            changed = True
        elif GAMBLIN is None:
            channel, err = await _start_gamblin(kind, int(item.get("by", 0)))
            changed = True
            await log_event(f"🗓️ Scheduled {GAMBLIN_GAMES[kind][1]} " + (f"couldn't start: {err}" if err else "is starting now."))
        elif now - item["ts"] > 600:
            changed = True
            await log_event(f"🗓️ Scheduled {GAMBLIN_GAMES[kind][1]} was skipped — another game was still running 10 minutes later.")
        else:
            remaining.append(item)                         # another game is on: wait for it to finish
    if changed:
        POINTS.set_schedule(remaining)


async def _gamblin_scheduler() -> None:
    """Background task: starts scheduled games when their time comes (checked every 20 seconds)."""
    await bot.wait_until_ready()
    while not POINTS.ready:
        await asyncio.sleep(5)
    while True:
        await asyncio.sleep(20)
        try:
            await _run_due_schedule()
        except Exception:
            logger.exception("Gamblin scheduler tick failed")


