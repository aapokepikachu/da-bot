# Milo / meetings.py: private voice meetings: /meet, /meetjoin, ?meeting.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 📅 MEETING: a person schedules a private VOICE meeting, with a password. There are a few private voice rooms that already exist
# (MEETING_ROOM_IDS, e.g. 3). Milo does not make channels: he locks a room (@everyone can't connect or speak) and, when the meeting
# starts, gives ONLY the right people access (a per-person permission, no roles), then takes it away again when the meeting ends.
#   /meet       schedule a meeting (buttons), see and manage your meetings
#   /meetjoin   enter a meeting's code + password (also a 🔑 button on the announcement)
#   Invited people get a DM with Accept / Decline. Other people can come in with the password.
#   ?meeting list | end <code|all> | join <code> | setup     (managers: join or end any meeting at any time)
# One meeting per room at a time (so at most as many meetings as rooms), a few minutes between meetings in a room.
# ---------------------------------------------------------------------------
MEETING_ROOM_IDS = [int(x) for x in re.findall(r"\d{15,20}", os.getenv("MEETING_ROOM_IDS", ""))]
_raw_meeting_channel = os.getenv("MEETING_ANNOUNCE_CHANNEL_ID", "").strip()
MEETING_ANNOUNCE_CHANNEL_ID = int(_raw_meeting_channel) if _raw_meeting_channel.isdigit() else RESET_ANNOUNCE_CHANNEL_ID      # where meetings are announced
MEETING_MAX_PER_USER = _env_int("MEETING_MAX_PER_USER", 2)          # meetings one person may have scheduled or running
MEETING_MAX_MINUTES = _env_int("MEETING_MAX_MINUTES", 240)
MEETING_MAX_DAYS_AHEAD = _env_int("MEETING_MAX_DAYS_AHEAD", 30)
MEETING_MIN_MINUTES = 15
MEETING_BUFFER_SECONDS = 5 * 60                                      # gap between two meetings in the same room
MEETING_MAX_PEOPLE = 25
MEETING_PASS_TRIES = 3                                               # wrong passwords before a 10-minute lock
MEETING_PASS_LOCK = 600
MEETING_DM_GAP = 1.0                                                 # seconds between two invitation DMs
MEETING_WARN_SECONDS = 300                                           # "5 minutes left" notice
MEETING_EXTEND_SECONDS = 1800                                        # one extension = 30 minutes
MEETING_MAX_EXTENSIONS = 2
MT_PREFIX = "mt:"
_PW_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"                     # no look-alike characters
_mt_tries: dict[tuple[int, str], list] = {}                          # (user, code) -> [wrong guesses, locked until]
_mt_book_lock = asyncio.Lock()


def _mt_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.strip().lower().encode(), bytes.fromhex(salt), 120_000).hex()


def _mt_check(m: dict, password: str) -> bool:
    return hmac.compare_digest(_mt_hash(password, m["salt"]), m["hash"])


def _mt_gen_password() -> str:
    rng = random.SystemRandom()
    return "".join(rng.choice(_PW_ALPHABET) for _ in range(6))


def _mt_people(m: dict) -> list[int]:
    """Who gets access when the meeting starts: the host, everyone invited who did not decline, and anyone who came in with the password."""
    return list(dict.fromkeys([m["by"]] + [u for u in m["inv"] if u not in m["dec"]] + m["joined"]))


def _mt_length(m: dict) -> str:
    mins = (m["end"] - m["start"]) // 60
    return f"{mins // 60} h" + (f" {mins % 60} min" if mins % 60 else "") if mins >= 60 else f"{mins} min"


def _mt_conflict(room: int, start: int, end: int, exclude: str | None = None) -> dict | None:
    return next((x for x in EXTRAS.meetings.values() if x["room"] == room and x["id"] != exclude
                 and x["start"] - MEETING_BUFFER_SECONDS < end and start < x["end"] + MEETING_BUFFER_SECONDS), None)


def _mt_free_room(start: int, end: int, exclude: str | None = None) -> int | None:
    return next((r for r in MEETING_ROOM_IDS if _mt_conflict(r, start, end, exclude) is None), None)


def _mt_next_free(start: int, minutes: int) -> int | None:
    """The earliest time at or after `start` when some room is free for `minutes`."""
    best = None
    for room in MEETING_ROOM_IDS:
        t = start
        for _ in range(60):
            clash = _mt_conflict(room, t, t + minutes * 60)
            if clash is None:
                break
            t = clash["end"] + MEETING_BUFFER_SECONDS
        best = t if best is None else min(best, t)
    return best


def _mt_embed(m: dict, state: str | None = None) -> discord.Embed:
    state = state or m["status"]
    colors = {"scheduled": discord.Color.blurple(), "live": discord.Color.green(), "ended": discord.Color.light_grey(), "cancelled": discord.Color.red()}
    titles = {"scheduled": "📅 Meeting scheduled", "live": "🟢 Meeting is live", "ended": "⚫ Meeting ended", "cancelled": "🚫 Meeting cancelled"}
    e = discord.Embed(title=f"{titles[state]}: {m['title']}", color=colors[state])
    e.add_field(name="👤 Host", value=f"<@{m['by']}>", inline=True)
    e.add_field(name="🕒 When", value=f"<t:{m['start']}:F>\n<t:{m['start']}:R>", inline=True)
    e.add_field(name="⏳ Length", value=_mt_length(m), inline=True)
    e.add_field(name="🔒 Room", value=f"<#{m['room']}>", inline=True)
    e.add_field(name="👥 People", value=f"{len(m['inv'])} invited · {len(m['joined'])} joined with the password · max {m['max']}", inline=True)
    e.add_field(name="🔑 Code", value=f"`{m['id']}`", inline=True)
    if state in ("scheduled", "live"):
        e.description = ("Invited? Watch your private messages. Have the password from the host? Press **🔑 Enter the password** below, or use `/meetjoin` with the code. "
                         "Only invited people and people with the password get into the voice room.")
    return e


def _mt_invite_embed(m: dict, answer: str | None = None) -> discord.Embed:
    e = discord.Embed(title=f"📨 You're invited: {m['title']}", color=discord.Color.blurple(),
                      description=f"<@{m['by']}> invited you to a private voice meeting.\n\n🕒 <t:{m['start']}:F> (<t:{m['start']}:R>)\n⏳ {_mt_length(m)}\n🔒 Room: <#{m['room']}>\n"
                                  "You do **not** need a password. When it starts I give you access and send you a message.")
    e.set_footer(text={"acc": "You accepted ✅ (you can still press Decline)", "dec": "You declined ❌ (you can still press Accept)"}.get(answer, "Please answer: Accept or Decline") + f" · code {m['id']}")
    return e


def _mt_invite_view(code: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)                             # no callbacks: the raw on_interaction listener answers them
    view.add_item(discord.ui.Button(label="Accept", emoji="✅", style=discord.ButtonStyle.success, custom_id=f"{MT_PREFIX}acc:{code}"))
    view.add_item(discord.ui.Button(label="Decline", emoji="❌", style=discord.ButtonStyle.danger, custom_id=f"{MT_PREFIX}dec:{code}"))
    return view


def _mt_key_view(code: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Enter the password", emoji="🔑", style=discord.ButtonStyle.primary, custom_id=f"{MT_PREFIX}key:{code}"))
    return view


async def _mt_set(channel, target, **perms) -> bool:
    try:
        await channel.set_permissions(target, reason="Milo: private meeting", **perms)
        return True
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Couldn't change permissions on %s", getattr(channel, "id", "?"), exc_info=True)
        return False


async def _mt_clear(channel, target) -> bool:
    try:
        await channel.set_permissions(target, overwrite=None, reason="Milo: the meeting is over")
        return True
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Couldn't remove permissions on %s", getattr(channel, "id", "?"), exc_info=True)
        return False


async def _mt_lock_room(guild, room) -> list[str]:
    """Nobody can connect or speak unless given access one by one. Managers always can. Returns what failed (empty = fine)."""
    problems = []
    if not await _mt_set(room, guild.default_role, connect=False, speak=False):
        problems.append("lock the room for everyone")
    role = guild.get_role(MANAGER_ROLE_ID) if MANAGER_ROLE_ID else None
    if role is not None and not await _mt_set(room, role, view_channel=True, connect=True, speak=True):
        problems.append("give managers access")
    return problems


async def _mt_grant(room, member) -> bool:
    return await _mt_set(room, member, view_channel=True, connect=True, speak=True)


async def _mt_refresh(m: dict, state: str | None = None, view: bool = True) -> None:
    """Update the public announcement (its state, and its button while the meeting can still be joined)."""
    if not m.get("msg"):
        return
    msg = await _drop_message(m)
    if msg is None:
        return
    try:
        await msg.edit(embed=_mt_embed(m, state), view=_mt_key_view(m["id"]) if view else None)
    except discord.HTTPException:
        logger.warning("Couldn't update the meeting announcement %s", m["msg"])


async def _mt_send_invites(m: dict) -> None:
    failed = []
    for i, uid in enumerate(m["inv"]):
        if i:
            await asyncio.sleep(MEETING_DM_GAP)
        if not await _sg_dm_user(uid, "", embed=_mt_invite_embed(m), view=_mt_invite_view(m["id"])):
            failed.append(f"<@{uid}>")
    if failed:
        await _sg_dm_user(m["by"], f"📪 I couldn't send the invitation to: {', '.join(failed)} (their private messages are closed). Tell them yourself! The meeting code is `{m['id']}`.")
    await log_event(f"📅 Meeting `{m['id']}` invitations: {len(m['inv']) - len(failed)} sent" + (f", {len(failed)} failed ({', '.join(failed)})." if failed else "."))


def _mt_validate(owner_id: int, plan: dict, exclude: str | None = None) -> tuple[int | None, int, int, str | None]:
    """(room, start, end, error). The same checks the wizard shows and the booking enforces."""
    now = int(time.time())
    start = plan["start"] or now
    end = start + plan["minutes"] * 60
    if not MEETING_ROOM_IDS:
        return None, start, end, "No meeting rooms are set up yet (a manager has to set MEETING_ROOM_IDS)."
    if not MEETING_ANNOUNCE_CHANNEL_ID:
        return None, start, end, "The announcement channel isn't set up (a manager has to set MEETING_ANNOUNCE_CHANNEL_ID or RESET_ANNOUNCE_CHANNEL_ID)."
    mine = sum(1 for x in EXTRAS.meetings.values() if x["by"] == owner_id and x["id"] != exclude)
    if mine >= MEETING_MAX_PER_USER:
        return None, start, end, f"You already have {mine} meetings scheduled or running (the limit is {MEETING_MAX_PER_USER}). Cancel one first."
    if not MEETING_MIN_MINUTES <= plan["minutes"] <= MEETING_MAX_MINUTES:
        return None, start, end, f"A meeting lasts {MEETING_MIN_MINUTES} minutes to {MEETING_MAX_MINUTES // 60} hours."
    if plan["start"] and plan["start"] < now + 60:
        return None, start, end, "That start time has already passed. Pick a time at least a minute from now."
    if start > now + MEETING_MAX_DAYS_AHEAD * 86400:
        return None, start, end, f"That is too far away (the limit is {MEETING_MAX_DAYS_AHEAD} days)."
    if len(plan["invites"]) + 1 > plan["max"]:
        return None, start, end, f"You invited {len(plan['invites'])} people, but the limit is {plan['max']} people in all (with you). Raise the limit or invite fewer."
    room = _mt_free_room(start, end, exclude)
    if room is None:
        nxt = _mt_next_free(start, plan["minutes"])
        return None, start, end, ("All the meeting rooms are busy at that time." + (f" The next free time is <t:{nxt}:f>." if nxt else ""))
    return room, start, end, None


async def _mt_book(owner_id: int, plan: dict) -> tuple[bool, str, str | None]:
    """Reserve a room, save the meeting, announce it and invite people. Returns (ok, text, password) — the password is shown ONCE."""
    if not (POINTS.ready and EXTRAS.ready):
        return False, _POINTS_UNAVAILABLE, None
    blocked = frozen_block(owner_id)
    if blocked:
        return False, blocked, None
    guild = _sg_guild()
    if guild is None:
        return False, "❌ I can't find the server right now.", None
    async with _mt_book_lock:                                        # choosing a room and saving it is one step: two people can't get the same room
        room, start, end, err = _mt_validate(owner_id, plan)
        if err:
            return False, "❌ " + err, None
        pw = (plan.get("pw") or "").strip().lower() or _mt_gen_password()
        salt = os.urandom(8).hex()
        now = int(time.time())
        m = {"id": f"{random.randrange(16 ** 6):06x}", "g": guild.id, "by": owner_id, "title": plan["title"][:60] or "Meeting", "start": start, "end": end, "room": room,
             "inv": list(dict.fromkeys(plan["invites"])), "acc": [], "dec": [], "joined": [], "granted": [], "max": plan["max"], "salt": salt, "hash": _mt_hash(pw, salt),
             "status": "scheduled", "ch": 0, "msg": 0, "at": now, "warn": 0, "ext": 0}
        while m["id"] in EXTRAS.meetings:
            m["id"] = f"{random.randrange(16 ** 6):06x}"
        err = await EXTRAS.mt_put(m)
        if err:
            return False, "❌ I couldn't save the meeting (" + err + "). Nothing was booked.", None
    posted = False
    ch = await _sg_channel(MEETING_ANNOUNCE_CHANNEL_ID)
    if ch is not None:
        try:
            sent = await ch.send(embed=_mt_embed(m), view=_mt_key_view(m["id"]), allowed_mentions=discord.AllowedMentions.none())
            m["ch"], m["msg"] = ch.id, sent.id
            await EXTRAS.mt_put(m)
            posted = True
        except discord.HTTPException:
            logger.warning("Couldn't announce a meeting", exc_info=True)
    task = asyncio.create_task(_mt_send_invites(m))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    await log_event(f"📅 Meeting `{m['id']}` \"{m['title']}\" scheduled by <@{owner_id}> for <t:{start}:f> ({_mt_length(m)}), room <#{room}>, {len(m['inv'])} invited, max {m['max']}.")
    text = [f"✅ **Meeting scheduled!** **{m['title']}** · <t:{start}:F> (<t:{start}:R>) · {_mt_length(m)} · room <#{room}>",
            f"🔑 **Password (shown only now, write it down!):** `{pw}`",
            f"📋 Meeting code: `{m['id']}`. Share the code and the password with people you want to let in (they use `/meetjoin` or the 🔑 button).",
            f"📨 I'm sending {len(m['inv'])} invitation{'s' if len(m['inv']) != 1 else ''} with Accept / Decline. Invited people don't need the password."]
    if not posted:
        text.append("⚠️ I couldn't post the announcement. A manager may have to check the announcement channel.")
    if start <= now + 5:
        text.append("It starts in a few seconds. 🎙️")
        starter = asyncio.create_task(_mt_start(m["id"]))
        _background_tasks.add(starter)
        starter.add_done_callback(_background_tasks.discard)
    return True, "\n".join(text), pw


async def _mt_start(code: str) -> None:
    """The meeting time has come: lock the room and give the right people access, one by one."""
    async with EXTRAS._mt_lock:
        m = EXTRAS.meetings.get(code)
        if m is None or m["status"] != "scheduled":
            return
        m["status"] = "live"
        await EXTRAS.mt_put(m)
    guild = _sg_guild()
    room = guild.get_channel(m["room"]) if guild is not None else None
    problems: list[str] = []
    granted: list[int] = []
    if room is None:
        problems.append("find the voice room")
    else:
        problems += await _mt_lock_room(guild, room)
        for uid in _mt_people(m):
            member = await _sg_member(guild, uid)
            if member is not None and await _mt_grant(room, member):
                granted.append(uid)
            elif member is not None:
                problems.append(f"give access to {member.display_name}")
    m["granted"] = granted
    await EXTRAS.mt_put(m)
    await _mt_refresh(m, "live")
    for i, uid in enumerate(granted):
        if i:
            await asyncio.sleep(MEETING_DM_GAP)
        await _sg_dm_user(uid, f"🟢 **{m['title']}** is live! Join the voice room: <#{m['room']}> (it ends <t:{m['end']}:R>).")
    if problems:
        await _sg_dm_user(m["by"], f"⚠️ Your meeting started, but I couldn't: {'; '.join(problems)}. Please tell a manager (I need Manage Channels / Manage Permissions on the meeting rooms).")
    await log_event(f"🟢 Meeting `{code}` started: {len(granted)} people got access to <#{m['room']}>." + (f" ⚠️ Problems: {'; '.join(problems)}." if problems else ""))


async def _mt_end(code: str, why: str = "it ended") -> bool:
    """The meeting is over (or a manager ended it): take the access back, disconnect people, clean up. Works for a meeting that never started too."""
    async with EXTRAS._mt_lock:
        m = EXTRAS.meetings.get(code)
        if m is None:
            return False
        was = m["status"]
    guild = _sg_guild()
    room = guild.get_channel(m["room"]) if guild is not None else None
    kicked = 0
    if was == "live" and room is not None:
        for uid in m["granted"]:
            member = guild.get_member(uid)
            if member is not None:
                await _mt_clear(room, member)
        for member in list(getattr(room, "members", [])):               # whoever is still in the voice room (not managers) is disconnected
            if not is_full_manager(member):
                try:
                    await member.move_to(None, reason="Milo: the meeting is over")
                    kicked += 1
                except (discord.Forbidden, discord.HTTPException):
                    logger.warning("Couldn't disconnect %s", member.id, exc_info=True)
    await _mt_refresh(m, "ended" if was == "live" else "cancelled", view=False)
    if was == "scheduled":
        for uid in m["inv"]:
            await _sg_dm_user(uid, f"🚫 **{m['title']}** was cancelled.")
    await EXTRAS.mt_drop(code)
    await log_event(f"{'⚫' if was == 'live' else '🚫'} Meeting `{code}` \"{m['title']}\" {'ended' if was == 'live' else 'cancelled'} ({why}); access removed for {len(m['granted'])}, {kicked} disconnected.")
    return True


async def _meeting_loop() -> None:
    """Background task (every 20 s): starts meetings when their time comes and ends them when it is over. Catches up after a restart."""
    await bot.wait_until_ready()
    while not (POINTS.ready and EXTRAS.ready):
        await asyncio.sleep(5)
    while True:
        try:
            await _meeting_tick()
        except Exception:
            logger.exception("Meeting tick failed")
        await asyncio.sleep(20)


async def _meeting_tick() -> None:
    now = time.time()
    for code, m in list(EXTRAS.meetings.items()):
        if m["status"] == "scheduled" and m["end"] <= now:
            await _mt_end(code, "its time passed while I was away")
        elif m["status"] == "scheduled" and m["start"] <= now:
            await _mt_start(code)
        elif m["status"] == "live" and m["end"] <= now:
            await _mt_end(code, "its time is up")
        elif m["status"] == "live" and m["end"] - now <= MEETING_WARN_SECONDS and not m["warn"]:
            await _mt_warn(code)


def _mt_extend_view(code: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)                             # no callbacks: the raw on_interaction listener answers it
    view.add_item(discord.ui.Button(label="Extend 30 min", emoji="⏱️", style=discord.ButtonStyle.primary, custom_id=f"{MT_PREFIX}ext:{code}"))
    return view


async def _mt_warn(code: str) -> None:
    """Five minutes left: a notice in the announcement channel and a DM to the host with an "Extend 30 min" button."""
    async with EXTRAS._mt_lock:
        m = EXTRAS.meetings.get(code)
        if m is None or m["warn"]:
            return
        m["warn"] = 1                                                # saved first: the notice is sent once, even if sending fails
        await EXTRAS.mt_put(m)
    ch = await _sg_channel(m["ch"] or MEETING_ANNOUNCE_CHANNEL_ID)
    if ch is not None:
        try:
            await ch.send(f"⏰ **{m['title']}** ends <t:{m['end']}:R>. Time to wrap up! <#{m['room']}>", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.warning("Couldn't post the meeting warning", exc_info=True)
    can_extend = m["ext"] < MEETING_MAX_EXTENSIONS
    await _sg_dm_user(m["by"], f"⏰ Your meeting **{m['title']}** ends <t:{m['end']}:R>." + (" Need more time? Press **Extend 30 min**." if can_extend else " It can't be extended any more."),
                      **({"view": _mt_extend_view(code)} if can_extend else {}))
    await log_event(f"⏰ Meeting `{code}`: the 5-minute warning was sent.")


async def _mt_extend(code: str, uid: int, manager: bool = False) -> str:
    """Give a running meeting 30 more minutes (the host or a manager; at most twice; only if the room is free for that time)."""
    m = EXTRAS.meetings.get(code)
    if m is None or m["status"] != "live":
        return "That meeting isn't running."
    if uid != m["by"] and not manager:
        return "Only the host can extend it."
    if m["ext"] >= MEETING_MAX_EXTENSIONS:
        return f"A meeting can only be extended {MEETING_MAX_EXTENSIONS} times."
    new_end = m["end"] + MEETING_EXTEND_SECONDS
    clash = _mt_conflict(m["room"], m["end"], new_end, exclude=code)
    if clash is not None:
        return f"❌ Another meeting needs this room at <t:{clash['start']}:t>, so it can't be extended."
    async with EXTRAS._mt_lock:
        m["end"], m["ext"], m["warn"] = new_end, m["ext"] + 1, 0       # (the warning comes again before the new end)
        err = await EXTRAS.mt_put(m)
    if err:
        m["end"], m["ext"], m["warn"] = new_end - MEETING_EXTEND_SECONDS, m["ext"] - 1, 1
        return "I couldn't save that just now. Please try again."
    await _mt_refresh(m)
    await log_event(f"⏱️ Meeting `{code}` extended by 30 minutes (<@{uid}>), now ends <t:{new_end}:f>.")
    return f"✅ Extended by 30 minutes. It now ends <t:{new_end}:t> (<t:{new_end}:R>)."


def _mt_answer(code: str, uid: int, answer: str) -> str | None:
    """Accept or decline an invitation. Returns an error text, or None."""
    m = EXTRAS.meetings.get(code)
    if m is None:
        return "That meeting is over or was cancelled."
    if uid not in m["inv"]:
        return "That invitation is not for you."
    for lst in (m["acc"], m["dec"]):
        if uid in lst:
            lst.remove(uid)
    (m["acc"] if answer == "acc" else m["dec"]).append(uid)
    return None


async def _mt_try_password(uid: int, code: str, password: str, member) -> str:
    """Someone types a meeting's password. Returns what to tell them."""
    m = EXTRAS.meetings.get(code.strip().lower())
    if m is None:
        return "❌ I don't know a meeting with that code. Check the code the host gave you (it is 6 letters/numbers)."
    if uid == m["by"] or (uid in m["inv"] and uid not in m["dec"]):
        return "✅ You are already invited, so you don't need the password." + (f" Join the room: <#{m['room']}>" if m["status"] == "live" else f" I'll give you access when it starts <t:{m['start']}:R>.")
    key = (uid, m["id"])
    fails, until = _mt_tries.get(key, [0, 0])
    if until > time.time():
        return f"⏳ Too many wrong tries. Try again <t:{int(until)}:R>."
    manager = member is not None and is_full_manager(member)
    if not manager and not _mt_check(m, password):
        fails += 1
        if fails >= MEETING_PASS_TRIES:
            _mt_tries[key] = [0, time.time() + MEETING_PASS_LOCK]
            await log_event(f"🔑 <@{uid}> typed a wrong password for meeting `{m['id']}` {MEETING_PASS_TRIES} times: locked for {MEETING_PASS_LOCK // 60} minutes.")
            return f"❌ Wrong password. That was try {MEETING_PASS_TRIES} of {MEETING_PASS_TRIES}: you are locked out for {MEETING_PASS_LOCK // 60} minutes."
        _mt_tries[key] = [fails, 0]
        return f"❌ Wrong password. {MEETING_PASS_TRIES - fails} {'try' if MEETING_PASS_TRIES - fails == 1 else 'tries'} left."
    if uid in m["joined"]:
        return "✅ You are already in." + (f" Join the room: <#{m['room']}>" if m["status"] == "live" else "")
    if len(_mt_people(m)) >= m["max"]:
        return f"🚫 That meeting is full ({m['max']} people)."
    async with EXTRAS._mt_lock:
        m["joined"].append(uid)
        err = await EXTRAS.mt_put(m)
    if err:
        m["joined"].remove(uid)
        return "I couldn't save that just now. Please try again."
    _mt_tries.pop(key, None)
    await log_event(f"🔑 <@{uid}> joined meeting `{m['id']}` with the password.")
    await _sg_dm_user(m["by"], f"🔑 <@{uid}> entered the password for **{m['title']}** and will join.")
    await _mt_refresh(m)
    if m["status"] == "live":
        guild = _sg_guild()
        room = guild.get_channel(m["room"]) if guild is not None else None
        if room is not None and member is not None and await _mt_grant(room, member):
            m["granted"].append(uid)
            await EXTRAS.mt_put(m)
            return f"✅ Correct! You're in. Join the voice room now: <#{m['room']}>"
        return "✅ Correct, but I couldn't give you access just now. Please tell a manager."
    return f"✅ Correct! You're in. I'll give you access when it starts <t:{m['start']}:R> and send you a message."


class _MtJoinModal(discord.ui.Modal, title="Enter a meeting"):
    code = discord.ui.TextInput(label="Meeting code (6 letters/numbers)", min_length=3, max_length=12)
    password = discord.ui.TextInput(label="Password", min_length=1, max_length=40)

    def __init__(self, code: str | None = None) -> None:
        super().__init__()
        if code:
            self.code.default = code

    async def on_submit(self, interaction: discord.Interaction) -> None:
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        text = await _mt_try_password(interaction.user.id, str(self.code.value), str(self.password.value), member)
        await interaction.response.send_message(text, ephemeral=True)


async def _meeting_code_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """The meetings that can be joined right now (they were announced in public anyway): title and time, never the password."""
    rows = sorted(EXTRAS.meetings.values(), key=lambda m: m["start"]) if EXTRAS.ready else []
    out = []
    for m in rows:
        local = datetime.fromtimestamp(m["start"], _LIMIT_TZ).strftime("%d %b %H:%M")
        name = f"{m['title']} · {local} · {m['id']}"
        if current.lower() in name.lower():
            out.append(app_commands.Choice(name=name[:100], value=m["id"]))
    return out[:25]


@bot.tree.command(name="meetjoin", description="Enter a private voice meeting with its code and password.")
@app_commands.describe(code="Optional: pick the meeting from the list (you can type the code in the next window too)")
@app_commands.autocomplete(code=_meeting_code_autocomplete)
async def meetjoin_slash(interaction: discord.Interaction, code: str | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    only = list(EXTRAS.meetings)
    await interaction.response.send_modal(_MtJoinModal(code or (only[0] if len(only) == 1 else None)))


# ---- /meet: the scheduling windows and your own meetings -------------------------------------------------------------------------
_MT_STEPS = ("what", "when", "who", "secret", "review")
_MT_MINUTES = (30, 60, 120, 180, 240)
_MT_MAXES = (5, 10, 15, 25)


class _MtTitleModal(discord.ui.Modal, title="Name your meeting"):
    name = discord.ui.TextInput(label="Title", min_length=1, max_length=60)

    def __init__(self, wiz: "MeetWizard") -> None:
        super().__init__()
        self.wiz = wiz
        self.name.default = wiz.title

    async def on_submit(self, interaction: discord.Interaction) -> None:
        self.wiz.title = discord.utils.escape_mentions(str(self.name.value).strip()) or "Meeting"
        await self.wiz._show(interaction)


class _MtPasswordModal(discord.ui.Modal, title="Choose your password"):
    word = discord.ui.TextInput(label="Password (4 to 20 letters or numbers)", min_length=4, max_length=20)

    def __init__(self, wiz: "MeetWizard") -> None:
        super().__init__()
        self.wiz = wiz

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = str(self.word.value).strip().lower()
        if not re.fullmatch(r"[a-z0-9]{4,20}", value):
            await interaction.response.send_message("❌ Use only letters and numbers (4 to 20), no spaces. Press the ✏️ button to try again.", ephemeral=True)
            return
        self.wiz.pw = value
        await self.wiz._show(interaction)


class MeetWizard(OwnerView):
    """/meet → schedule: 1) title + length, 2) when, 3) who to invite, 4) password + size, 5) check and confirm. Nothing happens until Confirm."""
    cancel_text = "✖️ Cancelled. Nothing was scheduled."

    def __init__(self, owner_id: int, guild) -> None:
        super().__init__(owner_id, timeout=900)
        self.guild = guild
        self.step = "what"
        self.title, self.minutes = "Meeting", 60
        self.start = 0                                              # 0 = right now
        self.pw = ""                                                # "" = Milo makes one
        self.max = 10
        self._render()

    def plan(self) -> dict:
        return {"title": self.title, "minutes": self.minutes, "start": self.start, "invites": sorted(self.selected), "max": self.max, "pw": self.pw}

    def _nav(self, row: int, next_ok: bool = True) -> None:
        self._steps_nav(_MT_STEPS, row, next_ok)

    async def on_timeout(self) -> None:
        self.done = True

    def members(self) -> list:
        return sorted((m for m in self.guild.members if not m.bot and m.id != self.owner_id), key=lambda m: ((m.display_name or "").lower(), m.id))

    def _render(self) -> discord.Embed:
        self.clear_items()
        pos = _MT_STEPS.index(self.step) + 1
        e = discord.Embed(color=discord.Color.blurple(), title=f"📅 Schedule a meeting — step {pos} of {len(_MT_STEPS)}")
        e.set_footer(text="Nothing is scheduled until you press Confirm on the last step · ◀️ Back · ✖️ Cancel")
        if self.step == "what":
            e.description = (f"**What is it called, and how long is it?**\n\nTitle: **{self.title}**  — press ✏️ to change it.\nLength: **{_mt_length({'start': 0, 'end': self.minutes * 60})}** — tap a length.\n\n"
                             "A meeting uses one of the **private voice rooms**. Only the people you invite (and people who know the password) can get in. "
                             f"There are only **{len(MEETING_ROOM_IDS)}** rooms, so two meetings can't overlap more than that.")
            self._add("Change the title", self._title_modal, 0, discord.ButtonStyle.primary, emoji="✏️")
            for k, mins in enumerate(m for m in _MT_MINUTES if m <= MEETING_MAX_MINUTES):
                self._add(_mt_length({"start": 0, "end": mins * 60}), self._setter("minutes", mins), 1, discord.ButtonStyle.success if mins == self.minutes else discord.ButtonStyle.secondary)
            self._nav(2)
        elif self.step == "when":
            room, start, end, err = _mt_validate(self.owner_id, self.plan())
            e.description = ("**When does it start?**\n\n"
                             f"Right now: **{'right away' if not self.start else f'<t:{self.start}:F> (<t:{self.start}:R>)'}**\n"
                             "• ▶️ **Start now** — I open the room in a few seconds.\n• 📅 **Pick date & time** — type a date and a 24-hour time.\n\n"
                             + (f"✅ A room is free then: <#{room}>" if err is None else f"❌ {err}"))
            self._add("Start now", self._setter("start", 0), 0, discord.ButtonStyle.success if not self.start else discord.ButtonStyle.secondary, emoji="▶️")
            self._add("Pick date & time", self._time_modal, 0, discord.ButtonStyle.success if self.start else discord.ButtonStyle.secondary, emoji="📅")
            self._nav(1, next_ok=err is None)
        elif self.step == "who":
            people = self.members()
            pages = self._people_buttons(people)
            names = ", ".join(m.display_name for m in people if m.id in self.selected)
            e.description = ("**👥 Who do you want to invite?**\n\nTap a name to invite them (**green = invited**). Tap again to remove. You don't need to pick yourself: you are the host.\n"
                             "Invited people get a private message with **Accept / Decline** and can join **without the password**.\n"
                             "You can also invite nobody and just share the password.\n\n"
                             f"Page **{self.page + 1}/{pages}** · invited **{len(self.selected)}**: " + (names[:700] if names else "nobody yet"))
            self._page_buttons(pages)
            self._nav(4)
        elif self.step == "secret":
            e.description = ("**🔑 Password and size**\n\nPeople who are **not** invited need a password to get in. "
                             f"Right now: **{'I make a random one for you' if not self.pw else 'your own password (hidden)'}**.\n"
                             "• 🎲 **Make one for me** — a random 6-letter password. I show it to you **once**, when you confirm.\n"
                             "• ✏️ **I'll type my own** — 4 to 20 letters or numbers.\n\n"
                             f"**How many people at most?** (you + invited + people who use the password) — now **{self.max}**.")
            self._add("Make one for me", self._setter("pw", ""), 0, discord.ButtonStyle.success if not self.pw else discord.ButtonStyle.secondary, emoji="🎲")
            self._add("I'll type my own", self._pw_modal, 0, discord.ButtonStyle.success if self.pw else discord.ButtonStyle.secondary, emoji="✏️")
            for mx in _MT_MAXES:
                self._add(f"{mx} people", self._setter("max", mx), 1, discord.ButtonStyle.success if mx == self.max else discord.ButtonStyle.secondary)
            self._nav(2)
        else:
            plan = self.plan()
            room, start, end, err = _mt_validate(self.owner_id, plan)
            invited = ", ".join(m.display_name for m in self.members() if m.id in self.selected) or "nobody"
            e.title = "📅 Schedule a meeting — check everything"
            e.description = "**✅ Last step!** Look at everything, then press **Confirm**. Nothing is scheduled before that."
            e.add_field(name="📝 Meeting", value=f"**{self.title}** · {_mt_length({'start': 0, 'end': self.minutes * 60})}", inline=False)
            e.add_field(name="🕒 Starts", value="right away" if not self.start else f"<t:{self.start}:F> (<t:{self.start}:R>)", inline=True)
            e.add_field(name="🔒 Room", value=f"<#{room}>" if room else "—", inline=True)
            e.add_field(name="👥 Invited", value=invited[:900], inline=False)
            e.add_field(name="🔑 Password", value="a random one (shown once after Confirm)" if not self.pw else "the one you typed", inline=True)
            e.add_field(name="👪 Max people", value=str(self.max), inline=True)
            if err:
                e.add_field(name="❌ Fix this first", value=err[:1000], inline=False)
            self._add("Back", lambda it: self._go(it, "secret"), 0, emoji="◀️")
            self._add("Confirm", self._confirm, 0, discord.ButtonStyle.success, emoji="✅", disabled=err is not None)
            self._add("Cancel", self._cancel, 0, discord.ButtonStyle.danger, emoji="✖️")
        return e

    # ---- callbacks ----
    async def _title_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_MtTitleModal(self))

    async def _time_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(DateTimeModal(self, "When does it start?", self.start, MEETING_MAX_DAYS_AHEAD, self._set_time))

    def _set_time(self, when: int) -> None:
        self.start = when

    async def _pw_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_MtPasswordModal(self))

    async def _confirm(self, interaction: discord.Interaction) -> None:
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="⏳ One moment…", embed=None, view=None)
        ok, text, pw = await _mt_book(self.owner_id, self.plan())
        await interaction.edit_original_response(content=text)


def _mt_mine_embed(uid: int) -> discord.Embed:
    mine = sorted((m for m in EXTRAS.meetings.values() if m["by"] == uid), key=lambda m: m["start"])
    e = discord.Embed(title="📅 Your meetings", color=discord.Color.blurple())
    if mine:
        e.description = "\n".join(f"`{m['id']}` **{m['title']}** · {'🟢 live' if m['status'] == 'live' else '📅 scheduled'} · <t:{m['start']}:f> · {_mt_length(m)} · <#{m['room']}> · "
                                  f"{len(m['inv'])} invited ({len(m['acc'])} accepted, {len(m['dec'])} declined) · {len(m['joined'])} joined with the password" for m in mine)[:3900]
    else:
        e.description = "You have no meetings. Press **Schedule a meeting** to make one."
    e.set_footer(text=f"Rooms: {len(MEETING_ROOM_IDS)} · you can have {MEETING_MAX_PER_USER} at once · /meetjoin to enter a meeting with a password")
    return e


class MeetPanel(OwnerView):
    """/meet: schedule a new meeting, or manage the ones you have (cancel/end, new password)."""

    def __init__(self, owner_id: int, guild) -> None:
        super().__init__(owner_id)
        self.guild = guild
        self.picked: str | None = None
        self._build()

    def _mine(self) -> list[dict]:
        return sorted((m for m in EXTRAS.meetings.values() if m["by"] == self.owner_id), key=lambda m: m["start"])

    def _build(self) -> None:
        self.clear_items()
        btn = discord.ui.Button(label="Schedule a meeting", emoji="➕", style=discord.ButtonStyle.success, row=0)
        btn.callback = self._new
        self.add_item(btn)
        mine = self._mine()
        if mine:
            sel = discord.ui.Select(placeholder="Pick one of your meetings to manage…", row=1,
                                    options=[discord.SelectOption(label=f"{m['title']}"[:100], value=m["id"], description=f"{m['id']} · {'live' if m['status'] == 'live' else 'scheduled'}",
                                                                  default=m["id"] == self.picked) for m in mine[:25]])
            sel.callback = self._pick
            self.add_item(sel)
            live = next((m for m in mine if m["id"] == self.picked), None)
            cancel = discord.ui.Button(label="End it now" if live and live["status"] == "live" else "Cancel it", emoji="🗑️", style=discord.ButtonStyle.danger, row=2, disabled=live is None)
            cancel.callback = self._cancel
            self.add_item(cancel)
            newpw = discord.ui.Button(label="New password", emoji="🔑", style=discord.ButtonStyle.secondary, row=2, disabled=live is None)
            newpw.callback = self._newpw
            self.add_item(newpw)
            ext = discord.ui.Button(label="Extend 30 min", emoji="⏱️", style=discord.ButtonStyle.secondary, row=2, disabled=live is None or live["status"] != "live")
            ext.callback = self._extend
            self.add_item(ext)

    async def _new(self, interaction: discord.Interaction) -> None:
        wiz = MeetWizard(self.owner_id, self.guild)
        await interaction.response.edit_message(embed=wiz.current_embed(), view=wiz)

    async def _pick(self, interaction: discord.Interaction) -> None:
        self.picked = (interaction.data or {}).get("values", [None])[0]
        self._build()
        await interaction.response.edit_message(embed=_mt_mine_embed(self.owner_id), view=self)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        m = EXTRAS.meetings.get(self.picked or "")
        if m is None or m["by"] != self.owner_id:
            await interaction.response.send_message("That meeting is already over.", ephemeral=True)
            return
        await _mt_end(m["id"], "the host ended it")
        self.picked = None
        self._build()
        await interaction.response.edit_message(content="🗑️ Done.", embed=_mt_mine_embed(self.owner_id), view=self)

    async def _extend(self, interaction: discord.Interaction) -> None:
        text = await _mt_extend(self.picked or "", self.owner_id)
        self._build()
        await interaction.response.edit_message(content=text, embed=_mt_mine_embed(self.owner_id), view=self)

    async def _newpw(self, interaction: discord.Interaction) -> None:
        m = EXTRAS.meetings.get(self.picked or "")
        if m is None or m["by"] != self.owner_id:
            await interaction.response.send_message("That meeting is already over.", ephemeral=True)
            return
        pw = _mt_gen_password()
        m["salt"] = os.urandom(8).hex()
        m["hash"] = _mt_hash(pw, m["salt"])
        err = await EXTRAS.mt_put(m)
        if err:
            await interaction.response.send_message("I couldn't save that. The old password still works.", ephemeral=True)
            return
        await log_event(f"🔑 Meeting `{m['id']}`: the host <@{self.owner_id}> made a new password.")
        await interaction.response.send_message(f"🔑 New password for **{m['title']}** (shown only now): `{pw}`\nThe old one doesn't work any more. People who are already in stay in.", ephemeral=True)


@bot.tree.command(name="meet", description="Schedule a private voice meeting with a password, or manage your meetings.")
async def meet_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    if not MEETING_ROOM_IDS:
        await interaction.response.send_message("📅 Meetings aren't set up yet: a manager has to set `MEETING_ROOM_IDS`.", ephemeral=True)
        return
    blocked = frozen_block(interaction.user.id)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return
    guild = interaction.guild or _sg_guild()
    await interaction.response.send_message(embed=_mt_mine_embed(interaction.user.id), view=MeetPanel(interaction.user.id, guild), ephemeral=True)


async def handle_mt_click(interaction: discord.Interaction, custom_id: str) -> None:
    """The persistent meeting buttons: Accept / Decline in the invitation DM, 🔑 on the announcement."""
    parts = custom_id.split(":")
    kind, code = (parts[1] if len(parts) > 1 else ""), (parts[2] if len(parts) > 2 else "")
    uid = interaction.user.id
    if kind in ("acc", "dec"):
        err = _mt_answer(code, uid, kind)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        m = EXTRAS.meetings[code]
        await EXTRAS.mt_put(m)
        await interaction.response.edit_message(embed=_mt_invite_embed(m, kind), view=_mt_invite_view(code))
        if kind == "acc" and m["status"] == "live" and uid not in m["granted"]:                    # accepted after it started: let them in right away
            guild = _sg_guild()
            room = guild.get_channel(m["room"]) if guild is not None else None
            member = await _sg_member(guild, uid) if guild is not None else None
            if room is not None and member is not None and await _mt_grant(room, member):
                m["granted"].append(uid)
                await EXTRAS.mt_put(m)
                await _sg_dm_user(uid, f"🟢 **{m['title']}** is already live! Join the voice room: <#{m['room']}>")
        await _sg_dm_user(m["by"], f"{'✅' if kind == 'acc' else '❌'} <@{uid}> {'accepted' if kind == 'acc' else 'declined'} **{m['title']}**.")
        await log_event(f"📅 Meeting `{code}`: <@{uid}> {'accepted' if kind == 'acc' else 'declined'}.")
        return
    if kind == "ext":
        guild = _sg_guild()
        member = await _sg_member(guild, uid) if guild is not None else None
        text = await _mt_extend(code, uid, manager=member is not None and is_full_manager(member))
        if text.startswith("✅"):
            await interaction.response.edit_message(content=text, view=None)
        else:
            await interaction.response.send_message(text, ephemeral=True)
        return
    if kind == "key":
        if interaction.guild_id is not None and not is_allowed_guild(interaction.guild_id):
            await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
            return
        await interaction.response.send_modal(_MtJoinModal(code))


# ---- managers: ?meeting list | end <code|all> | join <code> | setup ---------------------------------------------------------------
async def _mt_manager_command(arg: str, mgr: discord.Member, guild) -> str:
    sub = arg.split(None, 1)[0].lower() if arg else "list"
    rest = arg.split(None, 1)[1].strip().lower() if len(arg.split(None, 1)) > 1 else ""
    if sub in ("list", "status"):
        if not EXTRAS.meetings:
            return "ℹ️ No meetings are scheduled or running.\nUsage: `?meeting list` · `?meeting end <code|all>` · `?meeting join <code>` · `?meeting setup`"
        rows = [f"`{m['id']}` {'🟢' if m['status'] == 'live' else '📅'} **{m['title']}** · host <@{m['by']}> · <t:{m['start']}:f>–<t:{m['end']}:t> · <#{m['room']}> · {len(_mt_people(m))}/{m['max']} people"
                for m in sorted(EXTRAS.meetings.values(), key=lambda m: m["start"])]
        return "📅 **Meetings**\n" + "\n".join(rows)
    if sub in ("end", "stop", "cancel"):
        codes = list(EXTRAS.meetings) if rest == "all" else [rest]
        if not rest:
            return "Usage: `?meeting end <code>` or `?meeting end all`."
        done = [c for c in codes if await _mt_end(c, f"ended by manager <@{mgr.id}>")]
        return f"✅ Ended {len(done)} meeting{'s' if len(done) != 1 else ''}." if done else "❌ I don't know a meeting with that code. `?meeting list` shows them."
    if sub == "join":
        m = EXTRAS.meetings.get(rest)
        if m is None:
            return "❌ I don't know a meeting with that code. `?meeting list` shows them."
        room = guild.get_channel(m["room"])
        if room is None or not await _mt_grant(room, mgr):
            return "❌ I couldn't give you access (I need Manage Channels / Manage Permissions on the room)."
        if mgr.id not in m["granted"]:
            m["granted"].append(mgr.id)
            await EXTRAS.mt_put(m)
        await log_event(f"📅 Manager <@{mgr.id}> joined meeting `{m['id']}`.")
        return f"✅ You can join now: <#{m['room']}>"
    if sub == "setup":
        if not MEETING_ROOM_IDS:
            return "❌ `MEETING_ROOM_IDS` is empty. Put the voice channel IDs there (comma-separated)."
        out = []
        for rid in MEETING_ROOM_IDS:
            room = guild.get_channel(rid)
            if room is None:
                out.append(f"<#{rid}> — ❌ not found")
                continue
            problems = await _mt_lock_room(guild, room)
            out.append(f"<#{rid}> — " + ("✅ locked (nobody can connect or speak unless added), managers allowed" if not problems else "⚠️ couldn't " + "; ".join(problems)))
        await log_event(f"📅 `?meeting setup` by <@{mgr.id}>: " + " · ".join(out))
        return "🔒 **Meeting rooms**\n" + "\n".join(out)
    return "Usage: `?meeting list` · `?meeting end <code|all>` · `?meeting join <code>` · `?meeting setup`"

