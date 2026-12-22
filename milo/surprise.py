# Milo / surprise.py: the anonymous gift: ?surprise, ?shelp, ?eventgive.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 🎅 SURPRISE: a person a manager allowed (?eventgive) secretly gives the SAME amount of their own points to everybody (or to
# some named people). Milo shows them a preview first. Optional guessing game ("find the giver"): while it runs nobody's points
# are shown to others, everybody who got the gift can vote once, and Milo pays a bonus (a % of the gift) to every right guess.
#   ?eventgive @name | remove @name | list      manager only: who may use ?surprise
#   ?surprise <points each> "<message>" <yes|no> [theme] [at DATE TIME | in 2h] <everyone | specific name name ...>
#   ?surprise cancel | status | stop            (stop is manager only)       ?shelp  the guide
# All of these work in a DM with Milo. In a server Milo deletes the message at once and answers in DMs, so the giver is never
# shown. Everything is logged to the log channel (managers only). One surprise at a time. It survives a restart.
# ---------------------------------------------------------------------------
SURPRISE_MIN_BALANCE = _env_int("SURPRISE_MIN_BALANCE", 50)         # a person needs at least this much to get a gift
SURPRISE_BONUS_PERCENT = _env_int("SURPRISE_BONUS_PERCENT", 30)     # Milo pays this % of the gift to everyone who finds the giver
SURPRISE_MAX_AMOUNT = _env_int("SURPRISE_MAX_AMOUNT", 100_000)      # most points per person (a typo guard)
SURPRISE_TEXT_MAX = 400
SURPRISE_REVEAL_SECONDS = 400                                       # 6 min 40 s between "the real Santa was..." and the name
SURPRISE_DM_GAP = 2.0                                               # seconds between two DMs (Discord is strict about bulk DMs)
SURPRISE_VOTE_HOURS = (1, 6, 12, 24, 48)
SURPRISE_DEFAULT_HOURS = 24
SURPRISE_MAX_DAYS_AHEAD = 370
SV_PREFIX = "sv:"
SURPRISE_THEMES: dict[str, dict] = {
    # "line": how the gift is announced · "the"/"giver": how the giver is called · "date": (month, day) the wizard offers as start time
    "xmas": {"emoji": "🎅", "name": "Christmas", "title": "A surprise from Santa!", "line": "The Santa has given you", "the": "the Santa", "giver": "Santa",
             "color": 0xE74C3C, "aliases": ("christmas", "santa"), "date": (12, 25),
             "default_text": "Ho ho ho! 🎅 Merry Christmas! A little surprise from Santa, enjoy!"},
    "newyear": {"emoji": "🎆", "name": "New Year", "title": "A New Year surprise!", "line": "The New Year spirit has given you", "the": "the New Year spirit",
                "giver": "New Year spirit", "color": 0xF1C40F, "aliases": ("new-year", "ny"), "date": (1, 1),
                "default_text": "Happy New Year! 🎆 May this year bring you lots of joy. Enjoy this little surprise!"},
    "birthday": {"emoji": "🎂", "name": "Birthday", "title": "A birthday surprise!", "line": "A birthday friend has given you", "the": "the birthday friend",
                 "giver": "birthday friend", "color": 0xE91E63, "aliases": ("bday",), "date": None,
                 "default_text": "🎂 Happy birthday! Here is a little surprise just for you. Enjoy!"},
    "halloween": {"emoji": "🎃", "name": "Halloween", "title": "A spooky surprise!", "line": "The Pumpkin King has given you", "the": "the Pumpkin King",
                  "giver": "Pumpkin King", "color": 0xE67E22, "aliases": ("spooky",), "date": (10, 31),
                  "default_text": "👻 Boo! The Pumpkin King left you a spooky surprise. Enjoy!"},
    "general": {"emoji": "🎁", "name": "General", "title": "A surprise for you!", "line": "The surprise giver gave you", "the": "the surprise giver",
                "giver": "surprise giver", "color": 0x9B59B6, "aliases": ("normal", "gift", "surprise"), "date": None,
                "default_text": "A little surprise just for you. Enjoy! 🎁"},
}
_SG_WORDS = {"?surprise", "?shelp", "?eventgive"}
_sg_tasks: dict[str, asyncio.Task] = {}
_SG_TEXT_RE = re.compile(r'^\s*[“"](.*?)[”"](?=\s+(?:yes|no)\b)\s*', re.I | re.S)
_SG_USAGE = ('Usage: `?surprise <points each> "<your message>" <yes/no> <theme> [at 2026-12-25 00:00 | in 2h] <everyone | specific names>`\n'
             'Example: `?surprise 100 "Merry Christmas!" yes xmas everyone` · full guide: `?shelp`')


def _sg_theme_key(token: str) -> str | None:
    t = token.lower()
    for key, th in SURPRISE_THEMES.items():
        if t == key or t in th["aliases"]:
            return key
    return None


def _sg_guild() -> discord.Guild | None:
    """The one server Milo lives in (DMs have no server, so we look it up)."""
    if ALLOWED_GUILD_ID:
        return bot.get_guild(ALLOWED_GUILD_ID)
    return bot.guilds[0] if len(bot.guilds) == 1 else None


async def _sg_member(guild, uid: int) -> discord.Member | None:
    member = guild.get_member(uid)
    if member is None:
        try:
            member = await guild.fetch_member(uid)
        except (discord.HTTPException, AttributeError):
            member = None
    return member


async def _sg_channel(cid: int | None):
    if not cid:
        return None
    try:
        return bot.get_channel(cid) or await bot.fetch_channel(cid)
    except Exception:
        return None


def _sg_short_names(members) -> dict[str, discord.Member]:
    """Short, typeable names: 'Archo ✨' -> 'archo'. Two people with the same short name get 2, 3 ... (lowest user id keeps the plain one)."""
    out: dict[str, discord.Member] = {}
    for m in sorted((m for m in members if not m.bot), key=lambda x: x.id):
        words = (m.display_name or "").split()
        base = re.sub(r"[\W_]+", "", words[0].lower()) if words else ""
        base = (base or re.sub(r"[\W_]+", "", (m.name or "").lower()) or "user")[:12]
        key, n = base, 2
        while key in out:
            key, n = f"{base}{n}", n + 1
        out[key] = m
    return out


def _sg_resolve(guild, names: list[str]) -> tuple[list[discord.Member], list[str]]:
    """Typed names -> members. Accepts the short name, the username, a pasted <@id> or a plain user id."""
    short = _sg_short_names(guild.members)
    by_username = {(m.name or "").lower(): m for m in guild.members if not m.bot}
    found: dict[int, discord.Member] = {}
    unknown: list[str] = []
    for raw in names:
        tok = raw.strip().lstrip("@").lower()
        if not tok:
            continue
        m = re.fullmatch(r"<@!?(\d+)>|(\d{15,20})", tok)
        member = guild.get_member(int(m.group(1) or m.group(2))) if m else (short.get(tok) or by_username.get(tok))
        if member is None or member.bot:
            unknown.append(raw.strip()[:30])
        else:
            found[member.id] = member
    return list(found.values()), unknown


def _sg_names_text(guild) -> str:
    lines = [f"`{k}` — {m.display_name}" for k, m in _sg_short_names(guild.members).items()]
    return ("👥 **Names you can type** (after the word `specific`, with a space between them). You can also type `everyone`.\n"
            + "\n".join(lines))[:1900]


def _sg_names_view() -> discord.ui.View:
    view = discord.ui.View(timeout=None)                              # no callback: the raw on_interaction listener answers it
    view.add_item(discord.ui.Button(label="Names", emoji="👥", custom_id=SV_PREFIX + "names", style=discord.ButtonStyle.secondary))
    return view


def _sg_parse_when(tokens: list[str]) -> tuple[int, str | None]:
    """Consumes 'at DATE [TIME]' or 'in 2h30m' from the front of tokens. Returns (unix time, error)."""
    kind = tokens.pop(0).lower()
    if not tokens:
        return 0, f"After `{kind}` I need a time, e.g. `at 2026-12-25 00:00` or `in 2h`."
    now = int(time.time())
    if kind == "in":
        m = re.fullmatch(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?", tokens.pop(0).lower())
        if not m or not any(m.groups()):
            return 0, "I couldn't read that time. Use days/hours/minutes like `in 2h`, `in 30m` or `in 1d12h`."
        secs = int(m.group(1) or 0) * 86400 + int(m.group(2) or 0) * 3600 + int(m.group(3) or 0) * 60
        when = now + secs
    else:
        text = tokens.pop(0)
        if tokens and re.fullmatch(r"\d{1,2}:\d{2}", tokens[0]):
            text += " " + tokens.pop(0)
        when = _parse_local_dt(text)
        if when is None:
            return 0, "I couldn't read that date. Use `at 2026-12-25 00:00` (24-hour time, year-month-day)."
    if when < now + 60:
        return 0, "That time is not in the future. Pick a time at least a minute from now."
    if when > now + SURPRISE_MAX_DAYS_AHEAD * 86400:
        return 0, f"That is too far away (the limit is {SURPRISE_MAX_DAYS_AHEAD} days)."
    return when, None


def _sg_parse(arg: str) -> tuple[dict | None, str]:
    """The text after '?surprise' -> (plan, ''), or (None, what is wrong)."""
    m = re.match(r"\s*([\d,]+)\s+(.*)$", arg, re.S)
    if not m or not m.group(1).replace(",", "").isdigit():
        return None, "Start with how many points EACH person gets, e.g. `100`."
    amount = int(m.group(1).replace(",", ""))
    if not 1 <= amount <= SURPRISE_MAX_AMOUNT:
        return None, f"Points each must be 1-{SURPRISE_MAX_AMOUNT:,}."
    rest = m.group(2)
    t = _SG_TEXT_RE.match(rest)
    if not t:
        return None, 'Put your message in quotes, then `yes` or `no`: `"Merry Christmas!" yes`.'
    text = discord.utils.escape_mentions(t.group(1).strip())
    if not text:
        return None, "Your message is empty."
    if len(text) > SURPRISE_TEXT_MAX:
        return None, f"Your message is too long ({len(text)}/{SURPRISE_TEXT_MAX} characters)."
    tokens = rest[t.end():].split()
    find = tokens.pop(0).lower() == "yes"
    theme = "general"
    if tokens and (key := _sg_theme_key(tokens[0])):
        theme = key
        tokens.pop(0)
    elif tokens and tokens[0].lower() not in ("at", "in", "everyone", "specific"):
        return None, f"I don't know the theme `{tokens[0][:20]}`. Themes: " + ", ".join(f"`{k}`" for k in SURPRISE_THEMES) + "."
    at = 0
    if tokens and tokens[0].lower() in ("at", "in"):
        at, err = _sg_parse_when(tokens)
        if err:
            return None, err
    if not tokens or tokens[0].lower() not in ("everyone", "specific"):
        return None, "Last, say who gets it: `everyone` or `specific archo kiki`."
    aud = tokens.pop(0).lower()
    names = [n for n in re.split(r"[\s,]+", " ".join(tokens)) if n]
    if aud == "everyone" and names:
        return None, "After `everyone` there should be nothing else. For named people use `specific archo kiki`."
    if aud == "specific" and not names:
        return None, "After `specific` type the names, e.g. `specific archo kiki`. Press the 👥 Names button to see them."
    return {"amt": amount, "text": text, "find": find, "theme": theme, "at": at, "aud": aud, "names": names, "uids": []}, ""


def _sg_recipients(guild, ev: dict) -> tuple[list[discord.Member], list[discord.Member]]:
    """(people who get the gift, people left out for having too few points). The GIVER is on the list when it is 'everyone' (or when they
    named themselves): they get the same message, so being the only one without a gift can't give them away. They pay only for the
    others and need no minimum. Never bots or frozen players."""
    giver = ev["by"]
    pool = [guild.get_member(u) for u in ev["uids"]] if ev["aud"] == "specific" else list(guild.members)
    ok, low = [], []
    for m in sorted((m for m in pool if m is not None), key=lambda x: x.id):
        if m.bot:
            continue
        if m.id == giver:
            ok.append(m)
        elif m.id in POINTS.frozen:
            continue
        else:
            (ok if POINTS.points(m.id) >= SURPRISE_MIN_BALANCE else low).append(m)
    return ok, low


def _sg_bonus(amount: int) -> int:
    return max(1, amount * SURPRISE_BONUS_PERCENT // 100)


def _sg_quote(text: str) -> str:
    return "\n".join("> " + line for line in text.split("\n"))


def _sg_embed(ev: dict, dm: bool) -> discord.Embed:
    th = SURPRISE_THEMES[ev["theme"]]
    e = discord.Embed(title=f"{th['emoji']} {th['title']}", color=discord.Color(th["color"]),
                      description=f"{th['emoji']} **{th['line']} +{pfmt(ev['amt'])}!**\n\n{_sg_quote(ev['text'])}")
    e.set_footer(text="Sent to you by Milo 🐾" if dm else "Surprise! 🐾 Check your private messages from Milo too.")
    return e


def _sg_vote_embed(ev: dict, closed_note: str = "") -> discord.Embed:
    th = SURPRISE_THEMES[ev["theme"]]
    if closed_note:
        return discord.Embed(title=f"🔎 Find {th['the']} — closed", color=discord.Color.light_grey(), description=closed_note)
    return discord.Embed(
        title=f"🔎 Find {th['the']}!", color=discord.Color(th["color"]),
        description=(f"Somebody secretly gave everyone **{pfmt(ev['amt'])}**. Who was it?\n\n"
                     "Pick a name in the menu below. **One vote each, and you can't change it.** Only people who got the surprise can vote.\n"
                     f"💰 A right guess gets **+{pfmt(ev['bonus'])}** from Milo (not from the giver).\n\n"
                     f"⏰ Voting ends <t:{ev['end']}:R> (<t:{ev['end']}:f>)\n🗳️ **{len(ev['votes'])}/{len(ev['voters'])}** voted"))


def _sg_vote_view(eid: str, disabled: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)                              # no callback: the raw on_interaction listener handles it
    view.add_item(discord.ui.UserSelect(custom_id=f"{SV_PREFIX}v:{eid}", placeholder="Who gave the surprise? Pick a name…",
                                        min_values=1, max_values=1, disabled=disabled))
    return view


def _sg_chunk_mentions(uids: list[int]) -> list[str]:
    chunks, cur = [], ""
    for u in uids:
        piece = f"<@{u}> "
        if len(cur) + len(piece) > 1800:
            chunks.append(cur.strip())
            cur = ""
        cur += piece
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


async def _sg_dm_user(uid: int, text: str, **kw) -> bool:
    """A private message to one person. Never raises."""
    try:
        user = bot.get_user(uid) or await bot.fetch_user(uid)
        await user.send(text or None, **kw)
        return True
    except Exception:
        logger.warning("Couldn't DM %s", uid)
        return False


def _sg_ensure_task() -> None:
    ev = EXTRAS.surprise
    old = _sg_tasks.get(ev["id"]) if ev is not None else None
    if ev is not None and (old is None or old.done()):
        task = asyncio.create_task(_sg_run(ev["id"]))
        _sg_tasks[ev["id"]] = task
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)


async def _sg_cancel_start(ev: dict, why: str) -> None:
    await EXTRAS.sg_clear()
    await _sg_dm_user(ev["by"], f"❌ Your surprise did not start: {why}\nNothing was taken from you.")
    await log_event(f"🎅 Surprise `{ev['id']}` by <@{ev['by']}> was cancelled before it started: {why}")


async def _sg_post_vote(ev: dict, guild) -> bool:
    """Post (or re-post after a restart) the voting message in the lottery channel. Saves where it is."""
    ch = await _sg_channel(LOTTERY_CHANNEL_ID or RESET_ANNOUNCE_CHANNEL_ID)
    if ch is None:
        await log_event(f"⚠️ Surprise `{ev['id']}`: I couldn't reach the lottery/announcement channel, so there is no voting message.")
        return False
    try:
        sent = await ch.send(embed=_sg_vote_embed(ev), view=_sg_vote_view(ev["id"]), allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        await log_event(f"⚠️ Surprise `{ev['id']}`: posting the voting message failed.")
        return False
    ev["ch"], ev["msg"] = ch.id, sent.id
    err = await EXTRAS.sg_save(ev)
    if err:
        logger.warning("Surprise %s: %s", ev["id"], err)
    return True


async def _sg_refresh_vote(ev: dict, note: str = "") -> None:
    if not ev.get("msg"):
        return
    msg = await _drop_message(ev)
    if msg is None:
        return
    try:
        await msg.edit(embed=_sg_vote_embed(ev, note), view=_sg_vote_view(ev["id"], disabled=bool(note)))
    except discord.HTTPException:
        logger.warning("Couldn't update the surprise voting message %s", ev["msg"])


async def _sg_send_dms(ev: dict, members: list, vote_url: str | None) -> None:
    """One DM at a time with a gap (bulk DMs get bots flagged). People with DMs closed still got the points and the announcement."""
    sent, failed = 0, []
    find_text = (f"🔎 **Find the person who gave you this surprise to get +{pfmt(ev['bonus'])} more!**\n"
                 f"Pick a name here: {vote_url}\nOne vote each — and don't count on the points board to help you 😼") if ev["find"] and vote_url else None
    for i, m in enumerate(members):
        if i:
            await asyncio.sleep(SURPRISE_DM_GAP)
        try:
            await m.send(embed=_sg_embed(ev, dm=True))
            if find_text:
                await m.send(find_text)
            sent += 1
        except (discord.Forbidden, discord.HTTPException):
            failed.append(m.display_name)
    report = f"📨 Surprise messages: **{sent}** sent" + (f", **{len(failed)}** could not be sent (private messages closed): {', '.join(failed)[:300]}. They still got the points." if failed else ".")
    await _sg_dm_user(ev["by"], report)
    await log_event(f"📨 Surprise `{ev['id']}` DMs: {sent} sent, {len(failed)} failed" + (f" ({', '.join(failed)[:300]})" if failed else "") + ".")


async def _sg_start(eid: str) -> None:
    """The moment the surprise really begins: points move, people are told, the game (if any) opens."""
    ev = EXTRAS.surprise
    if ev is None or ev["id"] != eid or ev["phase"] != "scheduled":
        return
    while GAMBLIN is not None:                                        # balance changes would clash with held bets
        await asyncio.sleep(15)
    guild = _sg_guild()
    if guild is None or not POINTS.ready:
        await _sg_cancel_start(ev, "I can't reach the server or the points database right now.")
        return
    async with EXTRAS._sg_lock:
        ev = EXTRAS.surprise
        if ev is None or ev["id"] != eid or ev["phase"] != "scheduled":
            return
        giver = ev["by"]
        ok, _low = _sg_recipients(guild, ev)
        others = [m for m in ok if m.id != giver]                      # the giver may be on the list too, but pays only for the others
        if not others:
            await _sg_cancel_start(ev, f"nobody else has at least {pamt(SURPRISE_MIN_BALANCE)} right now.")
            return
        cost = ev["amt"] * len(others)
        if POINTS.points(giver) < cost:
            await _sg_cancel_start(ev, f"it costs {pamt(cost)} ({pamt(ev['amt'])} × {len(others)} people) and you have {pamt(POINTS.points(giver))}.")
            return
        voters = [m.id for m in others if not (is_full_manager(m) or is_limited_manager(m))]
        find = ev["find"] and bool(voters)
        gap = ev.get("gap", 0)
        now = int(time.time())
        order = [m.id for m in ok]
        if gap:
            random.shuffle(order)                                      # a spread-out delivery must not follow any pattern
        span = gap * (len(order) - 1) if gap else 0
        live = dict(ev, phase="live", find=find, rec=order, voters=voters if find else [], votes={}, started=now, done=[], open=not gap,
                    bonus=_sg_bonus(ev["amt"]), end=(now + ev["dur"]) if (find and not gap) else 0, msg=0, ch=0, right=[],
                    hard=(now + span + ev["dur"] + SURPRISE_REVEAL_SECONDS + 3600) if find else 0)
        err = await EXTRAS.sg_save(live)
        if err:
            await _sg_cancel_start(ev, err + " Nothing was taken from you.")
            return
        POINTS.add_balance(giver, -cost)                              # a transfer: the same points move, none are created or destroyed
        if not gap:
            for m in others:
                POINTS.add_balance(m.id, ev["amt"])                   # (spread-out gifts are credited one by one in _sg_deliver)
        ev = live
    await log_event(f"🎅 Surprise `{eid}` started by <@{ev['by']}>: **{pamt(ev['amt'])}** each to **{len(others)}** people ({pamt(cost)} from the giver"
                    f"{', who is on the list too' if len(ok) > len(others) else ''}), theme `{ev['theme']}`, game {'ON, points hidden' if ev['find'] else 'off'}, "
                    + (f"one gift every {gap // 60} min (about {span // 60} min in all)." if gap else "all at once."))
    if gap:
        return                                                        # _sg_run takes it from here: _sg_deliver, then the vote opens
    vote_url = None
    if ev["find"]:
        if await _sg_post_vote(ev, guild):
            vote_url = f"https://discord.com/channels/{ev['g']}/{ev['ch']}/{ev['msg']}"
    # the announcement
    ch = await _sg_channel(RESET_ANNOUNCE_CHANNEL_ID)
    if ch is None:
        await log_event(f"⚠️ Surprise `{eid}`: I couldn't reach the announcement channel (RESET_ANNOUNCE_CHANNEL_ID). The DMs still go out.")
    else:
        try:
            if ev["aud"] == "everyone":
                await ch.send("@everyone", embed=_sg_embed(ev, dm=False), allowed_mentions=discord.AllowedMentions(everyone=True, roles=False, users=False))
            else:
                chunks = _sg_chunk_mentions(ev["rec"]) or [None]
                await ch.send(chunks[0], embed=_sg_embed(ev, dm=False), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
                for extra in chunks[1:]:
                    await ch.send(extra, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
            if ev["find"] and vote_url:
                await ch.send(f"🔎 **Find the person who gave you this surprise to get +{pfmt(ev['bonus'])} more!**\nVote here: {vote_url}",
                              allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await log_event(f"⚠️ Surprise `{eid}`: posting the announcement failed.")
    task = asyncio.create_task(_sg_send_dms(ev, [m for m in ok], vote_url))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    if not ev["find"]:
        await EXTRAS.sg_clear()                                       # no game: it is finished (the DMs carry on by themselves)


async def _sg_open_vote(eid: str) -> None:
    """Spread-out gifts: everybody has theirs now, so the voting message goes up and the voting time starts."""
    guild = _sg_guild()
    async with EXTRAS._sg_lock:
        ev = EXTRAS.surprise
        if ev is None or ev["id"] != eid or ev["phase"] != "live" or ev["open"]:
            return
        now = int(time.time())
        ev.update(open=True, end=now + ev["dur"], hard=now + ev["dur"] + SURPRISE_REVEAL_SECONDS + 3600)
        err = await EXTRAS.sg_save(ev)
        if err:
            logger.warning("Surprise %s: %s", eid, err)
    posted = await _sg_post_vote(ev, guild)
    ch = await _sg_channel(RESET_ANNOUNCE_CHANNEL_ID)
    if posted and ch is not None:
        url = f"https://discord.com/channels/{ev['g']}/{ev['ch']}/{ev['msg']}"
        chunks = _sg_chunk_mentions(ev["voters"])
        text = (f"🔎 **Everybody has their gift now! Find the person who gave you this surprise to get +{pfmt(ev['bonus'])} more!**\n"
                f"Vote here: {url}\n⏰ Voting ends <t:{ev['end']}:R>")
        try:
            await ch.send((chunks[0] + "\n" if chunks else "") + text, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
            for extra in chunks[1:]:
                await ch.send(extra, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
        except discord.HTTPException:
            await log_event(f"⚠️ Surprise `{eid}`: posting the 'voting is open' message failed.")
    await log_event(f"🔎 Surprise `{eid}`: every gift is delivered, voting is open until <t:{ev['end']}:f>.")


async def _sg_deliver(eid: str) -> None:
    """Gifts that are spread out ('one every 10 min'): one person at a time, at their own time. For each: the points, the private message
    and a small line in the announcement channel. Every step is saved first, so a restart carries on without paying anybody twice."""
    guild = _sg_guild()
    failed: list[str] = []
    while True:
        ev = EXTRAS.surprise
        if ev is None or ev["id"] != eid or ev["phase"] != "live" or ev["open"]:
            return
        todo = [(i, u) for i, u in enumerate(ev["rec"]) if u not in ev["done"]]
        if not todo:
            break
        idx, uid = todo[0]
        await asyncio.sleep(max(0, ev["started"] + idx * ev["gap"] - time.time()))
        async with EXTRAS._sg_lock:
            ev = EXTRAS.surprise
            if ev is None or ev["id"] != eid or ev["phase"] != "live" or uid in ev["done"]:
                continue
            m = await _sg_member(guild, uid) if guild is not None else None
            ev["done"].append(uid)
            err = await EXTRAS.sg_save(ev)                            # saved BEFORE the points move
            if err:
                logger.warning("Surprise %s: %s", eid, err)
            if uid != ev["by"]:                                        # the giver is on the list for show: they paid for the others
                POINTS.add_balance(uid if m is not None else ev["by"], ev["amt"])   # someone who left: the gift goes back to the giver
        if m is None:
            await log_event(f"⚠️ Surprise `{eid}`: <@{uid}> is not in the server any more, their gift went back to the giver.")
            continue
        th = SURPRISE_THEMES[ev["theme"]]
        try:
            await m.send(embed=_sg_embed(ev, dm=True))
            if ev["find"]:
                await m.send(f"🔎 **Find the person who gave you this surprise to get +{pfmt(ev['bonus'])} more!**\n"
                             "Voting opens when everybody has their gift. I'll announce it in the server. 😼")
        except (discord.Forbidden, discord.HTTPException):
            failed.append(m.display_name)
        ch = await _sg_channel(RESET_ANNOUNCE_CHANNEL_ID)
        if ch is not None:
            try:
                await ch.send(f"{th['emoji']} <@{uid}> has received a gift from {th['the']}!",
                              allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
            except discord.HTTPException:
                await log_event(f"⚠️ Surprise `{eid}`: posting the line for <@{uid}> failed.")
    ev = EXTRAS.surprise
    if ev is None or ev["id"] != eid:
        return
    await _sg_dm_user(ev["by"], f"📨 All **{len(ev['done'])}** gifts are delivered." + (f" {len(failed)} private messages could not be sent ({', '.join(failed)[:300]}), they still got the points." if failed else ""))
    await log_event(f"📨 Surprise `{eid}` delivered to {len(ev['done'])} people" + (f", {len(failed)} DMs failed ({', '.join(failed)[:300]})." if failed else "."))
    if ev["find"]:
        await _sg_open_vote(eid)
    else:
        await EXTRAS.sg_clear()


async def _sg_member_name(guild, uid: int) -> str:
    m = await _sg_member(guild, uid) if guild is not None else None
    return discord.utils.escape_markdown(m.display_name) if m else "someone who left"


async def _sg_tally(eid: str) -> None:
    """Voting is over: pay the right guesses (Milo pays), show the result, then wait for the reveal."""
    guild = _sg_guild()
    async with EXTRAS._sg_lock:
        ev = EXTRAS.surprise
        if ev is None or ev["id"] != eid or ev["phase"] != "live":
            return
        right = sorted(int(v) for v, t in ev["votes"].items() if int(t) == ev["by"])
        now = int(time.time())
        ev.update(phase="revealing", right=right, reveal=now + SURPRISE_REVEAL_SECONDS, hard=now + SURPRISE_REVEAL_SECONDS + 3600)
        err = await EXTRAS.sg_save(ev)                                # saved BEFORE paying, so a restart can't pay twice
        if err:
            logger.warning("Surprise %s: %s", eid, err)
        for uid in right:
            POINTS.add_balance(uid, ev["bonus"])
        EXTRAS.econ_add("in", "surprise", ev["bonus"] * len(right))
    th = SURPRISE_THEMES[ev["theme"]]
    voted, total = len(ev["votes"]), len(ev["voters"])
    counts: dict[int, int] = {}
    for t in ev["votes"].values():
        counts[int(t)] = counts.get(int(t), 0) + 1
    lines = [f"**{await _sg_member_name(guild, u)}** — {n} vote{'s' if n != 1 else ''}" for u, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    if not voted:
        verdict = "Nobody voted this time. 😿"
    elif len(right) == voted == total:
        verdict = f"🎉 **Everybody found them!** All {len(right)} people got **+{pfmt(ev['bonus'])}** from Milo."
    elif right:
        verdict = (f"🎉 **{len(right)} of {voted}** voter{'s' if voted != 1 else ''} guessed right and got **+{pfmt(ev['bonus'])}** each from Milo."
                   + (f" {total - voted} didn't vote." if total > voted else ""))
    else:
        verdict = "😼 **Nobody found them!** Nobody got the bonus."
    embed = discord.Embed(title="🗳️ Voting is over!", color=discord.Color(th["color"]),
                          description=(verdict + "\n\n" + ("\n".join(lines) if lines else "") + f"\n\n💰 Paid by Milo: **{pfmt(ev['bonus'] * len(right))}**").strip())
    await _sg_refresh_vote(ev, note="Voting is closed. The result is below! 👇")
    ch = await _sg_channel(ev["ch"] or LOTTERY_CHANNEL_ID or RESET_ANNOUNCE_CHANNEL_ID)
    if ch is not None:
        try:
            await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            await ch.send(f"🥁 And the real **{th['giver']}** was…", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await log_event(f"⚠️ Surprise `{eid}`: posting the result failed.")
    await log_event(f"🗳️ Surprise `{eid}` voting closed: {voted}/{total} voted, {len(right)} right, Milo paid {pamt(ev['bonus'] * len(right))}. Reveal <t:{ev['reveal']}:R>.")


async def _sg_reveal(eid: str) -> None:
    ev = EXTRAS.surprise
    if ev is None or ev["id"] != eid or ev["phase"] != "revealing":
        return
    ch = await _sg_channel(ev["ch"] or LOTTERY_CHANNEL_ID or RESET_ANNOUNCE_CHANNEL_ID)
    if ch is not None:
        try:
            await ch.send(f"👀 It was <@{ev['by']}>! 🎉", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await log_event(f"⚠️ Surprise `{eid}`: posting the reveal failed.")
    await EXTRAS.sg_clear()                                           # this ends the points blackout
    await _sg_dm_user(ev["by"], f"🎅 Your surprise is over. {len(ev['right'])} of {len(ev['voters'])} people found you. Thank you for being so kind! 🐾")
    await log_event(f"🎅 Surprise `{eid}` revealed (<@{ev['by']}>). Points are visible again.")


async def _sg_run(eid: str) -> None:
    """The life of one surprise: wait for its start, run it, wait for the end of voting, tally, wait, reveal. Picks up where it
    left off after a restart (every time is saved)."""
    try:
        ev = EXTRAS.surprise
        if ev and ev["id"] == eid and ev["phase"] == "scheduled":
            await asyncio.sleep(max(0, ev["at"] - time.time()))
            await _sg_start(eid)
        ev = EXTRAS.surprise
        if ev and ev["id"] == eid and ev["phase"] == "live":
            if not ev["open"]:                                        # gifts delivered one by one: carry on (or resume) delivering
                await _sg_deliver(eid)
                ev = EXTRAS.surprise
                if not (ev and ev["id"] == eid and ev["phase"] == "live" and ev["open"] and ev["find"]):
                    return
            if not ev["find"]:
                await EXTRAS.sg_clear()
                return
            if not ev["msg"]:
                await _sg_post_vote(ev, _sg_guild())
            await asyncio.sleep(max(0, ev["end"] - time.time()))
            await _sg_tally(eid)
        ev = EXTRAS.surprise
        if ev and ev["id"] == eid and ev["phase"] == "revealing":
            await asyncio.sleep(max(0, ev["reveal"] - time.time()))
            await _sg_reveal(eid)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Surprise %s failed", eid)
    finally:
        if _sg_tasks.get(eid) is asyncio.current_task():
            _sg_tasks.pop(eid, None)


async def _sg_stop(by_uid: int) -> str:
    """Manager emergency stop: ends the surprise now. Points already given stay given; no bonus is paid."""
    ev = EXTRAS.surprise
    if ev is None:
        return "ℹ️ No surprise is waiting or running."
    task = _sg_tasks.pop(ev["id"], None)
    if task is not None:
        task.cancel()
    was_live = ev["phase"] in ("live", "revealing")
    refund = 0
    if ev["phase"] == "live" and not ev.get("open", True):          # spread-out gifts that were not delivered yet go back to the giver
        refund = ev["amt"] * len([u for u in ev["rec"] if u != ev["by"] and u not in ev["done"]])
        if refund:
            POINTS.add_balance(ev["by"], refund)
    if was_live:
        await _sg_refresh_vote(ev, note="This surprise was ended early by a manager.")
    await EXTRAS.sg_clear()
    back = f" The {pamt(refund)} of gifts that were not delivered yet went back to the giver." if refund else ""
    if ev["by"] != by_uid:
        await _sg_dm_user(ev["by"], "🛑 A manager ended your surprise." + (" The gifts that were already given stay given." if was_live else " Nothing was taken from you.") + back)
    await log_event(f"🛑 Surprise `{ev['id']}` (giver <@{ev['by']}>) was stopped by <@{by_uid}> while {ev['phase']}. Points are visible again.{back}")
    return "✅ Stopped. " + ("Gifts already given stay given, no bonus is paid, and points are visible again." if was_live else "Nothing had been taken yet.") + back


def _sg_status_text(ev: dict | None, manager: bool) -> str:
    if ev is None:
        return "ℹ️ No surprise is waiting or running."
    th = SURPRISE_THEMES[ev["theme"]]
    lines = [f"{th['emoji']} **Surprise `{ev['id']}`** — {pamt(ev['amt'])} each · theme `{ev['theme']}` · game {'on' if ev['find'] else 'off'}"]
    if manager:
        lines.append(f"Giver: <@{ev['by']}>")
    if ev["phase"] == "scheduled":
        lines.append(f"⏰ Starts <t:{ev['at']}:R> (<t:{ev['at']}:f>). `?surprise cancel` stops it before it starts.")
    elif ev["phase"] == "live" and not ev.get("open", True):
        lines.append(f"🎁 Delivering one gift every {ev['gap'] // 60} min: {len(ev['done'])}/{len(ev['rec'])} done.")
    elif ev["phase"] == "live":
        lines.append(f"🔎 Voting ends <t:{ev['end']}:R> · {len(ev['votes'])}/{len(ev['voters'])} voted · {len(ev['rec'])} got the gift")
    else:
        lines.append(f"🥁 The reveal comes <t:{ev['reveal']}:R>.")
    return "\n".join(lines)


# ---- the preview + confirm step -------------------------------------------------------------------------------------
def _sg_preview(plan: dict, giver_id: int, ok: list, low: list, cost: int, balance: int, hours: int) -> list[discord.Embed]:
    ev = dict(plan, bonus=_sg_bonus(plan["amt"]))
    when = f"<t:{plan['at']}:f> (<t:{plan['at']}:R>)" if plan["at"] else "right after you press Confirm"
    info = discord.Embed(title="📝 Check it before it goes out", color=discord.Color.blurple())
    others = [m for m in ok if m.id != giver_id]
    has_self = len(others) != len(ok)
    who = (f"**{len(ok)}** people: " + ", ".join(m.display_name for m in ok[:20]) + (f" … +{len(ok) - 20} more" if len(ok) > 20 else "")) if plan["aud"] == "specific" \
        else f"**{len(others)}** people have at least {pamt(SURPRISE_MIN_BALANCE)}" + (" (and you get it too, so nobody can tell)" if has_self else "")
    who += ("\n⏭️ Left out (under " + pamt(SURPRISE_MIN_BALANCE) + "): " + ", ".join(m.display_name for m in low[:15])) if low and plan["aud"] == "specific" else ""
    if not has_self:
        who += "\n⚠️ **You are not on the list.** Everybody else gets a gift but you don't, so people may guess it is you. Add your own name to the list."
    info.add_field(name="👥 Who gets it", value=who[:1024], inline=False)
    info.add_field(name="💸 Cost", value=f"{pamt(plan['amt'])} × {len(others)} = **{pamt(cost)}**\nYou have {pamt(balance)} → {pamt(balance - cost)} after.\nTaken when it starts.", inline=True)
    info.add_field(name="⏰ Starts", value=when, inline=True)
    if plan["find"]:
        info.add_field(name="🔎 Guessing game: ON", inline=False, value=(
            f"Everyone who got the gift (not managers) can vote for **who gave it**. Right guess = **+{pamt(ev['bonus'])}** from Milo ({SURPRISE_BONUS_PERCENT}% of the gift, not from you).\n"
            f"⏳ Voting time: **{hours}h** (default {SURPRISE_DEFAULT_HOURS}h) — tap a time button to change it.\n"
            "🙈 While it runs, other people's points are hidden. The real giver is revealed after the result."))
    else:
        info.add_field(name="🔎 Guessing game: off", value="It is just a gift. Nothing is hidden.", inline=False)
    info.set_footer(text=f"Theme: {plan['theme']} · only you can see this · press Confirm to send it")
    head = discord.Embed(description="**1️⃣ How it looks in each person's private message**", color=discord.Color.light_grey())
    head2 = discord.Embed(description="**2️⃣ How it looks in the announcement channel**", color=discord.Color.light_grey())
    return [head, _sg_embed(ev, dm=True), head2, _sg_embed(ev, dm=False), info]


class SurpriseConfirmView(OwnerView):
    """Preview → (pick the voting time) → Confirm / Cancel. Only the giver can press."""

    def __init__(self, owner_id: int, plan: dict) -> None:
        super().__init__(owner_id, timeout=300)
        self.plan, self.hours = plan, SURPRISE_DEFAULT_HOURS
        self.message: discord.Message | None = None
        self.ctx: tuple | None = None                                  # (ok, low, cost, balance) for re-drawing the preview
        if plan["find"]:
            for h in SURPRISE_VOTE_HOURS:
                btn = discord.ui.Button(label=f"{h}h" + (" (default)" if h == SURPRISE_DEFAULT_HOURS else ""), row=0,
                                        style=discord.ButtonStyle.success if h == self.hours else discord.ButtonStyle.secondary)
                btn.callback = self._make_pick(h, btn)
                self.add_item(btn)
        self.add_item(discord.ui.Button(label="Names", emoji="👥", custom_id=SV_PREFIX + "names", row=1, style=discord.ButtonStyle.secondary))

    def _make_pick(self, hours: int, btn: discord.ui.Button):
        async def pick(interaction: discord.Interaction) -> None:
            self.hours = hours
            for child in self.children:
                if isinstance(child, discord.ui.Button) and child.row == 0:
                    child.style = discord.ButtonStyle.success if child.label.startswith(f"{hours}h") else discord.ButtonStyle.secondary
            if self.ctx:
                await interaction.response.edit_message(embeds=_sg_preview(self.plan, self.owner_id, *self.ctx, self.hours), view=self)
            else:
                await interaction.response.edit_message(view=self)
        return pick

    @discord.ui.button(label="Confirm — send it", emoji="✅", style=discord.ButtonStyle.success, row=1)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="⏳ One moment…", embeds=[], view=None)
        result = await _sg_create(self.owner_id, self.plan, self.hours)
        await interaction.edit_original_response(content=result)

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.danger, row=1)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="✖️ Cancelled. Nothing was sent and nothing was taken.", embeds=[], view=None)

    async def on_timeout(self) -> None:
        if not self.done and self.message is not None:
            try:
                await self.message.edit(content="⌛ That preview timed out. Nothing was sent. Type `?surprise …` again when you are ready.", embeds=[], view=None)
            except discord.HTTPException:
                pass


async def _sg_create(owner_id: int, plan: dict, hours: int) -> str:
    """Confirm was pressed: save the surprise and let its timer run (it may start in the same second)."""
    if not (POINTS.ready and EXTRAS.ready):
        return f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute."
    if EXTRAS.surprise is not None:
        return "❌ Another surprise is already waiting or running. Only one at a time."
    guild = _sg_guild()
    member = await _sg_member(guild, owner_id) if guild is not None else None
    if member is None or not (is_full_manager(member) or owner_id in EXTRAS.sg_givers):
        return "❌ You are not allowed to start a surprise any more."
    now = int(time.time())
    ev = {"id": f"{now:x}{random.randrange(16 ** 3):03x}", "g": guild.id, "by": owner_id, "amt": plan["amt"], "text": plan["text"], "find": plan["find"],
          "theme": plan["theme"], "aud": plan["aud"], "uids": plan["uids"], "at": plan["at"] or now, "dur": hours * 3600, "phase": "scheduled",
          "rec": [], "voters": [], "votes": {}, "ch": 0, "msg": 0, "end": 0, "reveal": 0, "hard": 0, "bonus": _sg_bonus(plan["amt"]), "right": [], "started": 0,
          "gap": int(plan.get("gap") or 0), "done": [], "open": False}
    ok, _low = _sg_recipients(guild, ev)
    others = [m for m in ok if m.id != owner_id]
    if not others or POINTS.points(owner_id) < ev["amt"] * len(others):
        return "❌ Things changed while you were looking at the preview (people's points or yours). Nothing was taken. Type `?surprise …` again."
    err = await EXTRAS.sg_save(ev)
    if err:
        return "❌ " + err + " Nothing was taken."
    _sg_ensure_task()
    await log_event(f"🎅 Surprise `{ev['id']}` confirmed by <@{owner_id}>: {pamt(ev['amt'])} each, theme `{ev['theme']}`, audience {ev['aud']}, "
                    f"game {'on (' + str(hours) + 'h)' if ev['find'] else 'off'}, " + (f"scheduled for <t:{ev['at']}:f>." if plan["at"] else "starting now."))
    if plan["at"]:
        return f"✅ **Scheduled** for <t:{ev['at']}:f> (<t:{ev['at']}:R>). Nothing is taken until then. Changed your mind? `?surprise cancel`."
    return "✅ **Done!** It is starting now. I'll send you a report when the private messages are out. 🐾"


# ---- the button-by-button setup (type ?surprise with nothing after it) -----------------------------------------------------
_SG_GAPS = ((0, "All at once"), (600, "10 min"), (1200, "20 min"), (1800, "30 min"), (2400, "40 min"), (3600, "1 hour"))
_SG_STEPS = ("intro", "amount", "theme", "text", "game", "time", "people", "delay", "review")


def _sg_theme_when(theme: str) -> int:
    """The theme's own date as a time (Christmas = 25 Dec 00:00, the next one coming up), or 0 when the theme has none."""
    d = SURPRISE_THEMES[theme].get("date")
    if not d:
        return 0
    now = datetime.now(_LIMIT_TZ)
    dt = datetime(now.year, d[0], d[1], 0, 0, tzinfo=_LIMIT_TZ)
    if dt.timestamp() < time.time() + 60:
        dt = dt.replace(year=now.year + 1)
    return int(dt.timestamp())


def _sg_fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, _LIMIT_TZ).strftime("%d %b %Y, %H:%M")


def _sg_gap_text(gap: int) -> str:
    return "all at once" if not gap else f"one person every {gap // 60} min" if gap < 3600 else "one person every hour"


def _sg_server_preview(plan: dict, ok: list, start_ts: int) -> tuple[str, list[discord.Embed]]:
    """How the announcement channel will look (for the review step of the setup)."""
    th = SURPRISE_THEMES[plan["theme"]]
    ev = dict(plan, bonus=_sg_bonus(plan["amt"]))
    if plan.get("gap"):
        base = start_ts or int(time.time())
        names = [m for m in ok][:3]
        lines = [f"<t:{base + i * plan['gap']}:t> → {th['emoji']} **{m.display_name}** has received a gift from {th['the']}!" for i, m in enumerate(names)]
        more = f"\n… and so on, one every {plan['gap'] // 60} min, for {len(ok)} people." if len(ok) > len(names) else ""
        note = "\n\n(Nobody is pinged with @everyone. Each person gets their private message at their own time.)"
        return "**Spread-out delivery — the channel gets one small line per person:**", [discord.Embed(description="\n".join(lines) + more + note, color=discord.Color(th["color"]))]
    if plan["aud"] == "everyone":
        return "**One announcement that pings @everyone:**", [_sg_embed(ev, dm=False)]
    mentions = ", ".join(m.display_name for m in ok[:20])
    return f"**One announcement that mentions: {mentions}**", [_sg_embed(ev, dm=False)]


class _SgAmountModal(discord.ui.Modal, title="How much does each person get?"):
    amount = discord.ui.TextInput(label=f"{PTS_NAME} for EACH person (a number)", placeholder="100", min_length=1, max_length=9)

    def __init__(self, wiz: "SurpriseWizard") -> None:
        super().__init__()
        self.wiz = wiz
        self.amount.default = str(wiz.amt)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.amount.value).replace(",", "").replace(" ", "")
        if not raw.isdigit() or not 1 <= int(raw) <= SURPRISE_MAX_AMOUNT:
            await interaction.response.send_message(f"❌ Please type a whole number from 1 to {SURPRISE_MAX_AMOUNT:,}, like `100`. Press the ✏️ button to try again.", ephemeral=True)
            return
        self.wiz.amt = int(raw)
        await self.wiz._show(interaction)


class _SgTextModal(discord.ui.Modal, title="Your message"):
    text = discord.ui.TextInput(label="What do you want to say?", style=discord.TextStyle.paragraph, min_length=1, max_length=SURPRISE_TEXT_MAX)

    def __init__(self, wiz: "SurpriseWizard") -> None:
        super().__init__()
        self.wiz = wiz
        self.text.default = wiz.text[:SURPRISE_TEXT_MAX]

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = discord.utils.escape_mentions(str(self.text.value).strip())
        if not value:
            await interaction.response.send_message("❌ The message is empty. Press the ✏️ button to try again.", ephemeral=True)
            return
        self.wiz.text = value
        self.wiz.text_custom = value != SURPRISE_THEMES[self.wiz.theme]["default_text"]
        await self.wiz._show(interaction)


class SurpriseWizard(OwnerView):
    """The whole surprise set up with buttons, one screen at a time. Nothing is sent or taken until the very last Confirm."""
    cancel_text = "✖️ Setup cancelled. Nothing was sent and nothing was taken. Type `?surprise` any time to start again."

    def __init__(self, owner_id: int, guild) -> None:
        super().__init__(owner_id, timeout=900)
        self.guild = guild
        self.step = "intro"
        self.amt = 100
        self.theme = "general"
        self.text, self.text_custom = SURPRISE_THEMES["general"]["default_text"], False
        self.find: bool | None = None
        self.hours = SURPRISE_DEFAULT_HOURS
        self.when_mode, self.when_custom = "default", 0                # default = the theme's own date (or right away if it has none)
        self.all_flag = False                                          # "Everyone" was pressed and nothing was changed since → @everyone
        self.gap = 0
        self.message: discord.Message | None = None
        self._render()

    # ---- state -> plan ----
    def when_ts(self) -> int:
        if self.when_mode == "now":
            return 0
        return _sg_theme_when(self.theme) if self.when_mode == "default" else self.when_custom

    def plan(self) -> dict:
        everyone = self.all_flag
        return {"amt": self.amt, "text": self.text, "find": bool(self.find), "theme": self.theme, "at": self.when_ts(), "aud": "everyone" if everyone else "specific",
                "names": [], "uids": [] if everyone else sorted(self.selected), "gap": self.gap}

    def members(self) -> list:
        return sorted((m for m in self.guild.members if not m.bot), key=lambda m: ((m.display_name or "").lower(), m.id))

    def _recipients(self) -> tuple[list, list]:
        plan = self.plan()
        return _sg_recipients(self.guild, {"by": self.owner_id, "aud": plan["aud"], "uids": plan["uids"]})

    # ---- buttons ----
    def _nav(self, row: int, next_ok: bool = True, next_label: str = "Next") -> None:
        self._steps_nav(_SG_STEPS, row, next_ok, next_label)

    def _selection_changed(self) -> None:
        self.all_flag = False

    async def on_timeout(self) -> None:
        if not self.done and self.message is not None:
            try:
                await self.message.edit(content="⌛ This setup timed out (15 minutes). Nothing was sent. Type `?surprise` to start again.", embed=None, view=None)
            except discord.HTTPException:
                pass

    def _render(self) -> discord.Embed:
        self.clear_items()
        th = SURPRISE_THEMES[self.theme]
        n = len(_SG_STEPS) - 1
        pos = _SG_STEPS.index(self.step)
        e = discord.Embed(color=discord.Color(th["color"]) if self.step != "intro" else discord.Color.gold())
        e.set_footer(text="Nothing is sent until the very last step · ◀️ Back goes back · ✖️ Cancel stops everything")
        if self.step == "intro":
            e.title = "🧙 Secret surprise — setup"
            e.description = (
                f"Hi! I'll help you give a **secret present** to the server. 🎁\n"
                f"I take the {PTS_NAME} from **you**, give the same amount to each person, and **nobody is told it was you**.\n\n"
                "**How this works**\n"
                "• I'll ask a few small questions, one screen at a time.\n"
                "• You only press **buttons**. Sometimes a button opens a small window where you type a number or a message, then press *Submit*.\n"
                "• The button you chose turns **green**.\n"
                "• ▶️ **Next** goes forward, ◀️ **Back** goes back so you can change things, ✖️ **Cancel** stops everything.\n"
                "• At the end I show you exactly what everybody will see. **Nothing is sent until you press Confirm.**\n\n"
                "Ready? Press the green button!")
            self._add("Start the setup", lambda it: self._go(it, "amount"), 0, discord.ButtonStyle.success, emoji="🚀")
            self._add("Cancel", self._cancel, 0, discord.ButtonStyle.danger, emoji="✖️")
            return e
        e.title = f"{th['emoji']} Surprise setup — step {pos} of {n}"
        if self.step == "amount":
            e.description = (f"**💰 How many {PTS_NAME} should EACH person get?**\n\n"
                             "Press ✏️ **Type the amount**, write a number like `100` and press Submit.\n"
                             f"Right now it is **{pfmt(self.amt)}** for each person. If that is fine, just press **Next**.\n\n"
                             f"*The price is that number × the number of people. I show you the price before anything is sent.*")
            self._add("Type the amount", self._amount_modal, 0, discord.ButtonStyle.primary, emoji="✏️")
            self._nav(1)
        elif self.step == "theme":
            lines = "\n".join(f"{t['emoji']} **{t['name']}** — “{t['line']} +100 …!”" for t in SURPRISE_THEMES.values())
            e.description = ("**🎭 Pick a theme**\n\nThe theme changes how the message sounds and who the “giver” is called. "
                             f"Right now: **{th['emoji']} {th['name']}**.\n\n{lines}")
            for k, t in SURPRISE_THEMES.items():
                self._add(t["name"], self._pick_theme(k), 0, discord.ButtonStyle.success if k == self.theme else discord.ButtonStyle.secondary, emoji=t["emoji"])
            self._nav(1)
        elif self.step == "text":
            e.description = ("**✉️ Your message**\n\nThis is what people read in their private message and in the server.\n"
                             "I already wrote a nice **default message** for this theme (below).\n"
                             "• Happy with it? Just press **Next**.\n"
                             "• Want your own words? Press ✏️ **Edit the message**, change it and press Submit.\n"
                             "• Changed your mind? Press 🔄 **Use the default message**.\n\n"
                             f"**Your message right now** ({'your own' if self.text_custom else 'the default'}):\n{_sg_quote(self.text)}")
            self._add("Edit the message", self._text_modal, 0, discord.ButtonStyle.primary, emoji="✏️")
            self._add("Use the default message", self._default_text, 0, emoji="🔄", disabled=not self.text_custom)
            self._nav(1)
        elif self.step == "game":
            on = "—" if self.find is None else ("**Yes**" if self.find else "**No**")
            e.description = (f"**🔎 The guessing game** (your choice: {on})\n\n"
                             "**Yes** → after the gifts, everybody who got one can **vote for who they think gave it**. Anyone who guesses right gets "
                             f"**+{SURPRISE_BONUS_PERCENT}% of your gift from Milo** (it does not cost you anything extra).\n"
                             "While the game runs, other people's points are **hidden** so nobody can spy.\n"
                             "When voting ends I show the result, and **6 minutes 40 seconds later I reveal that it was you**.\n\n"
                             "**No** → it is just a gift. Nothing is hidden.\n\n" +
                             (f"⏳ **How long should voting stay open?** Right now: **{self.hours} hours** (the usual is 24). Tap a time to change it." if self.find else "Press **Yes** or **No** to continue."))
            self._add("Yes — play the game", self._setter("find", True), 0, discord.ButtonStyle.success if self.find is True else discord.ButtonStyle.secondary, emoji="✅")
            self._add("No — just a gift", self._setter("find", False), 0, discord.ButtonStyle.success if self.find is False else discord.ButtonStyle.secondary, emoji="❌")
            if self.find:
                for h in SURPRISE_VOTE_HOURS:
                    self._add(f"{h} h" + (" (usual)" if h == SURPRISE_DEFAULT_HOURS else ""), self._setter("hours", h), 1,
                              discord.ButtonStyle.success if h == self.hours else discord.ButtonStyle.secondary)
            self._nav(2, next_ok=self.find is not None)
        elif self.step == "time":
            ts = self.when_ts()
            bad = bool(ts) and not (time.time() + 60 <= ts <= time.time() + SURPRISE_MAX_DAYS_AHEAD * 86400)
            theme_ts = _sg_theme_when(self.theme)
            e.description = ("**⏰ When should it be sent?**\n\n"
                             f"Right now: **{'right away, when you press Confirm' if not ts else _sg_fmt_ts(ts)}**" + (f" (<t:{ts}:R>)" if ts else "") + "\n\n"
                             "• ▶️ **Right away** — as soon as you press Confirm at the end.\n"
                             + (f"• {th['emoji']} **{th['name']} date** — the usual date for this theme: **{_sg_fmt_ts(theme_ts)}**.\n" if theme_ts else "")
                             + "• 📅 **Pick date & time** — type your own date and time (24-hour clock, like `2026-12-25` and `00:00`).\n\n"
                             "*Nothing is taken from you until that time. I check your balance again then.*"
                             + ("\n\n⚠️ **That time is not possible any more.** Pick another." if bad else ""))
            self._add("Right away", self._setter("when_mode", "now"), 0, discord.ButtonStyle.success if not ts else discord.ButtonStyle.secondary, emoji="▶️")
            if theme_ts:
                self._add(f"{th['name']} date", self._setter("when_mode", "default"), 0,
                          discord.ButtonStyle.success if (self.when_mode == "default" and ts) else discord.ButtonStyle.secondary, emoji=th["emoji"])
            self._add("Pick date & time", self._time_modal, 0, discord.ButtonStyle.success if self.when_mode == "custom" else discord.ButtonStyle.secondary, emoji="📅")
            self._nav(1, next_ok=not bad)
        elif self.step == "people":
            people = self.members()
            pages = self._people_buttons(people)
            sel_names = [m.display_name for m in people if m.id in self.selected]
            e.description = ("**👥 Who gets the gift?**\n\nTap a name to select it (**green = selected**). Tap again to un-select.\n"
                             "• **Everyone** selects all, **Clear** un-selects all. Use ◀️ ▶️ to see more people.\n\n"
                             "⚠️ **IMPORTANT: select YOURSELF too!** If you are the only one without a gift, everybody will guess it was you. "
                             "You don't lose anything for it: you only pay for the **other** people.\n\n"
                             f"Page **{self.page + 1}/{pages}** · selected **{len(self.selected)}**" + (" (everyone)" if self.all_flag else "") + ": "
                             + (", ".join(sel_names)[:700] if sel_names else "nobody yet")
                             + ("" if self.owner_id in self.selected or not self.selected else "\n\n⚠️ **You are not selected yet.**"))
            self._add("Everyone", self._select_all, 3, emoji="🌍")
            self._page_buttons(pages)
            names_btn = discord.ui.Button(label="Names", emoji="👥", custom_id=SV_PREFIX + "names", row=3, style=discord.ButtonStyle.secondary)
            self.add_item(names_btn)                                   # answered by the raw listener, like the other Names buttons
            self._nav(4, next_ok=bool(self.selected))
        elif self.step == "delay":
            ok, _ = self._recipients()
            n_people = len(ok)
            span = self.gap * max(0, n_people - 1)
            e.description = ("**📬 How fast should the gifts go out?**\n\n"
                             "• **All at once** — everybody gets their gift and private message together. I send the private messages one by one with tiny pauses so Discord never blocks me.\n"
                             "• **10 min … 1 hour** — one person at a time, with this wait between each person. "
                             "Example with 1 hour: Kiki gets it at 00:00, Archo at 01:00, Anya at 02:00 … For each person I send their private message and a small line in the server like "
                             f"“{th['emoji']} Kiki has received a gift from {th['the']}!”. Nobody is pinged with @everyone.\n\n"
                             f"Right now: **{_sg_gap_text(self.gap)}**" + (f" → about **{span // 60} minutes** in all for {n_people} people." if self.gap and n_people > 1 else ".")
                             + ("\n🔎 With the game, voting opens after the **last** gift is delivered." if self.gap and self.find else ""))
            for k, (g, label) in enumerate(_SG_GAPS):
                self._add(label, self._setter("gap", g), k // 3, discord.ButtonStyle.success if g == self.gap else discord.ButtonStyle.secondary)
            self._nav(2)
        else:                                                           # review
            self._review(e)
        return e

    def _review(self, e: discord.Embed) -> None:
        plan = self.plan()
        ok, low = self._recipients()
        others = [m for m in ok if m.id != self.owner_id]
        cost, balance = plan["amt"] * len(others), POINTS.points(self.owner_id)
        ts = plan["at"]
        problems = []
        if not others:
            problems.append(f"Nobody else would get it (nobody selected has at least {pamt(SURPRISE_MIN_BALANCE)}).")
        if cost > balance:
            problems.append(f"It costs {pamt(cost)} but you only have {pamt(balance)}.")
        if ts and not (time.time() + 60 <= ts <= time.time() + SURPRISE_MAX_DAYS_AHEAD * 86400):
            problems.append("The start time is not possible any more. Go back to the time step.")
        if EXTRAS.surprise is not None:
            problems.append("Another surprise is already waiting or running. Only one at a time.")
        e.title = f"{SURPRISE_THEMES[self.theme]['emoji']} Surprise setup — check everything"
        e.description = "**✅ Last step!** Look at everything. Use the two 👀 buttons to see exactly what people will receive. Nothing is sent until you press **Confirm**."
        e.add_field(name="🎁 The gift", value=f"**{pamt(plan['amt'])}** each · theme **{SURPRISE_THEMES[self.theme]['name']}**\n{_sg_quote(plan['text'][:300])}", inline=False)
        names = ", ".join(m.display_name for m in ok[:25]) + (f" … +{len(ok) - 25} more" if len(ok) > 25 else "")
        who = f"**{len(ok)}** people: {names}" if ok else "nobody"
        if low:
            who += f"\n⏭️ Left out (under {pamt(SURPRISE_MIN_BALANCE)}): " + ", ".join(m.display_name for m in low[:15])
        if ok and self.owner_id not in {m.id for m in ok}:
            who += "\n⚠️ **You are not on the list.** Everybody else gets a gift but you don't, so people may guess it is you. Go back and select yourself too."
        e.add_field(name="👥 Who gets it", value=who[:1024], inline=False)
        e.add_field(name="💸 Cost", value=f"{pamt(plan['amt'])} × {len(others)} = **{pamt(cost)}**\nYou have {pamt(balance)} → {pamt(balance - cost)} after.", inline=True)
        e.add_field(name="⏰ Sent", value=("right away" if not ts else f"<t:{ts}:f>") + f"\n📬 {_sg_gap_text(self.gap)}", inline=True)
        game = f"**Yes** — voting {self.hours} h, right guess = +{pamt(_sg_bonus(plan['amt']))} from Milo. Points are hidden while it runs. After the result, 6 min 40 s later the giver is revealed." if plan["find"] else "**No** — just a gift."
        e.add_field(name="🔎 Guessing game", value=game, inline=False)
        if problems:
            e.add_field(name="❌ Fix this first", value="\n".join(problems)[:1024], inline=False)

        async def see_dm(it: discord.Interaction) -> None:
            ev = dict(plan, bonus=_sg_bonus(plan["amt"]))
            extra = (f"\n\n🔎 *Second private message:* **Find the person who gave you this surprise to get +{pfmt(ev['bonus'])} more!**" if plan["find"] else "")
            await it.response.send_message("👀 **This is the private message each person gets:**" + extra, embed=_sg_embed(ev, dm=True))

        async def see_server(it: discord.Interaction) -> None:
            content, embeds = _sg_server_preview(plan, ok, ts)
            await it.response.send_message("👀 " + content, embeds=embeds)

        async def confirm(it: discord.Interaction) -> None:
            if self.done:
                return
            self.done = True
            self.stop()
            await it.response.edit_message(content="⏳ One moment…", embed=None, view=None)
            result = await _sg_create(self.owner_id, plan, self.hours)
            await it.edit_original_response(content=result)

        self._add("See the private message", see_dm, 0, emoji="👀")
        self._add("See the server message", see_server, 0, emoji="👀")
        i = _SG_STEPS.index("review")
        self._add("Back", lambda it: self._go(it, _SG_STEPS[i - 1]), 1, emoji="◀️")
        self._add("Confirm — send it", confirm, 1, discord.ButtonStyle.success, emoji="✅", disabled=bool(problems))
        self._add("Cancel", self._cancel, 1, discord.ButtonStyle.danger, emoji="✖️")

    # ---- callbacks ----
    async def _amount_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_SgAmountModal(self))

    async def _text_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_SgTextModal(self))

    async def _time_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(DateTimeModal(self, "When should it be sent?", self.when_ts(), SURPRISE_MAX_DAYS_AHEAD, self._set_custom_time))

    def _set_custom_time(self, when: int) -> None:
        self.when_mode, self.when_custom = "custom", when

    async def _default_text(self, interaction: discord.Interaction) -> None:
        self.text, self.text_custom = SURPRISE_THEMES[self.theme]["default_text"], False
        await self._show(interaction)

    def _pick_theme(self, key: str):
        async def cb(interaction: discord.Interaction) -> None:
            self.theme = key
            if not self.text_custom:                                    # an untouched message follows the theme; your own words stay
                self.text = SURPRISE_THEMES[key]["default_text"]
            await self._show(interaction)
        return cb

    async def _select_all(self, interaction: discord.Interaction) -> None:
        self.selected = {m.id for m in self.members()}
        self.all_flag = True
        await self._show(interaction)

def _sg_next_xmas() -> str:
    now = datetime.now(_LIMIT_TZ)
    year = now.year + (1 if (now.month, now.day) > (12, 25) else 0)
    return f"{year}-12-25 00:00"


def _sg_help_messages(manager: bool) -> list[discord.Embed]:
    xmas = _sg_next_xmas()
    themes = ", ".join(f"`{k}`" for k in SURPRISE_THEMES)
    e1 = discord.Embed(title="🎁 Surprise guide — part 1: what is it?", color=discord.Color.gold(), description=(
        "A **surprise** is a secret present! 🎅\n"
        f"You give some of **your own {PTS_NAME}** to people, and nobody is told it was you.\n\n"
        "**How it goes, step by step**\n"
        "```\n"
        "1. You tell Milo what to give and what to say.\n"
        "2. Milo shows you a PREVIEW, so you can check it.\n"
        "3. You press the green Confirm button.\n"
        f"4. Milo takes the {PTS_NAME} from YOU and\n"
        "   gives the same amount to each person.\n"
        "5. Everybody gets a private message from Milo\n"
        "   and a note appears in the server.\n"
        "```\n"
        "**Good to know**\n"
        f"• Only people with at least **{SURPRISE_MIN_BALANCE} {PTS_NAME}** get a gift.\n"
        f"• Price = {PTS_NAME} each × number of OTHER people. Milo shows the price first.\n"
        "• **Put yourself on the list too!** You get the same message (you only pay for the others). "
        "If you are the only one without a gift, everybody will guess it was you. 😼\n"
        "• Only **one** surprise can wait or run at a time.\n"
        "• Managers get the gift too, but they can't vote in the guessing game.\n"
        "• Do everything in a **private message (DM) with Milo**. If you type a command in a server, Milo deletes it at once and talks to you in DMs, so nobody sees you.\n"
        "• Everything you do is secret from players. Only managers can see Milo's log."))
    e_btn = discord.Embed(title="🎁 Surprise guide — part 2: the easy way (buttons)", color=discord.Color.gold(), description=(
        "Type just this, in a DM with Milo:\n"
        "```\n"
        "?surprise\n"
        "```\n"
        "Milo sends a message with a **🚀 Start the setup** button. After that you only press buttons, one screen at a time.\n\n"
        "**How to use the buttons**\n"
        "• The button you picked turns **green**.\n"
        "• A button with ✏️ or 📅 opens a **small window**. Type your answer there and press **Submit**.\n"
        "• ▶️ **Next** goes forward. ◀️ **Back** goes back so you can change something. ✖️ **Cancel** stops everything (even on the last screen).\n"
        "• **Nothing is sent** until you press ✅ **Confirm** on the very last screen.\n\n"
        "**The screens**\n"
        "```\n"
        f"Step 1  How many {PTS_NAME} EACH person gets (type a number)\n"
        "Step 2  Theme: Christmas, New Year, Birthday,\n"
        "        Halloween or General\n"
        "Step 3  Your message. A nice one is already written\n"
        "        for the theme: keep it or write your own\n"
        "Step 4  Guessing game: Yes or No (and for how many\n"
        "        hours people can vote, usually 24)\n"
        "Step 5  When to send it. The theme date is ready:\n"
        "        Christmas = 25 Dec 00:00. Or right away,\n"
        "        or type your own date and time\n"
        "Step 6  Who gets it: tap the names (green = chosen).\n"
        "        ➡️ shows more people. PICK YOURSELF TOO!\n"
        "Step 7  How fast: all at once, or one person every\n"
        "        10 / 20 / 30 / 40 min or 1 hour\n"
        "Step 8  Check everything. Two 👀 buttons show the\n"
        "        private message and the server message.\n"
        "        Then press Confirm.\n"
        "```\n"
        "**About step 7 (spread out)**\n"
        "With *1 hour*: at 00:00 Kiki gets her private message and the server says *“Kiki has received a gift from the Santa!”*. "
        "At 01:00 Archo gets his, and the server says it for him, and so on. Nobody is pinged with @everyone. "
        "With the game, voting opens after the **last** gift."))
    e2 = discord.Embed(title="🎁 Surprise guide — part 3: the quick way (one command)", color=discord.Color.gold(), description=(
        "Like typing it all at once. Good when you already know what you want.\n"
        "```\n"
        '?surprise  <points>  "<message>"  <game>  <theme>  [when]  <who>\n'
        "```\n"
        "```\n"
        "<points>   How many each person gets.        100\n"
        '"message"  What you want to say. Use quotes. "Merry Christmas!"\n'
        "<game>     yes = guessing game, no = no game. yes   or   no\n"
        "<theme>    How it sounds. Leave out = general.  xmas\n"
        "[when]     Optional. Leave it out = start now.\n"
        "             at 2026-12-25 00:00     (date, 24h time)\n"
        "             in 2h                   (d = days, h = hours, m = minutes)\n"
        "<who>      everyone   (you are included)\n"
        "             or  specific archo kiki   (press the 👥 Names button\n"
        "                                        to see the names I know;\n"
        "                                        add your own name too!)\n"
        "```\n"
        f"**Themes:** {themes}\n"
        "🎅 `xmas` → *\"The Santa has given you +100 …!\"* · 🎁 `general` → *\"The surprise giver gave you +100 …!\"*\n"
        "*(The quick way sends everything at once. For a spread-out delivery use the button way.)*"))
    e3 = discord.Embed(title="🎁 Surprise guide — part 4: full examples", color=discord.Color.gold(), description=(
        "**Example 1 — Christmas, planned for 25th December at midnight, with the guessing game**\n"
        "```\n"
        f'?surprise 100 "Ho ho ho! Merry Christmas from Santa!" yes xmas at {xmas} everyone\n'
        "```\n"
        "```\n"
        "What happens:\n"
        "  now        Milo shows a preview. You pick a voting time\n"
        "             (24h is the default) and press Confirm.\n"
        "  25th 12:00 AM (sharp)\n"
        "             Milo takes 100 from you for each other person,\n"
        "             sends everybody the private message and\n"
        "             posts the announcement with @everyone.\n"
        "             Other people's points are now hidden.\n"
        "  +24 hours  Voting closes. Milo shows the result.\n"
        "  +6m 40s    \"…and the real Santa was…\" → your name!\n"
        "```\n"
        "**Example 2 — right now, no guessing game**\n"
        "```\n"
        '?surprise 50 "A little gift because you are awesome!" no general everyone\n'
        "```\n"
        "```\n"
        "What happens:\n"
        "  now        Milo shows a preview. You press Confirm.\n"
        "  right away 50 each to everyone, DMs + announcement.\n"
        "             Done. Nothing is hidden, nobody votes.\n"
        "```\n"
        "**Example 3 — only some friends (and you)**\n"
        "```\n"
        '?surprise 100 "Thanks for helping me!" no general specific archo kiki yourname\n'
        "```\n"
        "**Changed your mind?** `?surprise cancel` stops a surprise that has not started yet. `?surprise status` shows what is going on."))
    e4 = discord.Embed(title="🎁 Surprise guide — part 5: the guessing game", color=discord.Color.gold(), description=(
        "When you say **yes**, after the gift Milo tells everybody: *\"Find the person who gave you this surprise!\"*\n"
        "```\n"
        "• Milo posts a voting message in the lottery channel\n"
        "  with a name menu. One vote each, no changes.\n"
        "• While the game runs, other people's points are HIDDEN\n"
        "  (leaderboard, profile cards, game results) so nobody\n"
        "  can spy on who got poorer. They come back at the reveal.\n"
        "• Voting closes after the time you chose (1h to 48h).\n"
        f"• Everyone who guessed right gets +{SURPRISE_BONUS_PERCENT}% of your gift\n"
        "  from MILO. It never comes out of your pocket.\n"
        "• Milo says \"…and the real Santa was…\", waits\n"
        "  6 minutes 40 seconds, then shows your name.\n"
        "```\n"
        "**Tip:** talk to the others and make them guess! 😼"))
    embeds = [e1, e_btn, e2, e3, e4]
    if manager:
        embeds.append(discord.Embed(title="🛠️ For managers", color=discord.Color.teal(), description=(
            "```\n"
            "?eventgive @name          let this person use ?surprise\n"
            "?eventgive remove @name   take the permission away\n"
            "?eventgive list           who may use it\n"
            "?surprise status          what is going on (shows the giver)\n"
            "?surprise stop            end it now (gifts stay given,\n"
            "                          no bonus is paid, points show again;\n"
            "                          gifts not yet delivered go back\n"
            "                          to the giver)\n"
            "```\n"
            "You can also give surprises yourself, and you also get the guide with `?shelp`. "
            "Everything is written to the log channel. The giver's name is never shown to players until the reveal.")))
    return embeds


# ---- the text commands --------------------------------------------------------------------------------------------------
async def _handle_surprise_message(message: discord.Message, word: str) -> bool:
    """?surprise, ?shelp and ?eventgive. Returns False (and leaves the message alone) for anyone who is not allowed."""
    author = message.author
    in_guild = message.guild is not None
    if in_guild:
        if not is_allowed_guild(message.guild.id) or not isinstance(author, discord.Member):
            return False
        guild, member = message.guild, author
    else:
        guild = _sg_guild()
        member = await _sg_member(guild, author.id) if guild is not None else None
        if member is None:
            return False
    manager = is_full_manager(member)
    allowed = manager if word == "?eventgive" else (manager or author.id in EXTRAS.sg_givers)
    if not allowed:
        if EXTRAS.ready:
            await log_event(f"🕵️ <@{author.id}> tried `{word}` without permission.")
        return False
    if in_guild:                                                       # the giver must never be seen in a channel
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass
    warned = False

    async def say(content: str | None = None, **kw):
        """Sends a private message. Returns the sent message (truthy), or None when it could not be sent."""
        nonlocal warned
        try:
            return await author.send(content, **kw) or True
        except (discord.Forbidden, discord.HTTPException):
            if in_guild and not warned:
                warned = True
                try:
                    await message.channel.send("📪 I can't send a private message to someone who tried a hidden command. Open your DMs for this server and try again.", delete_after=8)
                except discord.HTTPException:
                    pass
            return None

    text = message.content.strip()
    parts = text.split(None, 1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    sub = arg.split(None, 1)[0].lower() if arg else ""
    ready = POINTS.ready and EXTRAS.ready

    if word == "?shelp":
        for embed in _sg_help_messages(manager):
            if not await say(embed=embed, view=_sg_names_view() if embed.title.endswith("part 3: the quick way (one command)") else None):
                break
        return True

    if word == "?eventgive":
        if not ready:
            await say(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
            return True
        if sub == "list":
            rows = [f"• {m.display_name if (m := guild.get_member(u)) else u}" for u in EXTRAS.sg_givers]
            await say("🎁 **People who can use `?surprise`** (managers always can):\n" + ("\n".join(rows) if rows else "nobody yet. `?eventgive @name` adds one."))
            return True
        removing = sub in ("remove", "revoke", "off")
        target_text = arg.split(None, 1)[1] if removing and len(arg.split(None, 1)) > 1 else ("" if removing else arg)
        members, unknown = _sg_resolve(guild, [target_text.strip()]) if target_text.strip() else ([], [])
        mm = re.search(r"<@!?(\d+)>", target_text)
        if mm and not members:
            m2 = await _sg_member(guild, int(mm.group(1)))
            members, unknown = ([m2], []) if m2 is not None and not m2.bot else ([], [target_text])
        if not members:
            await say("Usage: `?eventgive @name` · `?eventgive remove @name` · `?eventgive list`" + (f"\n❌ I don't know `{unknown[0]}`." if unknown else ""))
            return True
        target = members[0]
        if removing:
            err = await EXTRAS.sg_set_giver(target.id, author.id, False)
            if err:
                await say("❌ " + err)
                return True
            ev = EXTRAS.surprise
            note = ""
            if ev and ev["by"] == target.id and ev["phase"] == "scheduled":
                task = _sg_tasks.pop(ev["id"], None)
                if task is not None:
                    task.cancel()
                await EXTRAS.sg_clear()
                note = " Their surprise that was waiting to start was cancelled."
            await log_event(f"🎁 `?eventgive remove` by <@{author.id}>: <@{target.id}> can no longer use `?surprise`.{note}")
            await say(f"✅ {target.display_name} can no longer use `?surprise`.{note}")
            return True
        err = await EXTRAS.sg_set_giver(target.id, author.id, True)
        if err:
            await say("❌ " + err)
            return True
        told = await _sg_dm_user(target.id, "🎁 **A manager gave you a secret power!** You can now start a *surprise*: give some of your points to everyone, anonymously.\n"
                                            "Type `?shelp` here (in a private message to me) for the full guide with examples. Keep it secret! 🤫")
        await log_event(f"🎁 `?eventgive` by <@{author.id}>: <@{target.id}> can now use `?surprise`." + ("" if told else " (I couldn't DM them the guide hint.)"))
        await say(f"✅ {target.display_name} can now use `?surprise`. " + ("I told them to use `?shelp`." if told else "⚠️ I couldn't send them a private message, please tell them to use `?shelp` themselves."))
        return True

    # ---- ?surprise ----
    if sub == "help":
        await say(_SG_USAGE, view=_sg_names_view())
        return True
    if sub == "status":
        ev = EXTRAS.surprise
        if ev is not None and not manager and ev["by"] != author.id:
            await say("ℹ️ A surprise is already waiting or running (not yours).")
        else:
            await say(_sg_status_text(ev, manager))
        return True
    if sub == "stop":
        await say(await _sg_stop(author.id) if manager else "❌ Only managers can stop a surprise. You can cancel your own with `?surprise cancel` before it starts.")
        return True
    if sub == "cancel":
        ev = EXTRAS.surprise
        if ev is None or ev["by"] != author.id:
            await say("ℹ️ You have no surprise waiting.")
        elif ev["phase"] != "scheduled":
            await say("⏱️ It already started, so it can't be cancelled." + (" A manager can stop it with `?surprise stop`." if not manager else " Use `?surprise stop`."))
        else:
            task = _sg_tasks.pop(ev["id"], None)
            if task is not None:
                task.cancel()
            await EXTRAS.sg_clear()
            await log_event(f"🎅 Surprise `{ev['id']}` was cancelled by its giver <@{author.id}> before it started.")
            await say("✅ Cancelled. Nothing was taken from you.")
        return True

    if not ready:
        await say(f"❌ {PTS_CAP} haven't loaded from the database yet — try again in a minute.")
        return True
    if EXTRAS.surprise is not None:
        await say("❌ A surprise is already waiting or running. Only one at a time — `?surprise status` shows it.")
        return True
    if not RESET_ANNOUNCE_CHANNEL_ID:
        await say("❌ The announcement channel isn't set up (a manager must set `RESET_ANNOUNCE_CHANNEL_ID`), so I have nowhere to announce it.")
        return True
    if sub in ("", "setup", "start", "wizard"):                      # nothing after ?surprise: the button-by-button setup
        wiz = SurpriseWizard(author.id, guild)
        sent = await say("🧙 **Secret surprise setup**", embed=wiz.current_embed(), view=wiz)
        wiz.message = sent or None
        if sent:
            await log_event(f"🎅 `?surprise` setup opened by <@{author.id}>.")
        return True
    plan, err = _sg_parse(arg)
    if plan is None:
        await say(f"❌ {err}\n{_SG_USAGE}", view=_sg_names_view())
        return True
    if plan["aud"] == "specific":
        members, unknown = _sg_resolve(guild, plan["names"])
        if unknown:
            await say(f"❌ I don't know: {', '.join(f'`{u}`' for u in unknown)}.\n" + _sg_names_text(guild), view=_sg_names_view())
            return True
        plan["uids"] = [m.id for m in members]
    probe = {"by": author.id, "aud": plan["aud"], "uids": plan["uids"]}
    ok, low = _sg_recipients(guild, probe)
    others = [m for m in ok if m.id != author.id]
    if not others:
        await say(f"❌ Nobody would get it: nobody on that list has at least {pamt(SURPRISE_MIN_BALANCE)} right now.")
        return True
    cost, balance = plan["amt"] * len(others), POINTS.points(author.id)
    if cost > balance:
        await say(f"❌ It would cost {pamt(plan['amt'])} × {len(others)} people = **{pamt(cost)}** and you have {pamt(balance)}.")
        return True
    if not (await _sg_channel(RESET_ANNOUNCE_CHANNEL_ID)):
        await say("❌ I can't reach the announcement channel right now, so I won't start. Tell a manager.")
        return True
    view = SurpriseConfirmView(author.id, plan)
    view.ctx = (ok, low, cost, balance)
    sent = await say("👀 **Preview** — nothing has been sent yet. Press **Confirm** to send it, or **Cancel**.", embeds=_sg_preview(plan, author.id, ok, low, cost, balance, view.hours), view=view)
    view.message = sent or None
    if sent:
        await log_event(f"🎅 `?surprise` preview shown to <@{author.id}>: {pamt(plan['amt'])} each, theme `{plan['theme']}`, {len(others)} people.")
    return True


# ---- buttons and the voting menu ------------------------------------------------------------------------------------------
class _SvConfirmVote(discord.ui.View):
    def __init__(self, eid: str, target: int) -> None:
        super().__init__(timeout=120)                                  # no callbacks: the raw on_interaction listener handles the buttons
        self.add_item(discord.ui.Button(label="Lock my vote", emoji="🗳️", custom_id=f"{SV_PREFIX}ok:{eid}:{target}", style=discord.ButtonStyle.success))
        self.add_item(discord.ui.Button(label="Pick again", custom_id=f"{SV_PREFIX}no:{eid}", style=discord.ButtonStyle.secondary))


async def handle_sv_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str, **kw) -> None:
        await interaction.response.send_message(text, ephemeral=True, **kw)

    parts = custom_id.split(":")
    kind = parts[1] if len(parts) > 1 else ""
    uid = interaction.user.id
    if kind == "names":                                               # only for people who may use ?surprise (also works in a DM)
        guild = _sg_guild()
        member = await _sg_member(guild, uid) if guild is not None else None
        if member is None or not (is_full_manager(member) or uid in EXTRAS.sg_givers):
            await say("Nothing to see here 🐾")
            return
        await say(_sg_names_text(guild))
        return
    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    if not (POINTS.ready and EXTRAS.ready):
        await say(_POINTS_UNAVAILABLE)
        return
    eid = parts[2] if len(parts) > 2 else ""
    ev = EXTRAS.surprise
    if kind == "no":
        await interaction.response.edit_message(content="Okay — pick a name in the menu again. 🐾", view=None)
        return
    if ev is None or ev["id"] != eid or ev["phase"] != "live" or time.time() >= ev["end"]:
        await say("⏰ Voting for this one is over. 🐾")
        return
    if uid not in ev["voters"]:
        await say("Only people who got this surprise can vote. 🐾")
        return
    if str(uid) in ev["votes"]:
        await say("You already voted — one vote each, no changes. 🐾")
        return
    guild = interaction.guild or _sg_guild()
    if kind == "v":
        values = (interaction.data or {}).get("values") or []
        target = int(values[0]) if values and str(values[0]).isdigit() else 0
        tm = guild.get_member(target) if (guild is not None and target) else None
        if tm is None or tm.bot:
            await say("Pick a real person from the server (not a bot). 🐾")
            return
        if target == uid:
            await say("It wasn't you! Pick someone else. 😼")
            return
        await interaction.response.send_message(f"Vote for **{discord.utils.escape_markdown(tm.display_name)}**? You can't change it afterwards.",
                                                view=_SvConfirmVote(eid, target), ephemeral=True)
        return
    if kind == "ok":
        target = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        tm = guild.get_member(target) if (guild is not None and target) else None
        if tm is None or tm.bot or target == uid:
            await say("Pick a real person from the server. 🐾")
            return
        status = await EXTRAS.sg_vote(eid, uid, target)
        if status == "ok":
            await interaction.response.edit_message(content=f"🗳️ **Vote locked:** {discord.utils.escape_markdown(tm.display_name)}. Results when voting closes <t:{ev['end']}:R>. 🐾", view=None)
            await log_event(f"🗳️ Surprise `{eid}`: <@{uid}> voted for <@{target}>.")
            await _sg_refresh_vote(ev)
        elif status == "used":
            await say("You already voted — one vote each. 🐾")
        elif status == "no":
            await say("Only people who got this surprise can vote. 🐾")
        elif status == "over":
            await say("⏰ Voting for this one is over. 🐾")
        else:
            await say("I couldn't record that just now. Please try again in a moment.")
