# Milo / manager.py: the hidden manager ?commands.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🛠️ Manager toolbox -- hidden ?commands (Manager role only, silent to others)
#
#   ?give @user +300 pts     add points   (or -40 pts to take some away)
#   ?set @user 500           set someone's balance to an exact number
#   ?undo                    reverse the last ?give / ?set (this session)
#   ?check @user             a person's balance, earned, rank, spins today
#   ?balances                everyone's current points (shown here, then vanishes)
#   ?resetspins @user        give someone their free + bonus spins back for today
#   ?snapshot                post everyone's points to the log channel right now
#   ?mhelp                   this list
#
# Every change is also written to the log channel (LOG_CHANNEL_ID, optional),
# which also gets a "points at reset" snapshot every night at the daily reset.
# These change balances only -- never the all-time "earned" leaderboard.
# ---------------------------------------------------------------------------
_raw_log_channel = os.getenv("LOG_CHANNEL_ID", "").strip()
LOG_CHANNEL_ID = int(_raw_log_channel) if _raw_log_channel.isdigit() else None
MGR_MAX_AMOUNT = 1_000_000
_MGR_TARGET = r"(?:<@!?(\d+)>|(\d{15,20}))"
_GIVE_RE = re.compile(rf"^\?give\s+{_MGR_TARGET}\s+([+-]?[\d,]+)\s*(?:pts?|points?)?\s*(.*)$", re.I | re.S)
_SET_RE = re.compile(rf"^\?set\s+{_MGR_TARGET}\s+([\d,]+)\s*(?:pts?|points?)?\s*(.*)$", re.I | re.S)
_ONLY_TARGET_RE = re.compile(rf"^\?\w+\s+{_MGR_TARGET}\s*$", re.I)
_MGR_WORDS = {"?give", "?set", "?undo", "?check", "?balances", "?resetspins", "?snapshot", "?mhelp", "?mmhelp",
              "?resetleaderboard", "?resetleaderbord", "?freeze", "?unfreeze", "?frozen", "?backup",
              "?restore", "?announce", "?resetpreview", "?giveitem", "?takeitem",
              "?newplayertag", "?getplayertag", "?preview", "?presentdrop", "?meeting", "?bonus", "?economy", "?status", "?addredeem", "?removeredeem", "?redeems", "?customid", "?limitedshop"}
# The ONLY text commands a member who has just MILO_ROLE_ID may use (plus "?gamblin schedule list", handled in
# _handle_gamblin_command). Everything else needs MANAGER_ROLE_ID. This is checked in the handlers, not just hidden in help.
_LIMITED_WORDS = {"?announce", "?snapshot", "?check", "?balances", "?mmhelp"}


def _role_ids(member) -> set[int]:
    return {r.id for r in getattr(member, "roles", [])}


def is_full_manager(member) -> bool:
    return bool(MANAGER_ROLE_ID) and MANAGER_ROLE_ID in _role_ids(member)


def is_limited_manager(member) -> bool:
    """Has MILO_ROLE_ID (and is NOT a full manager)."""
    return bool(MILO_ROLE_ID) and MILO_ROLE_ID in _role_ids(member) and not is_full_manager(member)
_mgr_history: list[dict] = []           # recent balance changes, newest last (memory only)


async def log_event(text: str | None = None, embed: discord.Embed | None = None, file: discord.File | None = None) -> None:
    """Write to the log channel (if LOG_CHANNEL_ID is set). Never raises."""
    if text:
        logger.info("LOG: %s", text.replace("\n", " | "))
    if not LOG_CHANNEL_ID or discord_blocked():
        return
    try:
        channel = bot.get_channel(LOG_CHANNEL_ID) or await bot.fetch_channel(LOG_CHANNEL_ID)
        await channel.send(content=text, embed=embed, file=file, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        logger.warning("Couldn't write to the log channel (check LOG_CHANNEL_ID and Milo's permissions).", exc_info=True)


def _snapshot_embeds(title: str) -> list[discord.Embed]:
    """Everyone's current points, richest first, split into as many embeds as needed."""
    rows = sorted(((u, b) for u, b in POINTS.balance.items() if b != 0), key=lambda t: (-t[1], t[0]))
    total = sum(b for _, b in rows)
    footer = f"{len(rows)} people with {PTS_NAME} · {pamt(total)} in total"
    if not rows:
        return [discord.Embed(title=title, description=f"Nobody has any {PTS_NAME} yet.", color=discord.Color.dark_teal())]
    chunks: list[list[str]] = [[]]
    size = 0
    for i, (uid, bal) in enumerate(rows, 1):
        line = f"`#{i}` <@{uid}> — **{bal:,}** (earned {POINTS.total_earned(uid):,})"
        if size + len(line) > 3500:
            chunks.append([])
            size = 0
        chunks[-1].append(line)
        size += len(line) + 1
    embeds = []
    for n, lines in enumerate(chunks, 1):
        e = discord.Embed(
            title=title if n == 1 else f"{title} (cont. {n})",
            description="\n".join(lines), color=discord.Color.dark_teal(),
        )
        if n == len(chunks):
            e.set_footer(text=footer)
        embeds.append(e)
    return embeds


async def post_snapshot(title: str) -> None:
    for e in _snapshot_embeds(title):
        await log_event(embed=e)


async def _log_startup_and_daily_snapshots() -> None:
    """Background task: say hello in the log channel, then post everyone's
    points every night at the daily reset (LIMIT_RESET_TZ, default IST)."""
    await bot.wait_until_ready()
    while not POINTS.ready:
        await asyncio.sleep(5)
    await log_event(f"🟢 **Milo is online** — {PTS_NAME} loaded for {len(POINTS.balance)} people.")
    while True:
        day, secs = _day_info()
        await asyncio.sleep(secs + 2)
        try:
            await post_snapshot(f"🌙 Daily reset — everyone's {PTS_NAME} at the end of {day}")
            await post_backup(f"💾 Nightly backup — {day} (keep this file safe; `?restore` loads it back)")
        except Exception:
            logger.exception("Daily snapshot failed")


def _mgr_rank_text(uid: int) -> str:
    rank = POINTS.rank_of(uid)
    return f"#{rank}" if rank else f"not on it ({EXTRAS.season_earned(uid):,}/{LEADERBOARD_MIN_POINTS:,})"


class ResetLeaderboardView(discord.ui.View):
    """Confirm / Cancel for ?resetleaderboard. Only the manager who typed it can press."""

    def __init__(self, owner_id: int, name: str, num: str) -> None:
        super().__init__(timeout=45)
        self.owner_id, self.name, self.num = owner_id, name, num
        self.message: discord.Message | None = None
        self.done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the manager who typed this can press it 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Yes, start the new season", emoji="⚠️", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return
        self.done = True
        self.stop()
        if GAMBLIN is not None:
            await interaction.response.edit_message(content="🎰 A Gamblin game started in the meantime — try again when it's over.", view=None)
            return
        if not (POINTS.ready and EXTRAS.ready):
            await interaction.response.edit_message(content=f"❌ {PTS_CAP} aren't loaded yet — try again in a minute.", view=None)
            return
        await interaction.response.edit_message(content="Archiving the old season…", view=None)
        ok, detail, old = await EXTRAS.reset_season(self.name, self.num)
        if not ok:
            await interaction.edit_original_response(content=f"❌ {detail}")
            return
        top = "\n".join(f"{i}. <@{u}> {v:,}" for i, (u, v) in enumerate(old["top"][:10], 1)) or "(empty)"
        await interaction.edit_original_response(
            content=(f"✅ **{old['label']}** is archived ({old['players']} on its board) and **{EXTRAS.season_label()}** has started. "
                     f"Nobody's {PTS_NAME}, lifetime earnings or stats changed. Past seasons: `/leaderboard season:`."))
        await log_event(f"🧹 `?resetleaderboard` by <@{interaction.user.id}> — archived **{old['label']}**, started **{EXTRAS.season_label()}**.\n"
                        f"**Final top 10:**\n{top}")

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


_DATE_ARG = r"\d{4}-\d{2}-\d{2}(?:[ T]\d{1,2}:\d{2})?"


def _parse_period(text: str) -> tuple[int, int] | str:
    """'2026-12-01 2026-12-31' (each optionally with 'HH:MM') -> (start, end) unix times, or an error text."""
    found = re.findall(_DATE_ARG, text)
    leftover = re.sub(_DATE_ARG, "", text).strip()
    if len(found) != 2 or leftover:
        return "I need a start and an end, like `2026-12-01 2026-12-31` (or with a time: `2026-12-01 18:00 2026-12-31 23:59`)."
    start, end = _parse_local_dt(found[0]), _parse_local_dt(found[1], end_of_day=True)
    if start is None or end is None:
        return "One of those dates isn't a real date. Use `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` (24-hour)."
    if end <= start:
        return "The end has to be after the start."
    if end <= time.time():
        return "That period has already ended."
    return start, end


def _listing_state(item_id: str) -> str:
    it = CATALOG[item_id]
    if it.get("listed"):
        return f"in shop · {pamt(shop_base_price(item_id) or 0)}"
    lst = EXTRAS.limited.get(item_id)
    if not lst:
        return "not in shop"
    now = time.time()
    if now < lst["start"]:
        return f"limited · starts <t:{lst['start']}:d> · {pamt(lst['price'])}"
    if now < lst["end"]:
        return f"limited · LIVE until <t:{lst['end']}:d> · {pamt(lst['price'])}"
    return "limited · ended"


def _customid_embeds() -> list[discord.Embed]:
    """Every ID there is, grouped, including seasonal and unlisted items (so you can use them in redeem codes)."""
    def lines(ids) -> str:
        return "\n".join(f"`{i}` — {item_name(i)} *({_listing_state(i)})*" for i in ids)[:1024] or "—"

    e1 = discord.Embed(title="🆔 Customization IDs (1/3) — designs", color=discord.Color.dark_teal(),
                       description="Use these IDs in `?addredeem`, `?limitedshop`, `?giveitem`. They never change.")
    for cat in ("daily", "slots", "quick", "win"):
        ids = [i for i, v in CATALOG.items() if v["cat"] == cat and not v.get("season")]
        e1.add_field(name=_CAT_IDS_LABEL[cat], value=lines(ids), inline=False)
    e2 = discord.Embed(title="🆔 Customization IDs (2/3) — announcements, inspect cards, tags", color=discord.Color.dark_teal())
    for cat in ("jackpot", "inspect", "tag"):
        ids = [i for i, v in CATALOG.items() if v["cat"] == cat and not v.get("custom")]      # custom ?newplayertag tags are one-offs, not listed
        e2.add_field(name=_CAT_IDS_LABEL[cat], value=lines(ids), inline=False)
    e3 = discord.Embed(title="🆔 Customization IDs (3/3) — seasonal & rewards", color=discord.Color.dark_teal())
    seasonal = [i for i, v in CATALOG.items() if v.get("season")]
    for season in dict.fromkeys(CATALOG[i]["season"] for i in seasonal):
        e3.add_field(name=f"Limited-time · {season}", value=lines([i for i in seasonal if CATALOG[i]["season"] == season]), inline=False)
    e3.add_field(name="Redeemable rewards", inline=False, value=(
        "Any ID above works as a reward, and so does a Yarns amount like `+50`.\n"
        "Example: `?addredeem NEWYEAR2027 +100,slots_newyear`\n"
        "Default permanent codes: " + ", ".join(f"`{c}` ({', '.join(reward_text(r) for r in rw)})" for c, rw in DEFAULT_REDEEM_CODES.items())))
    e3.add_field(name="Alias", value="`title_zealous` is accepted as another name for `tag_zealous`; the old `title_*` profile titles are now the `card_*` Inspect Cards.", inline=False)
    return [e1, e2, e3]


async def _handle_manager_command(message: discord.Message, word: str) -> bool:
    """Returns True if the message was a manager command from a real Manager.
    Anyone else gets silence (and the message is left alone)."""
    if message.guild is None or not isinstance(message.author, discord.Member):
        return False
    full = is_full_manager(message.author)
    if not full and not (is_limited_manager(message.author) and word in _LIMITED_WORDS):
        return False                       # not allowed: stay silent and leave their message alone
    attachment_bytes = None                    # ?restore needs the file read BEFORE we delete the message
    if word == "?restore" and message.attachments and message.attachments[0].size <= 3_000_000:
        try:
            attachment_bytes = await message.attachments[0].read()
        except discord.HTTPException:
            attachment_bytes = None
    try:
        await message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

    async def reply(text: str, keep: int = 60) -> None:
        await message.channel.send(text, delete_after=keep, allowed_mentions=discord.AllowedMentions.none())

    text = message.content.strip()
    mgr = message.author

    async def find_member(uid_text: str) -> discord.Member | None:
        uid = int(uid_text)
        member = message.guild.get_member(uid)
        if member is None:
            try:
                member = await message.guild.fetch_member(uid)
            except discord.HTTPException:
                member = None
        if member is None or member.bot:
            await reply("❌ I can't find that person in this server (bots don't count).")
            return None
        return member

    def guard() -> str | None:
        if not POINTS.ready:
            return f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute."
        if GAMBLIN is not None:
            return "🎰 Gamblin is running — balance changes would clash with held bets. Wait for it to end or use `?gamblin stop`."
        return None

    async def change(member: discord.Member, *, delta: int | None, set_to: int | None, note: str, kind: str) -> None:
        blocked = guard()
        if blocked:
            await reply(blocked)
            return
        uid = member.id
        before = POINTS.points(uid)
        d = (set_to - before) if set_to is not None else delta
        clamped = False
        if before + d < 0:
            d, clamped = -before, True          # balances never go below 0
        if d == 0:
            await reply(f"ℹ️ No change — {member.display_name} already has {pfmt(before)}.")
            return
        POINTS.adjust_balance(uid, d)
        after = POINTS.points(uid)
        _mgr_history.append({"uid": uid, "applied": d, "before": before, "after": after, "undone": False, "kind": kind})
        del _mgr_history[:-25]
        msg = f"✅ **{member.display_name}**: {before:,} → **{after:,}** ({d:+,})"
        if clamped:
            msg += " — they didn't have that many, so it stopped at 0"
        await reply(msg + "\nSaved within a few minutes (or run `?updateDB`).")
        extra = f" — {note}" if note else ""
        await log_event(f"🧾 `{kind}` by <@{mgr.id}>: <@{uid}> {before:,} → **{after:,}** ({d:+,}){extra}")

    # ---- ?give ----
    if word == "?give":
        m = _GIVE_RE.match(text)
        amount = int(m.group(3).replace(",", "")) if m and m.group(3).replace(",", "").lstrip("+-").isdigit() else None
        if not m or amount is None:
            await reply("Usage: `?give @user +300` · `?give @user -40` (add a note after it if you like; the unit is optional)")
            return
        if abs(amount) > MGR_MAX_AMOUNT:
            await reply(f"❌ That's a lot — the limit per command is {MGR_MAX_AMOUNT:,}.")
            return
        member = await find_member(m.group(1) or m.group(2))
        if member:
            await change(member, delta=amount, set_to=None, note=m.group(4).strip(), kind="?give")
        return

    # ---- ?set ----
    if word == "?set":
        m = _SET_RE.match(text)
        if not m or not m.group(3).replace(",", "").isdigit():
            await reply("Usage: `?set @user 500`")
            return
        value = int(m.group(3).replace(",", ""))
        if value > MGR_MAX_AMOUNT * 10:
            await reply("❌ That number is too big.")
            return
        member = await find_member(m.group(1) or m.group(2))
        if member:
            await change(member, delta=None, set_to=value, note=m.group(4).strip(), kind="?set")
        return

    # ---- ?undo ----
    if word == "?undo":
        blocked = guard()
        if blocked:
            await reply(blocked)
            return
        entry = next((h for h in reversed(_mgr_history) if not h["undone"]), None)
        if entry is None:
            await reply("ℹ️ Nothing to undo (only changes since Milo last started are remembered).")
            return
        uid = entry["uid"]
        before = POINTS.points(uid)
        d = -entry["applied"]
        if before + d < 0:
            d = -before
        entry["undone"] = True
        if d:
            POINTS.adjust_balance(uid, d)
        after = POINTS.points(uid)
        await reply(f"↩️ Undid {entry['kind']} for <@{uid}>: {before:,} → **{after:,}** ({d:+,})")
        await log_event(f"↩️ `?undo` by <@{mgr.id}>: <@{uid}> {before:,} → **{after:,}** ({d:+,})")
        return

    # ---- ?check / ?resetspins (need a target) ----
    if word in ("?check", "?resetspins"):
        m = _ONLY_TARGET_RE.match(text)
        if not m:
            await reply(f"Usage: `{word} @user`")
            return
        member = await find_member(m.group(1) or m.group(2))
        if member is None:
            return
        uid = member.id
        day, secs = _day_info()
        if word == "?check":
            free, bonus = POINTS.used(uid, day)
            unsaved = "yes" if uid in POINTS.unsaved_users() else "no"
            await reply(
                f"🔎 **{member.display_name}**\n"
                f"Balance **{POINTS.points(uid):,}** · lifetime earned {POINTS.total_earned(uid):,} · {EXTRAS.season_label()}: {EXTRAS.season_earned(uid):,} · leaderboard {_mgr_rank_text(uid)}\n"
                f"Spins today: {free}/{_free_spins()} free, {bonus}/{SLOTS_PAID_SPINS} bonus · unsaved changes: {unsaved}\n"
                f"Daily streak {POINTS.daily_state(uid)[1]} (last claim {POINTS.daily_state(uid)[0] or 'never'}) · "
                f"777 pity {POINTS.jp_count(uid)}/{SLOTS_JACKPOT_PITY_AT} · sent today {POINTS.sent_today(uid, day)}/{PAY_DAILY_CAP} · "
                f"frozen: {'YES 🧊' if uid in POINTS.frozen else 'no'}",
                keep=90,
            )
            return
        if not POINTS.ready:
            await reply(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
            return
        key = (day, uid)
        cur = POINTS.spins.get(key, [0, 0])
        used = list(cur)
        if not any(used):
            await reply(f"ℹ️ {member.display_name} hasn't used any spins today.")
            return
        for idx in (0, 1):
            if used[idx]:
                POINTS.spins[key][idx] = 0
                POINTS._p_spins.setdefault(key, [0, 0])[idx] -= used[idx]
        POINTS.pity.pop(uid, None)
        POINTS.last_spin.pop(uid, None)
        await reply(f"🔄 Reset today's spins for **{member.display_name}** ({used[0]} free + {used[1]} bonus given back).")
        await log_event(f"🔄 `?resetspins` by <@{mgr.id}>: <@{uid}> ({used[0]} free + {used[1]} bonus spins restored)")
        return

    # ---- ?balances ----
    if word == "?balances":
        if not POINTS.ready:
            await reply(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
            return
        embeds = _snapshot_embeds(f"💰 Everyone's {PTS_NAME} right now")
        await message.channel.send(
            embed=embeds[0], delete_after=120, allowed_mentions=discord.AllowedMentions.none()
        )
        if len(embeds) > 1:
            await reply(f"…plus {len(embeds) - 1} more page(s) — use `?snapshot` to post them all to the log channel.")
        return

    # ---- ?snapshot ----
    if word == "?snapshot":
        if not POINTS.ready:
            await reply(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
            return
        if not LOG_CHANNEL_ID:
            await reply("⚠️ Set `LOG_CHANNEL_ID` first so I know where to post it.")
            return
        await post_snapshot(f"📸 Snapshot requested by {mgr.display_name}")
        await reply("📸 Posted to the log channel.")
        return

    # ---- ?resetleaderboard sname:<name> snum:<number> ----
    if word in ("?resetleaderboard", "?resetleaderbord"):
        m = re.match(r"^\?\w+\s+(?:sname:\s*(.+?)\s+snum:\s*(.+?)|snum:\s*(.+?)\s+sname:\s*(.+?))\s*$", text, re.I | re.S)
        if not m:
            await reply("Usage: `?resetleaderboard sname:Christmas snum:Season 01`\n"
                        f"Now showing: **{EXTRAS.season_label()}**. The old season is archived and a fresh one starts; "
                        f"nobody's {PTS_NAME} or lifetime stats change.", keep=60)
            return
        sname, snum = ((m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3)))
        sname, snum = " ".join(sname.split()), " ".join(snum.split())
        if not (1 <= len(sname) <= 30 and 1 <= len(snum) <= 20) or any(c in sname + snum for c in "`\n@<>"):
            await reply("❌ `sname` can be 1–30 characters and `snum` 1–20 (no @, <, > or backticks).")
            return
        blocked = guard()
        if blocked:
            await reply(blocked)
            return
        if not EXTRAS.ready:
            await reply("❌ Seasons haven't loaded from the database yet — try again in a minute.")
            return
        will = len(EXTRAS.season_board())
        view = ResetLeaderboardView(mgr.id, sname, snum)
        view.message = await message.channel.send(
            f"⚠️ **Start a new leaderboard season?**\n"
            f"• Archive **{EXTRAS.season_label()}** ({will} on its board) so it can still be viewed\n"
            f"• Start **{sname} · {snum}** with a fresh board\n"
            f"• {PTS_CAP} balances, lifetime earnings and stats are **not** touched\n"
            "This can't be undone.",
            view=view, allowed_mentions=discord.AllowedMentions.none(),
        )
        return

    # ---- ?addredeem / ?removeredeem / ?redeems ----
    if word == "?addredeem":
        m = re.match(r"^\?addredeem\s+(\S+)\s+(.+)$", text, re.I | re.S)
        usage = ("Usage: `?addredeem CODE +50,daily_christmas,slots_christmas` — add `expires:2026-12-31` (or `expires:2026-12-31 18:00`) "
                 "for an expiry date; leave it out for a permanent code. IDs: `?customid`")
        if not m:
            await reply(usage, keep=90)
            return
        code, rest = m.group(1).upper(), m.group(2)
        if not _CODE_RE.match(code):
            await reply("❌ A code is 3–32 characters: letters, numbers, `_` or `-`.")
            return
        expires = 0
        em = re.search(r"[\[(]?\s*\bexpires?\s*[:=]\s*(" + _DATE_ARG + r")\s*[\])]?", rest, re.I)      # also accepts [expires:2026-12-31]
        if em:
            expires = _parse_local_dt(em.group(1), end_of_day=True) or -1
            rest = rest[:em.start()] + " " + rest[em.end():]
            if expires <= time.time():
                await reply("❌ That expiry date isn't valid or is already in the past.")
                return
        tokens = [t for t in re.split(r"[,\s]+", rest.strip()) if t]
        if not tokens or len(tokens) > 10:
            await reply(usage if not tokens else "❌ At most 10 rewards per code.", keep=90)
            return
        bad = [t for t in tokens if normalize_reward(t) is None]
        if bad:
            await reply("❌ Nothing was created. I don't know these rewards: " + ", ".join(f"`{b}`" for b in bad)
                        + f"\nUse a Yarns amount like `+50` (up to {REDEEM_MAX_YARNS:,}) or an ID from `?customid`.", keep=90)
            return
        rewards = [normalize_reward(t) for t in tokens]
        items = [r for r in rewards if not r.startswith("+")]
        if len(set(items)) != len(items):
            await reply("❌ Nothing was created: the same reward ID is listed twice.")
            return
        if not EXTRAS.ready:
            await reply("❌ Redeem codes haven't loaded from the database yet — try again in a minute.")
            return
        err = await EXTRAS.add_code(code, rewards, expires, mgr.id)
        if err:
            await reply(f"❌ {err}")
            return
        await reply(f"✅ Code `{code}` created: " + ", ".join(reward_text(r) for r in rewards)
                    + (f" · expires <t:{expires}:f>" if expires else " · never expires"), keep=60)
        await log_event(f"🎟️ `?addredeem` by <@{mgr.id}>: `{code}` → {', '.join(rewards)}" + (f" (expires <t:{expires}:f>)" if expires else ""))
        return
    if word == "?removeredeem":
        m = re.match(r"^\?removeredeem\s+(\S+)\s*$", text, re.I)
        if not m:
            await reply("Usage: `?removeredeem CODE`")
            return
        code = m.group(1).upper()
        err = await EXTRAS.remove_code(code)
        if err:
            await reply(f"❌ {err}")
            return
        await reply(f"🗑️ Code `{code}` removed. Nobody can redeem it any more.")
        await log_event(f"🎟️ `?removeredeem` by <@{mgr.id}>: `{code}`")
        return
    if word == "?redeems":
        rows = [f"`{c}` — {', '.join(reward_text(r) for r in v['rewards'])} · "
                + ("permanent default" if v["default"] else (f"expires <t:{v['expires']}:d>" if v["expires"] else "permanent"))
                + f" · used {len(EXTRAS.used.get(c, ()))}×" for c, v in EXTRAS.all_codes().items()]
        await message.channel.send("🎟️ **Redeem codes**\n" + "\n".join(rows), delete_after=120, allowed_mentions=discord.AllowedMentions.none())
        return

    # ---- ?customid ----
    if word == "?customid":
        await message.channel.send(embeds=_customid_embeds(), delete_after=300)
        return

    # ---- ?limitedshop ----
    if word == "?limitedshop":
        parts = text.split(None, 2)
        sub = parts[1].lower() if len(parts) > 1 else ""
        args = parts[2] if len(parts) > 2 else ""
        usage = ("`?limitedshop add <item_id> <price> <start> <end>` — e.g. `?limitedshop add slots_christmas 250 2026-12-01 2026-12-31`\n"
                 "`?limitedshop season newyear <start> <end>` — list the whole New Year set at once\n"
                 "`?limitedshop price <item_id> <new_price>` · `?limitedshop time <item_id> <start> <end>` · "
                 "`?limitedshop remove <item_id>` · `?limitedshop list`\n"
                 f"Dates are `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` (24h) in {LIMIT_RESET_TZ}; an end date with no time lasts to the end of that day.")
        if sub == "list":
            rows = [f"`{i}` — {CATALOG[i]['name']} · {pamt(v['price'])} · <t:{v['start']}:f> → <t:{v['end']}:f> · {_listing_state(i).split(' · ')[0]}"
                    for i, v in sorted(EXTRAS.limited.items(), key=lambda kv: kv[1]["start"])]
            await message.channel.send("🕰️ **Limited shop**\n" + ("\n".join(rows) or "Nothing listed."), delete_after=120,
                                       allowed_mentions=discord.AllowedMentions.none())
            return
        if sub == "season" and args.strip():
            name, _, when = args.strip().partition(" ")
            ids = [i for i, v in CATALOG.items() if v.get("sale") and v.get("season", "").lower().replace(" ", "") == name.lower()]
            period = _parse_period(when.strip())
            if not ids or isinstance(period, str):
                await reply("❌ " + (period if ids else f"I have no season set called `{name}` (try `newyear`).")
                            + "\nUsage: `?limitedshop season newyear <start> <end>`", keep=90)
                return
            if not EXTRAS.ready:
                await reply("❌ The limited shop hasn't loaded from the database yet — try again in a minute.")
                return
            rows = []
            for i in ids:
                err = await EXTRAS.limited_add(i, CATALOG[i]["sale"], period[0], period[1], mgr.id)
                rows.append(f"❌ `{i}`: {err}" if err else f"✅ `{i}` — {pamt(CATALOG[i]['sale'])}")
            await reply(f"<t:{period[0]}:f> → <t:{period[1]}:f>\n" + "\n".join(rows), keep=120)
            await log_event(f"🕰️ `?limitedshop season {name}` by <@{mgr.id}>: {len(ids)} items")
            return
        if sub not in ("add", "price", "time", "remove") or not args.strip():
            await reply("Usage:\n" + usage, keep=90)
            return
        if not EXTRAS.ready:
            await reply("❌ The limited shop hasn't loaded from the database yet — try again in a minute.")
            return
        tok = args.split(None, 1)
        item = resolve_item_id(tok[0])
        if item is None:
            await reply(f"❌ `{tok[0]}` isn't an item ID. See `?customid`.")
            return
        if CATALOG[item].get("listed") and sub in ("add", "price", "time"):
            await reply(f"❌ **{CATALOG[item]['name']}** is already sold in the permanent shop, so it can't be a limited listing.")
            return
        tail = tok[1].strip() if len(tok) > 1 else ""
        if sub == "remove":
            err = await EXTRAS.limited_remove(item)
            msg = f"🗑️ **{CATALOG[item]['name']}** removed from the limited shop. Owners keep it; the design stays in the catalog."
        elif sub in ("add", "price"):
            pm = re.match(r"^([\d,_]+)\s*(?:yarns?|pts?|points?)?\s*(.*)$", tail, re.I | re.S)
            price = int(re.sub(r"[,_]", "", pm.group(1))) if pm and re.sub(r"[,_]", "", pm.group(1)).isdigit() else 0
            if not pm or not 1 <= price <= 10_000_000:
                await reply("❌ The price must be a whole number from 1 to 10,000,000.")
                return
            if sub == "price":
                if pm.group(2).strip():
                    await reply("❌ Usage: `?limitedshop price <item_id> <new_price>`")
                    return
                err = await EXTRAS.limited_update(item, price=price)
                msg = f"✅ **{CATALOG[item]['name']}** now costs {pamt(price)} in the limited shop."
            else:
                period = _parse_period(pm.group(2))
                if isinstance(period, str):
                    await reply("❌ " + period + "\nUsage: `?limitedshop add <item_id> <price> <start> <end>`")
                    return
                err = await EXTRAS.limited_add(item, price, period[0], period[1], mgr.id)
                msg = (f"✅ **{CATALOG[item]['name']}** (`{item}`) added for {pamt(price)}: <t:{period[0]}:f> → <t:{period[1]}:f>. "
                       "It leaves the shop by itself when the time is up; owners keep it.")
        else:  # time
            period = _parse_period(tail)
            if isinstance(period, str):
                await reply("❌ " + period + "\nUsage: `?limitedshop time <item_id> <start> <end>`")
                return
            err = await EXTRAS.limited_update(item, start=period[0], end=period[1])
            msg = f"✅ **{CATALOG[item]['name']}** is now on sale <t:{period[0]}:f> → <t:{period[1]}:f>."
        if err:
            await reply(f"❌ {err}")
            return
        await reply(msg, keep=60)
        await log_event(f"🕰️ `?limitedshop {sub}` by <@{mgr.id}>: `{item}` — {msg}")
        return

    # ---- ?freeze / ?unfreeze / ?frozen ----
    if word in ("?freeze", "?unfreeze"):
        m = re.match(rf"^\?(?:un)?freeze\s+{_MGR_TARGET}\s*(.*)$", text, re.I | re.S)
        if not m:
            await reply(f"Usage: `{word} @user`" + (" `optional reason`" if word == "?freeze" else ""))
            return
        if not POINTS.ready:
            await reply(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
            return
        member = await find_member(m.group(1) or m.group(2))
        if member is None:
            return
        flag = word == "?freeze"
        reason = m.group(3).strip()
        if not POINTS.set_frozen(member.id, flag):
            await reply(f"ℹ️ {member.display_name} is already {'frozen' if flag else 'not frozen'}.")
            return
        await reply(f"🧊 **{member.display_name}** is now frozen (no earning, gambling or trading)." if flag
                    else f"☀️ **{member.display_name}** is unfrozen.")
        await log_event(f"{'🧊' if flag else '☀️'} `{word}` by <@{mgr.id}>: <@{member.id}>" + (f" — {reason}" if reason else ""))
        return
    if word == "?frozen":
        lines = [f"<@{u}>" for u in sorted(POINTS.frozen)]
        await reply("🧊 **Frozen:** " + (", ".join(lines) if lines else "nobody"), keep=60)
        return

    # ---- ?backup / ?restore ----
    if word == "?backup":
        if not POINTS.ready:
            await reply(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
        elif not LOG_CHANNEL_ID:
            await reply("⚠️ Set `LOG_CHANNEL_ID` first — backups are posted to the log channel so they stay private.")
        else:
            await post_backup(f"💾 Backup requested by <@{mgr.id}>")
            await reply("💾 Backup posted to the log channel.")
        return
    if word == "?restore":
        blocked = guard()
        if blocked:
            await reply(blocked)
            return
        if attachment_bytes is None:
            await reply("Attach the backup `.json` file (under 3 MB) to your `?restore` message.")
            return
        data, err = _validate_backup(attachment_bytes)
        if err:
            await reply(f"❌ {err}")
            return
        view = RestoreView(mgr.id, data)
        view.message = await message.channel.send(
            "⚠️ **Restore this backup?**\n"
            + (f"Made <t:{data['created']}:F>" + (f" by Milo {data['bot']}" if data.get("bot") else "") + f" (<t:{data['created']}:R>)\n" if data["created"] else "")
            + f"• {len(data['balance'])} balances ({pfmt(sum(data['balance'].values()))} in the file vs {sum(POINTS.balance.values()):,} now)\n"
            + _restore_diff(data)
            + f"• {len(data['earned'])} leaderboard totals, {len(data['jackpot'])} jackpot counters, {len(data['daily'])} daily streaks, "
            f"{len(data['stats'])} Gamblin records, {len(data['frozen'])} frozen, {len(data['shop'])} shop inventories\n"
            + _extras_summary(data) +
            "Only people **in the file** are changed (everyone else is left alone); the frozen list is set to match the file exactly.\n"
            "This overwrites current numbers and can't be undone — run `?backup` first if you're unsure.",
            view=view, allowed_mentions=discord.AllowedMentions.none(),
        )
        return

    # ---- ?giveitem / ?takeitem (shop designs) ----
    if word in ("?giveitem", "?takeitem"):
        m = re.match(rf"^\?(?:give|take)item\s+{_MGR_TARGET}\s+(\w+)\s*$", text, re.I)
        if not m or resolve_item_id(m.group(3)) is None:
            await reply(f"Usage: `{word} @user item_id` — all IDs are listed by `?customid`.", keep=60)
            return
        if not POINTS.ready:
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        member = await find_member(m.group(1) or m.group(2))
        if member is None:
            return
        item = resolve_item_id(m.group(3))
        item_label_text, was_custom = CATALOG[item]["name"], bool(CATALOG[item].get("custom"))      # read before a take can delete it
        if word == "?giveitem":
            POINTS.grant_item(member.id, item, equip=False)
            await reply(f"🎁 Gave **{item_label_text}** to {member.display_name}.")
        elif POINTS.revoke_item(member.id, item):
            gone = was_custom and item not in CATALOG
            await reply(f"↩️ Took **{item_label_text}** from {member.display_name}."
                        + (" Nobody else had that tag, so it was deleted from the database." if gone else ""))
        else:
            await reply(f"ℹ️ {member.display_name} doesn't own that design.")
            return
        await log_event(f"🛍️ `{word}` by <@{mgr.id}>: <@{member.id}> — {item_label_text} (`{item}`)")
        return

    # ---- ?economy / ?status: reports for the manager ----
    if word == "?economy":
        if not (POINTS.ready and EXTRAS.ready):
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        await message.channel.send(embed=_economy_embed(), delete_after=300, allowed_mentions=discord.AllowedMentions.none())
        return
    if word == "?status":
        await message.channel.send(embed=await _status_embed(), delete_after=300, allowed_mentions=discord.AllowedMentions.none())
        return

    # ---- ?bonus start "Name" daily +20 slots +5 lottery +200 [hours N | days N | until DATE] [ping] [silent] | stop [id|all] | list ----
    if word == "?bonus":
        arg = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        sub = arg.split(None, 1)[0].lower() if arg else ""
        kinds = ", ".join(f"`{k}` ({BONUS_KINDS[k][1]})" for k in BONUS_KINDS)
        usage = ('Usage: `?bonus start "Christmas Boost" daily +20 slots +5 lottery +200 days 1` — kinds: ' + kinds + ".\n"
                 "End time (optional): `hours 12`, `days 2` or `until 2026-12-26` (no end time = it runs until you stop it). Add `ping` for @everyone, `silent` for no announcement.\n"
                 "Start later (optional): `at 2026-12-25 00:00` or `in 2h` (hours/days of the end time then count from that start; it is announced when it starts).\n"
                 "`?bonus list` shows running and scheduled events · `?bonus stop [id|all]` ends or cancels them.")
        if not (POINTS.ready and EXTRAS.ready):
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        if sub in ("", "list", "status"):
            if not EXTRAS.bonus_events:
                await reply("ℹ️ No bonus event is running.\n" + usage, keep=90)
                return
            lines = [f"`{i}` **{e['n']}** — " + " · ".join(f"{k} +{v:,}" for k, v in e["b"].items())
                     + (f" · ⏰ starts <t:{e['s']}:R>" if e.get("s", 0) > time.time() else "")
                     + (f" · ends <t:{e['end']}:R>" if e["end"] else " · until stopped") for i, e in EXTRAS.bonus_events.items()]
            await message.channel.send("🎉 **Bonus events** (running and scheduled)\n" + "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
            return
        if sub in ("stop", "end"):
            word2 = arg.split()[1].lower() if len(arg.split()) > 1 else None
            if word2 == "all":
                targets = list(EXTRAS.bonus_events)
            elif word2 is None and len(EXTRAS.bonus_events) == 1:
                targets = list(EXTRAS.bonus_events)
            elif word2 in EXTRAS.bonus_events:
                targets = [word2]
            else:
                await reply("❌ Which event? " + ("Running: " + ", ".join(f"`{i}`" for i in EXTRAS.bonus_events) if EXTRAS.bonus_events else "None is running.")
                            + " Use `?bonus stop <id>` or `?bonus stop all`.")
                return
            names = []
            for event_id in targets:
                task = _bonus_tasks.pop(event_id, None)
                if task is not None:
                    task.cancel()
                done = await _end_bonus(event_id)
                if done:
                    names.append(done["n"])
            await reply("✅ Stopped: " + (", ".join(f"**{n}**" for n in names) or "nothing (already stopped)") + ". The bonuses no longer apply.")
            return
        if sub not in ("start", "add", "new"):
            await reply(usage, keep=90)
            return
        rest = arg.split(None, 1)[1] if len(arg.split(None, 1)) > 1 else ""
        nm = re.search(r'["“”](.+?)["“”]', rest)
        name = discord.utils.escape_mentions(" ".join(nm.group(1).split()))[:40] if nm else "Bonus event"
        if nm:
            rest = rest[:nm.start()] + " " + rest[nm.end():]
        amounts: dict[str, int] = {}
        for kind in BONUS_KINDS:
            m = re.search(rf"\b{kind}\b\s*[:=]?\s*\+?(\d[\d,]*)", rest, re.I)
            if m:
                amounts[kind] = int(m.group(1).replace(",", ""))
        if not amounts or any(not 1 <= n <= BONUS_KINDS[k][2] for k, n in amounts.items()):
            limits = ", ".join(f"{k} 1-{BONUS_KINDS[k][2]:,}" for k in BONUS_KINDS)
            await reply("❌ Give at least one bonus, within its limit (" + limits + ").\n" + usage, keep=90)
            return
        now = int(time.time())
        start = 0                                                                 # 0 = right now; otherwise a scheduled start
        am = re.search(r"\bat\s+(\d{4}-\d{2}-\d{2})(?:\s+(\d{1,2}:\d{2}))?", rest, re.I)
        im = re.search(r"\bin\s+((?:\d+[dhm])+)\b", rest, re.I)
        if am:
            start = _parse_local_dt(am.group(1) + " " + (am.group(2) or "00:00")) or -1
        elif im:
            parts = re.findall(r"(\d+)([dhm])", im.group(1).lower())
            start = now + sum(int(n) * {"d": 86400, "h": 3600, "m": 60}[u] for n, u in parts)
        elif re.search(r"\b(at|in)\b", rest, re.I):                                # a start word that isn't a time (e.g. "in soon", "in 30s")
            await reply("❌ I didn't understand the start time. Use `at 2026-12-25 00:00` or `in 2h`.")
            return
        if start == -1 or (start and not now + 60 <= start <= now + BONUS_MAX_AHEAD_DAYS * 86400):
            await reply(f"❌ The start time must be at least a minute from now and within {BONUS_MAX_AHEAD_DAYS} days.")
            return
        base = start or now
        end = 0
        dm = re.search(r"\b(hours?|days?)\s*[:=]?\s*(\d+)\b", rest, re.I)
        um = re.search(r"\buntil\s*[:=]?\s*(" + _DATE_ARG + ")", rest, re.I)
        if dm:
            n = int(dm.group(2)) * (3600 if dm.group(1).lower().startswith("h") else 86400)
            end = base + n
        elif um:
            end = _parse_local_dt(um.group(1), end_of_day=True) or -1
        if re.search(r"\b(until|hours?|days?)\b", rest, re.I) and not (dm or um):      # an end time was meant but not understood: never start an open-ended event by accident
            await reply("❌ I didn't understand the end time. Use `hours 12`, `days 2` or `until 2026-12-26`.")
            return
        if end == -1 or (end and not base < end <= base + BONUS_MAX_DAYS * 86400 + 60):
            await reply(f"❌ The end time must be after the start and within {BONUS_MAX_DAYS} days of it.")
            return
        if len(EXTRAS.bonus_events) >= BONUS_MAX_ACTIVE:
            await reply(f"❌ {BONUS_MAX_ACTIVE} bonus events are already running. Stop one with `?bonus stop <id>` first.")
            return
        ping = bool(re.search(r"\bping\b", rest, re.I))
        silent = bool(re.search(r"\bsilent\b", rest, re.I))
        event_id = f"{int(time.time()):x}{random.randrange(16 ** 3):03x}"
        event = {"n": name, "b": amounts, "end": end, "g": message.guild.id, "ch": message.channel.id, "msg": 0, "by": mgr.id, "s": start, "p": ping, "sil": silent}
        sent = None
        if not silent and not start:                                                # a scheduled event is announced when it starts
            try:
                sent = await message.channel.send("@everyone" if ping else None, embed=_bonus_embed(event), allowed_mentions=discord.AllowedMentions(everyone=ping))
            except discord.HTTPException:
                await reply("❌ I couldn't post the announcement here (use `silent` to start without one).")
                return
            event["msg"] = sent.id
        err = await EXTRAS.bonus_create(event_id, event)
        if err:
            if sent is not None:
                try:
                    await sent.delete()
                except discord.HTTPException:
                    pass
            await reply("❌ " + err)
            return
        if end or start:
            _start_bonus_timer(event_id)
        await log_event(f"🎉 `?bonus` by <@{mgr.id}>: `{event_id}` **{name}** " + ", ".join(f"{k} +{v:,}" for k, v in amounts.items())
                        + (f" starts <t:{start}:f>" if start else "") + (f" until <t:{end}:f>" if end else " (until stopped)"))
        await reply(f"✅ Bonus event `{event_id}` " + (f"scheduled for <t:{start}:f> (<t:{start}:R>): " if start else "started: ") + ", ".join(f"{k} +{v:,}" for k, v in amounts.items())
                    + (f", ends <t:{end}:R>." if end else f". It runs until you stop it: `?bonus stop {event_id}`."), keep=30)
        return

    # ---- ?meeting list | end <code|all> | join <code> | setup ----
    if word == "?meeting":
        arg = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        if not (POINTS.ready and EXTRAS.ready):
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        out = await _mt_manager_command(arg, mgr, message.guild)
        await message.channel.send(out[:1900], delete_after=90, allowed_mentions=discord.AllowedMentions.none())
        return

    # ---- ?presentdrop <points> <minutes> [theme] [ping] [message] | end [id] | list ----
    if word == "?presentdrop":
        arg = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        sub = arg.split(None, 1)[0].lower() if arg else ""
        themes = ", ".join(f"`{k}`" for k in PRESENT_THEMES)
        usage = (f"Usage: `?presentdrop <points each> <minutes> [theme] [ping] [your message]`, e.g. `?presentdrop 50 10 christmas ping Merry Christmas!`\n"
                 f"Themes: {themes} (default `gift`). `ping` adds @everyone. Max {PRESENT_MAX_AMOUNT:,} points and {PRESENT_MAX_MINUTES} minutes.\n"
                 "`?presentdrop list` shows running drops · `?presentdrop end [id]` closes one early.")
        if not (POINTS.ready and EXTRAS.ready):
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        if sub in ("", "list", "status"):
            if not EXTRAS.drops:
                await reply("ℹ️ No Present Drop is running.\n" + usage, keep=90)
                return
            lines = [f"`{i}` {PRESENT_THEMES.get(d['theme'], PRESENT_THEMES['gift'])[0]} +{d['amt']:,} each · ends <t:{d['end']}:R> · "
                     f"{len(EXTRAS.drop_claimed.get(i, ()))} claimed · [message](https://discord.com/channels/{d['g']}/{d['ch']}/{d['msg']})"
                     for i, d in EXTRAS.drops.items()]
            await message.channel.send("🎁 **Running Present Drops**\n" + "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
            return
        if sub in ("end", "stop"):
            want = arg.split()[1].lower() if len(arg.split()) > 1 else None
            if want is None and len(EXTRAS.drops) == 1:
                want = next(iter(EXTRAS.drops))
            if want is None or want not in EXTRAS.drops:
                await reply("❌ Which drop? " + ("Running: " + ", ".join(f"`{i}`" for i in EXTRAS.drops) if EXTRAS.drops else "None is running.") + " Use `?presentdrop end <id>`.")
                return
            task = _drop_tasks.pop(want, None)
            if task is not None:
                task.cancel()
            done = await _end_drop(want)
            await reply(f"✅ Closed drop `{want}`: **{done['count']}** claimed {done['amt']:,} each ({done['amt'] * done['count']:,} total)." if done else "ℹ️ That drop was already closed.")
            return
        tok = arg.split()
        try:
            amount, minutes = int(tok[0].replace(",", "")), int(re.sub(r"(?i)m(in(ute)?s?)?$", "", tok[1]))
        except (ValueError, IndexError):
            await reply(usage, keep=90)
            return
        if not 1 <= amount <= PRESENT_MAX_AMOUNT or not 1 <= minutes <= PRESENT_MAX_MINUTES:
            await reply(f"❌ Points each must be 1-{PRESENT_MAX_AMOUNT:,} and the time 1-{PRESENT_MAX_MINUTES} minutes.")
            return
        rest = tok[2:]
        theme = rest.pop(0).lower() if rest and rest[0].lower() in PRESENT_THEMES else "gift"
        ping = bool(rest) and rest[0].lower() == "ping"
        if ping:
            rest.pop(0)
        note = discord.utils.escape_mentions(" ".join(rest))[:300]
        if len(EXTRAS.drops) >= PRESENT_MAX_ACTIVE:
            await reply(f"❌ {PRESENT_MAX_ACTIVE} drops are already running. Close one with `?presentdrop end <id>` first.")
            return
        drop_id = f"{int(time.time()):x}{random.randrange(16 ** 3):03x}"
        drop = {"g": message.guild.id, "ch": message.channel.id, "msg": 0, "amt": amount, "end": int(time.time()) + minutes * 60,
                "theme": theme, "text": note, "by": mgr.id}
        try:
            sent = await message.channel.send("@everyone" if ping else None, embed=_drop_embed(drop), view=_drop_view(drop_id, theme, minutes * 60),
                                              allowed_mentions=discord.AllowedMentions(everyone=ping))
        except discord.HTTPException:
            await reply("❌ I couldn't post the drop here (do I have permission to send messages and embeds?).")
            return
        drop["msg"] = sent.id
        err = await EXTRAS.drop_create(drop_id, drop)
        if err:
            try:
                await sent.delete()
            except discord.HTTPException:
                pass
            await reply("❌ " + err)
            return
        _start_drop_timer(drop_id)
        await log_event(f"🎁 `?presentdrop` by <@{mgr.id}>: `{drop_id}` {theme}, {amount:,} each for {minutes} min in <#{message.channel.id}>.")
        await reply(f"✅ Drop `{drop_id}` started: **{amount:,}** each for **{minutes} min**. It closes by itself (or `?presentdrop end {drop_id}`).", keep=30)
        return

    # ---- ?preview item_id: see any design (even ones not in the shop) on yourself; nothing is bought or changed ----
    if word == "?preview":
        parts = text.split()
        if len(parts) != 2:
            await reply("Usage: `?preview item_id` — e.g. `?preview slots_newyear`. All IDs: `?customid`", keep=60)
            return
        raw = parts[1].lower()
        classic = {v: k for k, v in _CLASSIC_PREVIEW.items()}
        item = resolve_item_id(raw) or (raw if raw in classic else None)
        if item is None:
            close = difflib.get_close_matches(raw, [*CATALOG, *classic], n=3, cutoff=0.6)
            await reply(f"❌ I don't know `{parts[1][:40]}`." + (f" Did you mean {', '.join(f'`{c}`' for c in close)}?" if close else "") + " All IDs: `?customid`", keep=60)
            return
        label = CATALOG[item]["name"] if item in CATALOG else _CAT_NONE_LABEL[classic[item]]
        try:
            embed = _shop_preview(mgr.id, item, mgr)
            await message.channel.send(f"👀 Preview of **{label}** (`{item}`) on your own data. Nothing was bought or changed.",
                                       embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await reply("❌ Discord wouldn't show that preview.")
        return

    # ---- ?newplayertag "text" @user: a custom player tag for one person ----
    if word == "?newplayertag":
        m = re.match(rf'^\?newplayertag\s+["“”](.+?)["“”]\s+{_MGR_TARGET}\s*$', text, re.I | re.S)
        label = clean_tag_label(m.group(1)) if m else None
        if not m or label is None:
            await reply(f'Usage: `?newplayertag "🥇 S00 Rank 1" @user` — the tag is 2–{CUSTOM_TAG_MAX} characters, one line, emoji welcome.', keep=60)
            return
        if not POINTS.ready:
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        member = await find_member(m.group(2) or m.group(3))
        if member is None:
            return
        item = custom_tag_id(label)
        if item in CATALOG and not CATALOG[item].get("custom"):
            await reply("❌ That text is already a shop tag — use `?giveitem` for it.")
            return
        if POINTS.owns(member.id, item):
            await reply(f"ℹ️ {member.display_name} already has the tag **{CATALOG[item]['name']}**.")
            return
        item = POINTS.grant_custom_tag(member.id, label)
        auto = style_of(member.id, "tag") == "classic"
        if auto:
            POINTS.equip(member.id, "tag", item)
        await reply(f"🎖️ Gave **{CATALOG[item]['name']}** to {member.display_name}" + (" and equipped it." if auto else " — they can equip it in `/inventory`.")
                    + f"\nRemove it with `?takeitem {member.mention} {item}`")
        await log_event(f"🎖️ `?newplayertag` by <@{mgr.id}>: <@{member.id}> — {CATALOG[item]['name']} (`{item}`)")
        return

    # ---- ?getplayertag @user: every player tag they own ----
    if word == "?getplayertag":
        m = _ONLY_TARGET_RE.match(text)
        if not m:
            await reply("Usage: `?getplayertag @user`", keep=60)
            return
        if not POINTS.ready:
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        member = await find_member(m.group(1) or m.group(2))
        if member is None:
            return
        tags = _owned_in(member.id, "tag")
        worn = style_of(member.id, "tag")
        if not tags:
            await reply(f"ℹ️ {member.display_name} has no player tags.")
            return
        kind = lambda i: "custom" if CATALOG[i].get("custom") else ("shop" if CATALOG[i].get("price") else "reward")
        lines = [f"{'✅' if i == worn else '▫️'} {item_name(i)} · `{i}` · {kind(i)}" for i in tags]
        e = discord.Embed(title=f"🎖️ Player tags of {member.display_name}", description="\n".join(lines)[:4000], color=discord.Color.teal())
        e.set_footer(text="✅ = equipped · Remove one with ?takeitem @user item_id (a custom tag nobody else has is deleted completely)")
        await message.channel.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        return

    # ---- ?resetpreview: see the midnight message without pinging anyone ----
    if word == "?resetpreview":
        await message.channel.send(
            "👀 **Preview** of the midnight announcement (the real one pings @everyone"
            + ("" if RESET_ANNOUNCE_CHANNEL_ID else " — but `RESET_ANNOUNCE_CHANNEL_ID` isn't set, so it's currently OFF")
            + "):",
            embed=_reset_announce_embed(), delete_after=60, allowed_mentions=discord.AllowedMentions.none(),
        )
        return

    # ---- ?announce ----
    if word == "?announce":
        await _do_announce(message, reply)
        return

    # ---- ?mmhelp (MILO_ROLE_ID and managers) ----
    if word == "?mmhelp":
        e = discord.Embed(title="🧰 Milo role commands", color=discord.Color.teal(),
                          description="These are the only management commands the Milo role can use (six).")
        e.add_field(name="Commands", inline=False, value=(
            "`?send message` — speak as Milo in this channel (attach images/files if you like)\n"
            "`?announce Title | message` — post a fancy embed (optional `#channel` and `--ping` for @everyone), e.g. `?announce --ping Movie night | 8pm in voice!`\n"
            "`?snapshot` — post everyone's balances to the log channel\n"
            "`?gamblin schedule list` — see today's daily games and anything scheduled (read-only)\n"
            "`?check @user` — a player's balance, rank, spins, streak, frozen status\n"
            "`?balances` — everyone's balances right now"))
        e.set_footer(text="Anything that changes balances, shop, codes or leaderboards needs the Manager role.")
        await message.channel.send(embed=e, delete_after=120)
        return

    # ---- ?mhelp (full managers only) ----
    if word == "?mhelp":
        e = discord.Embed(title="🛠️ Manager commands", description="Full Manager role only. Milo-role members see `?mmhelp` instead.", color=discord.Color.dark_teal())
        e.add_field(name="💰 Player management", inline=False, value=(
            f"`?give @user +300` / `-40` — add or remove {PTS_NAME} (optional note) · `?set @user 500` — exact balance · `?undo` — reverse the last ?give / ?set\n"
            f"`?check @user` · `?balances` · `?resetspins @user` — restore today's spins\n"
            "`?freeze @user [reason]` / `?unfreeze @user` / `?frozen` — stop (or allow) earning, gambling and trading\n"
            "`?giveitem @user item_id` / `?takeitem @user item_id` — give or remove any design, inspect card or tag\n"
            '`?newplayertag "🥇 S00 Rank 1" @user` — make a custom player tag for that person · `?getplayertag @user` — list their tags and IDs (remove one with `?takeitem`)'))
        e.add_field(name="🎟️ Redeem codes", inline=False, value=(
            "`?addredeem CODE +50,daily_christmas,slots_christmas [expires:2026-12-31]` — rewards are Yarns amounts and/or IDs; all are checked first\n"
            "`?removeredeem CODE` — delete a custom code · `?redeems` — list codes and how often each was used\n"
            "Permanent defaults: `MILO_GIFTS` (+50), `MILO_TAG` (Zealous tag)"))
        e.add_field(name="🎉 Events & reports", inline=False, value=(
            "`?presentdrop <points> <minutes> [theme] [ping] [message]` — a time-limited gift everybody can grab once (themes: christmas, newyear, birthday, halloween, valentine, easter, party, gift) · `?presentdrop list` · `?presentdrop end [id]`\n"
            "`?meeting list` · `?meeting end <code|all>` · `?meeting join <code>` · `?meeting setup` — private voice meetings (`/meet`): see them, end any, join any, lock the rooms\n"
            "`?eventgive @name` — let someone give anonymous gifts with `?surprise` (they get told to use `?shelp`) · `?eventgive remove @name` · `?eventgive list` · `?surprise status` · `?surprise stop` — secret, DMs only, see `?shelp`\n"
            "`?bonus start \"Name\" daily +20 slots +5 lottery +200 [hours N|days N|until DATE]` — extra rewards for an event (daily reward, free slots spins, lottery pot) · `?bonus list` · `?bonus stop [id|all]`\n"
            "`?status` — is Milo healthy? (database, last save, unsaved changes, running events, uptime, version) \n"
            "`?economy` — where the points came from and went (and a shop price check)"))
        e.add_field(name="🕰️ Limited shop & IDs", inline=False, value=(
            "`?preview item_id` — see any design on yourself (even seasonal ones not in the shop), nothing is bought\n"
            "`?customid` — every design / inspect card / tag / 777-style ID, including seasonal and unlisted ones\n"
            "`?limitedshop add <item_id> <price> <start> <end>` — e.g. `add slots_christmas 250 2026-12-01 2026-12-31`\n"
            "`?limitedshop season newyear <start> <end>` — the whole New Year set\n"
            "`?limitedshop price <item_id> <new_price>` · `?limitedshop time <item_id> <start> <end>` · "
            "`?limitedshop remove <item_id>` · `?limitedshop list`\n"
            f"Dates: `YYYY-MM-DD` or `YYYY-MM-DD HH:MM`, in {LIMIT_RESET_TZ}"))
        e.add_field(name="🎲 Gamblin & schedule", inline=False, value=(
            "`?gamblin` — pick a game, ping everyone and start it · `?gamblin duck` (`slots`, `bj`, `roulette`, `crash`, `dice`, `hilo`) — start now · `?gamblin stop`\n"
            "`?gamblin schedule duck 8pm` / `?gamblin schedule 8pm` — announce + auto-start later\n"
            "`?gamblin schedule list` — today's daily games + manual ones (read-only) · `?gamblin schedule cancel`\n"
            "`?resetpreview` — preview the midnight announcement (no ping)"))
        e.add_field(name="🏆 Leaderboard", inline=False, value=(
            "`?resetleaderboard sname:Christmas snum:Season 01` — archive this season and start a fresh board (asks to confirm). "
            "Balances and lifetime stats never change. Past seasons: `/leaderboard season:`"))
        e.add_field(name="📢 Chat, backups & saving", inline=False, value=(
            "`?announce Title | message` (`#channel`, `--ping`) · `?send` — speak as Milo (Milo role too) · `?rolemenu` — post the self-role menu\n"
            f"`?backup` / `?restore` (attach file) · `?snapshot` — everyone's {PTS_NAME} to the log channel · `?updateDB` — save to Upstash now"))
        e.set_footer(text="Balance changes never touch the leaderboard. Daily games: see DAILY_* env vars.")
        await message.channel.send(embed=e, delete_after=240)
        return
    return True


