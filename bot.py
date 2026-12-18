"""
Milo - a simple, single-server, cat-themed Discord bot.

Features:
- Slash commands (/aboutme, /join, /ping, /hi, /8ball, /poll, /coinflip,
  /roll, /serverinfo, /userinfo, /help) using discord.py 2.x -- these all
  show up in Discord's "/" command list
- A persistent "Interested" button on /join messages that survives bot
  restarts WITHOUT a database (the author's user ID is encoded in the
  button's custom_id)
- A cat-themed welcome message when new members join
- A self-assign roles system (button-based, no database) posted via the
  hidden "?rolemenu" command
- Two hidden, Manager-role-only text commands: "?send" (post an announcement
  as Milo) and "?rolemenu" (post the self-assign roles menu) -- both are
  intentionally plain text commands, not slash commands, so neither ever
  shows up in Discord's "/" command list and neither is listed in /help
- A tiny built-in HTTP server (aiohttp) so this can run as a Render Free Web Service
- No database, no local persistent files -- everything is derived from
  environment variables and Discord interaction/event data.

Run locally:
    python bot.py

See .env.example for every environment variable this bot uses.
"""

import asyncio
import difflib
import hashlib
import hmac
import io
import json
import logging
import math
import os
import random
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import discord
from aiohttp import web
from discord import app_commands

# python-dotenv lets us load a local .env file for local development.
# On Render, environment variables are provided directly by the platform,
# so load_dotenv() simply does nothing there (no .env file exists).
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("milo")

# ---------------------------------------------------------------------------
# Configuration (from environment variables only -- never hardcode secrets)
# ---------------------------------------------------------------------------
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
CREATOR_USER_ID = os.getenv("CREATOR_USER_ID", "").strip()

# The server's actual custom :Milo: emoji. Defaults to the real one you gave
# us, but stays overridable via env in case you ever move servers.
MILO_EMOJI = os.getenv("MILO_EMOJI", "<:Milo:1554818642804482078>").strip()


# ---------------------------------------------------------------------------
# The points currency: its NAME and EMOJI come from the environment, so you can call
# it "Milo Chips", "Treats", whatever. Every message in the bot is built from these.
#   POINTS_NAME           plural name, default "points"          e.g. Milo Chips
#   POINTS_NAME_SINGULAR  optional; otherwise a trailing "s" is dropped for "1 ..."
#   POINTS_EMOJI          a custom emoji ID (digits), a full <:name:id> / <a:name:id>,
#                         or a normal emoji like 🪙. Default: none.
# Slash COMMAND names (/points, /pay ...) are fixed; only the wording changes.
# ---------------------------------------------------------------------------
def _parse_emoji(raw: str) -> str:
    raw = raw.strip()
    return f"<:points:{raw}>" if raw.isdigit() else raw


def _singular(name: str) -> str:
    return name[:-1] if len(name) > 1 and name.lower().endswith("s") and not name.lower().endswith("ss") else name


PTS_NAME = " ".join(os.getenv("POINTS_NAME", "").split())[:24] or "points"
PTS_ONE = " ".join(os.getenv("POINTS_NAME_SINGULAR", "").split())[:24] or _singular(PTS_NAME)
PTS_EMOJI = _parse_emoji(os.getenv("POINTS_EMOJI", ""))
PTS_CAP = PTS_NAME[:1].upper() + PTS_NAME[1:]          # for the start of a sentence / a title


# ---------------------------------------------------------------------------
# The game token ("Golden Paw"): its NAME and EMOJI come from the environment so you can rename it any time.
#   HOST_TOKEN_NAME          singular, default "Golden Paw"        HOST_TOKEN_NAME_PLURAL  optional (otherwise "s" is added)
#   HOST_TOKEN_EMOJI         a custom emoji ID, a <:name:id> or a normal emoji. Default 🐾
# ---------------------------------------------------------------------------
HOST_TOKEN_NAME = " ".join(os.getenv("HOST_TOKEN_NAME", "").split())[:24] or "Golden Paw"
HOST_TOKEN_NAME_PLURAL = " ".join(os.getenv("HOST_TOKEN_NAME_PLURAL", "").split())[:26] or HOST_TOKEN_NAME + "s"
HOST_TOKEN_EMOJI = _parse_emoji(os.getenv("HOST_TOKEN_EMOJI", "")) or "🐾"


def tname(n: int) -> str:
    """'1 Golden Paw', '2 Golden Paws'."""
    return f"{n:,} {HOST_TOKEN_NAME if n == 1 else HOST_TOKEN_NAME_PLURAL}"


def pname(n: int = 2) -> str:
    """The currency's name for this amount: '1 chip', '5 chips'."""
    return PTS_ONE if n == 1 else PTS_NAME


def pamt(n: int) -> str:
    """Plain text, no emoji -- for footers, buttons, modals and logs (they can't show custom emoji)."""
    return f"{n:,} {pname(n)}"


def pfmt(n: int) -> str:
    """Amount + name, then the emoji if one is set -- for normal messages."""
    return pamt(n) + (f" {PTS_EMOJI}" if PTS_EMOJI else "")


def pcompact(n: int, bold: bool = False) -> str:
    """Emoji ONLY when one is set (else the name) -- for tight spots like leaderboards."""
    num = f"**{n:,}**" if bold else f"{n:,}"
    return f"{num} {PTS_EMOJI}" if PTS_EMOJI else f"{num} {pname(n)}"

# Optional: TheCatAPI started requiring an API key on /v1/breeds around late
# September 2026 (it used to work unauthenticated). Free to get at
# thecatapi.com/signup. Without it, /catbreed is disabled with a clear
# message rather than failing silently.
CAT_API_KEY = os.getenv("CAT_API_KEY", "").strip()

# Optional: free API key from console.groq.com, needed for /ask. Groq is an
# unrelated company to xAI/SpaceX despite the name sounding like "Grok" --
# sign up there, not at x.ai or spacex.com.
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
# When this process started, for the uptime line in /ping.
START_TIME = time.time()
BOT_VERSION = "v7.8"                                 # shown by ?status; bump it when you deliver a new zip

# Optional: channels where /ask is allowed, as comma-separated channel IDs
# (e.g. ASK_CHANNEL_IDS=111111111111111111,222222222222222222). Lets you keep
# /ask out of busy channels like #spam so it doesn't burn the shared daily
# limit. Blank = /ask works in every channel. Threads inside an allowed
# channel are allowed too.
ASK_CHANNEL_IDS: set[int] = set()
for _tok in re.split(r"[,\s]+", os.getenv("ASK_CHANNEL_IDS", "").strip()):
    if not _tok:
        continue
    if _tok.isdigit():
        ASK_CHANNEL_IDS.add(int(_tok))
    else:
        logger.warning("Ignoring invalid ASK_CHANNEL_IDS entry: %r", _tok)

# Per-person cooldown for /ask. The AI limit is shared by the whole server, so
# this stops one person from using up everyone's share.
ASK_COOLDOWN_SECONDS = 15
_ask_cooldowns: dict[int, float] = {}

# Which Groq model /ask uses. Groq retired llama-3.1-8b-instant on
# August 16, 2026 (that's what caused a 404 here), and recommends
# openai/gpt-oss-20b as its replacement. Model names change over time, so
# this is overridable via the GROQ_MODEL env var -- if Groq retires this one
# too, set GROQ_MODEL in Render to the new name instead of editing code.
# Current list: https://console.groq.com/docs/models
GROQ_MODEL = os.getenv("GROQ_MODEL", "").strip() or "openai/gpt-oss-20b"

# Milo's birthday, shown in /aboutme and told to the /ask AI. One constant so
# changing it later is a one-word edit.
MILO_BIRTHDAY = "27 September 2026"

_MILO_PERSONA = (
    "You are Milo, a male (he/him) cat-themed Discord bot in the Da Game GNG "
    f"server, created by AAPoke. Birthday: {MILO_BIRTHDAY} (if asked your age, "
    "give the birthday, no date math). Only mention your gender if asked. You "
    "help with game lobbies, role menus, trivia, and chat.\n"
    "Talk like a playful cat: sprinkle in 'meow', 'mrrp', 'purr', cat puns, and "
    "small actions like *stretches*, but still give a correct, helpful answer. "
)
_MILO_IDENTITY_RULES = (
    "If asked who you are, say you're Milo. If someone sincerely asks whether "
    "you're a bot or AI, admit you're an AI-powered Discord bot with a cat "
    "personality. Never claim to be human."
)
# Quick answers for /ask (cheap on the shared token budget).
MILO_SYSTEM_PROMPT = (
    _MILO_PERSONA
    + "Keep replies to 2-4 sentences, under 600 characters, plain text. "
    + _MILO_IDENTITY_RULES
)
# Deeper answers for the "Think harder" / "Second opinion" buttons.
MILO_THINK_PROMPT = (
    _MILO_PERSONA
    + "This is a question someone wants answered more carefully: reason it "
    "through, then give a thorough but readable answer in up to about 1,500 "
    "characters, plain text, short paragraphs, no headings. "
    + _MILO_IDENTITY_RULES
)

_raw_allowed_guild = os.getenv("ALLOWED_GUILD_ID", "").strip()
ALLOWED_GUILD_ID = int(_raw_allowed_guild) if _raw_allowed_guild.isdigit() else None

# Optional: channel where new-member welcome messages get posted.
# If not set, the welcome feature is simply skipped (logged once at startup).
_raw_welcome_channel = os.getenv("WELCOME_CHANNEL_ID", "").strip()
WELCOME_CHANNEL_ID = int(_raw_welcome_channel) if _raw_welcome_channel.isdigit() else None

# Optional: the Manager role. Can use BOTH hidden commands: "?send" and
# "?rolemenu". If not set, ?rolemenu is disabled entirely (and ?send only
# works for MILO_ROLE_ID below, if that's set).
_raw_manager_role = os.getenv("MANAGER_ROLE_ID", "").strip()
MANAGER_ROLE_ID = int(_raw_manager_role) if _raw_manager_role.isdigit() else None

# Optional: a second, more limited role. Can use "?send" ONLY -- not
# "?rolemenu", which stays Manager-only. If not set, only MANAGER_ROLE_ID
# can use ?send.
_raw_milo_role = os.getenv("MILO_ROLE_ID", "").strip()
MILO_ROLE_ID = int(_raw_milo_role) if _raw_milo_role.isdigit() else None

# Optional: self-assignable roles shown by ?rolemenu, as
# "ROLE_ID|Label|Emoji,ROLE_ID|Label|Emoji,...". Emoji is optional per entry.
# A pipe delimiter is used (not a colon) so custom emoji codes like
# <:Gamer:123456789012345678>, which already contain colons, parse cleanly.
_raw_self_roles = os.getenv("SELF_ROLES", "").strip()
SELF_ROLES: list[tuple[int, str, str | None]] = []
if _raw_self_roles:
    for _entry in _raw_self_roles.split(","):
        _entry = _entry.strip()
        if not _entry:
            continue
        _parts = _entry.split("|")
        if len(_parts) < 2 or not _parts[0].strip().isdigit():
            logger.warning("Skipping malformed SELF_ROLES entry: %r", _entry)
            continue
        _role_id = int(_parts[0].strip())
        _label = _parts[1].strip()
        _emoji = _parts[2].strip() if len(_parts) > 2 and _parts[2].strip() else None
        SELF_ROLES.append((_role_id, _label, _emoji))
    if len(SELF_ROLES) > 25:
        logger.warning(
            "SELF_ROLES has %d entries; only the first 25 fit on one button menu.",
            len(SELF_ROLES),
        )
        SELF_ROLES = SELF_ROLES[:25]

# Optional: the games /join can look for players in, as
# "ROLE_ID|Name|Emoji|Call to action,ROLE_ID|Name|Emoji|Call to action,...".
# Only the role ID and name are required. Emoji (shown before the ping) and the
# call-to-action line (default "Join now!") are optional. Avoid commas in the
# call to action. If JOIN_GAMES isn't set, the original two games are used so
# nothing changes until you set it.
_raw_join_games = os.getenv("JOIN_GAMES", "").strip()
JOIN_GAMES: list[tuple[int, str, str | None, str]] = []
if _raw_join_games:
    for _entry in _raw_join_games.split(","):
        _entry = _entry.strip()
        if not _entry:
            continue
        _parts = [_p.strip() for _p in _entry.split("|")]
        if len(_parts) < 2 or not _parts[0].isdigit() or not _parts[1]:
            logger.warning("Skipping malformed JOIN_GAMES entry: %r", _entry)
            continue
        JOIN_GAMES.append((
            int(_parts[0]),
            _parts[1][:100],
            _parts[2] if len(_parts) > 2 and _parts[2] else None,
            _parts[3] if len(_parts) > 3 and _parts[3] else "Join now!",
        ))
    if len(JOIN_GAMES) > 25:
        logger.warning("JOIN_GAMES has %d entries; only the first 25 fit in a Discord dropdown.", len(JOIN_GAMES))
        JOIN_GAMES = JOIN_GAMES[:25]
if not JOIN_GAMES:
    JOIN_GAMES = [
        (1532265584069185597, "VBL", "🏐", "Join the lobby now!"),
        (1536962762952146944, "Minecraft", None, "Join the Server now!"),
    ]

PORT = int(os.getenv("PORT", "10000"))

if not DISCORD_TOKEN:
    raise RuntimeError(
        "DISCORD_TOKEN environment variable is required. "
        "Set it in your .env file (local) or in Render's Environment settings."
    )

# Prefix used to identify our "Interested" button clicks inside custom_id.
JOIN_BUTTON_PREFIX = "join_interested:"

# Prefix used to identify self-assign role button clicks inside custom_id.
SELF_ROLE_BUTTON_PREFIX = "self_role:"

# Custom status shown under the bot's name in the member list (right sidebar).
BOT_CUSTOM_STATUS = "I am in Da Game GNG server! AAPoke made me!!"

# Simple in-memory cooldown for /join, so one person can't spam it.
# Resets on restart -- that's fine, it's just spam prevention, not data
# that needs to survive.
JOIN_COOLDOWN_SECONDS = 30
_join_cooldowns: dict[int, float] = {}

# ---------------------------------------------------------------------------
# Cat-themed content pools (no database -- just plain Python lists)
# ---------------------------------------------------------------------------
HI_RESPONSES = [
    "{emoji} Hi! *stretches paws* How are you doing today?",
    "{emoji} Meow! Just woke up from a nap — how's it going?",
    "{emoji} Hey there, friend! Milo's tail is wagging — how are you?",
    "{emoji} *purrs softly* Hi! Hope your day's been as cozy as a sunbeam.",
    "{emoji} Hiya! Chasing a laser pointer earlier, now I'm all yours — how are you?",
    "{emoji} Hi hi! Whiskers twitching with excitement to chat. How are you?",
    "{emoji} Meow meow! Milo reporting in — how's your day treating you?",
    "{emoji} *kneads the couch* Hi! What's new with you?",
    "{emoji} Hey! Just knocked something off a shelf for fun. How are you doing?",
    "{emoji} Hi there! Curled up in a sunny spot, ready to chat. How are you?",
    "{emoji} Prrrt? Oh hi! Didn't see you there. How's it going?",
    "{emoji} Hi! Milo here, mid-zoomies. How are you feeling today?",
    "{emoji} *slow blink* Hi friend. How's your day been so far?",
    "{emoji} Hey hey! Just finished a nap in a cardboard box. How are you?",
    "{emoji} Meow! Batting at some yarn but always time to say hi. How are you?",
    "{emoji} Hi! Sniffing around for treats and good vibes. How's it going with you?",
    "{emoji} *ears perk up* Oh, hi! How are you doing today?",
    "{emoji} Hiya! Milo's on watch duty by the window. How are you?",
    "{emoji} Hey! Just had a snack, feeling great. How about you?",
    "{emoji} Meow-morning! (or afternoon, or evening — who's counting) How are you?",
    "{emoji} Hi! Practicing my best cat loaf pose. How's your day going?",
    "{emoji} *tail flick* Hi there! What's up with you today?",
    "{emoji} Hi! Just supervised some very important box-sitting. How are you?",
    "{emoji} Meow! Milo's here, paws crossed you're having a great day.",
    "{emoji} Hey friend! Chasing dust motes in the sunlight. How are you?",
]

MAGIC_8BALL_RESPONSES = [
    "It is certain.",
    "Without a doubt.",
    "Yes, definitely.",
    "You may rely on it.",
    "As I see it, yes.",
    "Most likely.",
    "Outlook good.",
    "Yes.",
    "Signs point to yes.",
    "Reply hazy, try again.",
    "Ask again later.",
    "Better not tell you now.",
    "Cannot predict now.",
    "Concentrate and ask again.",
    "Don't count on it.",
    "My reply is no.",
    "My sources say no.",
    "Outlook not so good.",
    "Very doubtful.",
]

WELCOME_MESSAGES = [
    "{emoji} Yo GUYS! {user} just joined — everybody say hi and give 'em a paw-five! 🐾",
    "{emoji} *perks up ears* Look who wandered in — welcome, {user}! Make yourself at home.",
    "{emoji} Meow! {user} has joined the pack — say hi, everyone!",
    "{emoji} New friend alert! {user} just walked in, go say hi! 🐾",
    "{emoji} *stretches and pads over* Welcome {user}! Milo's already claiming you as a new best friend.",
    "{emoji} Yo GUYS! {user} slid into the server — roll out the welcome mat!",
    "{emoji} Hiss— just kidding! Welcome {user}, glad you're here. Say hi, everyone!",
    "{emoji} A new human (or cat?) has appeared: {user}! Everyone say hi!",
    "{emoji} *purrs loudly* Welcome aboard, {user}! Milo approves.",
    "{emoji} Yo GUYS! {user} just joined — someone get the treats, we've got a guest!",
]

# ---------------------------------------------------------------------------
# Auto-response architecture (kept for future extensibility)
# Requires the privileged "Message Content" intent, which is now enabled
# below because the hidden "?send" command also needs it.
# ---------------------------------------------------------------------------
AUTO_RESPONSES: dict[str, str] = {
    # "hello": "Hello!",
    # "dino dance": "https://example.com/dino.gif",
}

# ---------------------------------------------------------------------------
# Guild restriction helper
# ---------------------------------------------------------------------------
def is_allowed_guild(guild_id: int | None) -> bool:
    """Return True if commands/interactions from this guild should be handled.

    If ALLOWED_GUILD_ID is not set, every guild is allowed.
    """
    if ALLOWED_GUILD_ID is None:
        return True
    return guild_id == ALLOWED_GUILD_ID


# ---------------------------------------------------------------------------
# Discord "blocked" handling
#
# On shared hosts (like Render's free tier) Cloudflare sometimes blocks the host's IP
# for a while: every Discord REST call then fails with "429 ... blocked from accessing
# our API temporarily" (error code 0). That is NOT something Milo caused and it clears
# by itself. What Milo does about it: stay quiet (one short log line, not a traceback),
# don't fire extra doomed requests, and retry the few IMPORTANT posts with a back-off.
# ---------------------------------------------------------------------------
_discord_block_until = 0.0


def _is_discord_block(exc: BaseException) -> bool:
    exc = getattr(exc, "original", exc)
    return (isinstance(exc, discord.HTTPException) and exc.status == 429
            and (getattr(exc, "code", 1) == 0 or "blocked from accessing" in str(exc)))


def discord_blocked() -> bool:
    return time.time() < _discord_block_until


def _note_discord_block(where: str) -> None:
    global _discord_block_until
    now = time.time()
    if now >= _discord_block_until:
        logger.warning(
            "Discord is temporarily blocking this host's IP address (seen in %s). That's a Discord/Cloudflare limit on "
            "the shared host, not a Milo bug, and it clears on its own. Backing off for 2 minutes.", where)
    _discord_block_until = now + 120


async def _retry_discord(make_call, what: str, delays=(60, 180, 420)) -> bool:
    """Run an IMPORTANT Discord call. If Discord is blocking us (or having a server error), wait and try again,
    a few times at most. Returns True once it worked. `make_call` builds a fresh call each attempt."""
    for attempt in range(len(delays) + 1):
        try:
            await make_call()
            return True
        except discord.HTTPException as exc:
            blocked = _is_discord_block(exc)
            if blocked:
                _note_discord_block(what)
            if (blocked or exc.status >= 500) and attempt < len(delays):
                await asyncio.sleep(delays[attempt])
                continue
            logger.warning("Couldn't complete '%s': %s", what, exc)
            return False
        except Exception:
            logger.warning("Couldn't complete '%s'", what, exc_info=True)
            return False
    return False



# ---------------------------------------------------------------------------
# Discord bot setup
# ---------------------------------------------------------------------------
intents = discord.Intents.default()
intents.guilds = True
# Message Content is a privileged intent, now required because the hidden
# "?send" command reads plain message text. Must also be enabled in the
# Discord Developer Portal's Bot tab.
intents.message_content = True
# Server Members is a privileged intent, required so on_member_join fires
# reliably for the welcome message. Must also be enabled in the Developer
# Portal's Bot tab.
intents.members = True


class MiloClient(discord.Client):
    async def on_error(self, event_method: str, *args, **kwargs) -> None:
        exc = sys.exc_info()[1]
        if exc is not None and _is_discord_block(exc):
            _note_discord_block(f"the {event_method} handler")
            return
        await super().on_error(event_method, *args, **kwargs)

    """discord.Client subclass so we can sync the slash command tree once at
    startup, while still handling the one hidden text command ("?send") via
    a normal on_message listener."""

    def __init__(self) -> None:
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        # Shared HTTP client session for the free public APIs behind
        # /catfact, /meow, /quote, /define, /weather, and the
        # /hug /slap /pat reaction gifs. Created in setup_hook (needs a
        # running event loop) and closed in close() on shutdown.
        self.session: aiohttp.ClientSession | None = None

    async def setup_hook(self) -> None:
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        )

        if ALLOWED_GUILD_ID:
            guild_obj = discord.Object(id=ALLOWED_GUILD_ID)
            # Copies globally-defined commands into this guild and syncs
            # them there specifically, which makes them show up almost
            # instantly (a global sync can take up to an hour to propagate).
            self.tree.copy_global_to(guild=guild_obj)
            await self.tree.sync(guild=guild_obj)
            logger.info("Synced slash commands to guild %s", ALLOWED_GUILD_ID)
        else:
            await self.tree.sync()
            logger.info(
                "Synced slash commands globally (can take up to an hour to "
                "appear everywhere; set ALLOWED_GUILD_ID for instant sync)."
            )

        if not WELCOME_CHANNEL_ID:
            logger.info("WELCOME_CHANNEL_ID not set -- welcome messages are disabled.")
        if not MANAGER_ROLE_ID:
            logger.info("MANAGER_ROLE_ID not set -- the hidden ?rolemenu command is disabled.")
        if THINK_TIERS:
            logger.info(
                "Think buttons enabled: %s",
                ", ".join(f"{t.label} -> {t.model}" for t in THINK_TIERS),
            )
            if LIMIT_STORE.persistent:
                logger.info("Think limits are stored in Upstash Redis (survive restarts).")
            else:
                logger.warning(
                    "Think limits are kept in memory only -- a restart/redeploy resets "
                    "everyone's daily uses. Set UPSTASH_REDIS_REST_URL and "
                    "UPSTASH_REDIS_REST_TOKEN to make them permanent."
                )
        if not MANAGER_ROLE_ID and not MILO_ROLE_ID:
            logger.info("Neither MANAGER_ROLE_ID nor MILO_ROLE_ID set -- the hidden ?send command is disabled.")
        if not MANAGER_ROLE_ID:
            logger.info("MANAGER_ROLE_ID not set -- the hidden ?updateDB command is disabled.")
        # Load points (or switch to memory-only with a loud warning) and start
        # the background autosave. /slots, /points and /leaderboard stay
        # politely unavailable until the load succeeds.
        POINTS.start()
        EXTRAS.start()
        if LOG_CHANNEL_ID:
            task = asyncio.create_task(_log_startup_and_daily_snapshots())
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)
        else:
            logger.info("LOG_CHANNEL_ID not set -- the manager log channel is disabled.")
        sched_task = asyncio.create_task(_gamblin_scheduler())
        _background_tasks.add(sched_task)
        sched_task.add_done_callback(_background_tasks.discard)
        daily_games_task = asyncio.create_task(_daily_games_loop())      # the ONE daily-games scheduler
        _background_tasks.add(daily_games_task)
        daily_games_task.add_done_callback(_background_tasks.discard)
        bonus_task = asyncio.create_task(_bonus_resume())             # carries on timed bonus events after a restart
        _background_tasks.add(bonus_task)
        bonus_task.add_done_callback(_background_tasks.discard)
        drops_task = asyncio.create_task(_drops_resume())              # carries on Present Drops that were running before a restart
        _background_tasks.add(drops_task)
        drops_task.add_done_callback(_background_tasks.discard)
        meeting_task = asyncio.create_task(_meeting_loop())           # starts and ends private voice meetings (/meet)
        _background_tasks.add(meeting_task)
        meeting_task.add_done_callback(_background_tasks.discard)
        host_task = asyncio.create_task(_host_loop())                  # starts player-hosted games (/host) when the table is free
        _background_tasks.add(host_task)
        host_task.add_done_callback(_background_tasks.discard)
        surprise_task = asyncio.create_task(_sg_resume())              # carries on a surprise that was waiting or running before a restart
        _background_tasks.add(surprise_task)
        surprise_task.add_done_callback(_background_tasks.discard)
        react_task = asyncio.create_task(_react_refresher())
        _background_tasks.add(react_task)
        react_task.add_done_callback(_background_tasks.discard)
        lottery_task = asyncio.create_task(_lottery_loop())
        _background_tasks.add(lottery_task)
        lottery_task.add_done_callback(_background_tasks.discard)
        if RESET_ANNOUNCE_CHANNEL_ID:
            reset_task = asyncio.create_task(_daily_reset_announcer())
            _background_tasks.add(reset_task)
            reset_task.add_done_callback(_background_tasks.discard)
        else:
            logger.info("RESET_ANNOUNCE_CHANNEL_ID not set -- the midnight announcement is disabled.")

    async def close(self) -> None:
        # Last chance to save: Render gives ~30 seconds after SIGTERM. The save
        # needs the HTTP session, so it must happen BEFORE the session closes.
        POINTS.stop()
        await _gamblin_shutdown()
        try:
            ok, people, detail = await asyncio.wait_for(POINTS.flush("shutdown"), timeout=20)
            if ok and detail != "nothing unsaved":
                logger.info("Shutdown save done: %d people's points saved.", people)
            elif not ok and POINTS.store is not None and POINTS.ready:
                logger.error("SHUTDOWN SAVE FAILED -- recent points may be lost: %s", detail)
        except asyncio.TimeoutError:
            logger.error("SHUTDOWN SAVE TIMED OUT -- recent points may be lost.")
        except Exception:
            logger.exception("Unexpected error during the shutdown save")
        try:
            await asyncio.wait_for(log_event(f"🔴 **Milo is shutting down** (redeploy or restart) — {PTS_NAME} were saved first."), timeout=4)
        except Exception:
            pass
        if self.session is not None:
            await self.session.close()
        await super().close()


bot = MiloClient()


async def _fetch_json(url: str, retries: int = 1, **kwargs):
    """GET a URL and return parsed JSON, or None on any failure. Used by all
    the free-API-backed commands below so each one can fail gracefully
    instead of crashing if an external API is slow, down, or rate-limited.

    Free public APIs occasionally have a single slow/dropped request without
    actually being down, so a timeout gets one automatic retry (default) --
    everything else (404, 429, connection refused, etc.) fails immediately
    without retrying, since retrying those wastes the deferred-response
    window for no benefit."""
    for attempt in range(retries + 1):
        try:
            async with bot.session.get(url, **kwargs) as resp:
                if resp.status != 200:
                    logger.warning("GET %s returned status %s", url, resp.status)
                    return None
                return await resp.json(content_type=None)
        except asyncio.TimeoutError:
            if attempt < retries:
                logger.warning("Timed out fetching %s, retrying...", url)
                continue
            logger.warning("Timed out fetching %s after %d attempt(s)", url, retries + 1)
            return None
        except Exception:
            logger.exception("Failed to fetch %s", url)
            return None


class JoinView(discord.ui.View):
    """View shown under a /join message.

    The button has NO callback of its own -- all handling happens in the
    global on_interaction listener below. That is what lets this keep working
    after a bot restart: we don't need to re-register this exact View object,
    we only need to read the author's ID back out of the custom_id whenever
    Discord sends us the click.
    """

    def __init__(self, author_id: int):
        super().__init__(timeout=None)  # timeout=None -> button never expires
        button = discord.ui.Button(
            label="Interested",
            emoji="✔️",  # A plain check mark reads cleaner than a boxed emoji
            style=discord.ButtonStyle.success,  # success = Discord's green button style
            custom_id=f"{JOIN_BUTTON_PREFIX}{author_id}",
        )
        self.add_item(button)


class SelfRoleView(discord.ui.View):
    """Posted once by ?rolemenu. Each button's custom_id encodes the role ID
    directly (e.g. "self_role:123456789012345678"), so clicking it keeps
    working forever -- even after a bot restart -- with no database, using
    the exact same trick as the Interested button above."""

    def __init__(self):
        super().__init__(timeout=None)  # timeout=None -> buttons never expire
        for role_id, label, emoji in SELF_ROLES:
            button = discord.ui.Button(
                label=label,
                emoji=emoji,  # None is fine -- Discord just shows no emoji
                style=discord.ButtonStyle.secondary,
                custom_id=f"{SELF_ROLE_BUTTON_PREFIX}{role_id}",
            )
            self.add_item(button)


# ---------------------------------------------------------------------------
# Slash commands
# ---------------------------------------------------------------------------
@bot.tree.command(name="aboutme", description="Learn about Milo.")
async def aboutme_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    if CREATOR_USER_ID:
        profile_url = f"https://discord.com/users/{CREATOR_USER_ID}"
        # NOTE: Discord only renders [text](url) markdown links as clickable
        # inside embeds, not in plain message content, so we use an embed here.
        creator_line = f"[AAPoke]({profile_url}) is my creator"
    else:
        creator_line = "AAPoke is my creator (profile link not configured)"

    description = (
        f"Hi, I'm Milo! {MILO_EMOJI} A cat-themed group-management bot, through and through.\n\n"
        f"Here's what I get up to around here:\n"
        f"• 🏐 Rounding up players for game lobbies with `/join`\n"
        f"• 🎭 Letting you pick your own roles\n"
        f"• 🎰 Handing out {PTS_NAME} in `/slots` (and keeping a leaderboard)\n"
        f"• 🐾 Saying hi, flipping coins, rolling dice, answering the magic 8-ball, and running polls\n"
        f"• 👋 Welcoming new members the moment they join\n\n"
        f"I run on pure vibes and whatever's happening right now — no database, no memory banks, "
        f"just me, my whiskers, and the occasional nap.\n\n"
        f"🎂 My birthday is {MILO_BIRTHDAY}.\n"
        f"{creator_line}"
    )
    embed = discord.Embed(description=description, color=discord.Color.green())
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="join", description="Look for players for a game.")
@app_commands.describe(
    game="Which game are you looking for players for?",
    message="Optional extra message to include (e.g. 'Need 2 more players')",
)
@app_commands.choices(
    game=[app_commands.Choice(name=_g[1], value=str(_i)) for _i, _g in enumerate(JOIN_GAMES)]
)
async def join_slash(
    interaction: discord.Interaction,
    game: app_commands.Choice[str],
    message: str | None = None,
):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    # Simple in-memory cooldown so one person can't spam /join.
    now = time.monotonic()
    last_used = _join_cooldowns.get(interaction.user.id)
    if last_used is not None and (now - last_used) < JOIN_COOLDOWN_SECONDS:
        remaining = round(JOIN_COOLDOWN_SECONDS - (now - last_used))
        await interaction.response.send_message(
            f"⏳ Please wait {remaining}s before using `/join` again.", ephemeral=True
        )
        return

    custom_message = (message or "").strip()
    # Safety cap so a huge paste can't break the message (Discord's own limit
    # is 2000 chars per message; this keeps well under that).
    if len(custom_message) > 300:
        custom_message = custom_message[:300]

    author_mention = interaction.user.mention

    try:
        role_id, _game_name, game_emoji, call_to_action = JOIN_GAMES[int(game.value)]
    except (ValueError, IndexError):
        await interaction.response.send_message(
            "That game isn't on the list anymore — try `/join` again.", ephemeral=True
        )
        return

    content = (
        f"{game_emoji + ' ' if game_emoji else ''}**{author_mention}** is looking for players!\n"
        f"<@&{role_id}>\n"
        f"{call_to_action}"
    )

    if custom_message:
        content += f"\n{custom_message}"

    view = JoinView(interaction.user.id)
    # Explicitly allow role mentions so the ping actually notifies members
    # of that role (not just a highlighted, silent mention). If members
    # still aren't notified after this, it's a server-side permission
    # issue -- see the README's "Role isn't notifying anyone" section.
    await interaction.response.send_message(
        content,
        view=view,
        allowed_mentions=discord.AllowedMentions(roles=True, users=True, everyone=False),
    )
    _join_cooldowns[interaction.user.id] = now


def _ping_dot(ms: float | None) -> str:
    if ms is None:
        return "⚪"
    if ms < 150:
        return "🟢"
    if ms < 350:
        return "🟡"
    return "🔴"


def _fmt_ms(ms: float | None) -> str:
    return "unavailable" if ms is None else f"{round(ms)} ms"


def _format_uptime(seconds: float) -> str:
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s"


async def _timed_get_ms(url: str) -> float | None:
    """Time a plain GET (until the full response is read). None on failure."""
    try:
        start = time.perf_counter()
        async with bot.session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
            await resp.read()
        return (time.perf_counter() - start) * 1000
    except Exception:
        return None


@bot.tree.command(name="ping", description="Check Milo's latency: gateway, APIs, web server, average, uptime.")
async def ping_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    # How long Discord took to hand this command to Milo (created_at is the
    # moment Discord made the interaction).
    delivery_ms = max(
        0.0, (discord.utils.utcnow() - interaction.created_at).total_seconds() * 1000
    )

    # 1) Gateway (WebSocket) -- the live connection Discord keeps open to Milo.
    raw_latency = bot.latency
    gateway_ms = raw_latency * 1000 if math.isfinite(raw_latency) else None

    # 2) Message round trip -- send a reply and time how long Discord takes
    #    to confirm it. Doubles as the "give Discord a reply" step.
    t0 = time.perf_counter()
    await interaction.response.send_message("🏓 Pinging...")
    response_ms = (time.perf_counter() - t0) * 1000

    # 3) Discord's API, called as Milo (needs his token).
    try:
        t0 = time.perf_counter()
        await asyncio.wait_for(bot.application_info(), timeout=5)
        api_auth_ms = (time.perf_counter() - t0) * 1000
    except Exception:
        api_auth_ms = None

    # 4) Discord's API, public endpoint (no token) -- plain HTTP reachability.
    api_public_ms = await _timed_get_ms("https://discord.com/api/v10/gateway")

    # 5) Milo's own little web server (the one Render/UptimeRobot poke). If
    #    this is slow, Milo himself is busy, not the network.
    internal_ms = await _timed_get_ms(f"http://127.0.0.1:{PORT}/health")

    # Average of the pings that actually travel to Discord. Command delivery
    # (one-way, clock-dependent) and the internal check are shown but kept
    # out of the average on purpose.
    discord_pings = [
        m for m in (gateway_ms, api_auth_ms, api_public_ms, response_ms) if m is not None
    ]
    average_ms = sum(discord_pings) / len(discord_pings) if discord_pings else None

    def line(label: str, ms: float | None) -> str:
        return f"{_ping_dot(ms)} **{label}:** {_fmt_ms(ms)}"

    if average_ms is None:
        color = discord.Color.blurple()
    elif average_ms < 150:
        color = discord.Color.green()
    elif average_ms < 350:
        color = discord.Color.gold()
    else:
        color = discord.Color.red()

    embed = discord.Embed(
        title=f"🏓 Pong! {MILO_EMOJI}",
        description="\n".join(
            [
                line("Gateway (WebSocket)", gateway_ms),
                line("Discord API (as Milo)", api_auth_ms),
                line("Discord API (public HTTP)", api_public_ms),
                line("Message round trip", response_ms),
                line("Command delivery", delivery_ms),
                line("Milo's own web server", internal_ms),
            ]
        ),
        color=color,
    )
    embed.add_field(
        name="📊 Average (Discord pings)",
        value=f"{_ping_dot(average_ms)} {_fmt_ms(average_ms)}",
        inline=True,
    )
    embed.add_field(
        name="⏱️ Uptime", value=_format_uptime(time.time() - START_TIME), inline=True
    )
    embed.set_footer(text="🟢 under 150 ms · 🟡 under 350 ms · 🔴 slower · ⚪ unavailable")
    await interaction.edit_original_response(content=None, embed=embed)


@bot.tree.command(name="hi", description="Say hi to Milo!")
async def hi_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    response = random.choice(HI_RESPONSES).format(emoji=MILO_EMOJI)
    await interaction.response.send_message(response)


@bot.tree.command(name="8ball", description="Ask Milo the magic 8-ball a question.")
@app_commands.describe(question="What do you want to ask?")
async def eightball_slash(interaction: discord.Interaction, question: str):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    answer = random.choice(MAGIC_8BALL_RESPONSES)
    await interaction.response.send_message(
        f"🎱 **Q:** {question}\n**A:** {answer}"
    )


NUMBER_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]


@bot.tree.command(name="poll", description="Post a quick poll with up to 5 options.")
@app_commands.describe(
    question="The poll question",
    option1="First option",
    option2="Second option",
    option3="Third option (optional)",
    option4="Fourth option (optional)",
    option5="Fifth option (optional)",
)
async def poll_slash(
    interaction: discord.Interaction,
    question: str,
    option1: str,
    option2: str,
    option3: str | None = None,
    option4: str | None = None,
    option5: str | None = None,
):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    options = [o for o in [option1, option2, option3, option4, option5] if o]
    lines = [f"{NUMBER_EMOJIS[i]} {opt}" for i, opt in enumerate(options)]
    embed = discord.Embed(
        title=f"📊 {question}",
        description="\n".join(lines),
        color=discord.Color.blurple(),
    )
    embed.set_footer(text=f"Poll started by {interaction.user.display_name}")

    await interaction.response.send_message(embed=embed)
    sent_message = await interaction.original_response()
    for i in range(len(options)):
        try:
            await sent_message.add_reaction(NUMBER_EMOJIS[i])
        except discord.HTTPException:
            logger.warning("Failed to add reaction %s to poll message", NUMBER_EMOJIS[i])


@bot.tree.command(name="coinflip", description="Flip a coin.")
async def coinflip_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    result = random.choice(["Heads", "Tails"])
    await interaction.response.send_message(f"🪙 The coin lands on... **{result}**!")


@bot.tree.command(name="roll", description="Roll some dice.")
@app_commands.describe(
    sides="How many sides per die? (default 6)",
    count="How many dice to roll? (default 1, max 20)",
)
async def roll_slash(
    interaction: discord.Interaction,
    sides: app_commands.Range[int, 2, 1000] = 6,
    count: app_commands.Range[int, 1, 20] = 1,
):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    rolls = [random.randint(1, sides) for _ in range(count)]
    rolls_text = ", ".join(str(r) for r in rolls)
    total_text = f" (total: {sum(rolls)})" if count > 1 else ""
    await interaction.response.send_message(
        f"🎲 Rolled {count}d{sides}: **{rolls_text}**{total_text}"
    )


@bot.tree.command(name="serverinfo", description="Show info about this server.")
async def serverinfo_slash(interaction: discord.Interaction):
    if interaction.guild is None:
        await interaction.response.send_message(
            "This command only works inside a server.", ephemeral=True
        )
        return
    if not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    guild = interaction.guild
    embed = discord.Embed(title=f"📋 {guild.name}", color=discord.Color.blurple())
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    embed.add_field(name="Owner", value=str(guild.owner) if guild.owner else "Unknown")
    embed.add_field(name="Members", value=str(guild.member_count))
    embed.add_field(name="Created", value=discord.utils.format_dt(guild.created_at, style="D"))
    embed.add_field(name="Roles", value=str(len(guild.roles)))
    embed.add_field(name="Text Channels", value=str(len(guild.text_channels)))
    embed.add_field(name="Voice Channels", value=str(len(guild.voice_channels)))
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="userinfo", description="Show info about a server member.")
@app_commands.describe(user="Whose info to show (defaults to you)")
async def userinfo_slash(
    interaction: discord.Interaction, user: discord.Member | None = None
):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    member = user or interaction.user
    embed = discord.Embed(title=f"👤 {member.display_name}", color=discord.Color.blurple())
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Username", value=str(member))
    embed.add_field(name="User ID", value=str(member.id))
    embed.add_field(
        name="Account Created", value=discord.utils.format_dt(member.created_at, style="D")
    )
    if isinstance(member, discord.Member) and member.joined_at:
        embed.add_field(
            name="Joined Server", value=discord.utils.format_dt(member.joined_at, style="D")
        )
        top_role = member.top_role.mention if member.top_role else "None"
        embed.add_field(name="Top Role", value=top_role)
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------------------
# Cat Corner: /catfact, /meow, /purr
# ---------------------------------------------------------------------------
PURR_RESPONSES = [
    "{emoji} Purrrrrr~",
    "{emoji} /ᐠ. .ᐟ\\ゝ Meow.",
    "{emoji} I knead you to know this moment was purr-fectly timed.",
    "{emoji} =^..^= *stretches*",
    "{emoji} Feline fine, thanks for asking!",
    "{emoji} /ᐠ˵ •⩊• ˵マ I regret nothing.",
    "{emoji} That's paws-itively the best thing I've heard all day.",
    "{emoji} 乁( •_• )ㄏ *stares into your soul, then naps*",
    "{emoji} This is fur real my favorite conversation.",
    "{emoji} /ᐠ - ˕ -マ Purr purr.",
    "{emoji} No thoughts, just vibes and a sunbeam.",
    "{emoji} I'm feline a little mischievous right meow.",
    "{emoji} ⩊• *chases a dust particle, loses interest immediately*",
    "{emoji} Claw-some. Absolutely claw-some.",
    "{emoji} /ᐠ.ᆺ.ᐟ\\ noot noot, said the cat, incorrectly.",
]


@bot.tree.command(name="catfact", description="Get a random cat fact.")
async def catfact_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json("https://catfact.ninja/fact")
    fact = data.get("fact") if data else None
    if not fact:
        await interaction.followup.send(
            f"{MILO_EMOJI} Hmm, my whiskers couldn't catch a fact this time. Try again?"
        )
        return
    await interaction.followup.send(f"🐱 {fact}")


@bot.tree.command(name="meow", description="Get a random cat photo.")
async def meow_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json("https://cataas.com/cat?json=true")
    image_path = data.get("url") if data else None
    if not image_path:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch a cat photo right now — try again in a bit!"
        )
        return
    image_url = f"https://cataas.com{image_path}" if image_path.startswith("/") else image_path
    embed = discord.Embed(color=discord.Color.green())
    embed.set_image(url=image_url)
    embed.set_footer(text="via cataas.com")
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="purr", description="A random cat-ism from Milo.")
async def purr_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.send_message(random.choice(PURR_RESPONSES).format(emoji=MILO_EMOJI))


# ---------------------------------------------------------------------------
# Games: /rps, /trivia
# ---------------------------------------------------------------------------
RPS_EMOJI = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
RPS_BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}


@bot.tree.command(name="rps", description="Play rock-paper-scissors against Milo.")
@app_commands.choices(
    choice=[
        app_commands.Choice(name="Rock", value="rock"),
        app_commands.Choice(name="Paper", value="paper"),
        app_commands.Choice(name="Scissors", value="scissors"),
    ]
)
async def rps_slash(interaction: discord.Interaction, choice: app_commands.Choice[str]):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    player_pick = choice.value
    milo_pick = random.choice(["rock", "paper", "scissors"])

    if player_pick == milo_pick:
        result = "It's a tie!"
    elif RPS_BEATS[player_pick] == milo_pick:
        result = "You win! 🎉"
    else:
        result = f"Milo wins! {MILO_EMOJI}"

    await interaction.response.send_message(
        f"{RPS_EMOJI[player_pick]} vs {RPS_EMOJI[milo_pick]} — **{result}**"
    )


TRIVIA_QUESTIONS = [
    {
        "question": "What is a group of cats called?",
        "options": ["A clowder", "A pack", "A herd", "A gaggle"],
        "answer": 0,
    },
    {
        "question": "What is the largest planet in our solar system?",
        "options": ["Saturn", "Neptune", "Jupiter", "Uranus"],
        "answer": 2,
    },
    {
        "question": "How many hearts does an octopus have?",
        "options": ["1", "2", "3", "9"],
        "answer": 2,
    },
    {
        "question": "What language has the most native speakers worldwide?",
        "options": ["English", "Spanish", "Hindi", "Mandarin Chinese"],
        "answer": 3,
    },
    {
        "question": "Cats can't taste which flavor?",
        "options": ["Sour", "Bitter", "Sweet", "Salty"],
        "answer": 2,
    },
    {
        "question": "What's the smallest country in the world?",
        "options": ["Monaco", "Vatican City", "San Marino", "Liechtenstein"],
        "answer": 1,
    },
    {
        "question": "How many bones are in the human body?",
        "options": ["186", "206", "226", "246"],
        "answer": 1,
    },
    {
        "question": "What do you call a baby cat?",
        "options": ["Cub", "Pup", "Kit", "Kitten"],
        "answer": 3,
    },
    {
        "question": "Which planet is known as the Red Planet?",
        "options": ["Venus", "Mars", "Jupiter", "Mercury"],
        "answer": 1,
    },
    {
        "question": "What's the fastest land animal?",
        "options": ["Lion", "Cheetah", "Pronghorn", "Greyhound"],
        "answer": 1,
    },
]


class TriviaButton(discord.ui.Button):
    def __init__(self, label: str, index: int, correct_index: int):
        super().__init__(label=label, style=discord.ButtonStyle.primary)
        self.index = index
        self.correct_index = correct_index

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.index == self.correct_index:
            await interaction.response.send_message(
                f"✅ Correct, {interaction.user.mention}! {MILO_EMOJI}", ephemeral=True
            )
        else:
            correct_letter = "ABCD"[self.correct_index]
            await interaction.response.send_message(
                f"❌ Not quite, {interaction.user.mention} — the answer was **{correct_letter}**.",
                ephemeral=True,
            )


class TriviaView(discord.ui.View):
    def __init__(self, correct_index: int):
        super().__init__(timeout=60)  # Short-lived -- no need to persist across restarts.
        for i, letter in enumerate("ABCD"):
            self.add_item(TriviaButton(letter, i, correct_index))


@bot.tree.command(name="trivia", description="Answer a random trivia question.")
async def trivia_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    q = random.choice(TRIVIA_QUESTIONS)
    options_text = "\n".join(
        f"**{letter}.** {opt}" for letter, opt in zip("ABCD", q["options"])
    )
    embed = discord.Embed(
        title="🧠 Trivia Time!",
        description=f"{q['question']}\n\n{options_text}",
        color=discord.Color.blurple(),
    )
    embed.set_footer(text="You have 60 seconds. Answers are shown only to you.")
    view = TriviaView(q["answer"])
    await interaction.response.send_message(embed=embed, view=view)


# ---------------------------------------------------------------------------
# /grouptrivia: a YAGPDB-style group round. Everyone can answer the same
# question; what each person picked stays hidden, but their name is added to
# a visible "answered so far" list the moment they lock one in. After 60
# seconds the correct answer is revealed and everyone who got it right is
# mentioned. No database -- all state lives in memory for the 60-second
# window only, the same way /trivia and /riddle already work, just extended
# to track multiple participants instead of answering once and vanishing.
# ---------------------------------------------------------------------------
GROUP_TRIVIA_WINDOW_SECONDS = 60
# Leaves comfortable margin under Discord's hard 2000-char message cap when
# chunking winner mentions across multiple messages.
_MENTION_CHUNK_LIMIT = 1900


class GroupTriviaButton(discord.ui.Button):
    def __init__(self, label: str, index: int):
        super().__init__(label=label, style=discord.ButtonStyle.primary)
        self.index = index

    async def callback(self, interaction: discord.Interaction) -> None:
        view: GroupTriviaView = self.view  # type: ignore[assignment]
        if view is None:
            return

        if interaction.user.id in view.answers:
            await interaction.response.send_message(
                "You've already locked in an answer for this round!", ephemeral=True
            )
            return

        view.answers[interaction.user.id] = self.index
        view.participant_order.append(interaction.user.id)

        await interaction.response.send_message(
            "✅ Your answer is locked in! What you picked stays secret until time's up.",
            ephemeral=True,
        )

        try:
            await view.refresh_public_message()
        except (discord.NotFound, discord.HTTPException):
            pass


class GroupTriviaView(discord.ui.View):
    def __init__(self, question: dict):
        super().__init__(timeout=GROUP_TRIVIA_WINDOW_SECONDS)
        self.question = question
        self.answers: dict[int, int] = {}  # user_id -> chosen index (kept secret)
        self.participant_order: list[int] = []  # user_id, in the order they answered
        self.message: discord.Message | None = None  # filled in right after sending
        for i, letter in enumerate("ABCD"):
            if i < len(question["options"]):
                self.add_item(GroupTriviaButton(letter, i))

    def build_embed(self, *, revealed: bool = False) -> discord.Embed:
        options_text = "\n".join(
            f"**{letter}.** {opt}" for letter, opt in zip("ABCD", self.question["options"])
        )
        if revealed:
            correct_letter = "ABCD"[self.question["answer"]]
            correct_text = self.question["options"][self.question["answer"]]
            status = f"⏰ Time's up! The correct answer was **{correct_letter}. {correct_text}**."
            color = discord.Color.green()
        else:
            status = (
                f"You have {GROUP_TRIVIA_WINDOW_SECONDS} seconds. Pick an answer below -- "
                "what you pick stays secret until time's up!"
            )
            color = discord.Color.blurple()

        embed = discord.Embed(
            title="🧠 Group Trivia!",
            description=f"{self.question['question']}\n\n{options_text}\n\n{status}",
            color=color,
        )

        count = len(self.participant_order)
        if count:
            if revealed:
                embed.add_field(name="Participants", value=f"{count} people answered.", inline=False)
            else:
                mentions = " ".join(f"<@{uid}>" for uid in self.participant_order)
                # Keep this field itself under Discord's 1024-char field
                # limit -- if a huge group pushes past that, show a count
                # instead of truncating mentions mid-tag.
                if len(mentions) > 1000:
                    mentions = f"{count} people have answered so far!"
                embed.add_field(name=f"Answered so far ({count})", value=mentions, inline=False)

        return embed

    async def refresh_public_message(self) -> None:
        if self.message is not None:
            await self.message.edit(embed=self.build_embed(), view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True

        if self.message is not None:
            try:
                await self.message.edit(embed=self.build_embed(revealed=True), view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

        if self.message is None:
            return

        correct_index = self.question["answer"]
        correct_letter = "ABCD"[correct_index]
        winner_ids = [uid for uid, choice in self.answers.items() if choice == correct_index]

        if not winner_ids:
            no_winner_text = (
                "Nobody answered in time!" if not self.participant_order
                else "Nobody got it right this time! Better luck next round."
            )
            try:
                await self.message.reply(no_winner_text)
            except (discord.NotFound, discord.HTTPException, discord.Forbidden):
                pass
            return

        await _send_group_trivia_winners(self.message, winner_ids, correct_letter)


async def _send_group_trivia_winners(
    message: discord.Message, winner_ids: list[int], correct_letter: str
) -> None:
    """Announces winners, splitting across multiple messages if the mention
    list would blow past Discord's 2000-char message limit (a big enough
    group genuinely can)."""
    header = f"🎉 Correct answer was **{correct_letter}**! Winners: "
    continuation_header = "🎉 Winners (continued): "

    chunks: list[str] = []
    current = header
    for uid in winner_ids:
        mention = f"<@{uid}> "
        if len(current) + len(mention) > _MENTION_CHUNK_LIMIT:
            chunks.append(current.rstrip())
            current = continuation_header
        current += mention
    chunks.append(current.rstrip())

    try:
        await message.reply(chunks[0])
        for chunk in chunks[1:]:
            await message.channel.send(chunk)
    except (discord.NotFound, discord.HTTPException, discord.Forbidden):
        pass


@bot.tree.command(
    name="grouptrivia",
    description="Start a group trivia round -- everyone can answer, winners revealed after 60s.",
)
async def grouptrivia_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    blocked = gamblin_block_text("`/grouptrivia`")
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return

    question = random.choice(TRIVIA_QUESTIONS)
    view = GroupTriviaView(question)
    await interaction.response.send_message(embed=view.build_embed(), view=view)
    view.message = await interaction.original_response()


# ---------------------------------------------------------------------------
# Reactions: /react -- several SFW anime-GIF APIs behind one command
#
# For each reaction, Milo picks RANDOMLY among the sources that have it, and if that
# source fails it quietly tries another (a source that keeps failing is paused for a
# while). A reaction only one source has still works -- it just uses that source.
# nekos.best and Gifukai publish their own category lists, which Milo reads at startup
# and every 6 hours (the lists below are the verified fallback). Nothing NSFW is used.
#
#   otakugifs.xyz  keyless   https://api.otakugifs.xyz/gif?reaction=<name>
#   nekos.best     keyless   https://nekos.best/api/v2/<category>  (needs a real User-Agent)
#   gifukai.com    keyless   https://api.gifukai.com/v1/<action>
#   purrbot.site   keyless   https://api.purrbot.site/v2/img/sfw/<category>/<gif|img>
# ---------------------------------------------------------------------------
REACT_DISABLE = {x.strip().lower() for x in os.getenv("REACT_DISABLE", "").split(",") if x.strip()}   # whole sources to switch off
REACT_BLOCK = {x.strip().lower() for x in os.getenv("REACT_BLOCK", "").split(",") if x.strip()}         # single reactions to hide
API_USER_AGENT = os.getenv("API_USER_AGENT", "").strip() or (
    f"MiloCatBot/1.0 (https://discord.com/users/{os.getenv('CREATOR_USER_ID', '1061069702287339590').strip()})"
)
_CAT_OK = re.compile(r"^[a-z0-9]{2,24}$")
# A safety net for names we DISCOVER at runtime (the fixed lists below are already SFW-only):
_CAT_BAD = re.compile(r"(nsfw|hentai|lewd|ecchi|porn|nude|naked|boob|blowjob|handjob|anal|sex|fuck|kill|trap)")

_OTAKU_CATS = [
    "airkiss", "angrystare", "bite", "bleh", "blush", "brofist", "celebrate",
    "cheers", "clap", "confused", "cool", "cry", "cuddle", "dance", "drool",
    "evillaugh", "facepalm", "handhold", "happy", "headbang", "hug", "huh",
    "kiss", "laugh", "lick", "love", "mad", "nervous", "no", "nom",
    "nosebleed", "nuzzle", "nyah", "pat", "peek", "pinch", "poke", "pout",
    "punch", "roll", "run", "sad", "scared", "shout", "shrug", "shy", "sigh",
    "sip", "slap", "sleep", "slowclap", "smack", "smile", "smug", "sneeze",
    "sorry", "stare", "stop", "surprised", "sweat", "thumbsup", "tickle",
    "tired", "wave", "wink", "woah", "yawn", "yay", "yes",
]
_NEKOSBEST_GIFS = [
    "angry", "baka", "bite", "bleh", "blowkiss", "blush", "bonk", "bored", "carry", "clap", "confused",
    "cry", "cuddle", "dance", "facepalm", "feed", "handhold", "handshake", "happy", "highfive", "hug",
    "kabedon", "kick", "kiss", "lappillow", "laugh", "lurk", "nod", "nom", "nope", "nya", "pat", "peck",
    "poke", "pout", "punch", "run", "salute", "shake", "shoot", "shocked", "shrug", "sip", "slap", "sleep",
    "smile", "smug", "spin", "stare", "tableflip", "teehee", "think", "thumbsup", "tickle", "wag", "wave",
    "wink", "yawn", "yeet",
]
_NEKOSBEST_IMGS = ["husbando", "kitsune", "neko", "waifu"]
_GIFUKAI_ACTIONS = ["pat", "hug", "kiss", "cry", "sleep", "blush", "pout"]       # more are discovered at runtime
_PURRBOT_GIFS = ["angry", "bite", "blush", "comfy", "cry", "cuddle", "dance", "eevee", "fluff", "hug", "kiss",
                 "lay", "lick", "neko", "pat", "poke", "pout", "slap", "smile", "tickle"]
_PURRBOT_IMGS = ["holo", "kitsune", "okami", "senko", "shiro"]

# provider -> {"label", "cats": {reaction name: (remote name, "gif" | "img")}}
REACT_PROVIDERS: dict[str, dict] = {
    "otakugifs": {"label": "otakugifs.xyz", "cats": {c: (c, "gif") for c in _OTAKU_CATS}},
    "nekosbest": {"label": "nekos.best", "cats": {**{c: (c, "gif") for c in _NEKOSBEST_GIFS}, **{c: (c, "img") for c in _NEKOSBEST_IMGS}}},
    "gifukai": {"label": "gifukai.com", "cats": {c: (c, "gif") for c in _GIFUKAI_ACTIONS}},
    "purrbot": {"label": "purrbot.site", "cats": {**{("wag" if c == "tail" else c): (c, "gif") for c in _PURRBOT_GIFS + ["tail"]},
                                                  **{c: (c, "img") for c in _PURRBOT_IMGS}}},
}
REACT_CATALOG: dict[str, list[tuple[str, str, str]]] = {}      # reaction -> [(provider, remote, kind), ...]


def _rebuild_react_catalog() -> None:
    catalog: dict[str, list[tuple[str, str, str]]] = {}
    for prov, info in REACT_PROVIDERS.items():
        if prov in REACT_DISABLE:
            continue
        for cat, (remote, kind) in info["cats"].items():
            if cat not in REACT_BLOCK:
                catalog.setdefault(cat, []).append((prov, remote, kind))
    REACT_CATALOG.clear()
    REACT_CATALOG.update(catalog)


_rebuild_react_catalog()


def _good_url(value) -> str | None:
    return value if isinstance(value, str) and value.startswith("https://") and len(value) < 500 else None


async def _react_get(url: str, ua: bool = False):
    kwargs = {"timeout": aiohttp.ClientTimeout(total=5)}
    if ua:
        kwargs["headers"] = {"User-Agent": API_USER_AGENT}
    return await _fetch_json(url, retries=0, **kwargs)


async def _rf_otakugifs(remote: str, kind: str):
    data = await _react_get(f"https://api.otakugifs.xyz/gif?reaction={remote}")
    url = _good_url(data.get("url")) if isinstance(data, dict) else None
    return {"url": url} if url else None


async def _rf_nekosbest(remote: str, kind: str):
    data = await _react_get(f"https://nekos.best/api/v2/{remote}", ua=True)
    results = data.get("results") if isinstance(data, dict) else None
    first = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else None
    url = _good_url(first.get("url")) if first else None
    return {"url": url, "anime": first.get("anime_name"), "artist": first.get("artist_name")} if url else None


async def _rf_gifukai(remote: str, kind: str):
    data = await _react_get(f"https://api.gifukai.com/v1/{remote}", ua=True)
    url = _good_url(data.get("url")) if isinstance(data, dict) else None
    return {"url": url, "anime": data.get("anime")} if url else None


async def _rf_purrbot(remote: str, kind: str):
    data = await _react_get(f"https://api.purrbot.site/v2/img/sfw/{remote}/{'gif' if kind == 'gif' else 'img'}", ua=True)
    url = _good_url(data.get("link")) if isinstance(data, dict) and not data.get("error") else None
    return {"url": url} if url else None


REACT_FETCHERS = {"otakugifs": _rf_otakugifs, "nekosbest": _rf_nekosbest, "gifukai": _rf_gifukai,
                  "purrbot": _rf_purrbot}

# --- circuit breakers: a (source, reaction) pair that fails 3x is paused 30 min; a whole source
# --- that fails 6x in a row is paused 10 min. If EVERYTHING for a reaction is paused, we try anyway.
_react_pair_fails: dict[tuple[str, str], int] = {}
_react_pair_off: dict[tuple[str, str], float] = {}
_react_prov_fails: dict[str, int] = {}
_react_prov_off: dict[str, float] = {}


def _react_available(prov: str, cat: str) -> bool:
    now = time.time()
    return _react_pair_off.get((prov, cat), 0) <= now and _react_prov_off.get(prov, 0) <= now


def _react_ok(prov: str, cat: str) -> None:
    _react_pair_fails.pop((prov, cat), None)
    _react_prov_fails[prov] = 0


def _react_bad(prov: str, cat: str) -> None:
    now = time.time()
    n = _react_pair_fails.get((prov, cat), 0) + 1
    _react_pair_fails[(prov, cat)] = n
    if n >= 3:
        _react_pair_off[(prov, cat)] = now + 1800
        _react_pair_fails.pop((prov, cat), None)
        logger.warning("/react: pausing %s for '%s' for 30 minutes (3 failures)", prov, cat)
    pf = _react_prov_fails.get(prov, 0) + 1
    _react_prov_fails[prov] = pf
    if pf >= 6:
        _react_prov_off[prov] = now + 600
        _react_prov_fails[prov] = 0
        logger.warning("/react: pausing the whole %s source for 10 minutes (6 failures in a row)", prov)


async def _react_fetch(cat: str):
    """Returns (result dict, provider key, kind) or None. Random source first; up to 3 sources tried."""
    options = list(REACT_CATALOG.get(cat, []))
    live = [o for o in options if _react_available(o[0], cat)]
    options = live or options
    random.shuffle(options)
    for prov, remote, kind in options[:3]:
        result = await REACT_FETCHERS[prov](remote, kind)
        if result:
            _react_ok(prov, cat)
            return result, prov, kind
        _react_bad(prov, cat)
    return None


async def _react_refresh() -> None:
    """Read the live category lists from nekos.best and Gifukai (both document an endpoint for it)."""
    data = await _react_get("https://nekos.best/api/v2/endpoints", ua=True)
    if isinstance(data, dict):
        cats = {}
        for name, info in data.items():
            if isinstance(name, str) and _CAT_OK.match(name) and not _CAT_BAD.search(name) and isinstance(info, dict):
                cats[name] = (name, "gif" if info.get("format") == "gif" else "img")
        if len(cats) >= 10:                                    # ignore anything that looks truncated
            REACT_PROVIDERS["nekosbest"]["cats"] = dict(list(cats.items())[:200])
    data = await _react_get("https://api.gifukai.com/v1/actions", ua=True)
    actions = data.get("actions") if isinstance(data, dict) else None
    names = list(actions) if isinstance(actions, (dict, list)) else []
    names = [n for n in names if isinstance(n, str) and _CAT_OK.match(n) and not _CAT_BAD.search(n)]
    if len(names) >= 3:
        REACT_PROVIDERS["gifukai"]["cats"] = {n: (n, "gif") for n in names[:200]}
    _rebuild_react_catalog()
    logger.info("/react ready: %d reactions across %d sources", len(REACT_CATALOG),
                len([p for p in REACT_PROVIDERS if p not in REACT_DISABLE]))


async def _react_refresher() -> None:
    """Background task: refresh the category lists now and every 6 hours."""
    await bot.wait_until_ready()
    while True:
        try:
            await _react_refresh()
        except Exception:
            logger.exception("Couldn't refresh the /react category lists (the built-in lists still work)")
        await asyncio.sleep(6 * 3600)


_POPULAR_REACTIONS = ["hug", "pat", "kiss", "slap", "cry", "wave", "dance", "cuddle", "poke", "bite", "blush",
                      "wink", "laugh", "smile", "happy", "nom", "highfive", "handhold", "bonk", "yeet",
                      "facepalm", "smug", "pout", "sleep", "stare"]


@bot.tree.command(name="reactions", description="See every reaction you can use with /react.")
async def reactions_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    names = [f"{c} 🖼️" if all(kind == "img" for _, _, kind in REACT_CATALOG[c]) else c for c in sorted(REACT_CATALOG)]
    embed = discord.Embed(
        title=f"🎭 {len(names)} reactions for /react",
        description=" · ".join(names)[:4000],
        color=discord.Color.green(),
    )
    embed.set_footer(text="Use /react, type any of these names, then pick the person · 🖼️ = a still picture, not a gif")
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def _reaction_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    needle = current.strip().lower().removesuffix("🖼️").strip()
    cats = sorted(REACT_CATALOG)
    if not needle:
        # Discord shows at most 25 suggestions, so lead with the popular ones (not just a-z).
        ordered = [c for c in _POPULAR_REACTIONS if c in REACT_CATALOG]
        ordered += [c for c in cats if c not in ordered]
    else:
        ordered = [c for c in cats if c.startswith(needle)] + [c for c in cats if needle in c and not c.startswith(needle)]
    out = []
    for c in ordered[:25]:
        pic_only = all(kind == "img" for _, _, kind in REACT_CATALOG[c])
        out.append(app_commands.Choice(name=f"{c} 🖼️" if pic_only else c, value=c))
    return out


@bot.tree.command(name="react", description="Send an anime reaction gif at someone (start typing to search).")
@app_commands.describe(reaction="Which reaction (start typing to search)", user="Who to react at")
@app_commands.autocomplete(reaction=_reaction_autocomplete)
async def react_slash(interaction: discord.Interaction, reaction: str, user: discord.Member):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    reaction_clean = reaction.strip().lower().removesuffix("🖼️").strip()
    if reaction_clean not in REACT_CATALOG:
        await interaction.response.send_message(
            f"`{reaction}` isn't a reaction I know — start typing in the `reaction` "
            "field and pick one of the suggestions.",
            ephemeral=True,
        )
        return

    await interaction.response.defer()
    fetched = await _react_fetch(reaction_clean)
    if fetched is None:
        await interaction.followup.send(
            f"{interaction.user.mention} reacts with **{reaction_clean}** at {user.mention}! {MILO_EMOJI}\n"
            "*(the gif sites are all being shy right now — try again in a bit)*"
        )
        return
    result, prov, kind = fetched
    if kind == "img":
        text = f"{interaction.user.mention} sends a **{reaction_clean}** pic to {user.mention}! {MILO_EMOJI}"
    else:
        text = f"{interaction.user.mention} reacts with **{reaction_clean}** at {user.mention}! {MILO_EMOJI}"
    embed = discord.Embed(description=text, color=discord.Color.green())
    embed.set_image(url=result["url"])
    credit = [f"via {REACT_PROVIDERS[prov]['label']}"]
    if isinstance(result.get("anime"), str) and result["anime"].strip():
        credit.append(result["anime"].strip()[:80])
    if kind == "img" and isinstance(result.get("artist"), str) and result["artist"].strip():
        credit.append(f"art by {result['artist'].strip()[:60]}")
    embed.set_footer(text=" · ".join(credit))
    await interaction.followup.send(embed=embed)


# ---------------------------------------------------------------------------
# Lookups: /quote, /define, /weather
# ---------------------------------------------------------------------------
@bot.tree.command(name="quote", description="Get a random inspirational quote.")
async def quote_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json("https://zenquotes.io/api/random")
    quote_text = author = None
    if isinstance(data, list) and data:
        quote_text = data[0].get("q")
        author = data[0].get("a")

    if not quote_text:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch a quote right now — try again soon."
        )
        return
    await interaction.followup.send(f"💬 *\"{quote_text}\"*\n— {author or 'Unknown'}")


# ---------------------------------------------------------------------------
# /weather
#
# Open-Meteo's free API limits by IP address, and on shared hosting (Render)
# every app on the same IP shares that quota -- so it regularly answers 429
# ("too many requests") even though nothing is wrong with Milo or Open-Meteo.
# Defences: (1) a backup provider (MET Norway), (2) a short cache so repeat
# lookups don't spend quota at all.
# ---------------------------------------------------------------------------
WEATHER_CACHE_SECONDS = 600       # weather barely changes in 10 minutes
GEOCODE_CACHE_SECONDS = 86400     # places don't move
_weather_cache: dict[tuple[float, float], tuple[float, dict]] = {}
_geocode_cache: dict[str, tuple[float, list]] = {}


def _prune_cache(cache: dict, max_entries: int = 500) -> None:
    if len(cache) > max_entries:
        for key in sorted(cache, key=lambda k: cache[k][0])[: len(cache) - max_entries]:
            del cache[key]


async def _weather_open_meteo(lat: float, lon: float) -> dict | None:
    data = await _fetch_json(
        "https://api.open-meteo.com/v1/forecast",
        params={"latitude": lat, "longitude": lon, "current_weather": "true"},
    )
    current = data.get("current_weather") if isinstance(data, dict) else None
    if not current or current.get("temperature") is None:
        return None
    return {"temp": current["temperature"], "wind": current.get("windspeed"), "source": "Open-Meteo"}


async def _weather_metno(lat: float, lon: float) -> dict | None:
    # MET Norway asks every client to identify itself with a descriptive
    # User-Agent that includes a way to contact the developer.
    contact = f"+https://discord.com/users/{CREATOR_USER_ID}" if CREATOR_USER_ID else "+https://discord.com"
    data = await _fetch_json(
        "https://api.met.no/weatherapi/locationforecast/2.0/compact",
        params={"lat": f"{float(lat):.4f}", "lon": f"{float(lon):.4f}"},
        headers={"User-Agent": f"MiloDiscordBot/1.0 ({contact})"},
    )
    try:
        details = data["properties"]["timeseries"][0]["data"]["instant"]["details"]
        temp = details["air_temperature"]
    except (KeyError, IndexError, TypeError):
        return None
    wind_ms = details.get("wind_speed")  # metres/second -> km/h
    return {
        "temp": temp,
        "wind": round(wind_ms * 3.6, 1) if wind_ms is not None else None,
        "source": "MET Norway",
    }


WEATHER_PROVIDERS = [("Open-Meteo", _weather_open_meteo), ("MET Norway", _weather_metno)]


async def _get_weather(lat: float, lon: float) -> dict | None:
    key = (round(float(lat), 2), round(float(lon), 2))
    cached = _weather_cache.get(key)
    if cached and time.time() - cached[0] < WEATHER_CACHE_SECONDS:
        return cached[1]
    for name, provider in WEATHER_PROVIDERS:
        try:
            result = await provider(lat, lon)
        except Exception:
            logger.exception("Weather provider %s crashed", name)
            result = None
        if result:
            _weather_cache[key] = (time.time(), result)
            _prune_cache(_weather_cache)
            return result
        logger.warning("Weather provider %s gave no result; trying the next one", name)
    return None


def _pick_place(results: list[dict], hint: str) -> dict:
    """Choose among geocoding matches. With 'Bengaluru, India' the part after
    the comma narrows it to the match whose country/state/code fits."""
    hint = hint.strip().lower()
    if hint:
        for r in results:
            fields = {str(r.get(k, "")).lower() for k in ("country", "country_code", "admin1")} - {""}
            if hint in fields or (len(hint) >= 3 and any(hint in f for f in fields)):
                return r
    return results[0]


async def _geocode(name: str) -> list[dict] | None:
    """Matches for a place name, [] if there are none, None if the lookup failed."""
    key = name.lower()
    cached = _geocode_cache.get(key)
    if cached and time.time() - cached[0] < GEOCODE_CACHE_SECONDS:
        return cached[1]
    geo = await _fetch_json(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": name, "count": 10, "language": "en"},
    )
    if geo is None:
        return None
    results = geo.get("results") or []
    if results:
        _geocode_cache[key] = (time.time(), results)
        _prune_cache(_geocode_cache)
    return results


@bot.tree.command(name="weather", description="Get current weather for a place.")
@app_commands.describe(location="City, e.g. 'Bengaluru, India' or 'Sao Paulo' (add a country after a comma to be precise)")
async def weather_slash(interaction: discord.Interaction, location: str):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    name, _, hint = location.partition(",")
    name = name.strip() or location.strip()
    if not name:
        await interaction.response.send_message("Tell me a place to look up!", ephemeral=True)
        return

    await interaction.response.defer()
    results = await _geocode(name)
    if results is None:
        await interaction.followup.send(
            f"{MILO_EMOJI} I couldn't look that place up right now -- the free map service "
            "is busy. Try again in a few minutes."
        )
        return
    if not results:
        await interaction.followup.send(
            f"Couldn't find a place called **{name}**. Check the spelling "
            "(e.g. `Bengaluru`, not `Banglore`)."
        )
        return

    place = _pick_place(results, hint)
    place_name = place.get("name", name)
    admin1 = place.get("admin1")
    title_parts = [place_name]
    if admin1 and admin1 != place_name:
        title_parts.append(admin1)
    if place.get("country"):
        title_parts.append(place["country"])

    weather = await _get_weather(place["latitude"], place["longitude"])
    if not weather:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch the weather for **{place_name}** right now -- the free "
            "weather services limit busy servers like Milo's. Try again in a few minutes."
        )
        return

    embed = discord.Embed(
        title=f"🌦️ Weather in {', '.join(title_parts)}", color=discord.Color.blurple()
    )
    embed.add_field(name="Temperature", value=f"{weather['temp']}°C")
    if weather.get("wind") is not None:
        embed.add_field(name="Wind Speed", value=f"{weather['wind']} km/h")
    embed.set_footer(text=f"Source: {weather['source']}")
    await interaction.followup.send(embed=embed)


# ---------------------------------------------------------------------------
# Utility: /avatar, /firstmessage, /color
# ---------------------------------------------------------------------------
@bot.tree.command(name="avatar", description="Show a member's full-size avatar.")
@app_commands.describe(user="Whose avatar to show (defaults to you)")
async def avatar_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    member = user or interaction.user
    embed = discord.Embed(title=f"{member.display_name}'s avatar", color=discord.Color.blurple())
    embed.set_image(url=member.display_avatar.url)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="firstmessage", description="Jump to the first message in a channel.")
@app_commands.describe(channel="Which channel (defaults to this one)")
async def firstmessage_slash(
    interaction: discord.Interaction, channel: discord.TextChannel | None = None
):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    target_channel = channel or interaction.channel
    if not isinstance(target_channel, discord.TextChannel):
        await interaction.response.send_message("That's not a text channel.", ephemeral=True)
        return

    await interaction.response.defer()
    try:
        first_message = [msg async for msg in target_channel.history(limit=1, oldest_first=True)]
    except discord.Forbidden:
        await interaction.followup.send(
            "I don't have permission to read history in that channel."
        )
        return

    if not first_message:
        await interaction.followup.send(f"{target_channel.mention} has no messages yet.")
        return

    msg = first_message[0]
    await interaction.followup.send(
        f"📜 The first message in {target_channel.mention} was by **{msg.author}**: {msg.jump_url}"
    )


@bot.tree.command(name="color", description="Show a color swatch from a hex code.")
@app_commands.describe(hex_code="Hex color code, e.g. 'ff6600' or '#00ff00'")
async def color_slash(interaction: discord.Interaction, hex_code: str):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    clean_hex = hex_code.strip().lstrip("#").lower()
    if len(clean_hex) == 3:
        clean_hex = "".join(c * 2 for c in clean_hex)
    if len(clean_hex) != 6 or any(c not in "0123456789abcdef" for c in clean_hex):
        await interaction.response.send_message(
            "That doesn't look like a valid hex code. Try something like `ff6600`.",
            ephemeral=True,
        )
        return

    embed = discord.Embed(title=f"#{clean_hex.upper()}", color=int(clean_hex, 16))
    embed.set_thumbnail(url=f"https://singlecolorimage.com/get/{clean_hex}/200x200")
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------------------
# More fun: /riddle, /slots, /emojify, /yesno, /catbreed
# ---------------------------------------------------------------------------
RIDDLES = [
    {
        "question": "I speak without a mouth and hear without ears. I have no body, but I come alive with wind. What am I?",
        "answer": "An echo",
    },
    {
        "question": "The more you take, the more you leave behind. What am I?",
        "answer": "Footsteps",
    },
    {
        "question": "What has keys but no locks, space but no room, and you can enter but not go inside?",
        "answer": "A keyboard",
    },
    {
        "question": "I'm tall when I'm young and short when I'm old. What am I?",
        "answer": "A candle",
    },
    {
        "question": "What has a head and a tail but no body?",
        "answer": "A coin",
    },
    {
        "question": "What can travel around the world while staying in a corner?",
        "answer": "A stamp",
    },
    {
        "question": "What has to be broken before you can use it?",
        "answer": "An egg",
    },
    {
        "question": "I have cities, but no houses. I have mountains, but no trees. I have water, but no fish. What am I?",
        "answer": "A map",
    },
    {
        "question": "What gets wetter the more it dries?",
        "answer": "A towel",
    },
    {
        "question": "What has one eye but can't see?",
        "answer": "A needle",
    },
]


class RiddleRevealButton(discord.ui.Button):
    def __init__(self, answer: str):
        super().__init__(label="Reveal Answer", style=discord.ButtonStyle.secondary, emoji="🔍")
        self.answer = answer

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            f"🔍 The answer is: **{self.answer}**", ephemeral=True
        )


class RiddleView(discord.ui.View):
    def __init__(self, answer: str):
        super().__init__(timeout=120)  # Short-lived -- no need to persist across restarts.
        self.add_item(RiddleRevealButton(answer))


@bot.tree.command(name="riddle", description="Get a random riddle. Answer is hidden behind a button.")
async def riddle_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    riddle = random.choice(RIDDLES)
    embed = discord.Embed(
        title="🧩 Riddle me this...",
        description=riddle["question"],
        color=discord.Color.blurple(),
    )
    embed.set_footer(text="Click below to reveal the answer (only you'll see it).")
    view = RiddleView(riddle["answer"])
    await interaction.response.send_message(embed=embed, view=view)


# Matches any Discord markup token wrapped in angle brackets: custom emoji
# (<:name:id> / <a:name:id>), user/role/channel mentions (<@id>, <@&id>,
# <#id>), and timestamps (<t:...>). These need to pass through completely
# untouched -- shredding their letters/digits into emoji breaks them so
# Discord can no longer recognize them at all.
_DISCORD_TOKEN_RE = re.compile(r"(<[^<>]+>)")


def _emojify_text(text: str) -> str:
    regional_offset = ord("🇦") - ord("a")
    # Two regional-indicator letters placed directly next to each other get
    # auto-merged into a country flag by Discord's renderer (e.g. "H"+"I"
    # becomes a flag instead of two boxed letters). A zero-width space
    # between them is invisible but breaks that adjacency, so each letter
    # renders on its own.
    zwsp = "\u200b"

    def emojify_plain(segment: str) -> str:
        parts = []
        for char in segment.lower():
            if char.isalpha() and "a" <= char <= "z":
                parts.append(chr(ord(char) + regional_offset) + zwsp)
            elif char.isdigit():
                parts.append(f"{char}\ufe0f\u20e3")  # keycap digit emoji
            elif char == " ":
                parts.append("  ")  # a little extra gap reads better between emoji
            else:
                parts.append(char)  # leave punctuation, unicode emoji, etc. as-is
        return "".join(parts)

    segments = _DISCORD_TOKEN_RE.split(text)
    result = []
    for segment in segments:
        if _DISCORD_TOKEN_RE.fullmatch(segment):
            result.append(segment)  # a Discord token -- leave completely untouched
        else:
            result.append(emojify_plain(segment))
    return "".join(result)


@bot.tree.command(name="emojify", description="Turn text into regional-indicator emoji letters.")
@app_commands.describe(text="The text to emojify (letters and numbers work best)")
async def emojify_slash(interaction: discord.Interaction, text: str):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    clean_text = text.strip()
    if not clean_text:
        await interaction.response.send_message("Give me some text to emojify!", ephemeral=True)
        return
    if len(clean_text) > 80:
        clean_text = clean_text[:80]  # Discord renders very long emoji strings poorly

    await interaction.response.send_message(_emojify_text(clean_text))


@bot.tree.command(name="yesno", description="Get a random yes or no answer.")
async def yesno_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json("https://yesno.wtf/api")
    answer = data.get("answer") if data else None
    image_url = data.get("image") if data else None

    if not answer:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't get an answer right now — the universe is undecided."
        )
        return

    embed = discord.Embed(title=answer.upper(), color=discord.Color.green())
    if image_url:
        embed.set_image(url=image_url)
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="catbreed", description="Learn about a random cat breed.")
async def catbreed_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    if not CAT_API_KEY:
        await interaction.response.send_message(
            f"{MILO_EMOJI} `/catbreed` needs a free TheCatAPI key to work -- ask "
            "whoever runs this bot to grab one at thecatapi.com/signup and set "
            "`CAT_API_KEY`.",
            ephemeral=True,
        )
        return

    await interaction.response.defer()
    data = await _fetch_json(
        "https://api.thecatapi.com/v1/breeds",
        headers={"x-api-key": CAT_API_KEY},
    )
    if not data or not isinstance(data, list):
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch cat breeds right now — try again soon."
        )
        return

    breed = random.choice(data)
    name = breed.get("name", "Mystery Cat")
    description = breed.get("description", "No description available.")
    temperament = breed.get("temperament", "Unknown")
    origin = breed.get("origin", "Unknown")
    life_span = breed.get("life_span", "Unknown")

    embed = discord.Embed(
        title=f"🐾 {name}",
        description=description,
        color=discord.Color.green(),
    )
    embed.add_field(name="Temperament", value=temperament, inline=True)
    embed.add_field(name="Origin", value=origin, inline=True)
    embed.add_field(name="Life Span", value=f"{life_span} years", inline=True)

    reference_image_id = breed.get("reference_image_id")
    if reference_image_id:
        embed.set_image(url=f"https://cdn2.thecatapi.com/images/{reference_image_id}.jpg")

    await interaction.followup.send(embed=embed)


# ---------------------------------------------------------------------------
# Even more fun: /fortune, /compliment, /icebreaker, /mock, /tableflip, /unflip
# All pure local logic -- no network calls, so nothing here can ever break
# the way /define did.
# ---------------------------------------------------------------------------
FORTUNES = [
    "A thrilling time is in your near future.",
    "The best way to predict the future is to create it.",
    "Your hard work is about to pay off in an unexpected way.",
    "A pleasant surprise is waiting for you this week.",
    "Good things come to those who wait... but better things come to those who work for it.",
    "An old friend will bring good news your way.",
    "Now is the time to try something new.",
    "Your creativity will lead you to new horizons.",
    "A small act of kindness today will come back to you tenfold.",
    "The next chapter of your life is about to begin.",
    "You will find success where you least expect it.",
    "Trust the timing of your life.",
    "A great change is coming -- embrace it.",
    "Someone is thinking of you right now.",
    "Your patience will soon be rewarded.",
    f"{MILO_EMOJI} A cat's purr is a sign that good fortune is near.",
    "Opportunity is knocking -- don't let it walk away.",
    "What you focus on grows. Choose wisely.",
    "A conversation today could change your week.",
    "You are closer to your goal than you think.",
    "Say yes to the thing that scares you a little.",
    "The universe rewards those who show up consistently.",
    "A fresh start is closer than it appears.",
    "Someone you haven't met yet will become important to you.",
    "Your next idea is better than you give it credit for.",
    "Slow progress is still progress.",
    "The risk you're avoiding might be the one worth taking.",
    "Laughter today brings luck tomorrow.",
    "A door you thought was closed is actually unlocked.",
    "You're about to learn something that changes your perspective.",
]

COMPLIMENTS = [
    "has really solid taste.",
    "makes this server better just by being in it.",
    "is probably the funniest person in this chat.",
    "gives great advice when it actually matters.",
    "has main character energy.",
    "is more talented than they realize.",
    "always knows exactly what to say.",
    "is the friend everyone wishes they had.",
    "has impeccable vibes.",
    "deserves more credit than they get.",
    "brightens up every conversation they're in.",
    "is quietly one of the most reliable people here.",
    "has a way of making hard days easier.",
    "notices the little things most people miss.",
    "is someone people genuinely enjoy being around.",
    "has great instincts.",
    "always shows up when it counts.",
    "has a talent for making people feel welcome.",
    "brings a calm energy to the chaos.",
    "is effortlessly cool.",
    "has one of the best senses of humor around here.",
    "makes everyone else's ideas better.",
    "is criminally underrated.",
    "has a gift for turning strangers into friends.",
    "just has that main character energy, no notes.",
]

ICEBREAKERS = [
    "What's a hobby you picked up recently?",
    "What's the best game you've played this year?",
    "If you could instantly master one skill, what would it be?",
    "What's a small thing that always makes your day better?",
    "What's your most-used emoji and why?",
    "What's a movie or show you could rewatch forever?",
    "If you had a free weekend with no obligations, what would you do?",
    "What's something you're weirdly good at?",
    "What's the last thing that made you laugh out loud?",
    "What's a food you could never get tired of?",
    "If this server had a mascot other than Milo, what would it be?",
    "What's a game or hobby you want to get into but haven't started yet?",
    "What's a skill you think everyone should learn?",
    "What's the most useless talent you have?",
    "What's a piece of advice you'd give your younger self?",
    "What's your go-to comfort food?",
    "What's a place you've always wanted to visit?",
    "What's a book, show, or game that changed how you think?",
    "What's your ideal way to spend a rainy day?",
    "What's a trend you just don't get?",
    "If you could have dinner with anyone, living or fictional, who would it be?",
    "What's the best piece of advice you've ever received?",
    "What's something you're really proud of?",
    "What's a childhood memory that still makes you smile?",
    "If you could instantly learn any language, which would you pick?",
]


@bot.tree.command(name="fortune", description="Get a fortune-cookie-style message.")
async def fortune_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.send_message(f"🥠 {random.choice(FORTUNES)}")


@bot.tree.command(name="compliment", description="Give someone a random compliment.")
@app_commands.describe(user="Who to compliment (defaults to you)")
async def compliment_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    target = user or interaction.user
    await interaction.response.send_message(
        f"✨ {target.mention} {random.choice(COMPLIMENTS)}"
    )


@bot.tree.command(name="icebreaker", description="Get a random conversation-starter question.")
async def icebreaker_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.send_message(f"💬 {random.choice(ICEBREAKERS)}")


@bot.tree.command(name="mock", description="sPoNgEbOb CaSe your text.")
@app_commands.describe(text="The text to mock")
async def mock_slash(interaction: discord.Interaction, text: str):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    clean_text = text.strip()
    if not clean_text:
        await interaction.response.send_message("Give me some text to mock!", ephemeral=True)
        return
    if len(clean_text) > 300:
        clean_text = clean_text[:300]

    mocked = "".join(
        char.upper() if i % 2 == 0 else char.lower()
        for i, char in enumerate(clean_text)
    )
    await interaction.response.send_message(mocked)


@bot.tree.command(name="tableflip", description="(╯°□°)╯︵ ┻━┻")
async def tableflip_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.send_message("(╯°□°)╯︵ ┻━┻")


@bot.tree.command(name="unflip", description="┬─┬ ノ( ゜-゜ノ)")
async def unflip_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.send_message("┬─┬ ノ( ゜-゜ノ)")


# /throw mirrors YAGPDB's own /fun throw command (same probability bands and
# message format, confirmed from its public source code): 5% chance of a
# triple throw, 10% chance of a double throw, otherwise a single throw.
THROWABLE_ITEMS = [
    "a remote-controlled car that only goes backwards",
    "a Roomba that's given up on life",
    "a Wi-Fi router with exactly one bar of signal",
    "a Jenga tower mid-collapse",
    "a fax machine from 1998",
    "a Magic 8-Ball that only ever says 'ask again later'",
    "a Bluetooth speaker stuck on 3% battery",
    "a printer that's perpetually out of toner",
    "a Tamagotchi that is deeply disappointed in you",
    "a GPS that keeps recalculating",
    "a microwave that beeps exactly once at 3am for no reason",
    f"a disapproving cat stare {MILO_EMOJI}",
    "a Roku remote with no batteries in it",
    "a rubber chicken with a pulley in the middle",
    "a Nokia 3310 (it survives the throw, obviously)",
    "a Dyson vacuum that's purely for decoration",
    "an aux cord that doesn't actually connect to anything",
    "a fidget spinner, five years too late",
    "a CAPTCHA that insists you're a robot",
    "the sound of a 56k dial-up modem",
    "a participation trophy",
    "a to-do list with everything crossed off except the one important thing",
    "a single AirPod -- the left one, it's always the left one",
    "an email that just says 'per my last email'",
    "a Zoom call with someone's cat walking across the keyboard",
    "a slice of leftover pizza that's somehow still good",
    "a Roomba that's stuck fighting a cat",
    "a Discord notification at 3am",
    "a printer jam of truly biblical proportions",
    "a 'you have 1 new message' notification from 2014",
    "a Monopoly board mid-argument",
    "a Scooby-Doo villain mask",
    "a cardboard cutout of a disappointed parent",
    "a chair with one wheel that won't stop spinning",
]


@bot.tree.command(name="throw", description="Throw something at someone (or a random nearby person).")
@app_commands.describe(user="Who to throw at (leave blank for a random nearby person)")
async def throw_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    target = user.mention if user else "a random person nearby"

    roll = random.randint(0, 99)
    if roll < 5:
        items = random.sample(THROWABLE_ITEMS, 3)
        text = (
            f"🎯 TRIPLE THROW! Threw **{items[0]}**, **{items[1]}**, and "
            f"**{items[2]}** at {target}!"
        )
    elif roll < 15:
        items = random.sample(THROWABLE_ITEMS, 2)
        text = f"🎯 DOUBLE THROW! Threw **{items[0]}** and **{items[1]}** at {target}!"
    else:
        item = random.choice(THROWABLE_ITEMS)
        text = f"🎯 Threw **{item}** at {target}!"

    await interaction.response.send_message(text)


# ---------------------------------------------------------------------------
# More free-API fun: /joke, /advice, /comic, /meme
# Picked for having long, stable track records (unlike dictionaryapi.dev,
# which turned out to have a chronic multi-week outage -- see /define's
# removal in an earlier version of this file).
# ---------------------------------------------------------------------------
@bot.tree.command(name="joke", description="Get a random dad joke.")
async def joke_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json(
        "https://icanhazdadjoke.com/", headers={"Accept": "application/json"}
    )
    joke = data.get("joke") if data else None
    if not joke:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch a joke right now — try again soon."
        )
        return
    await interaction.followup.send(f"😹 {joke}")


@bot.tree.command(name="advice", description="Get a random piece of life advice.")
async def advice_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json("https://api.adviceslip.com/advice")
    advice = data.get("slip", {}).get("advice") if data else None
    if not advice:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch advice right now — try again soon."
        )
        return
    await interaction.followup.send(f"💡 {advice}")


@bot.tree.command(name="comic", description="Get a random xkcd comic.")
async def comic_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    latest = await _fetch_json("https://xkcd.com/info.0.json")
    max_num = latest.get("num") if latest else None
    if not max_num:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch a comic right now — try again soon."
        )
        return

    comic_num = random.randint(1, max_num)
    data = await _fetch_json(f"https://xkcd.com/{comic_num}/info.0.json")
    if not data or not data.get("img"):
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch a comic right now — try again soon."
        )
        return

    embed = discord.Embed(
        title=f"xkcd #{data.get('num')}: {data.get('title', '')}",
        color=discord.Color.blurple(),
    )
    embed.set_image(url=data["img"])
    if data.get("alt"):
        embed.set_footer(text=data["alt"][:2048])
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="meme", description="Get a random meme.")
async def meme_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    await interaction.response.defer()
    data = await _fetch_json("https://meme-api.com/gimme")
    image_url = data.get("url") if data else None
    title = data.get("title") if data else None
    if not image_url:
        await interaction.followup.send(
            f"{MILO_EMOJI} Couldn't fetch a meme right now — try again soon."
        )
        return

    embed = discord.Embed(title=title or "Random meme", color=discord.Color.green())
    embed.set_image(url=image_url)
    if data.get("subreddit"):
        embed.set_footer(text=f"r/{data['subreddit']}")
    await interaction.followup.send(embed=embed)


# ---------------------------------------------------------------------------
# /ask: quick AI-backed Q&A via Groq (free tier, no credit card).
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# /ask "think" tiers
#
# Under a normal /ask answer, optional buttons re-ask the SAME question with a
# smarter Groq model. Each button is a "tier" turned on by an env var:
#
#   GROQ_THINK_MODEL   -> 🧠 "Think harder"   (e.g. openai/gpt-oss-120b)
#   GROQ_SECOND_MODEL  -> 🔮 "Second opinion" (e.g. qwen/qwen3.8-27b)
#
# Groq tracks free-tier limits PER MODEL, so each tier spends its own separate
# allowance and never touches the fast model's. Same GROQ_API_KEY for all.
#
# Anti-bypass rules (all enforced in _handle_think_click / _claim_think):
#   * only the person who ran /ask can press the buttons
#   * buttons stop working 10 minutes after the answer (old answers error out)
#   * one press per answer per tier, even across restarts when Upstash is set
#   * a per-person daily limit, a server-wide daily cap, and a short cooldown
#   * one think at a time per tier (also keeps Groq's tokens-per-minute happy)
# Failed calls refund everything, so an error never costs anyone a use.
# ---------------------------------------------------------------------------
GROQ_THINK_MODEL = os.getenv("GROQ_THINK_MODEL", "").strip()
GROQ_SECOND_MODEL = os.getenv("GROQ_SECOND_MODEL", "").strip()
UPSTASH_URL = os.getenv("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
UPSTASH_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
# "Daily" limits reset at midnight in this timezone (IANA name).
LIMIT_RESET_TZ = os.getenv("LIMIT_RESET_TZ", "").strip() or "Asia/Kolkata"

THINK_BUTTON_PREFIX = "think:"
THINK_BUTTON_WINDOW_SECONDS = 10 * 60


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        logger.warning("Ignoring non-numeric %s=%r (using %d)", name, raw, default)
        return default


@dataclass(frozen=True)
class AskTier:
    key: str            # goes into button custom_ids and storage keys
    label: str          # button text
    emoji: str
    model: str
    style: discord.ButtonStyle
    user_daily: int     # uses per person per day
    global_daily: int   # uses by the whole server per day
    cooldown: int       # seconds between one person's uses
    max_tokens: int     # reply budget (reasoning tokens count too)
    effort: str         # reasoning effort, only sent to gpt-oss models


def _build_tiers() -> list[AskTier]:
    # Defaults assume a small server (~10 people) and Groq's free allowance of
    # 200,000 tokens/day per model; a think costs roughly 2,000-3,500 tokens.
    tiers: list[AskTier] = []
    if GROQ_THINK_MODEL:
        tiers.append(AskTier(
            "smart", "Think harder", "🧠", GROQ_THINK_MODEL, discord.ButtonStyle.primary,
            _env_int("THINK_USER_DAILY", 3), _env_int("THINK_GLOBAL_DAILY", 40),
            60, 3000, "high",
        ))
    if GROQ_SECOND_MODEL:
        tiers.append(AskTier(
            "second", "Second opinion", "🔮", GROQ_SECOND_MODEL, discord.ButtonStyle.secondary,
            _env_int("SECOND_USER_DAILY", 2), _env_int("SECOND_GLOBAL_DAILY", 25),
            60, 2500, "medium",
        ))
    return tiers


THINK_TIERS: list[AskTier] = _build_tiers()
_TIER_BY_KEY: dict[str, AskTier] = {t.key: t for t in THINK_TIERS}
_think_locks: dict[str, asyncio.Lock] = {}


# ---- "what day is it" in the reset timezone -------------------------------
def _load_limit_tz():
    try:
        return ZoneInfo(LIMIT_RESET_TZ)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        logger.warning("Unknown LIMIT_RESET_TZ=%r -- falling back to UTC.", LIMIT_RESET_TZ)
        return timezone.utc


_LIMIT_TZ = _load_limit_tz()


def _day_info(now: datetime | None = None) -> tuple[str, int]:
    """(today's date in the reset timezone, seconds until the next midnight there)."""
    now = (now or datetime.now(_LIMIT_TZ)).astimezone(_LIMIT_TZ)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return now.strftime("%Y-%m-%d"), max(1, int((tomorrow - now).total_seconds()))


def _format_wait(seconds: float) -> str:
    seconds = max(1, int(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    if seconds >= 60:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds}s"


# ---- where the limit counters live -----------------------------------------
class StoreError(Exception):
    """The limit store couldn't be reached or gave a bad answer."""


class MemoryStore:
    """Counters kept in Milo's own memory. Zero setup, but they reset whenever
    Milo restarts or redeploys -- so a restart hands everyone fresh uses."""

    persistent = False

    def __init__(self) -> None:
        self._data: dict[str, list] = {}  # key -> [count, expires_at]

    def _purge(self) -> None:
        now = time.time()
        for k in [k for k, (_, exp) in self._data.items() if exp <= now]:
            del self._data[k]

    def _get(self, key: str):
        entry = self._data.get(key)
        if entry is not None and entry[1] <= time.time():
            del self._data[key]
            return None
        return entry

    async def incr(self, key: str, ttl: int) -> int:
        if len(self._data) > 2000:
            self._purge()
        entry = self._get(key)
        if entry is None:
            self._data[key] = [1, time.time() + ttl]
            return 1
        entry[0] += 1
        return entry[0]

    async def decr(self, key: str) -> None:
        entry = self._get(key)
        if entry is not None:
            entry[0] = max(0, entry[0] - 1)

    async def set_nx(self, key: str, ttl: int) -> bool:
        if self._get(key) is not None:
            return False
        self._data[key] = [1, time.time() + ttl]
        return True

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def ttl(self, key: str) -> int:
        entry = self._get(key)
        return max(1, int(entry[1] - time.time())) if entry else 0


class UpstashStore:
    """Counters kept in Upstash Redis (free tier) over its REST API, so they
    survive restarts. Talks plain HTTPS -- no extra Python package needed."""

    persistent = True

    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _cmd(self, *args):
        try:
            async with bot.session.post(
                self._url,
                json=list(args),
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(data, dict) or "error" in data:
                    raise StoreError(f"Upstash replied {resp.status}: {str(data)[:200]}")
                return data.get("result")
        except StoreError:
            raise
        except Exception as exc:
            raise StoreError(f"Upstash request failed: {exc!r}") from exc

    async def incr(self, key: str, ttl: int) -> int:
        count = int(await self._cmd("INCR", key))
        if count == 1:  # first use -> start the expiry clock
            await self._cmd("EXPIRE", key, ttl)
        return count

    async def decr(self, key: str) -> None:
        await self._cmd("DECR", key)

    async def set_nx(self, key: str, ttl: int) -> bool:
        return (await self._cmd("SET", key, "1", "NX", "EX", ttl)) == "OK"

    async def delete(self, key: str) -> None:
        await self._cmd("DEL", key)

    async def ttl(self, key: str) -> int:
        remaining = await self._cmd("TTL", key)
        return max(1, int(remaining)) if remaining is not None and int(remaining) > 0 else 0

    async def pipeline(self, commands: list[list]) -> list:
        """Send several commands in ONE request. Upstash still bills each
        command separately, but a save finishes in a single round trip -- which
        matters when Render only gives us ~30 seconds at shutdown. Replies come
        back in order, each either {"result": ...} or {"error": "..."}; the
        commands run one after another and are NOT all-or-nothing."""
        try:
            async with bot.session.post(
                f"{self._url}/pipeline",
                json=commands,
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(data, list) or len(data) != len(commands):
                    raise StoreError(f"Upstash pipeline replied {resp.status}: {str(data)[:200]}")
                return data
        except StoreError:
            raise
        except Exception as exc:
            raise StoreError(f"Upstash pipeline failed: {exc!r}") from exc


LIMIT_STORE = UpstashStore(UPSTASH_URL, UPSTASH_TOKEN) if (UPSTASH_URL and UPSTASH_TOKEN) else MemoryStore()


# ---- claiming a use ----------------------------------------------------------
class ThinkClaim:
    """The result of trying to spend one think. `error` is None on success.
    On success, call release() if the AI call then fails, to refund every
    counter this claim touched."""

    def __init__(self, tier: AskTier) -> None:
        self.tier = tier
        self.error: str | None = None
        self.retry = 0            # seconds until trying again makes sense
        self.user_used = 0        # how many of today's uses this person has spent
        self._undo: list = []

    async def release(self) -> None:
        while self._undo:
            undo = self._undo.pop()
            try:
                await undo()
            except StoreError:
                logger.warning("Couldn't roll back a think limit counter")


async def _claim_think(tier: AskTier, user_id: int, message_id: int) -> ThinkClaim:
    """Check every rule and, if all pass, reserve one use. Order matters: the
    most informative refusal wins (daily limit before cooldown, etc.)."""
    claim = ThinkClaim(tier)
    day, secs_to_reset = _day_info()
    user_key = f"think:{tier.key}:{user_id}:{day}"
    global_key = f"thinkglobal:{tier.key}:{day}"
    cooldown_key = f"thinkcd:{tier.key}:{user_id}"
    message_key = f"thinkmsg:{tier.key}:{message_id}"

    async def refuse(code: str, retry: int = 0) -> ThinkClaim:
        claim.error, claim.retry = code, retry
        await claim.release()
        return claim

    try:
        used = await LIMIT_STORE.incr(user_key, secs_to_reset + 60)
        claim._undo.append(lambda: LIMIT_STORE.decr(user_key))
        if used > tier.user_daily:
            return await refuse("user_limit", secs_to_reset)
        claim.user_used = used

        total = await LIMIT_STORE.incr(global_key, secs_to_reset + 60)
        claim._undo.append(lambda: LIMIT_STORE.decr(global_key))
        if total > tier.global_daily:
            return await refuse("global_limit", secs_to_reset)

        if not await LIMIT_STORE.set_nx(cooldown_key, tier.cooldown):
            return await refuse("cooldown", await LIMIT_STORE.ttl(cooldown_key) or 1)
        claim._undo.append(lambda: LIMIT_STORE.delete(cooldown_key))

        # One press per answer per tier (the key outlives the button window).
        if not await LIMIT_STORE.set_nx(message_key, THINK_BUTTON_WINDOW_SECONDS * 2):
            return await refuse("used")
        claim._undo.append(lambda: LIMIT_STORE.delete(message_key))
    except StoreError:
        logger.exception("Limit store failed while claiming a think")
        claim.error = "store"
        await claim.release()
    return claim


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
    await interaction.response.send_message(embed=embed, ephemeral=True)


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


@bot.tree.command(name="help", description="Shows all Milo commands.")
async def help_slash(interaction: discord.Interaction):
    embed = discord.Embed(
        title=f"Milo Commands {MILO_EMOJI}",
        description="Your friendly cat-themed group-management bot.",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="🎮 Group & Server",
        value=(
            "`/join game:" + " / game:".join(_g[1] for _g in JOIN_GAMES) + "` — look for players "
            "(add `message:<text>` for a custom note)\n"
            "`/serverinfo` — info about this server\n"
            "`/userinfo user:<member>` — info about a member\n"
            "`/ping` — latency check (gateway, APIs, average, uptime)"
        ),
        inline=False,
    )
    embed.add_field(
        name="🐱 Cat Corner",
        value=(
            "`/aboutme` — learn about Milo and who made it\n"
            "`/hi` — say hi and get a cat-themed reply\n"
            "`/purr` — a random cat-ism\n"
            "`/catfact` — a random cat fact\n"
            "`/meow` — a random cat photo\n"
            "`/catbreed` — learn about a random cat breed"
        ),
        inline=False,
    )
    embed.add_field(
        name="🎉 Fun & Games",
        value=(
            "`/8ball question:<text>` — ask the magic 8-ball\n"
            "`/poll question option1 option2 ...` — quick poll with reactions\n"
            "`/coinflip` / `/roll sides:<n>` — flip a coin or roll dice\n"
            "`/rps choice:rock` — rock-paper-scissors vs Milo\n"
            "`/trivia` — answer a random trivia question (solo, private)\n"
            "`/grouptrivia` — everyone can answer; winners revealed after 60s\n"
            "`/riddle` — a riddle with the answer hidden behind a button\n"
            "`/yesno` — a random yes/no answer with a reaction gif\n"
            "`/throw user` — throw something at someone (or nearby, if left blank)\n"
            "`/react reaction:<search> user` — react at someone with a random anime gif "
            "(hug, slap, wave, cry, dance, and 100+ more from 4 sources), type to search · `/reactions` lists them all"
        ),
        inline=False,
    )
    payout_line = " · ".join(f"{sym} {pts}" for sym, pts in SLOT_PAYOUTS.items())
    embed.add_field(
        name=f"🎰 Slots & {PTS_CAP}",
        value=(
            f"`/slots` — spin for {PTS_NAME}: **{_free_spins()} free spins a day**, then up to "
            f"{SLOTS_PAID_SPINS} bonus spins ({SLOTS_PACK_SPINS}-spin packs for {pfmt(SLOTS_PACK_COST)}; buying a pack only adds the spins). "
            f"Every {SLOTS_JACKPOT_PITY_AT}th spin without a 777 **is** a 777! Spin one or all at once.\n"
            f"Match all 3 to win: {payout_line}\n"
            "`/points` — your balance, rank and spins left · `/inspect user:<member>` — a profile card (yours by default) · `/customize` — shape your profile card · `/inventory` — equip your designs, cards and tags\n"
            f"`/daily` — claim free {PTS_NAME} every day; a streak makes it bigger (+{DAILY_WEEK_BONUS} bonus every 7th day!)"
            + (f" Missed a day? Streak insurance can restore it for {STREAK_INSURANCE_PERCENT}% of your balance (you always see the fee first).\n" if STREAK_INSURANCE_PERCENT else "\n")
            + "`/quest` — daily and weekly quests with rewards\n"
            + "`/redeem code:<code>` — redeem a code for a reward (once per person)\n"
            f"`/pay @user amount` — send {PTS_NAME} to a friend (up to {pamt(PAY_DAILY_CAP)} a day"
            + (f", {PAY_FEE_PERCENT}% fee" if PAY_FEE_PERCENT else "") + ")\n"
            f"`/leaderboard [season]` — top 10 earners this season (earn {LEADERBOARD_MIN_POINTS:,} to join), top 5 richest, or a past season"
        ),
        inline=False,
    )
    embed.add_field(
        name="🎲 Gamblin, Lottery & Shop",
        value=(
            "`/gamblinstats` — your Gamblin record + the hall of fame\n"
            f"`/lottery` — buy tickets for the nightly draw: one winner takes the whole pot ({pamt(LOTTERY_COST)} a ticket)\n"
            f"`/shop` — buy daily cards, slot machines, 777 announcements, inspect cards, player tags & more with {PTS_NAME} (preview first!)\n"
            "Bonus packs: buy them in `/slots`, then spin when you like\n"
            "🎲 Managers sometimes run **Gamblin** nights (slots, blackjack, duck race, roulette, crash, lucky dice & higher or lower) — watch for the @everyone ping!"
        ),
        inline=False,
    )
    embed.add_field(
        name="✨ Party & Social",
        value=(
            "`/emojify text:<text>` — turn text into emoji letters\n"
            "`/mock text:<text>` — sPoNgEbOb CaSe your text\n"
            "`/fortune` — a fortune-cookie message\n"
            "`/compliment user` — give someone a compliment\n"
            "`/icebreaker` — a random conversation-starter question\n"
            "`/tableflip` / `/unflip` — (╯°□°)╯︵ ┻━┻ and back"
        ),
        inline=False,
    )
    embed.add_field(
        name="🌍 Lookups",
        value=(
            "`/quote` — a random inspirational quote\n"
            "`/weather location:<place>` — current weather\n"
            "`/joke` — a random dad joke\n"
            "`/advice` — random life advice\n"
            "`/comic` — a random xkcd comic\n"
            "`/meme` — a random meme"
        ),
        inline=False,
    )
    ask_help = (
        "`/ask question:<text>` — ask Milo anything (AI-powered, quick questions). "
        "Everyone shares one daily limit, so there's a short cooldown -- if Milo says "
        "he's out of brainpower, try again later!"
    )
    if THINK_TIERS:
        ask_help += (
            "\nUnder your answer: "
            + " / ".join(f"{t.emoji} **{t.label}**" for t in THINK_TIERS)
            + " re-ask the same question with a smarter model. Only you can press them, "
            f"for {THINK_BUTTON_WINDOW_SECONDS // 60} minutes, with limited tries per day."
        )
    embed.add_field(name="🤖 Ask Milo", value=ask_help, inline=False)
    embed.add_field(
        name="🛠️ Utility",
        value=(
            "`/avatar user:<member>` — full-size avatar\n"
            "`/firstmessage channel:<#channel>` — jump to a channel's first message\n"
            "`/color hex_code:<code>` — preview a hex color"
        ),
        inline=False,
    )
    embed.add_field(name="/help", value="Shows this command list.", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ---------------------------------------------------------------------------
# Slash command error handling
# ---------------------------------------------------------------------------
@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
):
    name = f"/{interaction.command.qualified_name}" if interaction.command else "a command"
    if _is_discord_block(error):
        _note_discord_block(name)          # replying would just be another request that gets blocked
        return
    logger.error("Slash command error in %s: %s", name, error)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                "⚠️ Something went wrong running that command.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "⚠️ Something went wrong running that command.", ephemeral=True
            )
    except Exception:
        # Never let error reporting itself crash the bot.
        pass


# ---------------------------------------------------------------------------
# Hidden "?send" and "?rolemenu" commands + auto-responses
#
# Both are deliberately plain text commands, not slash commands, so neither
# ever appears in Discord's "/" picker and neither is listed in /help.
#   ?send     -> MANAGER_ROLE_ID or MILO_ROLE_ID
#   ?rolemenu -> MANAGER_ROLE_ID only
# Anyone else typing either one is silently ignored -- their existence isn't
# revealed.
# ---------------------------------------------------------------------------
async def _handle_send_command(message: discord.Message) -> None:
    allowed_role_ids = {r for r in (MANAGER_ROLE_ID, MILO_ROLE_ID) if r is not None}
    if not allowed_role_ids:
        return  # Feature disabled -- neither role is configured.
    if message.guild is None or not isinstance(message.author, discord.Member):
        return  # Only works inside a server, where roles exist.

    author_role_ids = {role.id for role in message.author.roles}
    if not (allowed_role_ids & author_role_ids):
        return  # Not authorized -- stay silent.

    content_to_send = message.content[len("?send "):].strip()
    if not content_to_send:
        return

    # Try to remove the original command message to keep the channel clean
    # and keep it a bit more "hidden" -- harmless if the bot lacks
    # permission to delete it.
    try:
        await message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

    try:
        await message.channel.send(
            content_to_send,
            allowed_mentions=discord.AllowedMentions(roles=True, users=True, everyone=False),
        )
    except discord.Forbidden:
        logger.error(
            "?send failed in #%s (guild %s): missing permission to send messages there.",
            getattr(message.channel, "name", message.channel.id),
            message.guild.id,
        )
    except discord.HTTPException:
        logger.exception("?send failed to post the message")


async def _handle_rolemenu_command(message: discord.Message) -> None:
    if not MANAGER_ROLE_ID:
        return  # Feature disabled -- no manager role configured.
    if message.guild is None or not isinstance(message.author, discord.Member):
        return  # Only works inside a server, where roles exist.

    author_role_ids = {role.id for role in message.author.roles}
    if MANAGER_ROLE_ID not in author_role_ids:
        return  # Not authorized -- stay silent.

    if not SELF_ROLES:
        return  # Nothing configured to post -- stay silent.

    # Clean up the trigger message, same as ?send does.
    try:
        await message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

    lines = []
    for _role_id, label, emoji in SELF_ROLES:
        prefix = f"{emoji} " if emoji else "• "
        lines.append(f"{prefix}**{label}**")

    embed = discord.Embed(
        title=f"🎭 Pick your roles! {MILO_EMOJI}",
        description=(
            "Click a button below to add a role. Click it again to remove it — "
            "toggle on, toggle off, as many times as you like.\n\n" + "\n".join(lines)
        ),
        color=discord.Color.green(),
    )
    view = SelfRoleView()

    try:
        await message.channel.send(embed=embed, view=view)
    except discord.Forbidden:
        # Most likely missing "Embed Links" in this channel. Fall back to a
        # plain-text version (no embed styling) so the buttons still work,
        # rather than failing completely.
        logger.warning(
            "?rolemenu couldn't send an embed in #%s (guild %s) -- likely missing "
            "the 'Embed Links' permission there. Falling back to plain text.",
            getattr(message.channel, "name", message.channel.id),
            message.guild.id,
        )
        plain_text = f"🎭 **Pick your roles!** {MILO_EMOJI}\n\n" + "\n".join(lines)
        try:
            await message.channel.send(plain_text, view=view)
        except discord.Forbidden:
            logger.error(
                "?rolemenu failed completely in #%s (guild %s): missing "
                "permission to send messages there at all.",
                getattr(message.channel, "name", message.channel.id),
                message.guild.id,
            )
    except discord.HTTPException:
        logger.exception("?rolemenu failed to post the role menu")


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
GAMBLIN_MAX_BET = max(GAMBLIN_MIN_BET, _env_int("GAMBLIN_MAX_BET", 100))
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


def _gview(*buttons: discord.ui.Button) -> discord.ui.View:
    # Buttons have no callbacks: the raw on_interaction listener handles them.
    view = discord.ui.View(timeout=1800)
    for b in buttons:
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
        delta = payout - stake
        p.played += 1
        p.wagered += stake
        p.best_win = max(p.best_win, delta)
        POINTS.apply_gamble(p.uid, delta)
        p.net += delta
        p.round_net += delta
        return delta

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
                "• `/slots` and `/ask` are paused until it's over"
            ),
            color=discord.Color.gold(),
        )

    async def _lobby(self) -> None:
        end_ts = int(time.time()) + GAMBLIN_LOBBY_SECONDS
        embed = self._lobby_embed(end_ts)
        self.lobby_msg = await self._send(
            content="@everyone", embed=embed, view=_gview(_gb(f"Join {self.NAME}", self.JOIN_ID, "green")),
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
    return None


# ---- Slots Gamblin panels -----------------------------------------------------------------------------
# These are Discord "Components V2" layouts (discord.py 2.6+): text headings between rows of buttons, so the
# panel can look like   REEL 1 / 🍒 🍋 🍇 ⭐ 7️⃣  ...  Quick Select ...  Proceed to bet.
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


GAMBLIN_BET_STEPS = (5, 10, 20, 30, 40, 50, 70, 100)       # the quick-bet buttons in every Gamblin bet panel


def _g_bet_options(avail: int, cap: int) -> list[tuple[str, int, str]]:
    """(label, amount, colour) of the quick-bet buttons: the fixed steps you can afford (and that fit the
    min/max bet), then an All-in / Max button when your cap is not already one of the steps."""
    out = [(str(a), a, "grey") for a in GAMBLIN_BET_STEPS if GAMBLIN_MIN_BET <= a <= cap]
    if cap >= GAMBLIN_MIN_BET and cap not in GAMBLIN_BET_STEPS:
        out.append((f"{'All-in' if cap == avail else 'Max bet'} · {cap}", cap, "red"))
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
        _gb("Proceed to bet", "gmb:go", "blue", disabled=not ready),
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
                         discord.ui.ActionRow(_gb("← Edit reels", "gmb:edit", "grey")))
    buttons = [_gb(label, f"gmb:conf:{amt}", style) for label, amt, style in _g_bet_options(avail, cap)]
    buttons.append(_gb("✏️ Custom", "gmb:cust", "blue"))
    rows = [discord.ui.ActionRow(*buttons[i:i + 5]) for i in range(0, len(buttons), 5)]      # an action row holds at most 5 buttons
    return _g_layout(_g_text(head), *rows, discord.ui.ActionRow(_gb("← Edit reels", "gmb:edit", "grey")))


def _g_confirm_layout(p: GPlayer, amt: int) -> discord.ui.LayoutView:
    t = _g_tiers(p.draft)
    rows = "\n".join(f"{k} match{'es' if k > 1 else ''} → **{_pk_payout(amt, t[k][1]):,}** back (+{_pk_payout(amt, t[k][1]) - amt:,})"
                     + (" · bonus" if k == 3 else "") for k in (1, 2, 3))
    text = (f"## 🔒 Lock your bet?\nReels: **{_g_picks_text(p)}** · bet **{amt:,}**\n{rows}\n"
            f"No match → −{amt:,}\n⚠️ Once locked, it can't be changed.")
    return _g_layout(_g_text(text), discord.ui.ActionRow(
        _gb(f"🔒 Lock it in ({amt})", f"gmb:lock:{amt}", "green"), _gb("← Change amount", "gmb:go", "grey")))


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
            await say("⚡ Quick Select is on — press **Proceed to bet**, or undo it first.")
            return
        p.draft[r] = None if p.draft[r] == sym else sym          # press again to un-pick
        await _gshow(interaction, _g_picker_layout(p))
        return
    if action == "q" and len(parts) == 3 and parts[2].isdigit() and int(parts[2]) < len(G_SYMS):
        sym = int(parts[2])
        if p.quick == sym:                                       # pressing the active quick button undoes it
            p.quick, p.draft = None, [None, None, None]
        elif p.quick is not None:
            await say("⚡ Quick Select is on — press **Proceed to bet**, or undo it first.")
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
        _gb(f"🔒 Lock it in ({amt})", f"bj:lock:{amt}", "green"),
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
            buttons.append(_gb(f"⏫ Double ({now.bet})", "bj:dbl", "red"))
        if _bj_can_split(p, _g_avail(p)):
            buttons.append(_gb(f"✂️ Split ({now.bet})", "bj:split", "blue"))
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
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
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
        _gb(f"🔒 Lock it in ({amt})", f"dk:lock:{duck}:{amt}", "green"),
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
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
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
        buttons = [_gb(f"{DUCKS[i][0]} {DUCKS[i][1]} {_fx(g.mults[i])}", f"dk:pick:{i}", "grey") for i in range(6)]
        await _gpanel(interaction, "🦆 **Pick your duck** (one bet per race):\n" + g._lineup(), _gview(*buttons))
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
        _gb(f"🔒 Lock it in ({amt})", f"rl:lock:{t}:{amt}", "green"),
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
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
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
        _gb(f"🔒 Lock it in ({amt})", f"{g.PREFIX}lock:{key}:{amt}", "green"),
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
                                                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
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
    buttons = [_gb(f"🖐 Manual cash out ({amt})", f"cr:lock:{amt}:0", "green")]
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
                                                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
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



# ---------------------------------------------------------------------------
# 🎁 /daily  ·  💸 /pay  ·  📊 /gamblinstats
# ---------------------------------------------------------------------------
DAILY_BASE = _env_int("DAILY_BASE", 15)                  # day-1 reward
DAILY_STREAK_BONUS = _env_int("DAILY_STREAK_BONUS", 5)   # extra per streak day...
DAILY_STREAK_CAP = _env_int("DAILY_STREAK_CAP", 7)       # ...up to this many days
DAILY_WEEK_BONUS = _env_int("DAILY_WEEK_BONUS", 50)      # extra on every 7th day in a row
PAY_DAILY_CAP = _env_int("PAY_DAILY_CAP", 200)           # most points one person can /pay per day
try:                                                      # a fee (in %) on every /pay that is BURNED; 0 turns it off
    PAY_FEE_PERCENT = min(50, max(0, int(os.getenv("PAY_FEE_PERCENT", "5").strip() or 5)))
except ValueError:
    PAY_FEE_PERCENT = 5


def pay_fee(amount: int) -> int:
    """The fee on a /pay, rounded UP, at least 1 when the fee is on. The sender pays amount + fee; the
    receiver gets the full amount; the fee just disappears (it's burned, which shrinks the economy a little)."""
    return 0 if PAY_FEE_PERCENT == 0 else max(1, -(-amount * PAY_FEE_PERCENT // 100))


def _daily_reward(streak: int) -> int:
    reward = DAILY_BASE + DAILY_STREAK_BONUS * (min(streak, DAILY_STREAK_CAP) - 1)
    if streak % 7 == 0:
        reward += DAILY_WEEK_BONUS
    return reward


def _day_before(day: str) -> str:
    return (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")


try:                                                      # streak insurance: % of the CURRENT balance to restore a broken streak; 0 turns it off
    STREAK_INSURANCE_PERCENT = min(100, max(0, int(os.getenv("STREAK_INSURANCE_PERCENT", "5").strip() or 5)))
except ValueError:
    STREAK_INSURANCE_PERCENT = 5
STREAK_INSURANCE_MAX_MISSED_DAYS = _env_int("STREAK_INSURANCE_MAX_MISSED_DAYS", 7)   # longer gaps can't be insured


def _days_between(a: str, b: str) -> int:
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


def _insurance_offer(uid: int, day: str) -> dict | None:
    """Can this person restore a broken streak right now? Returns the offer (with the exact fee) or None.
    Worked out from the saved daily state, so it can't be offered twice for the same gap: once they claim
    today, last == today and there is nothing left to insure."""
    if STREAK_INSURANCE_PERCENT <= 0:
        return None
    last, streak = POINTS.daily_state(uid)
    if not last or streak < 2 or last >= day or last == _day_before(day):
        return None
    missed = _days_between(last, day) - 1
    if missed > STREAK_INSURANCE_MAX_MISSED_DAYS:
        return None
    balance = POINTS.points(uid)
    if balance < 1:
        return None
    fee = max(1, -(-balance * STREAK_INSURANCE_PERCENT // 100))        # rounded UP; shown to the player before they accept
    return {"streak": streak, "missed": missed, "fee": fee, "balance": balance} if balance >= fee else None


def _daily_card(user: discord.abc.User, uid: int, new_streak: int, old_streak: int, lost: bool, fee: int = 0) -> discord.Embed:
    reward = _daily_reward_now(new_streak)
    extra = EXTRAS.event_bonus("daily")
    return _render_daily(style_of(uid, "daily"), user.mention, reward, new_streak, lost, old_streak, fee,
                         f"Balance: {pamt(POINTS.points(uid))} · Miss a day and the streak resets"
                         + (f" · 🎉 event bonus +{extra:,} included" if extra else ""))


def _insurance_embed(offer: dict) -> discord.Embed:
    e = discord.Embed(title="You missed your streak", color=discord.Color.orange(),
                      description=(f"You missed **{offer['missed']}** day{'s' if offer['missed'] != 1 else ''} and your "
                                   f"**{offer['streak']}-day** streak is about to reset.\n"
                                   f"Streak insurance can save it. **Nothing is charged unless you press Restore.**"))
    e.add_field(name="Insurance fee", value=f"**{pamt(offer['fee'])}**\n{STREAK_INSURANCE_PERCENT}% of your {pamt(offer['balance'])}")
    e.add_field(name="If you restore", value=f"Streak continues: **{offer['streak'] + 1}** days today\nReward: **+{pamt(_daily_reward_now(offer['streak'] + 1))}**")
    e.add_field(name="If you don't", value=f"Streak resets to **1**\nReward: **+{pamt(_daily_reward_now(1))}**")
    return e


# ---- the "what's left today" nudge: a small private message after /daily, /slots or /lottery ---------------
_CHORES_SEEN: dict[str, set] = {}          # day -> {(user id, trigger)}: each nudge is sent at most once a day per person and command


def _chores_text(uid: int, just_did: str) -> str | None:
    """What this person still hasn't done today, leaving out the thing they just did. The /quest line is always there."""
    day = _day_info()[0]
    todo = []
    if just_did != "daily" and POINTS.daily_state(uid)[0] < day:
        todo.append("`/daily` — your daily reward is waiting")
    if just_did != "slots":
        left = _free_spins() - POINTS.used(uid, day)[0]
        if left > 0:
            todo.append(f"`/slots` — **{left}** free spin{'s' if left != 1 else ''} left")
    if just_did != "lottery" and POINTS.ticket_count(uid, day) == 0:
        todo.append("`/lottery` — you have no ticket for tonight's draw")
    todo.append("`/quest` — check your daily and weekly quests and complete them for rewards")
    head = {"daily": "✅ Daily claimed!", "slots": "🎰 Nice spin!", "lottery": "🎟️ Ticket bought, good luck!"}.get(just_did, "🐾")
    return f"{head} Still on today's list:\n" + "\n".join(f"• {t}" for t in todo)


async def _send_chores(interaction: discord.Interaction, just_did: str) -> None:
    """Send the nudge as a private follow-up. It is only a reminder, so a failure here never matters."""
    uid = interaction.user.id
    day = _day_info()[0]
    for old in [d for d in _CHORES_SEEN if d != day]:
        del _CHORES_SEEN[old]
    seen = _CHORES_SEEN.setdefault(day, set())
    if (uid, just_did) in seen:
        return
    text = _chores_text(uid, just_did)
    if text is None:
        return
    seen.add((uid, just_did))
    try:
        await interaction.followup.send(text, ephemeral=True)
    except discord.HTTPException:
        pass


class StreakInsuranceView(discord.ui.View):
    """Private choice shown when someone comes back after missing a day. The fee is only taken on 'Restore'."""

    def __init__(self, user: discord.abc.User, offer: dict) -> None:
        super().__init__(timeout=120)
        self.user, self.offer, self.used = user, offer, False
        self.message: discord.Message | None = None
        self.restore_btn.label = f"Restore streak · {pamt(offer['fee'])}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't your daily 🐾", ephemeral=True)
            return False
        return True

    async def _public_card(self, interaction: discord.Interaction, embed: discord.Embed) -> None:
        try:
            await interaction.followup.send(embed=embed)
        except discord.HTTPException:
            logger.warning("Couldn't post a /daily card (the reward was still claimed).")

    @discord.ui.button(label="Restore streak", style=discord.ButtonStyle.success)
    async def restore_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        uid = self.user.id
        day = _day_info()[0]
        last, _ = POINTS.daily_state(uid)
        if last >= day:
            await interaction.response.edit_message(content="You already claimed today — nothing was charged.", embed=None, view=None)
            return
        blocked = frozen_block(uid) or gamblin_block_text("streak insurance")
        if blocked:
            await interaction.response.edit_message(content=blocked + "\nNothing was charged — run `/daily` again.", embed=None, view=None)
            return
        offer = _insurance_offer(uid, day)                              # re-check everything: it may have changed since the button was shown
        if offer is None or offer["streak"] != self.offer["streak"]:
            await interaction.response.edit_message(content="That offer is no longer available. Nothing was charged — run `/daily` again.", embed=None, view=None)
            return
        if offer["fee"] != self.offer["fee"]:                           # the balance moved, so the fee did: show the NEW exact fee first
            view = StreakInsuranceView(self.user, offer)
            await interaction.response.edit_message(content="Your balance changed, so the fee changed. Nothing was charged.", embed=_insurance_embed(offer), view=view)
            view.message = await interaction.original_response()
            return
        new_streak = offer["streak"] + 1
        POINTS.insure_daily(uid, day, new_streak, _daily_reward_now(new_streak), offer["fee"])      # no awaits since the checks
        await interaction.response.edit_message(content=f"Streak restored for {pamt(offer['fee'])}.", embed=None, view=None)
        await self._public_card(interaction, _daily_card(self.user, uid, new_streak, offer["streak"], False, offer["fee"]))
        await _send_chores(interaction, "daily")
        await log_event(f"🛡️ `/daily` <@{uid}> bought streak insurance: {offer['streak']}-day streak restored for {offer['fee']:,} "
                        f"({STREAK_INSURANCE_PERCENT}% of {offer['balance']:,}).")

    @discord.ui.button(label="Start fresh", style=discord.ButtonStyle.secondary)
    async def fresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        uid = self.user.id
        day = _day_info()[0]
        last, streak = POINTS.daily_state(uid)
        if last >= day:
            await interaction.response.edit_message(content="You already claimed today.", embed=None, view=None)
            return
        POINTS.claim_daily(uid, day, 1, _daily_reward_now(1))
        await interaction.response.edit_message(content="Streak reset — nothing was charged.", embed=None, view=None)
        await self._public_card(interaction, _daily_card(self.user, uid, 1, streak, streak > 1))
        await _send_chores(interaction, "daily")

    async def on_timeout(self) -> None:
        if self.message is not None and not self.used:
            try:
                await self.message.edit(content="You didn't choose, so nothing happened and nothing was charged. Run `/daily` again when you're ready.",
                                        embed=None, view=None)
            except discord.HTTPException:
                pass


@bot.tree.command(name="daily", description=f"Claim your daily {PTS_NAME} — keep your streak going for bigger rewards!")
async def daily_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    blocked = frozen_block(uid)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return

    day, secs = _day_info()
    last, streak = POINTS.daily_state(uid)
    if last >= day:                                           # instant memory check, no awaits before the claim
        await interaction.response.send_message(
            f"You've already claimed today. Streak: **{streak}** day{'s' if streak != 1 else ''}.\n"
            f"Come back in {_format_wait(secs)} for **+{pfmt(_daily_reward(streak + 1))}**.",
            ephemeral=True,
        )
        return
    if last and last != _day_before(day):                     # they missed at least one day
        offer = _insurance_offer(uid, day)
        if offer is not None and not gamblin_block_text("streak insurance"):
            view = StreakInsuranceView(interaction.user, offer)
            await interaction.response.send_message(embed=_insurance_embed(offer), view=view, ephemeral=True)
            view.message = await interaction.original_response()
            return
    new_streak = streak + 1 if last == _day_before(day) else 1
    POINTS.claim_daily(uid, day, new_streak, _daily_reward_now(new_streak))
    await interaction.response.send_message(embed=_daily_card(interaction.user, uid, new_streak, streak, streak > 1 and new_streak == 1))
    await _send_chores(interaction, "daily")


def _pay_error(sender_id: int, recipient: discord.abc.User, amount: int) -> str | None:
    if not POINTS.ready:
        return _POINTS_UNAVAILABLE
    blocked = gamblin_block_text("`/pay`")
    if blocked:
        return blocked
    for uid in (sender_id, recipient.id):
        if uid in POINTS.frozen:
            return (f"🧊 Your {PTS_NAME} are frozen, so you can't send {PTS_NAME} right now." if uid == sender_id
                    else f"🧊 That person's {PTS_NAME} are frozen, so they can't receive {PTS_NAME} right now.")
    if recipient.id == sender_id:
        return "You can't pay yourself 🐾"
    if recipient.bot:
        return f"Bots don't need {PTS_NAME} 🐾"
    if amount < 1:
        return f"Send at least {pamt(1)}."
    day, secs = _day_info()
    sent = POINTS.sent_today(sender_id, day)
    if sent + amount > PAY_DAILY_CAP:
        left = max(0, PAY_DAILY_CAP - sent)
        return (f"💸 Daily limit: you can send {pcompact(PAY_DAILY_CAP, True)} a day and you've sent **{sent}**. "
                f"**{left}** left (resets in {_format_wait(secs)}).")
    fee = pay_fee(amount)
    if POINTS.points(sender_id) < amount + fee:
        if fee:
            return (f"You need {pfmt(amount + fee)} to send {pamt(amount)} (that includes a {pamt(fee)} fee) "
                    f"and you have {pfmt(POINTS.points(sender_id))}.")
        return f"You only have {pfmt(POINTS.points(sender_id))}."
    return None


class PayConfirmView(discord.ui.View):
    """Private 'send it?' step so a typo can't send points to the wrong person."""

    def __init__(self, sender: discord.abc.User, recipient: discord.Member, amount: int) -> None:
        super().__init__(timeout=30)
        self.sender, self.recipient, self.amount = sender, recipient, amount
        self.used = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.sender.id:
            await interaction.response.send_message("This isn't your payment 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Send", emoji="💸", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.used:
            await interaction.response.send_message("Already handled!", ephemeral=True)
            return
        self.used = True
        self.stop()
        err = _pay_error(self.sender.id, self.recipient, self.amount)      # re-check: things may have changed
        if err:
            await interaction.response.edit_message(content=err, view=None)
            return
        day = _day_info()[0]
        fee = pay_fee(self.amount)
        tx = POINTS.record_pay(self.sender.id, self.recipient.id, self.amount, day, fee)
        # every number below comes from the transaction itself, not from a second calculation
        breakdown = (f"Amount sent: **{pamt(tx['sent'])}**\n"
                     f"Amount received: **{pamt(tx['received'])}**\n"
                     f"Amount burned: **{pamt(tx['burned'])}**"
                     + (f"  *(the fee is paid by the sender on top, so {pamt(tx['deducted'])} left your balance)*" if tx["burned"] else ""))
        await interaction.response.edit_message(
            content=f"✅ Sent {pfmt(tx['sent'])} to {self.recipient.display_name}.\n{breakdown}", view=None
        )
        try:
            await interaction.followup.send(
                f"💸 {self.sender.mention} sent {pamt(tx['sent'])} to {self.recipient.mention}.\n\n{breakdown}",
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            )
        except discord.HTTPException:
            logger.warning("Couldn't announce a /pay (the points were still sent).")
        await log_event(f"💸 `/pay` <@{self.sender.id}> → <@{self.recipient.id}> **{self.amount:,}** "
                        f"(+{fee:,} fee burned, {POINTS.sent_today(self.sender.id, day)}/{PAY_DAILY_CAP} sent today)")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="Cancelled — nothing sent. 🐾", view=None)


@bot.tree.command(name="pay", description=f"Send some of your {PTS_NAME} to another member (daily limit applies).")
@app_commands.describe(user=f"Who gets the {PTS_NAME}", amount=f"How many {PTS_NAME} to send")
async def pay_slash(interaction: discord.Interaction, user: discord.Member, amount: app_commands.Range[int, 1, 1_000_000]):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    err = _pay_error(interaction.user.id, user, amount)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return
    day = _day_info()[0]
    left = PAY_DAILY_CAP - POINTS.sent_today(interaction.user.id, day)
    view = PayConfirmView(interaction.user, user, amount)
    fee = pay_fee(amount)
    cost = (f"A **{PAY_FEE_PERCENT}%** fee ({pamt(fee)}) is burned, so you pay **{pamt(amount + fee)}** and they get the full amount.\n"
            if fee else "")
    await interaction.response.send_message(
        f"💸 Send {pcompact(amount, True)} to **{user.display_name}**?\n{cost}"
        f"You have {POINTS.points(interaction.user.id):,} · you can still send {left:,} today (limit {PAY_DAILY_CAP}).",
        view=view, ephemeral=True,
    )


@bot.tree.command(name="gamblinstats", description="See your Gamblin record and the hall of fame.")
@app_commands.describe(user="Whose stats to show (defaults to you)")
async def gamblinstats_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    target = user or interaction.user
    st = POINTS.stats.get(target.id)
    embed = discord.Embed(title=f"🎲 {target.display_name}'s Gamblin record", color=discord.Color.gold())
    if not st:
        embed.description = "No Gamblin games yet — join the next one when a manager starts it!"
    else:
        fav = max(st["gm"].items(), key=lambda kv: kv[1])[0] if st.get("gm") else "—"
        embed.add_field(name="Games played", value=f"{st['s']:,}")
        embed.add_field(name="Total profit", value=f"{st['net']:+,}")
        embed.add_field(name=f"{PTS_CAP} wagered", value=f"{st['wg']:,}")
        embed.add_field(name="Biggest single win", value=f"+{st['bw']:,}")
        embed.add_field(name="Best game", value=f"+{st['bs']:,}")
        embed.add_field(name="Favourite", value=fav)

    def holder(field: str) -> str:
        best = max(POINTS.stats.items(), key=lambda kv: kv[1].get(field, 0), default=None)
        if best is None or best[1].get(field, 0) <= 0:
            return "—"
        return f"<@{best[0]}> · **{best[1][field]:,}**" if field != "bw" and field != "bs" else f"<@{best[0]}> · **+{best[1][field]:,}**"

    def loser() -> str:
        worst = min(POINTS.stats.items(), key=lambda kv: kv[1].get("net", 0), default=None)
        return "—" if worst is None or worst[1].get("net", 0) >= 0 else f"<@{worst[0]}> · **{worst[1]['net']:,}**"

    embed.add_field(
        name="🏛️ Hall of fame",
        value=(
            f"🏅 Biggest single win: {holder('bw')}\n"
            f"💎 Best single game: {holder('bs')}\n"
            f"🎲 Most games played: {holder('s')}\n"
            f"📈 Highest total profit: {holder('net')}\n"
            f"📉 Biggest total loss: {loser()}"
        ),
        inline=False,
    )
    await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="nleaderboard", description="The biggest total losses in Gamblin games (the most negative profit is first).")
async def nleaderboard_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    red = sorted(((uid, st["net"]) for uid, st in POINTS.stats.items() if st.get("net", 0) < 0), key=lambda kv: (kv[1], kv[0]))     # most negative first
    medals = ["🥀", "💸", "📉"]
    embed = discord.Embed(title="📉 Gamblin losses leaderboard", color=discord.Color.dark_red(),
                          description="Total profit from all Gamblin games. The **more negative**, the higher you are. Only players who are in the red are listed.")
    if red:
        rows = [f"{medals[i] if i < 3 else f'`#{i + 1}`'} {_named(uid)} — **{net:,}**" for i, (uid, net) in enumerate(red[:10])]
        embed.add_field(name="Top 10", value="\n".join(rows), inline=False)
    else:
        embed.add_field(name="Top 10", value="Nobody is in the red. Everybody is winning! 🎉", inline=False)
    mine = POINTS.stats.get(interaction.user.id)
    if mine and mine.get("net", 0) < 0:
        pos = next(i for i, (uid, _) in enumerate(red) if uid == interaction.user.id) + 1
        embed.set_footer(text=f"You are #{pos} with {mine['net']:,} · /gamblinstats shows your full record")
    else:
        embed.set_footer(text="You are not in the red · /gamblinstats shows your full record")
    await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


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
                "ch": int(d.get("ch") or 0), "msg": int(d.get("msg") or 0), "by": int(d.get("by") or 0)}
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
             "ch": int(d.get("ch") or 0), "msg": int(d.get("msg") or 0), "at": int(d.get("at") or 0)}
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
_CODE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")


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
        out["daily_games"] = {"day": str(b.get("day", ""))[:10], "games": games, "created": int(b.get("created") or 0)} if _DAY_RE.match(str(b.get("day", ""))) else {}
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
    if (b := block("econ", limit=5_000)) is not None:
        econ = {}
        for f, v in b.items():
            parts = str(f).split("|")
            if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10 ** 12 and (f == "since" or (parts[0] in ("a", "d") and len(parts) in (3, 4))):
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
            f"{len(ex.get('drops', {}))} drops, {len(ex.get('bonus_events', {}))} bonus events, {len((ex.get('surprise') or {}).get('givers', {}))} surprise givers, {len((ex.get('host') or {}).get('tokens', {}))} game-token records, {len(ex.get('meetings', {}))} meetings", f"{sum(len(u) for d in (lot or {}).get('tickets', {}).values() for u in d.values())} lottery tickets"]
    return "• Also: " + ", ".join(bits) + ". These are **added or overwritten** (nothing newer is deleted); the season, its history, today's game schedule and slot packs are **replaced**; economy counters only go up.\n"


def _full_backup() -> dict:
    """Everything that must survive a disaster: the points data plus the extras (codes, seasons, profiles, quests, drops, bonus events,
    the economy ledger ...) and the lottery."""
    data = POINTS.backup_data()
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
        for drop_id in EXTRAS.drops:
            if drop_id not in _drop_tasks:
                _start_drop_timer(drop_id)
        for event_id, event in EXTRAS.bonus_events.items():
            if event["end"] and event_id not in _bonus_tasks:
                _start_bonus_timer(event_id)
        _sg_ensure_task()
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



# ---------------------------------------------------------------------------
# 🗓️ DAILY GAMBLIN SCHEDULE -- N random games a day + one guaranteed game, all automatic.
#
#   DAILY_RANDOM_GAMES=3        how many random games per day (0 = none; the fixed game still happens)
#   DAILY_GAMES_START_TIME=10:50  earliest a RANDOM game may start (24h HH:MM)
#   DAILY_GAMES_END_TIME=23:45    latest a RANDOM game may start
#   DAILY_FIXED_GAME_TIME=23:00   the guaranteed game every day ("off" turns it off)
#   DAILY_GAMES_TZ=Asia/Kolkata   timezone for all of the above (default: LIMIT_RESET_TZ, i.e. IST)
#
# The schedule is generated once per day, saved to Upstash, announced in the midnight message, and
# survives restarts without being regenerated. Each game is marked started / done / missed, so none
# is announced or started twice. A game that is more than 10 minutes late (Milo was offline) is skipped.
# ---------------------------------------------------------------------------
DAILY_GAME_GAP_MIN = 25          # minimum minutes between two game START times (a game lasts roughly 10-15 minutes)
DAILY_GAME_GRACE_SECONDS = 600   # a game more than this late is skipped instead of started


def _parse_hhmm(env_name: str, default: str) -> int | None:
    raw = os.getenv(env_name, "").strip() or default
    if raw.lower() in ("off", "none", "disabled", "no") and env_name == "DAILY_FIXED_GAME_TIME":
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if m and int(m.group(1)) <= 23 and int(m.group(2)) <= 59:
        return int(m.group(1)) * 60 + int(m.group(2))
    logger.warning("Ignoring invalid %s=%r (use 24h HH:MM, e.g. %s) -- using %s.", env_name, raw, default, default)
    h, _, mi = default.partition(":")
    return int(h) * 60 + int(mi)


def _env_nonneg(name: str, default: int, maximum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return min(maximum, max(0, int(raw)))
    except ValueError:
        logger.warning("Ignoring non-numeric %s=%r (using %d)", name, raw, default)
        return default


DAILY_RANDOM_GAMES = _env_nonneg("DAILY_RANDOM_GAMES", 3, 8)
DAILY_START_MIN = _parse_hhmm("DAILY_GAMES_START_TIME", "10:50")
DAILY_END_MIN = _parse_hhmm("DAILY_GAMES_END_TIME", "23:45")
DAILY_FIXED_MIN = _parse_hhmm("DAILY_FIXED_GAME_TIME", "23:00")
if DAILY_END_MIN < DAILY_START_MIN:
    logger.warning("DAILY_GAMES_END_TIME is before DAILY_GAMES_START_TIME -- using 10:50 to 23:45.")
    DAILY_START_MIN, DAILY_END_MIN = 10 * 60 + 50, 23 * 60 + 45


def _load_games_tz():
    name = os.getenv("DAILY_GAMES_TZ", "").strip()
    if not name:
        return _LIMIT_TZ
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        logger.warning("Unknown DAILY_GAMES_TZ=%r -- using %s instead.", name, LIMIT_RESET_TZ)
        return _LIMIT_TZ


_GAMES_TZ = _load_games_tz()


def _games_day(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time(), _GAMES_TZ).strftime("%Y-%m-%d")


def _games_hhmm(ts: int) -> str:
    return datetime.fromtimestamp(ts, _GAMES_TZ).strftime("%H:%M")


def _build_daily_schedule(day: str, now: float, rng: random.Random | None = None) -> dict:
    """Pick today's games. Random games land on 5-minute marks inside the window, at least DAILY_GAME_GAP_MIN
    apart from each other and from the fixed game; the fixed game is added on top of the random count."""
    rng = rng or random
    midnight = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_GAMES_TZ)

    def ts_of(minute: int) -> int:
        return int((midnight + timedelta(minutes=minute)).timestamp())

    fixed_ts = ts_of(DAILY_FIXED_MIN) if DAILY_FIXED_MIN is not None else None
    picked: list[int] = []                                        # minutes of the random games
    candidates = [m for m in range(DAILY_START_MIN, DAILY_END_MIN + 1, 5)
                  if ts_of(m) > now + 120                          # generating late in the day: only the future is on offer
                  and (DAILY_FIXED_MIN is None or abs(m - DAILY_FIXED_MIN) >= DAILY_GAME_GAP_MIN)]
    rng.shuffle(candidates)
    for m in candidates:
        if len(picked) >= DAILY_RANDOM_GAMES:
            break
        if all(abs(m - p) >= DAILY_GAME_GAP_MIN for p in picked):
            picked.append(m)
    entries = [{"ts": ts_of(m), "fixed": False} for m in picked]
    if fixed_ts is not None and fixed_ts > now - DAILY_GAME_GRACE_SECONDS:
        entries.append({"ts": fixed_ts, "fixed": True})
    entries.sort(key=lambda e: e["ts"])
    keys, prev = list(GAMBLIN_GAMES), None
    games = []
    for e in entries:
        kind = rng.choice([k for k in keys if k != prev] or keys)       # never the same game twice in a row
        prev = kind
        games.append({"id": f"{day}:{_games_hhmm(e['ts']).replace(':', '')}", "ts": e["ts"], "kind": kind,
                      "fixed": e["fixed"], "status": "pending"})
    return {"day": day, "games": games, "created": int(now)}


def _daily_lines(only_pending: bool = False) -> list[str]:
    lines = []
    for g in sorted(EXTRAS.daily.get("games", []), key=lambda x: x["ts"]):
        if g.get("kind") not in GAMBLIN_GAMES:
            continue
        status = g.get("status", "pending")
        if only_pending and status != "pending":
            continue
        emoji, name, _ = GAMBLIN_GAMES[g["kind"]]
        mark = {"done": " · ✅ played", "missed": " · ⏭️ skipped", "started": " · ▶️ live"}.get(status, "")
        tag = " · daily game" if g.get("fixed") else ""
        lines.append(f"{emoji} **{name}** — <t:{g['ts']}:t> (<t:{g['ts']}:R>){tag}{mark}")
    return lines


def _daily_schedule_field(embed: discord.Embed) -> None:
    """Add 'Today's Gamblin games' to an announcement embed (does nothing if there's no schedule)."""
    lines = _daily_lines()
    if lines:
        embed.add_field(name="🗓️ Today's Gamblin games", value="\n".join(lines)[:1024], inline=False)


async def _post_daily_schedule_embed() -> None:
    """Post the schedule in the Gamblin channel (no ping)."""
    lines = _daily_lines()
    channel = await _gamblin_channel()
    if not lines or channel is None:
        return
    embed = discord.Embed(title="🗓️ Today's Gamblin games", description="\n".join(lines)[:4000], color=discord.Color.gold())
    embed.set_footer(text=f"Times shown in your own timezone · scheduled in {_GAMES_TZ}")

    async def send() -> None:
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    await _retry_discord(send, "the daily game schedule post")


async def _announce_next_game() -> None:
    """After a game ends: say which game is next (relative timestamp, NO @everyone)."""
    now = time.time()
    nxt = next((g for g in sorted(EXTRAS.daily.get("games", []), key=lambda x: x["ts"])
                if g.get("status") == "pending" and g["ts"] > now and g.get("kind") in GAMBLIN_GAMES), None)
    if nxt is None:
        return
    channel = await _gamblin_channel()
    if channel is None:
        return
    emoji, name, _ = GAMBLIN_GAMES[nxt["kind"]]

    async def send() -> None:
        await channel.send(f"⏭️ The next game is **{emoji} {name}**, starting <t:{nxt['ts']}:R> (<t:{nxt['ts']}:t>).",
                           allowed_mentions=discord.AllowedMentions.none())
    await _retry_discord(send, "the next-game announcement")


async def _after_daily_game(gid: str) -> None:
    g = next((x for x in EXTRAS.daily.get("games", []) if x.get("id") == gid), None)
    if g is None or g.get("status") == "done":
        return                                    # already handled: never announce the same follow-up twice
    g["status"] = "done"
    await EXTRAS.save_daily()
    await _announce_next_game()


def _daily_game_ended(session, gid: str) -> None:
    """Done-callback of a scheduled game's task (sync). Skips the follow-up when Milo itself is shutting down."""
    if getattr(session, "shutting_down", False):
        return
    try:
        task = asyncio.get_running_loop().create_task(_after_daily_game(gid))
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _run_due_daily() -> None:
    if not EXTRAS.daily.get("games"):
        return
    now = time.time()
    missed_any = False
    for g in sorted(EXTRAS.daily["games"], key=lambda x: x["ts"]):
        if g.get("status") != "pending" or g["ts"] > now:
            continue
        kind = g.get("kind")
        if kind not in GAMBLIN_GAMES or now - g["ts"] > DAILY_GAME_GRACE_SECONDS:
            g["status"] = "missed"
            await EXTRAS.save_daily()
            missed_any = True
            await log_event(f"🗓️ Daily game {GAMBLIN_GAMES.get(kind, ('', str(kind)))[1]} (<t:{g['ts']}:t>) was skipped — "
                            "Milo was offline, or another game kept the table busy for too long.")
            continue
        if GAMBLIN is not None:
            continue                                         # another game is on: wait (up to the grace time)
        g["status"] = "started"                              # mark + save BEFORE starting, so a restart can't start it twice
        await EXTRAS.save_daily()
        channel, err = await _start_gamblin(kind, bot.user.id if bot.user else 0, daily_id=g["id"])
        if err:
            g["status"] = "pending"
            await EXTRAS.save_daily()
            if not g.get("err"):
                g["err"] = True
                await log_event(f"🗓️ Daily {GAMBLIN_GAMES[kind][1]} couldn't start yet: {err} (I'll keep trying for 10 minutes).")
        break                                                # one game at a time
    if missed_any and GAMBLIN is None:
        await _announce_next_game()


async def _daily_games_loop() -> None:
    """Background task (started ONCE in setup_hook): generates the day's schedule and starts games on time."""
    await bot.wait_until_ready()
    while not (POINTS.ready and EXTRAS.ready):
        await asyncio.sleep(5)
    while True:
        try:
            await EXTRAS.ensure_daily()
            await _run_due_daily()
        except Exception:
            logger.exception("Daily games scheduler tick failed")
        await asyncio.sleep(15)


# ---------------------------------------------------------------------------
# 🌅 Midnight announcement -- "everything has reset!" in your #general
#
# At 12:00 AM (LIMIT_RESET_TZ, default IST -- the same moment the daily limits
# reset) Milo posts one embed with an @everyone ping. Off unless
# RESET_ANNOUNCE_CHANNEL_ID is set. Memory only: costs 0 Upstash commands.
# ---------------------------------------------------------------------------
_raw_reset_channel = os.getenv("RESET_ANNOUNCE_CHANNEL_ID", "").strip()
RESET_ANNOUNCE_CHANNEL_ID = int(_raw_reset_channel) if _raw_reset_channel.isdigit() else None


def _reset_announce_embed() -> discord.Embed:
    ask = "🤖 `/ask` — your daily limits are fresh again"
    if THINK_TIERS:
        ask += ": " + " · ".join(f"{t.emoji} {t.label} ×{t.user_daily}" for t in THINK_TIERS)
    lines = [
        f"🎁 `/daily` — claim your free {PTS_NAME} and keep your streak going 🔥",
        f"🎰 `/slots` — your **{_free_spins()} free spins** are back (bonus packs too)",
        "📜 `/quest` — fresh daily quests are ready (and your weekly ones are still going)",
        "🎟️ `/lottery` — a new draw is open: buy tickets, one winner takes the whole pot",
        ask,
        f"💸 `/pay` — your {pamt(PAY_DAILY_CAP)} sending limit is back",
    ]
    embed = discord.Embed(title="🌅 New day — everything has reset!", description="\n".join(lines), color=discord.Color.gold())
    winners = POINTS.jackpot_winners(_day_before(_day_info()[0]))
    if winners:
        names = " ".join(f"<@{u}>" + (f" ×{n}" if n > 1 else "") for u, n in sorted(winners.items(), key=lambda kv: (-kv[1], kv[0]))[:25])
        embed.add_field(name="💥 Yesterday's 777 winners", value=f"{names}\nCongratulations! 🎉", inline=False)
    _daily_schedule_field(embed)
    embed.set_footer(text=f"Limits reset every day at 12:00 AM ({LIMIT_RESET_TZ})")
    return embed


async def _post_reset_announcement() -> None:
    try:
        await EXTRAS.ensure_daily()                      # the new day's schedule must exist before it is announced
    except Exception:
        logger.exception("Couldn't prepare the daily Gamblin schedule")

    async def send() -> None:
        channel = bot.get_channel(RESET_ANNOUNCE_CHANNEL_ID) or await bot.fetch_channel(RESET_ANNOUNCE_CHANNEL_ID)
        await channel.send(
            content="@everyone", embed=_reset_announce_embed(),
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )
    if await _retry_discord(send, "the midnight announcement"):
        await log_event("📣 Midnight reset announcement posted.")
        if GAMBLIN_CHANNEL_ID and GAMBLIN_CHANNEL_ID not in (RESET_ANNOUNCE_CHANNEL_ID, LOTTERY_CHANNEL_ID):
            await _post_daily_schedule_embed()           # the Gamblin channel gets the schedule too (no ping)
    else:
        await log_event("⚠️ I couldn't post the midnight reset announcement — check my permissions in that channel "
                        "(or Discord was blocking this host; see the Render logs).")


async def _daily_reset_announcer() -> None:
    """Background task: posts the moment the day changes. If Milo was offline at
    midnight (a redeploy right then) that day's announcement is simply skipped."""
    await bot.wait_until_ready()
    last = _day_info()[0]
    while True:
        day, secs = _day_info()
        if day != last:
            last = day
            await _post_reset_announcement()
            continue
        await asyncio.sleep(max(0.5, min(secs, 30)))      # wakes right at midnight, not up to a minute late


# ---------------------------------------------------------------------------
# 🎟️ DAILY LOTTERY -- /lottery  (a raffle: everybody buys tickets, ONE winner takes the whole pot)
#
# Every ticket is one entry in tonight's draw (12:00 AM, LIMIT_RESET_TZ). The pot is every ticket sold
# (tickets x LOTTERY_TICKET_COST) plus anything rolled over from earlier draws. One ticket is drawn at
# random, so more tickets = better odds. To keep it a gamble, 2 or 3 EMPTY tickets are mixed into every
# draw; if one of them comes up, nobody wins and the pot rolls over to tomorrow. That chance is capped
# (LOTTERY_NOWIN_MAX_PERCENT, default 15%), so it stays rare. With fewer than LOTTERY_MIN_PLAYERS players
# there is no draw and everybody is refunded. Tickets + the pot are saved to the database; if Milo is
# offline at midnight the draw happens when it comes back. Prizes move balances only (not the leaderboard).
# ---------------------------------------------------------------------------
LOTTERY_EMPTY_TICKETS = (2, 3)                               # how many empty tickets are mixed in (picked at random per draw)
LOTTERY_NOWIN_MAX = min(50, max(0, _env_int("LOTTERY_NOWIN_MAX_PERCENT", 15))) / 100
LOTTERY_MIN_PLAYERS = max(1, _env_int("LOTTERY_MIN_PLAYERS", 2))


def _lottery_pot(day: str) -> int:
    return POINTS.tickets_sold(day) * LOTTERY_COST + POINTS.lottery["carry"]


def _lottery_nowin_chance(sold: int, ghosts: float = sum(LOTTERY_EMPTY_TICKETS) / len(LOTTERY_EMPTY_TICKETS)) -> float:
    """Chance that an EMPTY ticket comes up (so nobody wins), for a draw with `sold` real tickets."""
    return min(LOTTERY_NOWIN_MAX, ghosts / (sold + ghosts)) if sold else 0.0


def _lottery_embed(uid: int) -> discord.Embed:
    day = _day_info()[0]
    sold, players = POINTS.tickets_sold(day), len(POINTS.tickets.get(day, {}))
    mine = POINTS.ticket_count(uid, day)
    e = discord.Embed(
        title="🎟️ Daily Lottery", color=discord.Color.gold(),
        description=(
            f"Buy tickets — **one winner takes the whole pot**. More tickets, better chance.\n"
            f"The draw is every night at 12:00 AM ({LIMIT_RESET_TZ}). A ticket costs {pfmt(LOTTERY_COST)} · "
            f"up to **{LOTTERY_MAX_TICKETS}** per person per draw.\n"
            f"A few empty tickets are mixed in, so now and then nobody wins and the pot rolls over."
        ))
    e.add_field(name="💰 Pot right now", value=f"**{pfmt(_lottery_pot(day))}**" + (f"\n({pamt(POINTS.lottery['carry'])} rolled over)" if POINTS.lottery["carry"] else ""))
    if EXTRAS.event_bonus("lottery"):
        e.add_field(name="🎉 Bonus event", value=f"**+{pfmt(EXTRAS.event_bonus('lottery'))}** is added to the pot at the draw", inline=False)
    e.add_field(name="🎫 Tickets sold", value=f"**{sold:,}** from {players} player{'s' if players != 1 else ''}")
    chance = (mine / sold) * (1 - _lottery_nowin_chance(sold)) if sold else 0.0
    e.add_field(name=f"Your tickets ({mine}/{LOTTERY_MAX_TICKETS})", inline=False,
                value=(f"You hold **{mine}** — about **{chance * 100:.0f}%** to win tonight's pot." if mine else "You have none yet — grab one below!"))
    if players < LOTTERY_MIN_PLAYERS:
        e.add_field(name="Heads up", inline=False, value=f"It takes at least {LOTTERY_MIN_PLAYERS} players to run the draw. With fewer, everyone is refunded.")
    last = POINTS.lottery.get("last")
    if isinstance(last, dict) and last.get("kind"):
        if last["kind"] == "win":
            text = f"<@{last['winner']}> won **{pfmt(last['pot'])}** ({last['tickets']:,} tickets, {last['players']} players)"
        elif last["kind"] == "nowin":
            text = f"An empty ticket came up — nobody won, the pot rolled over to **{pfmt(last['carry'])}**"
        else:
            text = "Not enough players — everyone was refunded"
        e.add_field(name=f"Last draw ({last['day']})", value=text, inline=False)
    e.set_footer(text=f"Prizes never count for the leaderboard · {pamt(LOTTERY_COST)} per ticket")
    return e


def _lottery_max_qty(uid: int) -> int:
    day = _day_info()[0]
    return max(0, min(LOTTERY_MAX_TICKETS - POINTS.ticket_count(uid, day), POINTS.points(uid) // LOTTERY_COST))


def _lottery_buy_error(uid: int, qty: int = 1) -> str | None:
    if not POINTS.ready:
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/lottery`")
    if blocked:
        return blocked
    mine = POINTS.ticket_count(uid, _day_info()[0])
    if mine >= LOTTERY_MAX_TICKETS:
        return f"🎟️ You already have {LOTTERY_MAX_TICKETS} tickets for tonight's draw — good luck!"
    if mine + qty > LOTTERY_MAX_TICKETS:
        return f"🎟️ You can only hold {LOTTERY_MAX_TICKETS} tickets per draw (you have {mine})."
    if POINTS.points(uid) < LOTTERY_COST * qty:
        return f"🎟️ {qty} ticket{'s' if qty != 1 else ''} cost{'' if qty != 1 else 's'} {pfmt(LOTTERY_COST * qty)} and you have {pamt(POINTS.points(uid))}."
    return None


def _lottery_buy(uid: int, qty: int) -> None:
    """Take the money and record the tickets. Instant memory work (no awaits), saved with the next autosave."""
    day = _day_info()[0]
    for _ in range(qty):
        POINTS.buy_ticket(uid, day, (0, 0, 0), LOTTERY_COST, 0)         # a ticket is just an entry; (0,0,0) keeps the saved format


class LotteryMenuView(discord.ui.View):
    """Buy 1 / 5 / max tickets. Re-checked at click time; the panel refreshes after every buy."""

    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        room = _lottery_max_qty(owner_id)
        sizes = [q for q in (1, 5) if q <= room]
        if room >= 2 and room not in sizes:
            sizes.append(room)
        for q in sizes:
            b = discord.ui.Button(label=(f"Buy max ({q})" if q == room and q not in (1, 5) else f"Buy {q}"), emoji="🎟️",
                                  style=discord.ButtonStyle.success if q == 1 else discord.ButtonStyle.primary)
            b.callback = self._buyer(q)
            self.add_item(b)
        if not sizes:
            self.add_item(discord.ui.Button(label="No more tickets to buy", disabled=True, style=discord.ButtonStyle.secondary))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/lottery` 🐾", ephemeral=True)
            return False
        return True

    def _buyer(self, qty: int):
        async def callback(interaction: discord.Interaction) -> None:
            err = _lottery_buy_error(self.owner_id, qty)
            if err:
                await interaction.response.send_message(err, ephemeral=True)
                return
            _lottery_buy(self.owner_id, qty)
            await interaction.response.edit_message(
                content=f"✅ Bought **{qty}** ticket{'s' if qty != 1 else ''} (−{pfmt(LOTTERY_COST * qty)}). Good luck! 🍀",
                embed=_lottery_embed(self.owner_id), view=LotteryMenuView(self.owner_id))
            await _send_chores(interaction, "lottery")
        return callback


@bot.tree.command(name="lottery", description="Daily lottery — buy tickets, one winner takes the whole pot at midnight!")
async def lottery_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    await interaction.response.send_message(
        embed=_lottery_embed(interaction.user.id), view=LotteryMenuView(interaction.user.id), ephemeral=True,
    )


def _lottery_draw(day: str, rng: random.Random | None = None) -> dict | None:
    """Draw one day's raffle and pay the winner. Instant memory work.
    Returns the result, or None if there was nothing to draw (or it was already drawn)."""
    rng = rng or random
    state = POINTS.lottery
    if state["drawn"] >= day:
        return None
    tickets = {u: len(v) for u, v in POINTS.tickets.get(day, {}).items() if v}
    total = sum(tickets.values())
    if total == 0:
        POINTS.finish_lottery(day, state["carry"], None)
        return None
    carry = state["carry"]
    base = {"day": day, "tickets": total, "players": len(tickets), "winner": 0, "winner_tickets": 0, "ghosts": 0}
    if len(tickets) < LOTTERY_MIN_PLAYERS:                                 # not enough people: give everything back
        for uid, n in tickets.items():
            POINTS.add_balance(uid, n * LOTTERY_COST)
            EXTRAS.econ_add("in", "lottery", n * LOTTERY_COST)
        result = dict(base, kind="refund", pot=0, carry=carry)
    else:
        ghosts = rng.choice(LOTTERY_EMPTY_TICKETS)
        bonus = EXTRAS.event_bonus("lottery")                              # a running bonus event adds this to the pot (a refund night adds nothing)
        pot = total * LOTTERY_COST + carry + bonus
        base["bonus"] = bonus
        if rng.random() < min(LOTTERY_NOWIN_MAX, ghosts / (total + ghosts)):   # an empty ticket came up: nobody wins
            carry = pot
            result = dict(base, kind="nowin", pot=pot, carry=carry, ghosts=ghosts)
        else:
            pick = rng.randrange(total)                                    # one real ticket, every ticket equally likely
            winner = 0
            for uid, n in sorted(tickets.items()):
                if pick < n:
                    winner = uid
                    break
                pick -= n
            POINTS.add_balance(winner, pot)
            EXTRAS.econ_add("in", "lottery", pot - bonus)                   # what the pot held from tickets and roll-overs
            EXTRAS.econ_add("in", "bonus", bonus)                           # what a bonus event added tonight
            carry = LOTTERY_SEED
            result = dict(base, kind="win", pot=pot, carry=carry, winner=winner, winner_tickets=tickets[winner], ghosts=ghosts)
    POINTS.finish_lottery(day, carry, result)
    POINTS.tickets.pop(day, None)
    return result


def _lottery_result_embed(r: dict) -> discord.Embed:
    e = discord.Embed(title=f"🎟️ Lottery draw — {r['day']}", color=discord.Color.gold())
    lines = [f"{r['tickets']:,} ticket{'s' if r['tickets'] != 1 else ''} from {r['players']} player{'s' if r['players'] != 1 else ''} went into the draw."]
    if r.get("bonus"):
        lines.append(f"🎉 A bonus event added **{pfmt(r['bonus'])}** to the pot.")
    if r["kind"] == "win":
        lines.append(f"\n🏆 <@{r['winner']}> won the whole pot: **{pfmt(r['pot'])}** 🎉")
        lines.append(f"They held {r['winner_tickets']} of {r['tickets']} tickets.")
    elif r["kind"] == "nowin":
        lines.append(f"\n🫥 An **empty ticket** came up — nobody wins tonight!\nThe pot rolls over: **{pfmt(r['carry'])}** is up for grabs tomorrow.")
    else:
        lines.append(f"\nNot enough players (at least {LOTTERY_MIN_PLAYERS} needed), so everybody got their {PTS_NAME} back.")
    lines.append("\nNew tickets are on sale now — `/lottery`!")
    e.description = "\n".join(lines)
    return e


async def _post_lottery_result(r: dict) -> None:
    try:
        await EXTRAS.ensure_daily()
    except Exception:
        logger.exception("Couldn't prepare the daily Gamblin schedule")
    embed = _lottery_result_embed(r)
    _daily_schedule_field(embed)
    channel_id = LOTTERY_CHANNEL_ID or RESET_ANNOUNCE_CHANNEL_ID
    if channel_id:
        async def send() -> None:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        await _retry_discord(send, "the lottery result post")
    await log_event(f"🎟️ Lottery {r['day']}: {r['kind']} — {r['tickets']} tickets, {r['players']} players, pot {pamt(r['pot'])}"
                    + (f", winner <@{r['winner']}>" if r["kind"] == "win" else "") + f", rollover now {pamt(r['carry'])}.")


async def _lottery_settle(day: str) -> None:
    result = _lottery_draw(day)
    if result is None:
        return
    await POINTS.flush("lottery draw")          # prizes + the new pot are saved right away
    await _post_lottery_result(result)


async def _lottery_loop() -> None:
    """Background task: draws at the daily reset, and catches up on any day that was
    missed because Milo was offline at midnight."""
    await bot.wait_until_ready()
    while not POINTS.ready:
        await asyncio.sleep(5)
    today = _day_info()[0]
    for old_day in sorted(d for d in POINTS.tickets if d < today):
        await _lottery_settle(old_day)
    last = today
    while True:
        day, secs = _day_info()
        if day != last:
            ended, last = last, day
            await _lottery_settle(ended)
            continue
        await asyncio.sleep(max(0.5, min(secs, 30)))


# ---------------------------------------------------------------------------
# 🛍️ /shop -- cosmetic DESIGNS for Milo's messages (no Discord roles, so no 250-role limit)
#
# Categories (see SHOP_CATEGORIES): slots, spin-all, daily card, Gamblin win card, 777 announcement,
# inspect cards and player tags. Each design has a permanent ID in the CATALOG below.
# Designs are purely cosmetic (never odds or payouts). Everything can be previewed for free first.
# What you own + what you've equipped is saved to the database (IDs only -- the design itself always
# comes from the catalog). SHOP_PRICE_PERCENT scales the permanent prices; SHOP_DISCOUNT adds a sale;
# ?limitedshop sells catalog items for a limited time.
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 🗂️ THE CATALOG -- one list of every cosmetic Milo has, each with a permanent ID.
#
# Players' inventories, redeem codes and limited-shop listings only ever store the ID.
# The design itself (how it looks) is rendered from the code that matches the ID, so
# changing a design changes it for every owner at once. Nothing is copied per player.
#
#   cat      which part of Milo it changes (see SHOP_CATEGORIES)
#   price    base price in the permanent shop (None = not sold permanently)
#   listed   True = always in /shop. False = only sold while a ?limitedshop listing is active,
#            or never (redeem-only). Owned items stay usable forever either way.
#   season   optional label, shown in ?customid
#   emoji    optional (tags)
# ---------------------------------------------------------------------------
SHOP_CATEGORIES = {
    "slots": ("🎰", "/slots — single spin", "How your result looks when you spin once."),
    "quick": ("⚡", "/slots — spin all", "How the long result looks when you spin everything at once."),
    "daily": ("🎁", "/daily", "How your daily reward card looks."),
    "win": ("🏆", "Gamblin win card", "The card Milo posts when you have the biggest win of a Gamblin game."),
    "jackpot": ("💥", "777 announcement", "The message Milo posts when you hit 777 in /slots."),
    "inspect": ("🪪", "Inspect Cards", "A custom design for your /inspect profile card."),
    "tag": ("🎖️", "Player tags", "A badge shown after your name on /inspect and the leaderboard."),
}
_CAT_NONE_LABEL = {"slots": "Classic", "quick": "Classic", "daily": "Classic", "win": "Classic",
                   "jackpot": "Default announcement", "inspect": "Classic card", "tag": "No tag"}
_CAT_IDS_LABEL = {"daily": "Daily card designs", "slots": "Slot machine designs", "quick": "Spin-all designs",
                  "win": "Gamblin win cards", "jackpot": "777 announcement styles", "inspect": "Inspect cards",
                  "tag": "Player tags"}

CATALOG: dict[str, dict] = {
    # --- /slots single spin ---
    "slots_neon": {"cat": "slots", "name": "Neon Arcade", "price": 10_000, "listed": True, "blurb": "Electric colours and a glowing arcade cabinet."},
    "slots_royal": {"cat": "slots", "name": "Royal Casino", "price": 20_000, "listed": True, "blurb": "Gold, crowns and a framed, boxed-in machine."},
    "slots_cosmic": {"cat": "slots", "name": "Cosmic Milo", "price": 35_000, "listed": True, "blurb": "Stars, sparkles and Milo himself."},
    "slots_christmas": {"cat": "slots", "name": "Christmas Slots", "price": None, "listed": False, "season": "Christmas", "blurb": "Snowflakes, red and green, a festive machine."},
    "slots_newyear": {"cat": "slots", "name": "New Year 2027 Slots", "price": None, "listed": False, "season": "New Year", "blurb": "Gold and midnight blue with a 2027 countdown."},
    # --- /slots spin all ---
    "quick_receipt": {"cat": "quick", "name": "Receipt Roll", "price": 12_000, "listed": True, "blurb": "Your spins printed like a shop receipt."},
    "quick_score": {"cat": "quick", "name": "Scoreboard", "price": 22_000, "listed": True, "blurb": "Green and black tiles, easy to scan."},
    "quick_galaxy": {"cat": "quick", "name": "Galaxy Grid", "price": 40_000, "listed": True, "blurb": "A compact grid, wins sparkle."},
    # --- /daily ---
    "daily_sunrise": {"cat": "daily", "name": "Sunrise Card", "price": 10_000, "listed": True, "blurb": "A warm morning card with a streak bar."},
    "daily_treasure": {"cat": "daily", "name": "Treasure Chest", "price": 18_000, "listed": True, "blurb": "Open the chest, tick off the week."},
    "daily_gift": {"cat": "daily", "name": "Milo's Gift Box", "price": 30_000, "listed": True, "blurb": "A clean gift card with Milo on it."},
    "daily_christmas": {"cat": "daily", "name": "Christmas Morning", "price": None, "listed": False, "season": "Christmas", "blurb": "A gift under the tree, in festive red."},
    "daily_newyear": {"cat": "daily", "name": "Happy New Year 2027", "price": None, "listed": False, "season": "New Year", "blurb": "A celebratory 2027 card in gold."},
    "quick_christmas": {"cat": "quick", "name": "Wrapping Paper", "price": None, "listed": False, "season": "Christmas", "blurb": "Every spin gift-wrapped, with a snowflake on every win."},
    # --- Gamblin win card ---
    "win_champion": {"cat": "win", "name": "Champion Banner", "price": 15_000, "listed": True, "blurb": "A golden banner for the winner."},
    "win_fireworks": {"cat": "win", "name": "Fireworks", "price": 30_000, "listed": True, "blurb": "Light up the whole channel."},
    "win_legend": {"cat": "win", "name": "Hall of Legends", "price": 50_000, "listed": True, "blurb": "Your stats and records, in gold."},
    "win_christmas": {"cat": "win", "name": "Santa's Sleigh", "price": None, "listed": False, "season": "Christmas", "blurb": "The sleigh stops right at the winner's door."},
    # --- 777 announcement styles ---
    "jp777_neon": {"cat": "jackpot", "name": "Neon Overload", "price": 12_000, "listed": True, "blurb": "The arcade lights up for your 777."},
    "jp777_vault": {"cat": "jackpot", "name": "Vault Cracker", "price": 18_000, "listed": True, "blurb": "You cracked the vault. Steel and gold."},
    "jp777_royal": {"cat": "jackpot", "name": "Royal Decree", "price": 25_000, "listed": True, "blurb": "The House issues a formal decree."},
    "jp777_cosmic": {"cat": "jackpot", "name": "Supernova", "price": 40_000, "listed": True, "blurb": "Milo watches a star explode for you."},
    "jp777_christmas": {"cat": "jackpot", "name": "Ho Ho 777", "price": None, "listed": False, "season": "Christmas", "blurb": "The best present under the tree is a triple seven."},
    # --- /inspect cards (these used to be the five profile titles; the old title_* ids are aliases, see _ITEM_ALIASES) ---
    "card_lucky_paw": {"cat": "inspect", "name": "Lucky Paw", "price": 2_500, "listed": True, "blurb": "Clover green, a lucky-charm header and tidy stat lines."},
    "card_night_owl": {"cat": "inspect", "name": "Night Owl", "price": 5_000, "listed": True, "blurb": "Midnight indigo with moon and stars."},
    "card_high_roller": {"cat": "inspect", "name": "High Roller", "price": 8_000, "listed": True, "blurb": "A casino ledger: red felt, monospaced numbers."},
    "card_yarn_tycoon": {"cat": "inspect", "name": "Yarn Tycoon", "price": 15_000, "listed": True, "blurb": "A gold balance sheet with a big portrait."},
    "card_jackpot_hunter": {"cat": "inspect", "name": "Jackpot Hunter", "price": 20_000, "listed": True, "blurb": "A neon 777 scoreboard for jackpot chasers."},
    "card_christmas": {"cat": "inspect", "name": "Winter Wonderland", "price": None, "listed": False, "season": "Christmas", "blurb": "Snow, red and green, and a Christmas tree on top."},
    # --- player tags (redeem-only; ?newplayertag makes one-off custom tags, see custom_tag_id) ---
    "tag_zealous": {"cat": "tag", "name": "Zealous", "price": None, "listed": False, "emoji": "❤️‍🔥", "blurb": "A fiery badge for the truly devoted."},
    # --- player tags (sold; deliberately very expensive) ---
    "tag_luxurious": {"cat": "tag", "name": "Luxurious", "price": 100_000, "listed": True, "emoji": "💎", "blurb": "For players who only buy the finest."},
    "tag_majestic": {"cat": "tag", "name": "Majestic", "price": 175_000, "listed": True, "emoji": "👑", "blurb": "Bow down. The crown is yours."},
    "tag_immortal": {"cat": "tag", "name": "Immortal", "price": 250_000, "listed": True, "emoji": "🌌", "blurb": "The rarest badge Milo sells."},
}
# Alternative spellings that point at the same catalog entry (so nobody has two definitions of one thing).
_ITEM_ALIASES = {"title_zealous": "tag_zealous",
                 # the old profile titles became Inspect Cards (same names and prices, owners keep them)
                 "title_lucky_paw": "card_lucky_paw", "title_night_owl": "card_night_owl", "title_high_roller": "card_high_roller",
                 "title_yarn_tycoon": "card_yarn_tycoon", "title_jackpot_hunter": "card_jackpot_hunter"}
# Retired content. Never defined again; anything pointing at it is quietly dropped on load.
_RETIRED_ITEM_IDS = {"halloween2026daily", "hallweenspinslot", "daily_halloween", "slots_halloween"}


def resolve_item_id(raw: str) -> str | None:
    raw = (raw or "").strip().lower()
    raw = _ITEM_ALIASES.get(raw, raw)
    return raw if raw in CATALOG else None


def item_name(item_id: str) -> str:
    it = CATALOG.get(item_id)
    if it is None:
        return item_id
    return f"{it['emoji']} {it['name']}" if it.get("emoji") else it["name"]


def item_label(item_id: str) -> str:
    """'Neon Arcade (slot machine design)' style label for messages."""
    it = CATALOG.get(item_id)
    if it is None:
        return item_id
    return f"{item_name(item_id)} — {SHOP_CATEGORIES[it['cat']][1]}"


SHOP_PRICE_PERCENT = _env_int("SHOP_PRICE_PERCENT", 100)


# ---- discounts (SHOP_DISCOUNT="5, Happy New Year", SHOP_DISCOUNT_IDS=0 or id,id,id) ----
def _parse_shop_discount() -> tuple[int, str]:
    raw = os.getenv("SHOP_DISCOUNT", "").strip()
    if not raw:
        return 0, ""
    num, _, reason = raw.partition(",")
    num = num.strip().rstrip("%").strip()
    try:
        pct = int(num)
    except ValueError:
        logger.warning("Ignoring SHOP_DISCOUNT=%r (the first part must be a whole number, e.g. '5, Happy New Year').", raw)
        return 0, ""
    if not 1 <= pct <= 95:
        logger.warning("Ignoring SHOP_DISCOUNT=%r (the percentage must be 1-95).", raw)
        return 0, ""
    return pct, " ".join(reason.split())[:60] or "Discount"


def _parse_discount_ids() -> set[str] | None:
    """None = every eligible item. Otherwise the set of item ids that get the discount."""
    raw = os.getenv("SHOP_DISCOUNT_IDS", "0").strip() or "0"
    toks = [t.strip().lower() for t in re.split(r"[,\s]+", raw) if t.strip()]
    toks = [t for t in toks if t != "0"]
    if not toks:
        return None
    ids: set[str] = set()
    for t in toks:
        rid = resolve_item_id(t)
        if rid is None:
            logger.warning("SHOP_DISCOUNT_IDS: unknown item id %r (ignored).", t)
        else:
            ids.add(rid)
    if not ids:
        logger.warning("SHOP_DISCOUNT_IDS has no valid item ids, so the discount applies to nothing.")
    return ids


SHOP_DISCOUNT_PCT, SHOP_DISCOUNT_REASON = _parse_shop_discount()
SHOP_DISCOUNT_ITEMS = _parse_discount_ids()


def shop_base_price(item_id: str) -> int | None:
    """What the item costs before any discount, or None if it can't be bought right now."""
    it = CATALOG.get(item_id)
    if it is None:
        return None
    if it.get("listed") and it.get("price"):
        return max(1, it["price"] * SHOP_PRICE_PERCENT // 100)
    lst = EXTRAS.limited.get(item_id)
    if lst and lst["start"] <= time.time() < lst["end"]:
        return max(1, int(lst["price"]))
    return None


def shop_available(item_id: str) -> bool:
    return shop_base_price(item_id) is not None


def shop_price_info(item_id: str) -> tuple[int, int, str | None]:
    """(original price, price to pay, discount label or None). The ONE place a price is worked out."""
    orig = shop_base_price(item_id)
    if orig is None:
        raise KeyError(item_id)
    if SHOP_DISCOUNT_PCT and (SHOP_DISCOUNT_ITEMS is None or item_id in SHOP_DISCOUNT_ITEMS):
        final = max(1, -(-orig * (100 - SHOP_DISCOUNT_PCT) // 100))      # rounded UP, so the cut never exceeds the stated %
        if final < orig:
            return orig, final, f"{SHOP_DISCOUNT_PCT}% {SHOP_DISCOUNT_REASON}"
    return orig, orig, None


def shop_price(item_id: str) -> int:
    return shop_price_info(item_id)[1]


# ---- custom player tags (?newplayertag) -----------------------------------------------------
# A custom tag is NOT stored in a global list. Its text lives inside the shop record of each player who owns it
# (st["ct"] = {id: text}), so it is saved and backed up together with them, and when the last owner loses it
# nothing is left in the database. The id is a hash of the text, so giving the same text to a second person
# reuses the same id (that is how "only person having this tag" is known). The catalog entry is rebuilt from
# the owners' records when Milo starts.
CUSTOM_TAG_MAX = 40


def clean_tag_label(text: str) -> str | None:
    """Tidy a custom tag text: one line, single spaces, 2..CUSTOM_TAG_MAX characters. None if unusable."""
    t = " ".join((text or "").split())
    t = discord.utils.escape_mentions(t)
    return t if 2 <= len(t) <= CUSTOM_TAG_MAX else None


def custom_tag_id(label: str) -> str:
    return "ctag_" + hashlib.sha1(label.casefold().encode("utf-8")).hexdigest()[:10]


def _register_custom_tag(item_id: str, label: str) -> None:
    if item_id not in CATALOG:
        CATALOG[item_id] = {"cat": "tag", "name": label, "price": None, "listed": False, "custom": True,
                            "blurb": "A custom tag made just for you."}


def _clean_shop_state(raw) -> dict | None:
    """Keep only things we know about (so an old or odd saved value can't break anything).
    Also moves the old profile titles over to the Inspect Cards that replaced them."""
    if not isinstance(raw, dict):
        return None
    ct: dict[str, str] = {}
    if isinstance(raw.get("ct"), dict):
        for cid, label in raw["ct"].items():
            clean = clean_tag_label(label) if isinstance(label, str) else None
            if isinstance(cid, str) and clean and cid == custom_tag_id(clean):
                ct[cid] = clean
    def known(i) -> bool:
        return isinstance(i, str) and (i in CATALOG or i in ct)
    own = sorted({_ITEM_ALIASES.get(i, i) for i in raw.get("own", []) if isinstance(i, str)}) if isinstance(raw.get("own"), list) else []
    own = [i for i in own if known(i)]
    eq_raw = raw.get("eq", {}) if isinstance(raw.get("eq"), dict) else {}
    eq: dict[str, str] = {}
    for c, i in eq_raw.items():
        c, i = ("inspect" if c == "title" else c), _ITEM_ALIASES.get(i, i)
        cat = CATALOG[i]["cat"] if i in CATALOG else ("tag" if i in ct else None)
        if i in own and cat == c:
            eq[c] = i
    if not own:
        return None
    out = {"own": own, "eq": eq}
    ct = {i: t for i, t in ct.items() if i in own}
    if ct:
        out["ct"] = ct
    return out


def _register_state_tags(st: dict) -> None:
    """Make the catalog know the custom tags inside a (cleaned) shop record."""
    for cid, label in (st.get("ct") or {}).items():
        _register_custom_tag(cid, label)


def style_of(uid: int, cat: str) -> str:
    """The design id this person has equipped for a category ('classic' if none or not owned)."""
    st = POINTS.shop.get(uid)
    if not st:
        return "classic"
    item = st.get("eq", {}).get(cat)
    return item if item in CATALOG and item in st.get("own", []) and CATALOG[item]["cat"] == cat else "classic"


def _rgb(r: int, g: int, b: int) -> discord.Color:
    return discord.Color.from_rgb(r, g, b)


def _milo_emoji_url() -> str | None:
    """The picture behind MILO_EMOJI, so Milo himself can appear in a design (not just as text)."""
    m = re.search(r"<(a?):\w+:(\d+)>", MILO_EMOJI)
    if not m:
        return None
    return f"https://cdn.discordapp.com/emojis/{m.group(2)}.{'gif' if m.group(1) else 'png'}?size=128"


def _tag_of(uid: int) -> str | None:
    t = style_of(uid, "tag")
    return f"{CATALOG[t].get('emoji', '')} {CATALOG[t]['name']}".strip() if t != "classic" else None


def _blackout() -> bool:
    """True while a find-the-giver ?surprise is running. Nobody's balance may be shown to others then (see "🎅 SURPRISE")."""
    return EXTRAS.surprise_blackout()


SURPRISE_HIDDEN = "🙈 hidden for now"


def _bal_show(uid: int) -> str:
    """A balance number for a public message ('1,234'), or a hidden marker during a surprise."""
    return "🙈" if _blackout() else f"{POINTS.points(uid):,}"


def _bal_pamt(uid: int) -> str:
    return SURPRISE_HIDDEN if _blackout() else pamt(POINTS.points(uid))


def _named(uid: int) -> str:
    """The person's mention, followed by their equipped player tag: '@name · 💎 Luxurious'. Used on every leaderboard."""
    tag = _tag_of(uid)
    return f"<@{uid}> · {tag}" if tag else f"<@{uid}>"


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
            elif field_name == "since" or (parts[0] in ("a", "d") and len(parts) in (3, 4)):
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
            await self._save_quest(uid)
        if len(rec.get("wc") or []) >= HOST_TOKEN_QUEST_NEED and await self.tok_quest_bonus(uid):       # claimed enough weekly quests: one more token
            lines.append(f"{HOST_TOKEN_EMOJI} **+1 {HOST_TOKEN_NAME}** — host your own game with `/host`!")
        return total, lines

    async def _load_bonus_events(self, store) -> None:
        res = await store._cmd("HGETALL", EXTRA_KEY_BONUS)
        events: dict[str, dict] = {}
        for event_id, raw in _flat_pairs(res):
            try:
                d = json.loads(raw)
                b = {k: int(v) for k, v in d["b"].items() if k in BONUS_KINDS and int(v) > 0}
                if b:
                    events[str(event_id)] = {"n": str(d.get("n") or "Bonus event")[:40], "b": b, "end": int(d.get("end") or 0), "g": int(d.get("g") or 0),
                                             "ch": int(d.get("ch") or 0), "msg": int(d.get("msg") or 0), "by": int(d.get("by") or 0)}
            except (KeyError, TypeError, ValueError, AttributeError):
                logger.warning("Ignoring an unreadable bonus event %r in the database", event_id)
        self.bonus_events.update(events)

    # ---- bonus events (see "🎉 BONUS EVENTS" below) ----------------------------------------------
    def event_bonus(self, kind: str) -> int:
        """The extra amount of one kind (daily / slots / lottery) that running events add right now (an expired event adds nothing)."""
        now = time.time()
        return sum(e["b"].get(kind, 0) for e in self.bonus_events.values() if e["end"] == 0 or e["end"] > now)

    def event_names(self, kind: str) -> list[str]:
        now = time.time()
        return [e["n"] for e in self.bonus_events.values() if e["b"].get(kind) and (e["end"] == 0 or e["end"] > now)]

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
            self.daily = _build_daily_schedule(today, time.time())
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
    free, paid = EXTRAS.tok_counts(uid)
    e.add_field(name="🧰 Misc", inline=False, value=f"{HOST_TOKEN_EMOJI} {HOST_TOKEN_NAME} — host your own Gamblin game · {pamt(HOST_TOKEN_PRICE)}\nYou have {free} free + {paid} bought")
    e.set_footer(text="Designs are cosmetic only — they never change odds or payouts.")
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
        misc = discord.ui.Button(label="Misc", emoji="🧰", style=discord.ButtonStyle.primary)
        misc.callback = self._misc
        self.add_item(misc)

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
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    await interaction.response.send_message(embed=_shop_home_embed(interaction.user.id), view=ShopHomeView(interaction.user.id), ephemeral=True)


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
}
ECON_OUT: dict[str, str] = {
    "shop": "🛍️ Shop", "packs": "🎰 Bonus spin packs", "fees": "💸 /pay fees (burned)", "insurance": "🛟 Streak insurance",
    "lottery": "🎟️ Lottery tickets", "gamblin": "🎲 Gamblin losses", "manager": "🛠️ Manager removals", "slots": "🎰 Paid spin costs",
}
ECON_KEEP_DAYS = 15                                    # per-day ledger entries older than this are deleted

QUEST_REWARD_PERCENT = _env_int("QUEST_REWARD_PERCENT", 100)   # scales EVERY quest reward and bonus (50 = half, 200 = double)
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
                      description=f"Finish quests, then press **Claim** to collect the {PTS_NAME}. Progress counts automatically.")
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
    await interaction.response.send_message(embed=_quest_embed(interaction.user.id), view=QuestView(interaction.user.id), ephemeral=True)


# ---------------------------------------------------------------------------
# 🎁 PRESENT DROP: a manager-started, time-limited event. Everyone can grab the same gift once, as many people as
# want, until the time is up; then the button is disabled automatically. One mechanism for every occasion: the
# theme only changes the emoji, title and colour (Christmas, New Year, birthday ...).
# ---------------------------------------------------------------------------
PRESENT_MAX_AMOUNT = _env_int("PRESENT_MAX_AMOUNT", 100_000)       # most points one person can get from one drop (a typo guard)
PRESENT_MAX_MINUTES = _env_int("PRESENT_MAX_MINUTES", 120)         # longest a drop can run
PRESENT_MAX_ACTIVE = 3                                              # drops running at the same time
PD_PREFIX = "pd:"
PRESENT_THEMES: dict[str, tuple[str, str, str, int]] = {            # key -> (emoji, title, button text, side colour)
    "gift": ("🎁", "Present Drop", "Claim my present", 0xF1C40F),
    "christmas": ("🎄", "Christmas Present Drop", "Open my Christmas present", 0x2ECC71),
    "newyear": ("🎆", "New Year Present Drop", "Grab my New Year gift", 0x9B59B6),
    "birthday": ("🎂", "Birthday Present Drop", "Claim my birthday gift", 0xE91E63),
    "halloween": ("🎃", "Halloween Treat Drop", "Grab my treat", 0xE67E22),
    "valentine": ("💝", "Valentine's Drop", "Claim my gift", 0xFF5C8A),
    "easter": ("🐣", "Easter Egg Drop", "Grab my egg", 0x1ABC9C),
    "party": ("🎉", "Party Drop", "Join the party", 0x3498DB),
}
_drop_tasks: dict[str, asyncio.Task] = {}


# ---------------------------------------------------------------------------
# 🎉 BONUS EVENTS: a manager starts extra rewards (and stops them, or lets a timer stop them). One common mechanism
# for every occasion: an event is a name + a set of bonuses + an optional end time. To add a NEW kind of bonus,
# add it to BONUS_KINDS and call EXTRAS.event_bonus("<kind>") wherever it should apply.
# ---------------------------------------------------------------------------
BONUS_KINDS: dict[str, tuple[str, str, int]] = {       # kind -> (emoji, what it adds, the most one event may add)
    "daily": ("🎁", "on every /daily", 10_000),
    "slots": ("🎰", "free /slots spins a day", 500),
    "lottery": ("🎟️", "added to every lottery pot", 100_000),
}
BONUS_MAX_ACTIVE = 3
BONUS_MAX_DAYS = 30
_bonus_tasks: dict[str, asyncio.Task] = {}


def _bonus_lines(event: dict) -> list[str]:
    out = []
    for kind, n in event["b"].items():
        emoji, what, _ = BONUS_KINDS[kind]
        out.append(f"{emoji} **+{n:,}** {what}" if kind == "slots" else f"{emoji} **+{pfmt(n)}** {what}")
    return out


def _bonus_embed(event: dict, ended: bool = False) -> discord.Embed:
    if ended:
        return discord.Embed(title=f"🎉 {event['n']} — ended", color=discord.Color.light_grey(),
                             description="The bonuses are over. Thanks for playing! 🐾\n" + "\n".join(_bonus_lines(event)))
    when = f"Ends <t:{event['end']}:R> (<t:{event['end']}:f>)" if event["end"] else "Until a manager stops it"
    e = discord.Embed(title=f"🎉 {event['n']}", color=discord.Color.gold(),
                      description="Extra rewards are **on**. They apply automatically, nothing to claim!\n\n" + "\n".join(_bonus_lines(event)) + f"\n\n⏰ {when}")
    e.set_footer(text="Bonus event")
    return e


async def _end_bonus(event_id: str) -> dict | None:
    """Stop an event for good: the bonuses stop applying, its message says it ended and it is wiped from the database."""
    _bonus_tasks.pop(event_id, None)
    done = await EXTRAS.bonus_finish(event_id)
    if done is None:
        return None
    if done["msg"]:
        msg = await _drop_message({"ch": done["ch"], "msg": done["msg"]})
        if msg is not None:
            try:
                await msg.edit(content=None, embed=_bonus_embed(done, ended=True))
            except discord.HTTPException:
                logger.warning("Couldn't update the ended bonus message %s", done["msg"])
    await log_event(f"🎉 Bonus event `{event_id}` ({done['n']}) ended.")
    return done


async def _bonus_timer(event_id: str) -> None:
    try:
        event = EXTRAS.bonus_events.get(event_id)
        if event is not None and event["end"]:
            await asyncio.sleep(max(0, event["end"] - time.time()))
        await _end_bonus(event_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Bonus event timer %s failed", event_id)


def _start_bonus_timer(event_id: str) -> None:
    task = asyncio.create_task(_bonus_timer(event_id))
    _bonus_tasks[event_id] = task
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _bonus_resume() -> None:
    """After a restart: carry on every timed event (and close the ones that ran out while Milo was off)."""
    await bot.wait_until_ready()
    while not EXTRAS.ready:
        await asyncio.sleep(2)
    for event_id, event in list(EXTRAS.bonus_events.items()):
        if event["end"] and event_id not in _bonus_tasks:
            _start_bonus_timer(event_id)


def _free_spins() -> int:
    """Free /slots spins per person today: the normal number plus any running bonus event."""
    return SLOTS_FREE_SPINS + EXTRAS.event_bonus("slots")


def _daily_reward_now(streak: int) -> int:
    """What /daily pays right now: the normal reward plus any running bonus event."""
    return _daily_reward(streak) + EXTRAS.event_bonus("daily")


def _drop_embed(drop: dict, closed: bool = False, count: int = 0) -> discord.Embed:
    emoji, title, _, color = PRESENT_THEMES.get(drop["theme"], PRESENT_THEMES["gift"])
    text = (drop["text"] + "\n\n") if drop["text"] else ""
    if closed:
        e = discord.Embed(title=f"{emoji} {title} — closed", color=discord.Color.light_grey(),
                          description=f"{text}**{count}** {'person' if count == 1 else 'people'} grabbed **{pfmt(drop['amt'])}** each — "
                                      f"**{pfmt(drop['amt'] * count)}** given out in total. See you at the next one! 🐾")
        return e
    e = discord.Embed(title=f"{emoji} {title}", color=discord.Color(color),
                      description=f"{text}Everybody can grab **{pfmt(drop['amt'])}** — one each, no matter how many of you there are!\n"
                                  f"⏰ Ends <t:{drop['end']}:R> (<t:{drop['end']}:t>)")
    e.set_footer(text="Press the button below · one claim per person")
    return e


def _drop_view(drop_id: str, theme: str, seconds: int, disabled: bool = False) -> discord.ui.View:
    emoji, _, label, _ = PRESENT_THEMES.get(theme, PRESENT_THEMES["gift"])
    view = discord.ui.View(timeout=max(60, seconds + 120))              # no callbacks: the raw on_interaction listener handles it
    view.add_item(discord.ui.Button(label="Closed" if disabled else label, emoji=emoji, custom_id=PD_PREFIX + drop_id,
                                    style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.success, disabled=disabled))
    return view


async def _drop_message(drop: dict) -> discord.Message | None:
    try:
        channel = bot.get_channel(drop["ch"]) or await bot.fetch_channel(drop["ch"])
        return await channel.fetch_message(drop["msg"])
    except Exception:                      # the drop must still close even if its message can't be reached (deleted, no access ...)
        logger.warning("Couldn't reach the message of Present Drop %s", drop.get("msg"))
        return None


async def _end_drop(drop_id: str) -> dict | None:
    """Close a drop (timer ran out, or a manager ended it): no more claims, the button gets disabled, the result is shown."""
    _drop_tasks.pop(drop_id, None)
    done = await EXTRAS.drop_finish(drop_id)
    if done is None:
        return None
    msg = await _drop_message(done)
    if msg is not None:
        try:
            await msg.edit(content=None, embed=_drop_embed(done, closed=True, count=done["count"]), view=_drop_view(drop_id, done["theme"], 0, disabled=True))
        except discord.HTTPException:
            logger.warning("Couldn't update the closed Present Drop message %s", done["msg"])
    await log_event(f"🎁 Present Drop `{drop_id}` closed: {done['count']} claimed {done['amt']:,} each ({done['amt'] * done['count']:,} total).")
    return done


async def _drop_timer(drop_id: str) -> None:
    try:
        drop = EXTRAS.drops.get(drop_id)
        if drop is not None:
            await asyncio.sleep(max(0, drop["end"] - time.time()))
        await _end_drop(drop_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Present Drop timer %s failed", drop_id)


def _start_drop_timer(drop_id: str) -> None:
    task = asyncio.create_task(_drop_timer(drop_id))
    _drop_tasks[drop_id] = task
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _drops_resume() -> None:
    """After a restart: wait for the database, then carry on every drop that was running (or close the ones that ran out)."""
    await bot.wait_until_ready()
    while not EXTRAS.ready:
        await asyncio.sleep(2)
    for drop_id in list(EXTRAS.drops):
        if drop_id not in _drop_tasks:
            _start_drop_timer(drop_id)


async def handle_pd_click(interaction: discord.Interaction, custom_id: str) -> None:
    async def say(text: str) -> None:
        await interaction.response.send_message(text, ephemeral=True)

    if not is_allowed_guild(interaction.guild_id):
        await say("This bot is not configured for this server.")
        return
    if not (POINTS.ready and EXTRAS.ready):
        await say(_POINTS_UNAVAILABLE)
        return
    uid = interaction.user.id
    blocked = frozen_block(uid)
    if blocked:
        await say(blocked)
        return
    status, drop = await EXTRAS.drop_claim(custom_id[len(PD_PREFIX):], uid)
    if status == "ok":
        await say(f"{PRESENT_THEMES.get(drop['theme'], PRESENT_THEMES['gift'])[0]} You grabbed **+{pfmt(drop['amt'])}**! Balance: {pamt(POINTS.points(uid))} 🐾")
    elif status == "used":
        await say("You already grabbed this one! 🐾")
    elif status == "over":
        await say("⏰ This drop is over. Catch the next one! 🐾")
    else:
        await say("I couldn't record that just now. Please try again in a moment.")


# ---------------------------------------------------------------------------
# 📊 ?economy (where the points come from and go) and 🩺 ?status (is Milo healthy?)
# ---------------------------------------------------------------------------
def _economy_embed() -> discord.Embed:
    today = _day_info()[0]
    days7 = [_days_ago(today, i) for i in range(7)]
    balances = [b for b in POINTS.balance.values() if b > 0]
    total = sum(balances)
    e = discord.Embed(title="📊 Economy report", color=discord.Color.teal())
    since = EXTRAS.econ.get("since")
    top = max(balances) if balances else 0
    e.description = (f"**{pfmt(total)}** in circulation across **{len(balances):,}** players"
                     + (f" · average **{total // len(balances):,}** · the richest holds **{top * 100 // total}%**" if total else "")
                     + f"\n🎟️ **{pfmt(POINTS.lottery.get('carry', 0))}** is held in the lottery pot (not in circulation)\n"
                     + (f"Flows are tracked since <t:{since}:D> — before that nothing was counted." if since else "No flows tracked yet. Play a little and run this again."))
    sums: dict[str, dict[str, tuple[int, int, int]]] = {}
    for flow, cats in (("in", ECON_IN), ("out", ECON_OUT)):
        rows, tot_all, tot_7, tot_today = [], 0, 0, 0
        for cat, label in cats.items():
            a, w, t = EXTRAS.econ_sum(flow, cat), EXTRAS.econ_sum(flow, cat, days7), EXTRAS.econ_sum(flow, cat, [today])
            tot_all, tot_7, tot_today = tot_all + a, tot_7 + w, tot_today + t
            if a:
                rows.append((a, f"{label} — {a:,} · 7d {w:,} · today {t:,}"))
        rows.sort(reverse=True)
        sums[flow] = {"total": (tot_all, tot_7, tot_today)}
        title = "📥 Created (where points came from)" if flow == "in" else "📤 Removed (where points went)"
        e.add_field(name=title, value=("\n".join(r for _, r in rows) + f"\n**Total — {tot_all:,} · 7d {tot_7:,} · today {tot_today:,}**") if rows else "Nothing yet", inline=False)
    (in_all, in_7, in_t), (out_all, out_7, out_t) = sums["in"]["total"], sums["out"]["total"]
    e.add_field(name="⚖️ Net (created − removed)", value=f"All tracked time **{in_all - out_all:+,}** · last 7 days **{in_7 - out_7:+,}** · today **{in_t - out_t:+,}**\n"
                "_Gambling and the lottery move points around, so only part of this is new money._", inline=False)
    first_day = _days_ago(today, 6)
    active = sum(1 for v in POINTS.daily.values() if v.partition(":")[0] >= first_day)
    if active and in_7:
        made, kept = in_7 / 7 / active, (in_7 - out_7) / 7 / active
        lines = [f"👥 **{active}** active players (claimed `/daily` in the last 7 days)",
                 f"Each creates about **{made:,.0f}** a day and keeps about **{kept:,.0f}** a day on average (last 7 days)."]
        prices = sorted({shop_price(i) for i, v in CATALOG.items() if v.get("listed") and v.get("price")})
        if prices and kept > 0:
            picks = [prices[0], prices[len(prices) // 2], prices[-1]]
            lines.append("Shop price check (days of average saving): " + " · ".join(f"{pfmt(pr)} ≈ **{pr / kept:,.0f}** days" for pr in picks))
        elif prices:
            lines.append("The average player isn't saving anything right now, so shop prices look very far away.")
        e.add_field(name="🧮 Is the shop priced right?", value="\n".join(lines)[:1020], inline=False)
    return e


async def _status_embed() -> discord.Embed:
    e = discord.Embed(title=f"🩺 Milo status — {BOT_VERSION}", color=discord.Color.green())
    e.description = f"Up for **{_format_wait(time.time() - START_TIME)}** (since <t:{int(START_TIME)}:f>) · Python {sys.version.split()[0]} · discord.py {discord.__version__}"
    store = POINTS.store
    if store is None:
        db = "⚠️ **Not configured** — everything is memory only and is lost on a restart"
    else:
        started = time.perf_counter()
        try:
            await store._cmd("PING")
            db = f"✅ Upstash answered in **{(time.perf_counter() - started) * 1000:,.0f} ms**"
        except Exception as exc:
            db = f"❌ Upstash is **not reachable**: {str(exc)[:120]}"
    e.add_field(name="💾 Database", value=db, inline=False)
    saved = f"<t:{int(POINTS.last_saved)}:R>" if POINTS.last_saved else "not yet since this start"
    pending = POINTS.unsaved_users()
    extras_pending = len(EXTRAS._dirty) + len(EXTRAS._econ_pending) + len(EXTRAS._quest_dirty)
    e.add_field(name="🔄 Saving", value=(f"Points loaded: {'✅' if POINTS.ready else '❌ not yet'} · Extras loaded: {'✅' if EXTRAS.ready else '❌ not yet'}\n"
                                         f"Last save: {saved}" + (f" · last error: `{str(POINTS.last_error)[:100]}`" if POINTS.last_error else "") + "\n"
                                         f"Unsaved: **{len(pending)}** people, **{extras_pending}** other changes (saved every {POINTS_SAVE_SECONDS // 60} min; `?updateDB` saves now)"), inline=False)
    sched = [g for g in EXTRAS.daily.get("games", []) if g.get("status") == "pending"] if EXTRAS.daily.get("day") == _day_info()[0] else []
    e.add_field(name="🎮 Running now", value=(f"Gamblin: **{GAMBLIN.NAME if GAMBLIN else 'nothing'}** · scheduled games left today: **{len(sched)}**\n"
                                              f"Present Drops: **{len(EXTRAS.drops)}** · bonus events: **{len(EXTRAS.bonus_events)}** · lottery tickets today: **{POINTS.tickets_sold(_day_info()[0])}**\n"
                                              f"Players: **{len(POINTS.balance):,}** · frozen: **{len(POINTS.frozen)}** · redeem codes: **{len(EXTRAS.all_codes())}** · limited shop items: **{len(EXTRAS.limited)}**"), inline=False)
    def flag(ok: bool, name: str) -> str:
        return f"{'✅' if ok else '⚠️'} {name}"
    e.add_field(name="⚙️ Settings", value=" · ".join([flag(bool(ALLOWED_GUILD_ID), "ALLOWED_GUILD_ID"), flag(bool(MANAGER_ROLE_ID), "MANAGER_ROLE_ID"), flag(bool(LOG_CHANNEL_ID), "LOG_CHANNEL_ID"),
                                                       flag(bool(GAMBLIN_CHANNEL_ID), "GAMBLIN_CHANNEL_ID"), flag(bool(RESET_ANNOUNCE_CHANNEL_ID), "RESET_ANNOUNCE_CHANNEL_ID"),
                                                       flag(bool(GROQ_API_KEY), "GROQ_API_KEY (/ask)")]), inline=False)
    return e


# ---------------------------------------------------------------------------
# 🎒 /inventory: everything you own, and equip it without going through the shop
# ---------------------------------------------------------------------------
def _owned_in(uid: int, cat: str) -> list[str]:
    own = set(POINTS.shop_state(uid)["own"])
    return [i for i, v in CATALOG.items() if v["cat"] == cat and i in own]          # catalog order


def _inventory_embed(uid: int, cat: str | None = None) -> discord.Embed:
    e = discord.Embed(title="🎒 Your inventory", color=discord.Color.teal(),
                      description="Everything you own. Pick a category, choose an item and press **Equip** — no shop needed.\n"
                                  "Want more? `/shop` · Parts of your profile: `/customize`")
    for c, (emoji, label, _) in SHOP_CATEGORIES.items():
        eq = style_of(uid, c)
        owned = _owned_in(uid, c)
        names = ", ".join(item_name(i) for i in owned) or "nothing yet"
        text = f"Equipped: **{_CAT_NONE_LABEL[c] if eq == 'classic' else item_name(eq)}**\nOwned ({len(owned)}): {names}"
        e.add_field(name=f"{'▶ ' if c == cat else ''}{emoji} {label}", value=text[:1020], inline=False)
    return e


class InventoryView(discord.ui.View):
    def __init__(self, owner_id: int, cat: str | None = None, sel: str | None = None) -> None:
        super().__init__(timeout=300)
        self.owner_id, self.cat, self.sel = owner_id, cat, sel
        self._build()

    def _build(self) -> None:
        self.clear_items()
        uid = self.owner_id
        cat_opts = []
        for c, (emoji, label, _) in SHOP_CATEGORIES.items():
            eq = style_of(uid, c)
            cat_opts.append(discord.SelectOption(label=label, value=c, emoji=emoji, default=c == self.cat,
                                                 description=f"Equipped: {_CAT_NONE_LABEL[c] if eq == 'classic' else item_name(eq)} · own {len(_owned_in(uid, c))}"[:100]))
        self.cat_select = discord.ui.Select(placeholder="Pick a category…", options=cat_opts, row=0)
        self.cat_select.callback = self._cat_picked
        self.add_item(self.cat_select)
        if self.cat is None:
            return
        eq = style_of(uid, self.cat)
        if self.sel is None:
            self.sel = eq
        opts = [discord.SelectOption(label=_CAT_NONE_LABEL[self.cat], value="classic", description="The default", default=self.sel == "classic")]
        for i in _owned_in(uid, self.cat)[:24]:
            opts.append(discord.SelectOption(label=item_name(i)[:100], value=i, default=self.sel == i,
                                             description=("✅ equipped" if i == eq else "owned")))
        self.item_select = discord.ui.Select(placeholder="Pick an item…", options=opts, row=1)
        self.item_select.callback = self._item_picked
        self.add_item(self.item_select)
        already = self.sel == eq
        self.equip_btn = discord.ui.Button(
            label="Equipped ✓" if already else ("Use default" if self.sel == "classic" else "Equip"),
            style=discord.ButtonStyle.secondary if already else discord.ButtonStyle.success, disabled=already, row=2)
        self.equip_btn.callback = self._equip
        self.add_item(self.equip_btn)
        self.preview_btn = discord.ui.Button(label="Preview", emoji="👀", style=discord.ButtonStyle.secondary, row=2)
        self.preview_btn.callback = self._preview
        self.add_item(self.preview_btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/inventory` 🐾", ephemeral=True)
            return False
        return True

    async def _show(self, interaction: discord.Interaction, content: str | None = None) -> None:
        self._build()
        await interaction.response.edit_message(content=content, embed=_inventory_embed(self.owner_id, self.cat), view=self)

    async def _cat_picked(self, interaction: discord.Interaction) -> None:
        self.cat, self.sel = self.cat_select.values[0], None
        await self._show(interaction)

    async def _item_picked(self, interaction: discord.Interaction) -> None:
        self.sel = self.item_select.values[0]
        await self._show(interaction)

    async def _equip(self, interaction: discord.Interaction) -> None:
        if self.cat is None or self.sel is None:
            return
        if not POINTS.equip(self.owner_id, self.cat, None if self.sel == "classic" else self.sel):
            await interaction.response.send_message("You don't own that (anymore).", ephemeral=True)
            self.sel = None
            return
        name = _CAT_NONE_LABEL[self.cat] if self.sel == "classic" else item_name(self.sel)
        await self._show(interaction, f"✅ Equipped: **{name}**.")

    async def _preview(self, interaction: discord.Interaction) -> None:
        if self.cat is None or self.sel is None:
            await interaction.response.send_message("Pick an item first.", ephemeral=True)
            return
        style = _CLASSIC_PREVIEW[self.cat] if self.sel == "classic" else self.sel
        name = _CAT_NONE_LABEL[self.cat] if self.sel == "classic" else item_name(self.sel)
        await interaction.response.send_message(f"👀 **{name}** — this is how it looks:",
                                                embed=_shop_preview(self.owner_id, style, interaction.user), ephemeral=True)


@bot.tree.command(name="inventory", description="See everything you own and equip your player tags, inspect cards and other designs.")
async def inventory_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    await interaction.response.send_message(embed=_inventory_embed(uid), view=InventoryView(uid), ephemeral=True)


# ---------------------------------------------------------------------------
# 🪪 /inspect  (profile card)  ·  🎟️ /redeem
# ---------------------------------------------------------------------------
def _game_by_name(name: str) -> tuple[str, str, str] | None:
    """(kind, emoji, label) for the name Milo stores in stats (a session's NAME)."""
    for kind, (emoji, label, cls) in GAMBLIN_GAMES.items():
        if cls.NAME == name:
            return kind, emoji, label
    return None


def _favourite_game(uid: int) -> str | None:
    """The game shown on /inspect: the one they picked in /customize, else the one they've played most."""
    gm = (POINTS.stats.get(uid) or {}).get("gm") or {}
    kind = EXTRAS.fav.get(uid)
    if kind in GAMBLIN_GAMES:
        emoji, label, cls = GAMBLIN_GAMES[kind]
        plays = gm.get(cls.NAME, 0)
    elif gm:
        found = [(plays, g) for g, plays in gm.items() if _game_by_name(g)]
        if not found:
            return None
        plays, name = max(found)
        _, emoji, label = _game_by_name(name)
    else:
        return None
    return f"{emoji} {label}" + (f"\n{plays:,} played" if plays else "")


# Sidebar colours for the /inspect card (picked in /customize). key -> (label, swatch, (r, g, b))
PROFILE_COLORS: dict[str, tuple[str, str, tuple[int, int, int]]] = {
    "blurple": ("Blurple (default)", "💠", (88, 101, 242)),
    "red": ("Red", "🟥", (237, 66, 69)),
    "orange": ("Orange", "🟧", (250, 140, 40)),
    "gold": ("Gold", "🟨", (255, 200, 0)),
    "green": ("Green", "🟩", (67, 181, 129)),
    "teal": ("Teal", "🩵", (32, 178, 170)),
    "blue": ("Blue", "🟦", (52, 120, 246)),
    "purple": ("Purple", "🟪", (155, 89, 182)),
    "pink": ("Pink", "🌸", (255, 105, 180)),
    "white": ("White", "⬜", (240, 240, 240)),
}


# What /customize can show or hide on the card: key -> (label, emoji)
PROFILE_SECTIONS: dict[str, tuple[str, str]] = {
    "balance": ("Balance", "💰"), "rank": ("Rank", "🏆"), "earned": ("Lifetime earned", "📈"), "streak": ("Daily streak", "🔥"),
    "gamblin": ("Gamblin", "🎲"), "fav": ("Favourite game", "⭐"), "hosted": ("Games hosted", "🐾"), "equipped": ("Equipped designs", "🎨"), "joined": ("Server join date", "📅"),
}
PROFILE_AVATARS = {"small": "Small (top right)", "large": "Large (bottom)", "none": "Hidden"}
PROFILE_DIVIDERS: dict[str, tuple[str, str]] = {            # key -> (label, the line drawn under the name); "default" = the card design's own line
    "default": ("The card's own", ""), "paws": ("Paw prints", "🐾 · 🐾 · 🐾 · 🐾 · 🐾"), "stars": ("Stars", "✦ ✧ ✦ ✧ ✦ ✧ ✦ ✧ ✦"),
    "hearts": ("Hearts", "💗 · 💗 · 💗 · 💗 · 💗"), "waves": ("Waves", "🌊 ～～～～～～～～ 🌊"), "line": ("Plain line", "━━━━━━━━━━━━━━━━━━"),
    "none": ("No line", ""),
}
PROFILE_FEATURED: dict[str, tuple[str, str]] = {            # the big number at the top of the card: key -> (label, emoji)
    "balance": ("Balance", "💰"), "earned": ("Lifetime earned", "📈"), "streak": ("Daily streak", "🔥"),
    "bestwin": ("Best Gamblin win", "🏆"), "profit": ("Gamblin profit", "📊"), "rank": ("Leaderboard rank", "🥇"),
}
PROFILE_STATUS = ("🐱", "👑", "🔥", "⭐", "🍀", "🌙", "💎", "🎰", "🧶", "🦆", "🚀", "🎲")          # an emoji in front of your name
PROFILE_BIO_MAX = 100
PROFILE_MAX_SEASONS = 3


def _clean_profile_opts(raw) -> dict | None:
    """Keep only known, valid /customize options (so an odd saved value can't break /inspect)."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    out: dict = {}
    bio = " ".join(str(data.get("bio") or "").split())[:PROFILE_BIO_MAX]
    if bio:
        out["bio"] = discord.utils.escape_mentions(bio)
    hide = [k for k in PROFILE_SECTIONS if isinstance(data.get("hide"), list) and k in data["hide"]]
    if hide:
        out["hide"] = hide
    if data.get("av") in PROFILE_AVATARS and data.get("av") != "small":
        out["av"] = data["av"]
    if isinstance(data.get("hex"), str) and re.fullmatch(r"[0-9a-f]{6}", data["hex"].lower()):
        out["hex"] = data["hex"].lower()
    if data.get("feat") in PROFILE_FEATURED or data.get("feat") == "off":
        out["feat"] = data["feat"]
    if data.get("div") in PROFILE_DIVIDERS and data.get("div") != "default":
        out["div"] = data["div"]
    if data.get("emo") in PROFILE_STATUS:
        out["emo"] = data["emo"]
    if isinstance(data.get("seasons"), list):
        seen: list[str] = []
        for label in data["seasons"]:
            if isinstance(label, str) and 0 < len(label) <= 100 and label not in seen:
                seen.append(label)
        if seen:
            out["seasons"] = seen[:PROFILE_MAX_SEASONS]
    return out or None


def parse_hex_color(text: str) -> str | None:
    """'#f80', 'FF8800' ... -> 'ff8800'. None if it isn't a hex colour."""
    t = (text or "").strip().lstrip("#").lower()
    if re.fullmatch(r"[0-9a-f]{3}", t):
        t = "".join(c * 2 for c in t)
    return t if re.fullmatch(r"[0-9a-f]{6}", t) else None


# How each Inspect Card looks. Nothing here uses code boxes (custom emoji and bold do not work inside them).
#   layout: grid (stat fields) / list (one line per stat) / quote (the stats in a quote block)
#   head = big title line, divider = line under the name, mark = bullet, feat = the big number at the top (a /customize pick wins),
#   fields = emoji in front of each field name (grid), color = side bar (a /customize colour wins), av = default avatar size.
INSPECT_DESIGNS: dict[str, dict] = {
    "classic": {"layout": "grid"},
    "card_lucky_paw": {"layout": "list", "color": (67, 181, 129), "title": "🍀  {name}", "head": "## 🍀 Lucky Paw 🍀", "mark": "🍀",
                       "divider": "🌿 · · · · · · · · · · 🌿", "feat": "balance", "footer": "May your spins be lucky"},
    "card_night_owl": {"layout": "quote", "color": (88, 80, 190), "title": "🌙  {name}", "head": "## 🌙 Night Owl", "mark": "✦",
                       "divider": "· ˚ ✦ · ⋆ · ˚ ✦ · ⋆ · ˚", "feat": "streak", "footer": "Still up? So is Milo"},
    "card_high_roller": {"layout": "grid", "color": (200, 30, 60), "title": "♠ ♥  {name}  ♦ ♣", "head": "## ♠️ HIGH ROLLER ♠️", "fields": "♠♥♦♣",
                         "divider": "♠️ ♥️ ♦️ ♣️ ♠️ ♥️ ♦️ ♣️", "feat": "balance", "footer": "The house always fears you"},
    "card_yarn_tycoon": {"layout": "list", "color": (255, 196, 0), "title": "🧶  {name}", "head": "## 🧶 YARN TYCOON 🧶", "mark": "🧵",
                         "divider": "━━━━━━━━━━━━━━━━━━", "feat": "earned", "av": "large", "footer": "Built one yarn at a time"},
    "card_christmas": {"layout": "quote", "color": (196, 30, 58), "title": "🎄  {name}", "head": "## 🎄 Winter Wonderland ❄️", "mark": "❄️",
                       "divider": "❄️ · · · 🎄 · · · ❄️", "feat": "streak", "footer": "Merry Christmas from Milo"},
    "card_jackpot_hunter": {"layout": "quote", "color": (150, 80, 255), "title": "🎰  {name}", "head": "## 🎰 7️⃣ 7️⃣ 7️⃣ 🎰", "mark": "💎",
                            "divider": "💎 ─────────── 💎", "feat": "bestwin", "footer": "Hunting the next 777"},
}


def _streak_now(uid: int) -> int:
    """The running daily streak (0 once it has been broken)."""
    day, _ = _day_info()
    last, streak = POINTS.daily_state(uid)
    return streak if last and last >= _day_before(day) else 0


def _season_rank(uid: int, label: str) -> int | None:
    for h in EXTRAS.history:
        if h.get("label") == label:
            for i, row in enumerate(h.get("top", [])):
                if int(row[0]) == uid:
                    return i + 1
    return None


def _inspect_sections(uid: int, seasons: list[str] | None = None) -> dict[str, tuple[str, list[str]]]:
    """key -> (label, value lines) for every part of the card, before /customize hides any."""
    st = POINTS.stats.get(uid)
    rank = POINTS.rank_of(uid)
    out: dict[str, tuple[str, list[str]]] = {
        "balance": ("Balance", [SURPRISE_HIDDEN if _blackout() else pcompact(POINTS.points(uid), True)]),
        "rank": (f"Rank · {EXTRAS.season_label()}", [f"#{rank}" if rank else f"{EXTRAS.season_earned(uid):,}/{LEADERBOARD_MIN_POINTS:,} to join"]),
    }
    if seasons:
        rows = [f"**{label}** · " + (f"#{r}" if (r := _season_rank(uid, label)) else "unranked") for label in seasons
                if any(h.get("label") == label for h in EXTRAS.history)]
        if rows:
            out["pastranks"] = ("Past seasons", rows)
    out["earned"] = ("Lifetime earned", [f"{POINTS.total_earned(uid):,}"])
    out["streak"] = ("Daily streak", [f"🔥 **{_streak_now(uid)}**"])
    if st and st.get("s"):
        out["gamblin"] = ("Gamblin", [f"{st['s']:,} games", f"{st['net']:+,} profit", f"Best win **+{st['bw']:,}**"])
    else:
        out["gamblin"] = ("Gamblin", ["No games yet"])
    fav = _favourite_game(uid)
    if fav:
        out["fav"] = ("Favourite game", fav.split("\n"))
    hosted = EXTRAS.hosted_total(uid)
    if hosted:
        top = EXTRAS.top_host_week()
        out["hosted"] = ("Games hosted", [f"{hosted:,}"] + (["👑 Top host this week"] if top and top[0] == uid else []))
    eq = []
    for cat in ("daily", "slots", "quick", "win", "jackpot"):
        item = style_of(uid, cat)
        if item != "classic":
            eq.append(f"{SHOP_CATEGORIES[cat][1]}: **{CATALOG[item]['name']}**")
    out["equipped"] = ("Equipped designs", eq or ["Classic everything"])
    return out


def _featured(uid: int, key: str) -> tuple[str, str, str]:
    """(label, emoji, value) of the big number at the top of the card."""
    label, emoji = PROFILE_FEATURED[key]
    st = POINTS.stats.get(uid) or {}
    if key == "balance":
        value = SURPRISE_HIDDEN if _blackout() else pcompact(POINTS.points(uid))
    elif key == "earned":
        value = f"{POINTS.total_earned(uid):,}"
    elif key == "streak":
        value = str(_streak_now(uid))
    elif key == "bestwin":
        value = f"+{st['bw']:,}" if st.get("bw") else "—"
    elif key == "profit":
        value = f"{st['net']:+,}" if st.get("s") else "—"
    else:
        rank = POINTS.rank_of(uid)
        value = f"#{rank}" if rank else "unranked"
    return label, emoji, value


def _profile_color(uid: int, design: dict | None = None) -> discord.Color:
    """A hex colour beats a preset colour, which beats the card design's own colour."""
    hexcode = EXTRAS.opts.get(uid, {}).get("hex")
    if hexcode:
        return discord.Color(int(hexcode, 16))
    key = EXTRAS.color.get(uid)
    if key in PROFILE_COLORS:
        return discord.Color.from_rgb(*PROFILE_COLORS[key][2])
    if design and design.get("color"):
        return discord.Color.from_rgb(*design["color"])
    return discord.Color.blurple()


def _profile_embed(target: discord.Member | discord.User, design_id: str | None = None) -> discord.Embed:
    uid = target.id
    if design_id is None:
        design_id = style_of(uid, "inspect")
    design = INSPECT_DESIGNS.get(design_id, INSPECT_DESIGNS["classic"])
    opts = EXTRAS.opts.get(uid, {})
    hidden = set(opts.get("hide", ()))
    tag = _tag_of(uid)

    divider = PROFILE_DIVIDERS[opts["div"]][1] if opts.get("div") else design.get("divider", "")
    feat = opts.get("feat") or design.get("feat")
    top = [design["head"]] if design.get("head") else []
    top.append(f"@{target.name}" + (f"  ·  {tag}" if tag else ""))
    if opts.get("bio"):
        top.append(f"*{opts['bio']}*")
    if divider:
        top.append(divider)
    if feat in PROFILE_FEATURED:
        label, emoji, value = _featured(uid, feat)
        top.append(f"# {emoji} {value}\n*{label}*")

    shown_big = feat if feat in PROFILE_FEATURED else None            # the big number already shows that stat, so it isn't repeated below
    parts = {k: v for k, v in _inspect_sections(uid, opts.get("seasons")).items() if k not in hidden and k != shown_big}
    layout, mark = design["layout"], design.get("mark", "▸")
    name = (f"{opts['emo']} " if opts.get("emo") else "") + target.display_name
    e = discord.Embed(title=design.get("title", "{name}").format(name=name)[:256], color=_profile_color(uid, design))
    if layout == "grid":
        e.description = "\n".join(top)
        suits = design.get("fields", "")
        for i, (key, (label, lines)) in enumerate(parts.items()):
            deco = f"{suits[i % len(suits)]} " if suits else ""
            e.add_field(name=f"{deco}{label}", value="\n".join(lines), inline=key not in ("equipped", "pastranks"))
    else:
        bullet = "> " if layout == "quote" else ""
        rows = [f"{bullet}{mark} **{label}** · " + " · ".join(lines) for label, lines in parts.values()]
        e.description = "\n".join(top) + "\n\n" + "\n".join(rows)
    e.description = (e.description or "")[:4000]

    av = opts.get("av") or design.get("av", "small")
    if av == "large":
        e.set_image(url=target.display_avatar.url)
    elif av == "small":
        e.set_thumbnail(url=target.display_avatar.url)                # avatar: small, top-right
    foot = []
    if uid in POINTS.frozen:
        foot.append("Frozen by a manager")
    else:
        if design.get("footer"):
            foot.append(design["footer"])
        if "joined" not in hidden and isinstance(target, discord.Member) and target.joined_at:
            foot.append(f"In the server since {target.joined_at:%d %b %Y}")
    if foot:
        e.set_footer(text=" · ".join(foot))
    return e


class AboutMeModal(discord.ui.Modal, title="About me"):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.bio = discord.ui.TextInput(label="Shown on your /inspect card", required=False, max_length=PROFILE_BIO_MAX,
                                        default=EXTRAS.opts.get(owner_id, {}).get("bio", ""), placeholder="Leave empty to remove it")
        self.add_item(self.bio)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        text = " ".join(str(self.bio.value or "").split())
        err = await EXTRAS.set_opts(self.owner_id, bio=text or None)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await interaction.response.send_message("Saved. Your about-me line is on your `/inspect` card." if text else "Removed your about-me line.", ephemeral=True)


class HexColorModal(discord.ui.Modal, title="Card colour (hex code)"):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        cur = EXTRAS.opts.get(owner_id, {}).get("hex")
        self.code = discord.ui.TextInput(label="Hex code, like #FF8800", required=False, max_length=7, min_length=0,
                                         default=f"#{cur}" if cur else "", placeholder="Leave empty to go back to the normal colour")
        self.add_item(self.code)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.code.value or "").strip()
        code = parse_hex_color(raw) if raw else None
        if raw and code is None:
            await interaction.response.send_message("That isn't a hex colour. Use 3 or 6 digits (0-9, A-F), like `#FF8800` or `#f80`.", ephemeral=True)
            return
        err = await EXTRAS.set_opts(self.owner_id, hex=code)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await interaction.response.send_message(f"Saved. Your card colour is now **#{code.upper()}**." if code else "Removed your hex colour.", ephemeral=True)


class CustomizeView(discord.ui.View):
    """/customize, in four pages (Discord only allows 5 rows): Look, Content, Past ranks, About me.
    Each choice saves the moment it's picked."""
    PAGES = {"look": ("🎨", "Look", "Colour, hex colour, divider line, avatar size"),
             "content": ("📋", "Content", "Parts shown, big number, favourite game"),
             "seasons": ("🏆", "Past ranks", "Show your finish in up to 3 old seasons"),
             "about": ("✏️", "About me", "A short line and an emoji by your name")}

    def __init__(self, owner_id: int, page: str = "look") -> None:
        super().__init__(timeout=300)
        self.owner_id, self.page = owner_id, page
        self._build()

    def _add(self, item: discord.ui.Item, callback) -> None:
        item.callback = callback
        self.add_item(item)

    def _build(self) -> None:
        self.clear_items()
        uid = self.owner_id
        opts = EXTRAS.opts.get(uid, {})
        self.page_select = discord.ui.Select(
            placeholder="What do you want to customize?", row=0,
            options=[discord.SelectOption(label=label, value=key, emoji=emoji, description=desc, default=key == self.page)
                     for key, (emoji, label, desc) in self.PAGES.items()])
        self._add(self.page_select, self._page_picked)
        if self.page == "look":
            cc = EXTRAS.color.get(uid, "blurple")
            self.color_select = discord.ui.Select(
                placeholder="Colour…", row=1,
                options=[discord.SelectOption(label=label, value=key, emoji=swatch, default=key == cc) for key, (label, swatch, _) in PROFILE_COLORS.items()])
            self._add(self.color_select, self._picked_color)
            self.divider_select = discord.ui.Select(
                placeholder="Divider line…", row=2,
                options=[discord.SelectOption(label=label, value=key, description=line or None, default=key == opts.get("div", "default"))
                         for key, (label, line) in PROFILE_DIVIDERS.items()])
            self._add(self.divider_select, self._picked_divider)
            self.avatar_select = discord.ui.Select(
                placeholder="Avatar size…", row=3,
                options=[discord.SelectOption(label=label, value=key, emoji="🖼️", default=key == opts.get("av", "small")) for key, label in PROFILE_AVATARS.items()])
            self._add(self.avatar_select, self._picked_avatar)
            self._add(discord.ui.Button(label="Hex colour", emoji="🎨", style=discord.ButtonStyle.primary, row=4), self._hex)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=4), self._preview)
        elif self.page == "content":
            hidden = set(opts.get("hide", ()))
            self.sections_select = discord.ui.Select(
                placeholder="Parts shown on your card…", row=1, min_values=0, max_values=len(PROFILE_SECTIONS),
                options=[discord.SelectOption(label=label, value=key, emoji=emoji, default=key not in hidden) for key, (label, emoji) in PROFILE_SECTIONS.items()])
            self._add(self.sections_select, self._picked_sections)
            feat = opts.get("feat", "default")
            fopts = [discord.SelectOption(label="The card's own", value="default", default=feat == "default"),
                     discord.SelectOption(label="Nothing", value="off", default=feat == "off")]
            fopts += [discord.SelectOption(label=label, value=key, emoji=emoji, default=feat == key) for key, (label, emoji) in PROFILE_FEATURED.items()]
            self.featured_select = discord.ui.Select(placeholder="Big number at the top…", row=2, options=fopts)
            self._add(self.featured_select, self._picked_featured)
            cur = EXTRAS.fav.get(uid)
            gopts = [discord.SelectOption(label="Automatic: most played", value="auto", emoji="📊", default=cur is None, description="Shows the game you've played the most")]
            for kind, (emoji, label, _) in GAMBLIN_GAMES.items():
                gopts.append(discord.SelectOption(label=label, value=kind, emoji=emoji, default=cur == kind))
            self.select = discord.ui.Select(placeholder="Favourite game…", options=gopts, row=3)
            self._add(self.select, self._picked)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=4), self._preview)
        elif self.page == "seasons":
            chosen = set(opts.get("seasons", ()))
            history = list(reversed(EXTRAS.history))[:25]
            if history:
                sopts = []
                for h in history:
                    r = _season_rank(uid, h["label"])
                    sopts.append(discord.SelectOption(label=h["label"][:100], value=h["label"], emoji="🏆", default=h["label"] in chosen,
                                                      description=(f"You finished #{r}" if r else "You weren't in the top 25")))
                self.seasons_select = discord.ui.Select(placeholder="Pick up to 3 seasons to show…", row=1, min_values=0,
                                                        max_values=min(PROFILE_MAX_SEASONS, len(sopts)), options=sopts)
                self._add(self.seasons_select, self._picked_seasons)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=2), self._preview)
        else:
            cur_emo = opts.get("emo")
            eopts = [discord.SelectOption(label="No emoji", value="none", default=cur_emo is None)]
            eopts += [discord.SelectOption(label=f"{e} by my name", value=e, emoji=e, default=cur_emo == e) for e in PROFILE_STATUS]
            self.status_select = discord.ui.Select(placeholder="Emoji in front of your name…", row=1, options=eopts)
            self._add(self.status_select, self._picked_status)
            self._add(discord.ui.Button(label="About me", emoji="✏️", style=discord.ButtonStyle.primary, row=2), self._about)
            self._add(discord.ui.Button(label="Preview my card", emoji="👀", style=discord.ButtonStyle.secondary, row=2), self._preview)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/customize` 🐾", ephemeral=True)
            return False
        return True

    async def _saved(self, interaction: discord.Interaction, err: str | None, text: str) -> None:
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        self._build()
        await interaction.response.edit_message(content=text, view=self)

    async def _page_picked(self, interaction: discord.Interaction) -> None:
        self.page = self.page_select.values[0]
        self._build()
        await interaction.response.edit_message(content=_customize_text(self.owner_id, self.page), view=self)

    async def _picked(self, interaction: discord.Interaction) -> None:
        value = self.select.values[0]
        err = await EXTRAS.set_fav(self.owner_id, None if value == "auto" else value)
        shown = _favourite_game(self.owner_id)
        await self._saved(interaction, err, "Saved. Your `/inspect` profile will show: " + (shown.replace("\n", " · ") if shown else "nothing yet (play a game!)"))

    async def _picked_color(self, interaction: discord.Interaction) -> None:
        value = self.color_select.values[0]
        err = await EXTRAS.set_color(self.owner_id, None if value == "blurple" else value)
        await self._saved(interaction, err, f"Saved. Your `/inspect` card colour is now **{PROFILE_COLORS[value][0]}**."
                          + (" (Your hex colour still wins — remove it with the Hex colour button.)" if "hex" in EXTRAS.opts.get(self.owner_id, {}) else ""))

    async def _picked_divider(self, interaction: discord.Interaction) -> None:
        value = self.divider_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, div=None if value == "default" else value)
        await self._saved(interaction, err, f"Saved. Divider line: **{PROFILE_DIVIDERS[value][0]}**.")

    async def _picked_avatar(self, interaction: discord.Interaction) -> None:
        value = self.avatar_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, av=None if value == "small" else value)
        await self._saved(interaction, err, f"Saved. Avatar on your card: **{PROFILE_AVATARS[value]}**.")

    async def _picked_sections(self, interaction: discord.Interaction) -> None:
        shown = set(self.sections_select.values)
        err = await EXTRAS.set_opts(self.owner_id, hide=[k for k in PROFILE_SECTIONS if k not in shown])
        await self._saved(interaction, err, f"Saved. Your card shows {len(shown)} of {len(PROFILE_SECTIONS)} parts.")

    async def _picked_featured(self, interaction: discord.Interaction) -> None:
        value = self.featured_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, feat=None if value == "default" else value)
        name = {"default": "the card's own", "off": "nothing"}.get(value) or PROFILE_FEATURED[value][0]
        await self._saved(interaction, err, f"Saved. Big number at the top: **{name}**.")

    async def _picked_seasons(self, interaction: discord.Interaction) -> None:
        picked = list(self.seasons_select.values)[:PROFILE_MAX_SEASONS]
        err = await EXTRAS.set_opts(self.owner_id, seasons=picked)
        await self._saved(interaction, err, f"Saved. Your card shows your finish in {len(picked)} season{'s' if len(picked) != 1 else ''}." if picked
                          else "Saved. No past seasons on your card.")

    async def _picked_status(self, interaction: discord.Interaction) -> None:
        value = self.status_select.values[0]
        err = await EXTRAS.set_opts(self.owner_id, emo=None if value == "none" else value)
        await self._saved(interaction, err, "Saved. The emoji is in front of your name." if value != "none" else "Saved. No emoji by your name.")

    async def _hex(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(HexColorModal(self.owner_id))

    async def _about(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(AboutMeModal(self.owner_id))

    async def _preview(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("👀 This is your card right now:", embed=_profile_embed(interaction.user),
                                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


def _customize_text(uid: int, page: str) -> str:
    cur = _favourite_game(uid)
    color = PROFILE_COLORS.get(EXTRAS.color.get(uid, "blurple"), PROFILE_COLORS["blurple"])[0]
    if "hex" in EXTRAS.opts.get(uid, {}):
        color = f"#{EXTRAS.opts[uid]['hex'].upper()} (hex)"
    emoji, label, desc = CustomizeView.PAGES[page]
    notes = {
        "look": "A hex colour beats the preset colour, and either beats the colour of your Inspect Card. Colour now: " + color,
        "content": "Untick anything you don't want on your card. Favourite now: " + (cur.replace(chr(10), ' · ') if cur else 'nothing yet'),
        "seasons": "Pick up to 3 old leaderboard seasons to show your finish (top 25) on your card.",
        "about": "Your name line: emoji + name. The About me line is shown under it.",
    }
    return (f"**{emoji} Customize your profile — {label}**\n{notes[page]}\n"
            "Inspect Cards and Player tags are equipped in `/inventory` (bought in `/shop`). Everything saves the moment you pick it.")


@bot.tree.command(name="customize", description="Customize your /inspect profile (colours, parts, past ranks, avatar, about me…).")
async def customize_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    await interaction.response.send_message(_customize_text(uid, "look"), view=CustomizeView(uid), ephemeral=True)


@bot.tree.command(name="inspect", description="View a player's profile card (yours by default).")
@app_commands.describe(user="Whose profile to show (defaults to you)")
async def inspect_slash(interaction: discord.Interaction, user: discord.Member | None = None):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not POINTS.ready:
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    target = user or interaction.user
    if target.bot:
        await interaction.response.send_message("Bots don't have profiles 🐾", ephemeral=True)
        return
    await interaction.response.send_message(embed=_profile_embed(target), allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="redeem", description="Redeem a code for a reward.")
@app_commands.describe(code="The code to redeem")
async def redeem_slash(interaction: discord.Interaction, code: app_commands.Range[str, 1, 40]):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    blocked = frozen_block(interaction.user.id)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return
    status, info = await EXTRAS.redeem(interaction.user.id, code)
    if status == "ok":
        e = discord.Embed(title="Code redeemed", color=discord.Color.green(),
                          description="\n".join(f"• {l}" for l in info["lines"]) or "Done.")
        e.set_footer(text=f"Code: {info['code']} · equip cosmetics in /inventory")
        await interaction.response.send_message(embed=e, ephemeral=True)
        await log_event(f"🎟️ `/redeem` <@{interaction.user.id}> used `{info['code']}`")
        return
    msg = {
        "invalid": "That code isn't valid. It may have been removed, or check the spelling.",
        "expired": "That code has expired.",
        "used": "You've already redeemed that code.",
        "error": "I couldn't record that redemption right now, so nothing was given. Please try again in a moment.",
    }[status]
    await interaction.response.send_message(msg, ephemeral=True)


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
                 "`?limitedshop price <item_id> <new_price>` · `?limitedshop time <item_id> <start> <end>` · "
                 "`?limitedshop remove <item_id>` · `?limitedshop list`\n"
                 f"Dates are `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` (24h) in {LIMIT_RESET_TZ}; an end date with no time lasts to the end of that day.")
        if sub == "list":
            rows = [f"`{i}` — {CATALOG[i]['name']} · {pamt(v['price'])} · <t:{v['start']}:f> → <t:{v['end']}:f> · {_listing_state(i).split(' · ')[0]}"
                    for i, v in sorted(EXTRAS.limited.items(), key=lambda kv: kv[1]["start"])]
            await message.channel.send("🕰️ **Limited shop**\n" + ("\n".join(rows) or "Nothing listed."), delete_after=120,
                                       allowed_mentions=discord.AllowedMentions.none())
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
            + (f"Made <t:{data['created']}:F>\n" if data["created"] else "")
            + f"• {len(data['balance'])} balances ({pfmt(sum(data['balance'].values()))} in the file vs {sum(POINTS.balance.values()):,} now)\n"
            f"• {len(data['earned'])} leaderboard totals, {len(data['jackpot'])} jackpot counters, {len(data['daily'])} daily streaks, "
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
                 "`?bonus list` shows running events · `?bonus stop [id|all]` ends them.")
        if not (POINTS.ready and EXTRAS.ready):
            await reply("❌ Points haven't loaded from the database yet — try again in a minute.")
            return
        if sub in ("", "list", "status"):
            if not EXTRAS.bonus_events:
                await reply("ℹ️ No bonus event is running.\n" + usage, keep=90)
                return
            lines = [f"`{i}` **{e['n']}** — " + " · ".join(f"{k} +{v:,}" for k, v in e["b"].items())
                     + (f" · ends <t:{e['end']}:R>" if e["end"] else " · until stopped") for i, e in EXTRAS.bonus_events.items()]
            await message.channel.send("🎉 **Running bonus events**\n" + "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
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
        end = 0
        dm = re.search(r"\b(hours?|days?)\s*[:=]?\s*(\d+)\b", rest, re.I)
        um = re.search(r"\buntil\s*[:=]?\s*(" + _DATE_ARG + ")", rest, re.I)
        if dm:
            n = int(dm.group(2)) * (3600 if dm.group(1).lower().startswith("h") else 86400)
            end = int(time.time()) + n
        elif um:
            end = _parse_local_dt(um.group(1), end_of_day=True) or -1
        if re.search(r"\b(until|hours?|days?)\b", rest, re.I) and not (dm or um):      # an end time was meant but not understood: never start an open-ended event by accident
            await reply("❌ I didn't understand the end time. Use `hours 12`, `days 2` or `until 2026-12-26`.")
            return
        if end == -1 or (end and not time.time() < end <= time.time() + BONUS_MAX_DAYS * 86400 + 60):
            await reply(f"❌ The end time must be in the future and within {BONUS_MAX_DAYS} days.")
            return
        if len(EXTRAS.bonus_events) >= BONUS_MAX_ACTIVE:
            await reply(f"❌ {BONUS_MAX_ACTIVE} bonus events are already running. Stop one with `?bonus stop <id>` first.")
            return
        ping = bool(re.search(r"\bping\b", rest, re.I))
        silent = bool(re.search(r"\bsilent\b", rest, re.I))
        event_id = f"{int(time.time()):x}{random.randrange(16 ** 3):03x}"
        event = {"n": name, "b": amounts, "end": end, "g": message.guild.id, "ch": message.channel.id, "msg": 0, "by": mgr.id}
        sent = None
        if not silent:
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
        if end:
            _start_bonus_timer(event_id)
        await log_event(f"🎉 `?bonus` by <@{mgr.id}>: `{event_id}` **{name}** " + ", ".join(f"{k} +{v:,}" for k, v in amounts.items())
                        + (f" until <t:{end}:f>" if end else " (until stopped)"))
        await reply(f"✅ Bonus event `{event_id}` started: " + ", ".join(f"{k} +{v:,}" for k, v in amounts.items())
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



# ---------------------------------------------------------------------------
# 🐾 HOST: the weekly game token ("Golden Paw") and /host. A player spends one token to run their own Gamblin game, now or at a
# time they choose, in the normal Gamblin channel.
#   Tokens: everybody gets HOST_TOKEN_FREE free ones every ISO week (they expire on Sunday), claiming HOST_TOKEN_QUEST_NEED weekly
#   quests gives one more that week, and /shop -> Misc sells them for HOST_TOKEN_PRICE (bought ones never expire).
#   Guards: one game at a time (the same slot the daily games use), the daily and manager-scheduled games always go first, a cooldown
#   between hosted games, a limit of hosted games per day, one booking per player, a short queue. A hosted game is NOT "today's
#   game" for quests, and the host earns a small reward per player that joined (paid by Milo).
# ---------------------------------------------------------------------------
HOST_TOKEN_FREE = 1                                                 # free tokens per week (the weekly quest adds one more)
HOST_TOKEN_QUEST_NEED = _env_int("HOST_TOKEN_QUEST_NEED", 1)        # weekly quests to claim for the extra token
HOST_TOKEN_PRICE = _env_int("HOST_TOKEN_PRICE", 1_000_000)          # /shop -> Misc
HOST_COOLDOWN_MIN = _env_int("HOST_COOLDOWN_MIN", 30)               # minutes between two hosted games (start to start)
HOST_MAX_PER_DAY = _env_int("HOST_MAX_PER_DAY", 3)                  # hosted games per day, for the whole server
HOST_REWARD_PER_PLAYER = _env_int("HOST_REWARD_PER_PLAYER", 25)     # the host earns this for every OTHER player who played in the game
HOST_REWARD_MAX = _env_int("HOST_REWARD_MAX", 250)
HOST_MAX_QUEUE = 5
HOST_SLOT_SECONDS = 20 * 60                                         # room a game takes on the table (they last about 10-15 minutes)
HOST_MAX_DAYS_AHEAD = 7
HOST_LATE_SECONDS = 3600                                            # a booking that could not start for this long is cancelled and refunded
_host_lock = asyncio.Lock()


def _host_windows(exclude: str | None = None) -> list[tuple[int, int, str]]:
    """Times the table is already promised: today's daily games, manager-scheduled games and other hosted games."""
    out = []
    for g in EXTRAS.daily.get("games", []):
        if g.get("kind") in GAMBLIN_GAMES and g.get("status") in ("pending", "started"):
            emoji, name, _ = GAMBLIN_GAMES[g["kind"]]
            out.append((int(g["ts"]), int(g["ts"]) + HOST_SLOT_SECONDS, f"{emoji} {name} (a daily game)"))
    for x in POINTS.schedule:
        if x.get("kind") in GAMBLIN_GAMES:
            emoji, name, _ = GAMBLIN_GAMES[x["kind"]]
            out.append((int(x["ts"]), int(x["ts"]) + HOST_SLOT_SECONDS, f"{emoji} {name} (a scheduled game)"))
    for h in EXTRAS.hosts.values():
        if h["id"] != exclude:
            emoji, name, _ = GAMBLIN_GAMES[h["kind"]]
            out.append((h["ts"], h["ts"] + HOST_SLOT_SECONDS, f"{emoji} {name} (another hosted game)"))
    return sorted(out)


def _host_plan(want: int, exclude: str | None = None) -> tuple[int | None, list[str], str | None]:
    """When a game wanted at `want` (0 = as soon as possible) can really start. Returns (time, notes, error).
    It never overlaps another game: if one is in the way, the start moves to right after it and the notes say so."""
    now = int(time.time())
    others = [h for h in EXTRAS.hosts.values() if h["id"] != exclude]
    if len(others) >= HOST_MAX_QUEUE:
        return None, [], f"The queue is full ({HOST_MAX_QUEUE} hosted games are waiting). Try again later."
    if want > now + HOST_MAX_DAYS_AHEAD * 86400:
        return None, [], f"That is too far away (the limit is {HOST_MAX_DAYS_AHEAD} days)."
    t, notes = max(want, now), []
    if want <= now and GAMBLIN is not None:
        notes.append(f"⚠️ {GAMBLIN.EMOJI} **{GAMBLIN.NAME}** is running right now. Yours starts when it is over.")
    ready_at = EXTRAS.host_meta["last"] + HOST_COOLDOWN_MIN * 60
    if t < ready_at:
        notes.append(f"⏳ Hosted games are at least {HOST_COOLDOWN_MIN} minutes apart, so the earliest is <t:{ready_at}:t>.")
        t = ready_at
    windows = _host_windows(exclude)
    moved = False
    for _ in range(60):
        clash = next((w for w in windows if w[0] < t + HOST_SLOT_SECONDS and t < w[1]), None)
        if clash is None:
            break
        notes.append(f"⚠️ {clash[2]} is on at <t:{clash[0]}:t>.")
        t, moved = clash[1], True
    if moved:
        notes.append(f"➡️ So yours will start at <t:{t}:t> (<t:{t}:R>).")
    day = _games_day(t)
    booked = EXTRAS.host_meta["days"].get(day, 0) + sum(1 for h in others if _games_day(h["ts"]) == day)
    if booked >= HOST_MAX_PER_DAY:
        return None, notes, f"{HOST_MAX_PER_DAY} hosted games are already planned for that day (the limit). Pick another day."
    if t > now + HOST_MAX_DAYS_AHEAD * 86400:
        return None, notes, f"The first free time is too far away (the limit is {HOST_MAX_DAYS_AHEAD} days)."
    return t, notes, None


def _host_position(ts: int, at: int, exclude: str | None = None) -> int:
    return 1 + sum(1 for h in EXTRAS.hosts.values() if h["id"] != exclude and (h["ts"], h["at"]) < (ts, at))


def _host_blocked(now: float) -> bool:
    """A daily or manager-scheduled game is due (or about to be): it goes first and hosted games wait."""
    for g in EXTRAS.daily.get("games", []):
        if g.get("status") == "pending" and g.get("kind") in GAMBLIN_GAMES and g["ts"] <= now + HOST_SLOT_SECONDS:
            return True
    return any(x.get("kind") in GAMBLIN_GAMES and x["ts"] <= now + HOST_SLOT_SECONDS for x in POINTS.schedule)


async def _host_book(uid: int, kind: str, want: int) -> tuple[bool, str]:
    """Take a token and put the game in the queue. Returns (ok, text for the player)."""
    if not (POINTS.ready and EXTRAS.ready):
        return False, _POINTS_UNAVAILABLE
    blocked = frozen_block(uid)
    if blocked:
        return False, blocked
    if kind not in GAMBLIN_GAMES:
        return False, "That game doesn't exist."
    async with _host_lock:                                           # planning and booking are one step: two people can't pick the same time
        if any(h["by"] == uid for h in EXTRAS.hosts.values()):
            return False, "❌ You already have a hosted game booked. Use `/host` to see it or cancel it (you get your token back)."
        slot, notes, err = _host_plan(want)
        if err:
            return False, "❌ " + err
        try:
            spent = await EXTRAS.tok_spend(uid)
        except StoreError:
            return False, "❌ I couldn't save that just now. Nothing was taken. Try again in a moment."
        if spent is None:
            return False, (f"❌ You have no {HOST_TOKEN_NAME}. You get 1 free every week, one more for claiming a weekly quest in `/quest`, "
                           f"or you can buy one in `/shop` → Misc.")
        now = int(time.time())
        entry = {"id": f"{now:x}{random.randrange(16 ** 3):03x}", "by": uid, "kind": kind, "ts": slot, "at": now, "src": spent[0], "wk": spent[1], "tries": 0}
        err = await EXTRAS.host_put(entry)
        if err:
            await EXTRAS.tok_refund(uid, spent[0], spent[1])
            return False, "❌ I couldn't save the booking. Your token was given back. Try again in a moment."
        pos = _host_position(slot, now, exclude=entry["id"])
    emoji, name, _ = GAMBLIN_GAMES[kind]
    free, paid = EXTRAS.tok_counts(uid)
    await log_event(f"🐾 <@{uid}> booked {emoji} {name} ({HOST_TOKEN_NAME}), planned for <t:{slot}:f>, queue position {pos}.")
    if slot > now + 120:                                             # a game far in the future is announced (no ping)
        channel = await _gamblin_channel()
        if channel is not None:
            try:
                await channel.send(embed=discord.Embed(title=f"{emoji} {name} is coming!", color=discord.Color.gold(),
                                                       description=f"<@{uid}> is hosting it with a {HOST_TOKEN_NAME}.\nStarts <t:{slot}:F> (<t:{slot}:R>) in this channel."),
                                   allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                logger.warning("Couldn't announce a hosted game", exc_info=True)
    lines = [f"✅ **Booked!** {emoji} **{name}** is planned for <t:{slot}:f> (<t:{slot}:R>). Queue position: **#{pos}**."]
    lines += notes
    lines.append(f"{HOST_TOKEN_EMOJI} I took 1 {HOST_TOKEN_NAME}. You have **{free}** free + **{paid}** bought left.")
    lines.append(f"🎁 When it ends you earn **{pamt(HOST_REWARD_PER_PLAYER)}** for every other player who joined (up to {pamt(HOST_REWARD_MAX)}). It doesn't count as today's game for quests.")
    lines.append("Changed your mind? Use `/host` before it starts to cancel and get your token back.")
    return True, "\n".join(lines)


async def _host_cancel_entry(entry: dict, why: str, refund: bool = True) -> None:
    await EXTRAS.host_drop(entry["id"])
    if refund:
        await EXTRAS.tok_refund(entry["by"], entry["src"], entry["wk"])
    emoji, name, _ = GAMBLIN_GAMES[entry["kind"]]
    await _sg_dm_user(entry["by"], f"{emoji} Your hosted **{name}** was cancelled: {why}." + (f" Your {HOST_TOKEN_NAME} was given back." if refund else ""))
    await log_event(f"🐾 Hosted {emoji} {name} by <@{entry['by']}> cancelled: {why}." + (" Token refunded." if refund else ""))


async def _run_due_hosts() -> None:
    if not EXTRAS.hosts or GAMBLIN is not None or not (POINTS.ready and EXTRAS.ready):
        return
    now = time.time()
    entry = min(EXTRAS.hosts.values(), key=lambda h: (h["ts"], h["at"]))
    if entry["ts"] > now:
        return
    if now > entry["ts"] + HOST_LATE_SECONDS:
        await _host_cancel_entry(entry, "the table stayed busy for too long")
        return
    if _host_blocked(now) or now < EXTRAS.host_meta["last"] + HOST_COOLDOWN_MIN * 60:
        return                                                       # a daily game goes first / the cooldown is not over: wait
    await EXTRAS.host_drop(entry["id"])                              # removed and saved BEFORE starting, so a restart can't start it twice
    channel, err = await _start_gamblin(entry["kind"], entry["by"], host_id=entry["id"])
    if err:
        entry["tries"] += 1
        if entry["tries"] >= 5:
            await EXTRAS.tok_refund(entry["by"], entry["src"], entry["wk"])
            await _sg_dm_user(entry["by"], f"❌ Your hosted game could not start ({err}). Your {HOST_TOKEN_NAME} was given back.")
            await log_event(f"🐾 Hosted game of <@{entry['by']}> could not start: {err}. Token refunded.")
        else:
            await EXTRAS.host_put(entry)                              # try again on the next tick
        return
    await EXTRAS.host_count(entry["by"])
    EXTRAS.host_meta["last"] = int(now)
    day = _games_day(int(now))
    EXTRAS.host_meta["days"][day] = EXTRAS.host_meta["days"].get(day, 0) + 1
    await EXTRAS.host_meta_save()


async def _host_loop() -> None:
    """Background task: starts the next hosted game when the table is free (checked every 20 seconds)."""
    await bot.wait_until_ready()
    while not (POINTS.ready and EXTRAS.ready):
        await asyncio.sleep(5)
    while True:
        await asyncio.sleep(20)
        try:
            await _run_due_hosts()
        except Exception:
            logger.exception("Hosted-games tick failed")


def _host_game_ended(session) -> None:
    """Done-callback of a hosted game's task (sync): the host's reward."""
    if getattr(session, "shutting_down", False):
        return
    try:
        task = asyncio.get_running_loop().create_task(_after_host_game(session))
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _after_host_game(session) -> None:
    host = getattr(session, "hosted_by", 0)
    if not host or getattr(session, "aborted", False):
        return
    n = sum(1 for p in session.players.values() if p.played and p.uid != host)         # OTHER players who placed a bet that was settled
    joined = len(session.players)                                                       # everybody who pressed "participate" (the host too, if they did)
    reward = min(HOST_REWARD_MAX, HOST_REWARD_PER_PLAYER * n)
    if reward <= 0:
        try:
            await session.channel.send(f"{HOST_TOKEN_EMOJI} Host reward: none this time — {joined} joined in all, but nobody else placed a bet.",
                                       allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
        return
    POINTS.add_balance(host, reward)                                 # like quest rewards: balance only, not "earned"
    EXTRAS.econ_add("in", "host", reward)
    await log_event(f"🐾 Host reward: <@{host}> earned {pamt(reward)} for {n} other player{'s' if n != 1 else ''}.")
    try:
        await session.channel.send(f"{HOST_TOKEN_EMOJI} Host reward: <@{host}> earns **{pfmt(reward)}** — {joined} joined in all, "
                                   f"{n} other player{'s' if n != 1 else ''} placed a bet.", allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


def _host_queue_embed() -> discord.Embed:
    """What is on the table now and what is coming: running game, daily games, scheduled games and hosted games, in time order."""
    e = discord.Embed(title="📋 Game queue", color=discord.Color.gold())
    if GAMBLIN is not None:
        who = f" · hosted by <@{GAMBLIN.hosted_by}>" if GAMBLIN.hosted_by else ""
        e.add_field(name="▶️ Running now", value=f"{GAMBLIN.EMOJI} **{GAMBLIN.NAME}**{who}", inline=False)
    else:
        e.add_field(name="▶️ Running now", value="Nothing. The table is free!", inline=False)
    rows: list[tuple[int, str]] = []
    for g in EXTRAS.daily.get("games", []):
        if g.get("kind") in GAMBLIN_GAMES and g.get("status") == "pending":
            emoji, name, _ = GAMBLIN_GAMES[g["kind"]]
            rows.append((int(g["ts"]), f"<t:{int(g['ts'])}:t> · {emoji} {name} · daily game"))
    for x in POINTS.schedule:
        if x.get("kind") in GAMBLIN_GAMES:
            emoji, name, _ = GAMBLIN_GAMES[x["kind"]]
            rows.append((int(x["ts"]), f"<t:{int(x['ts'])}:t> · {emoji} {name} · scheduled by a manager"))
    for h in sorted(EXTRAS.hosts.values(), key=lambda h: (h["ts"], h["at"])):
        emoji, name, _ = GAMBLIN_GAMES[h["kind"]]
        rows.append((h["ts"], f"<t:{h['ts']}:t> · {emoji} {name} · {HOST_TOKEN_EMOJI} hosted by <@{h['by']}>"))
    rows.sort()
    e.add_field(name="🕒 Coming up", value="\n".join(t for _, t in rows[:12])[:1000] if rows else "Nothing is planned. Book a game with `/host`!", inline=False)
    top = EXTRAS.top_host_week()
    e.add_field(name="👑 Top host this week", value=f"<@{top[0]}> · {top[1]} game{'s' if top[1] != 1 else ''}" if top else "Nobody yet. Be the first!", inline=False)
    e.set_footer(text=f"Daily games always go first · {HOST_MAX_PER_DAY} hosted games a day · /host to book yours")
    return e


@bot.tree.command(name="queue", description="See which games are coming up on the table, including hosted ones.")
async def queue_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    await interaction.response.send_message(embed=_host_queue_embed(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


# ---- /host: two windows (pick a game, then when) ---------------------------------------------------------------------------
class _HostTimeModal(discord.ui.Modal, title="When should it start?"):
    day = discord.ui.TextInput(label="Date (year-month-day)", placeholder="2026-12-26", min_length=8, max_length=10)
    clock = discord.ui.TextInput(label="Time (24-hour, hour:minute)", placeholder="20:30", min_length=3, max_length=5)

    def __init__(self, wiz: "HostWizard") -> None:
        super().__init__()
        self.wiz = wiz
        local = datetime.fromtimestamp(self.wiz.when or (int(time.time()) + 3600), _LIMIT_TZ)
        self.day.default, self.clock.default = local.strftime("%Y-%m-%d"), local.strftime("%H:%M")

    async def on_submit(self, interaction: discord.Interaction) -> None:
        when = _parse_local_dt(f"{str(self.day.value).strip()} {str(self.clock.value).strip()}")
        now = int(time.time())
        if when is None:
            msg = "❌ I couldn't read that. Use a date like `2026-12-26` and a time like `20:30`. Press the 📅 button to try again."
        elif when < now + 60:
            msg = "❌ That time has already passed. Pick a time at least a minute from now."
        elif when > now + HOST_MAX_DAYS_AHEAD * 86400:
            msg = f"❌ That is too far away (the limit is {HOST_MAX_DAYS_AHEAD} days)."
        else:
            self.wiz.mode, self.wiz.when = "custom", when
            await self.wiz._show(interaction)
            return
        await interaction.response.send_message(msg, ephemeral=True)


class HostWizard(discord.ui.View):
    """/host in two windows: 1) pick the game, 2) start as soon as possible or at a time you choose, then Confirm."""

    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=600)
        self.owner_id = owner_id
        self.step = "game"
        self.kind: str | None = None
        self.mode, self.when = "now", 0
        self.done = False
        self._render()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def current_embed(self) -> discord.Embed:
        return self._render()

    def _add(self, label: str, cb, row: int, style=discord.ButtonStyle.secondary, emoji: str | None = None, disabled: bool = False) -> None:
        btn = discord.ui.Button(label=label, style=style, emoji=emoji, row=row, disabled=disabled)
        btn.callback = cb
        self.add_item(btn)

    async def _show(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content=None, embed=self._render(), view=self)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="✖️ Cancelled. Nothing was booked and no token was used.", embed=None, view=None)

    def _pick(self, kind: str):
        async def cb(interaction: discord.Interaction) -> None:
            self.kind = kind
            await self._show(interaction)
        return cb

    def _render(self) -> discord.Embed:
        self.clear_items()
        uid = self.owner_id
        free, paid = EXTRAS.tok_counts(uid)
        e = discord.Embed(color=discord.Color.gold())
        e.set_footer(text="Nothing is booked until you press Confirm on the second window.")
        if self.step == "game":
            e.title = f"{HOST_TOKEN_EMOJI} Host your own game — window 1 of 2: pick a game"
            e.description = (
                f"You have: **{free}** free {HOST_TOKEN_NAME if free == 1 else HOST_TOKEN_NAME_PLURAL} this week + **{paid}** bought.\n\n"
                "**How it works — please read** 🐾\n"
                f"• Hosting costs **1 {HOST_TOKEN_NAME}**. Everybody gets **{HOST_TOKEN_FREE} free every week** (it expires on Sunday night), "
                f"claiming a weekly quest in `/quest` gives **+1 more**, or you can buy one in `/shop` → **Misc** ({pamt(HOST_TOKEN_PRICE)}). Bought ones never expire.\n"
                "• You pick a game and **when**: right away or at a time you choose. I run it in the Gamblin channel like the daily games.\n"
                f"• 🎁 **You earn points too:** **{pamt(HOST_REWARD_PER_PLAYER)}** for every OTHER player who joins and plays (up to {pamt(HOST_REWARD_MAX)}). Milo pays it, not the players.\n"
                "• It does **not** count as \"today's game\" for quests (it still counts for \"play any Gamblin game\").\n"
                "• Only **one game runs at a time**. If the table is busy or a daily game is on, you wait in a **queue** and I tell you the time. "
                "**Daily games always go first.**\n"
                f"• Fair play: at least **{HOST_COOLDOWN_MIN} minutes** between hosted games, **{HOST_MAX_PER_DAY} hosted games a day** for the whole server, "
                "**one booking per person**. Cancel before it starts and you get your token back.\n\n"
                "**Pick the game you want to host:**")
            for i, (kind, (emoji, name, _)) in enumerate(GAMBLIN_GAMES.items()):
                self._add(name, self._pick(kind), i // 4, discord.ButtonStyle.success if kind == self.kind else discord.ButtonStyle.secondary, emoji=emoji)
            self._add("Next", self._to_when, 2, discord.ButtonStyle.primary, emoji="▶️", disabled=self.kind is None)
            self._add("See the queue", self._queue, 2, emoji="📋")
            self._add("Cancel", self._cancel, 2, discord.ButtonStyle.danger, emoji="✖️")
            return e
        emoji, name, _ = GAMBLIN_GAMES[self.kind]
        want = 0 if self.mode == "now" else self.when
        slot, notes, err = _host_plan(want)
        e.title = f"{HOST_TOKEN_EMOJI} Host your own game — window 2 of 2: when?"
        lines = [f"🎮 Game: **{emoji} {name}**",
                 f"💰 Cost: **1 {HOST_TOKEN_NAME}** (you have {free} free + {paid} bought)",
                 "",
                 "• ▶️ **Start as soon as possible** — right away if the table is free, otherwise as soon as it is.",
                 "• 📅 **Pick a date & time** — type when you want it (24-hour clock).",
                 ""]
        if err:
            lines.append(f"❌ **{err}**")
        else:
            pos = _host_position(slot, int(time.time()))
            lines.append(f"🕒 **Planned start: {'right away' if slot <= time.time() + 30 else f'<t:{slot}:f> (<t:{slot}:R>)'}** · queue position **#{pos}**")
            lines += notes
        if free + paid <= 0:
            lines.append(f"\n❌ You have no {HOST_TOKEN_NAME}. Claim a weekly quest or buy one in `/shop` → Misc.")
        lines.append(f"\n🎁 You earn {pamt(HOST_REWARD_PER_PLAYER)} per other player (max {pamt(HOST_REWARD_MAX)}) · not counted as today's game · daily games go first.")
        e.description = "\n".join(lines)
        self._add("Start as soon as possible", self._set_mode("now"), 0, discord.ButtonStyle.success if self.mode == "now" else discord.ButtonStyle.secondary, emoji="▶️")
        self._add("Pick a date & time", self._time_modal, 0, discord.ButtonStyle.success if self.mode == "custom" else discord.ButtonStyle.secondary, emoji="📅")
        self._add("Back", self._to_game, 1, emoji="◀️")
        self._add("Confirm", self._confirm, 1, discord.ButtonStyle.success, emoji="✅", disabled=bool(err) or free + paid <= 0)
        self._add("Cancel", self._cancel, 1, discord.ButtonStyle.danger, emoji="✖️")
        return e

    async def _queue(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=_host_queue_embed(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def _to_when(self, interaction: discord.Interaction) -> None:
        self.step = "when"
        await self._show(interaction)

    async def _to_game(self, interaction: discord.Interaction) -> None:
        self.step = "game"
        await self._show(interaction)

    def _set_mode(self, mode: str):
        async def cb(interaction: discord.Interaction) -> None:
            self.mode = mode
            await self._show(interaction)
        return cb

    async def _time_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_HostTimeModal(self))

    async def _confirm(self, interaction: discord.Interaction) -> None:
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="⏳ One moment…", embed=None, view=None)
        ok, text = await _host_book(self.owner_id, self.kind, 0 if self.mode == "now" else self.when)
        await interaction.edit_original_response(content=text)


class HostBookingView(discord.ui.View):
    """/host when you already have a booking: see it, or cancel it for your token back."""

    def __init__(self, owner_id: int, hid: str) -> None:
        super().__init__(timeout=300)
        self.owner_id, self.hid = owner_id, hid

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    @discord.ui.button(label="Cancel my booking (get my token back)", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = EXTRAS.hosts.get(self.hid)
        self.stop()
        if entry is None or entry["by"] != self.owner_id:
            await interaction.response.edit_message(content="That booking has already started or is gone.", embed=None, view=None)
            return
        await _host_cancel_entry(entry, "you cancelled it")
        await interaction.response.edit_message(content=f"🗑️ Cancelled. Your {HOST_TOKEN_NAME} was given back. Use `/host` to book another game.", embed=None, view=None)

    @discord.ui.button(label="See the queue", emoji="📋", style=discord.ButtonStyle.secondary)
    async def queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(embed=_host_queue_embed(), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary)
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="👍", embed=None, view=None)


def _host_booking_embed(entry: dict) -> discord.Embed:
    emoji, name, _ = GAMBLIN_GAMES[entry["kind"]]
    pos = _host_position(entry["ts"], entry["at"], exclude=entry["id"])
    free, paid = EXTRAS.tok_counts(entry["by"])
    return discord.Embed(title=f"{HOST_TOKEN_EMOJI} Your hosted game", color=discord.Color.gold(), description=(
        f"🎮 **{emoji} {name}**\n🕒 Planned for <t:{entry['ts']}:f> (<t:{entry['ts']}:R>) · queue position **#{pos}**\n"
        f"You have {free} free + {paid} bought {HOST_TOKEN_NAME_PLURAL} left.\n\n"
        "You can only have one booking at a time. Cancel it below if you want to change the game or the time."))


@bot.tree.command(name="host", description=f"Spend a {HOST_TOKEN_NAME} to host your own Gamblin game, now or at a time you choose."[:100])
async def host_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    uid = interaction.user.id
    blocked = frozen_block(uid)
    if blocked:
        await interaction.response.send_message(blocked, ephemeral=True)
        return
    existing = next((h for h in EXTRAS.hosts.values() if h["by"] == uid), None)
    if existing is not None:
        await interaction.response.send_message(embed=_host_booking_embed(existing), view=HostBookingView(uid, existing["id"]), ephemeral=True)
        return
    wiz = HostWizard(uid)
    await interaction.response.send_message(embed=wiz.current_embed(), view=wiz, ephemeral=True)


# ---- /shop -> Misc: the token is sold here (it is not a cosmetic, so it has its own small screen) -----------------------------
def _shop_misc_embed(uid: int) -> discord.Embed:
    free, paid = EXTRAS.tok_counts(uid)
    e = discord.Embed(title="🧰 Misc", color=discord.Color.gold(),
                      description=f"Useful extras. Your balance: **{pfmt(POINTS.points(uid))}**")
    e.add_field(name=f"{HOST_TOKEN_EMOJI} {HOST_TOKEN_NAME} — {pamt(HOST_TOKEN_PRICE)}", inline=False, value=(
        "Lets you host your own Gamblin game with `/host`: you pick the game and when it starts, and you earn "
        f"{pamt(HOST_REWARD_PER_PLAYER)} for every other player who joins.\n"
        f"You get **{HOST_TOKEN_FREE} free every week** (it expires on Sunday night) and **+1** for claiming a weekly quest. **Bought ones never expire.**\n"
        f"You have: **{free}** free this week + **{paid}** bought."))
    e.set_footer(text="Misc items are not cosmetics. They are used up when you use them.")
    return e


async def _misc_buy(uid: int) -> str:
    if not (POINTS.ready and EXTRAS.ready):
        return _POINTS_UNAVAILABLE
    blocked = frozen_block(uid) or gamblin_block_text("`/shop`")
    if blocked:
        return blocked
    price = HOST_TOKEN_PRICE
    if POINTS.points(uid) < price:
        return f"🧰 A {HOST_TOKEN_NAME} costs {pfmt(price)} and you have {pfmt(POINTS.points(uid))}. Keep grinding! 💪"
    POINTS.add_balance(uid, -price)                                  # no await between the check above and this line
    try:
        await EXTRAS.tok_add_paid(uid)
    except StoreError:
        POINTS.add_balance(uid, price)
        return "I couldn't save that just now. Nothing was taken. Try again in a moment."
    EXTRAS.econ_add("out", "shop", price)
    EXTRAS.quest_progress(uid, "spend", price)
    await log_event(f"🛍️ `/shop` <@{uid}> bought a {HOST_TOKEN_NAME} for {price:,}")
    free, paid = EXTRAS.tok_counts(uid)
    return f"🎉 You bought **1 {HOST_TOKEN_NAME}** for {pfmt(price)}! You now have {free} free + {paid} bought. Use `/host` to host a game."


class ShopMiscView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.buy_btn.label = f"Buy 1 · {pamt(HOST_TOKEN_PRICE)}"[:80]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Open your own with `/shop` 🐾", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Buy", emoji="🛒", style=discord.ButtonStyle.success)
    async def buy_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = self.owner_id
        if POINTS.points(uid) < HOST_TOKEN_PRICE:
            await interaction.response.send_message(f"🧰 A {HOST_TOKEN_NAME} costs {pfmt(HOST_TOKEN_PRICE)} and you have {pfmt(POINTS.points(uid))}. Keep grinding! 💪", ephemeral=True)
            return
        await interaction.response.edit_message(
            content=f"🛍️ Buy **1 {HOST_TOKEN_NAME}** for **{pfmt(HOST_TOKEN_PRICE)}**? You have {pfmt(POINTS.points(uid))}. It is used up when you host a game.",
            embed=None, view=ShopMiscConfirmView(uid))

    @discord.ui.button(label="Back", emoji="↩️", style=discord.ButtonStyle.secondary)
    async def back_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content=None, embed=_shop_home_embed(self.owner_id), view=ShopHomeView(self.owner_id))


class ShopMiscConfirmView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=60)
        self.owner_id, self.used = owner_id, False
        self.confirm_btn.label = f"Buy ({pamt(HOST_TOKEN_PRICE)})"[:80]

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
        text = await _misc_buy(self.owner_id)
        await interaction.response.edit_message(content=text, embed=_shop_misc_embed(self.owner_id), view=ShopMiscView(self.owner_id))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.used = True
        self.stop()
        await interaction.response.edit_message(content="Cancelled — nothing bought. 🐾", embed=_shop_misc_embed(self.owner_id), view=ShopMiscView(self.owner_id))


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
             "status": "scheduled", "ch": 0, "msg": 0, "at": now}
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


@bot.tree.command(name="meetjoin", description="Enter a private voice meeting with its code and password.")
async def meetjoin_slash(interaction: discord.Interaction):
    if interaction.guild is not None and not is_allowed_guild(interaction.guild.id):
        await interaction.response.send_message("This bot is not configured for this server.", ephemeral=True)
        return
    if not (POINTS.ready and EXTRAS.ready):
        await interaction.response.send_message(_POINTS_UNAVAILABLE, ephemeral=True)
        return
    only = [m for m in EXTRAS.meetings.values()]
    await interaction.response.send_modal(_MtJoinModal(only[0]["id"] if len(only) == 1 else None))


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


class _MtTimeModal(discord.ui.Modal, title="When does it start?"):
    day = discord.ui.TextInput(label="Date (year-month-day)", placeholder="2026-12-26", min_length=8, max_length=10)
    clock = discord.ui.TextInput(label="Time (24-hour, hour:minute)", placeholder="20:30", min_length=3, max_length=5)

    def __init__(self, wiz: "MeetWizard") -> None:
        super().__init__()
        self.wiz = wiz
        local = datetime.fromtimestamp(wiz.start or (int(time.time()) + 3600), _LIMIT_TZ)
        self.day.default, self.clock.default = local.strftime("%Y-%m-%d"), local.strftime("%H:%M")

    async def on_submit(self, interaction: discord.Interaction) -> None:
        when = _parse_local_dt(f"{str(self.day.value).strip()} {str(self.clock.value).strip()}")
        now = int(time.time())
        if when is None:
            msg = "❌ I couldn't read that. Use a date like `2026-12-26` and a time like `20:30`. Press the 📅 button to try again."
        elif when < now + 60:
            msg = "❌ That time has already passed. Pick a time at least a minute from now."
        elif when > now + MEETING_MAX_DAYS_AHEAD * 86400:
            msg = f"❌ That is too far away (the limit is {MEETING_MAX_DAYS_AHEAD} days)."
        else:
            self.wiz.start = when
            await self.wiz._show(interaction)
            return
        await interaction.response.send_message(msg, ephemeral=True)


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


class MeetWizard(discord.ui.View):
    """/meet → schedule: 1) title + length, 2) when, 3) who to invite, 4) password + size, 5) check and confirm. Nothing happens until Confirm."""

    def __init__(self, owner_id: int, guild) -> None:
        super().__init__(timeout=900)
        self.owner_id, self.guild = owner_id, guild
        self.step = "what"
        self.title, self.minutes = "Meeting", 60
        self.start = 0                                              # 0 = right now
        self.selected: set[int] = set()
        self.page = 0
        self.pw = ""                                                # "" = Milo makes one
        self.max = 10
        self.done = False
        self._render()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def current_embed(self) -> discord.Embed:
        return self._render()

    def plan(self) -> dict:
        return {"title": self.title, "minutes": self.minutes, "start": self.start, "invites": sorted(self.selected), "max": self.max, "pw": self.pw}

    def _add(self, label: str, cb, row: int, style=discord.ButtonStyle.secondary, emoji: str | None = None, disabled: bool = False) -> None:
        btn = discord.ui.Button(label=label, style=style, emoji=emoji, row=row, disabled=disabled)
        btn.callback = cb
        self.add_item(btn)

    def _nav(self, row: int, next_ok: bool = True) -> None:
        i = _MT_STEPS.index(self.step)
        if i:
            self._add("Back", lambda it: self._go(it, _MT_STEPS[i - 1]), row, emoji="◀️")
        self._add("Next", lambda it: self._go(it, _MT_STEPS[i + 1]), row, discord.ButtonStyle.primary, emoji="▶️", disabled=not next_ok)
        self._add("Cancel", self._cancel, row, discord.ButtonStyle.danger, emoji="✖️")

    async def _go(self, interaction: discord.Interaction, step: str) -> None:
        self.step = step
        await self._show(interaction)

    async def _show(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content=None, embed=self._render(), view=self)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="✖️ Cancelled. Nothing was scheduled.", embed=None, view=None)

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
                self._add(_mt_length({"start": 0, "end": mins * 60}), self._pick_minutes(mins), 1, discord.ButtonStyle.success if mins == self.minutes else discord.ButtonStyle.secondary)
            self._nav(2)
        elif self.step == "when":
            room, start, end, err = _mt_validate(self.owner_id, self.plan())
            e.description = ("**When does it start?**\n\n"
                             f"Right now: **{'right away' if not self.start else f'<t:{self.start}:F> (<t:{self.start}:R>)'}**\n"
                             "• ▶️ **Start now** — I open the room in a few seconds.\n• 📅 **Pick date & time** — type a date and a 24-hour time.\n\n"
                             + (f"✅ A room is free then: <#{room}>" if err is None else f"❌ {err}"))
            self._add("Start now", self._pick_now, 0, discord.ButtonStyle.success if not self.start else discord.ButtonStyle.secondary, emoji="▶️")
            self._add("Pick date & time", self._time_modal, 0, discord.ButtonStyle.success if self.start else discord.ButtonStyle.secondary, emoji="📅")
            self._nav(1, next_ok=err is None)
        elif self.step == "who":
            people = self.members()
            pages = max(1, -(-len(people) // _SG_PAGE))
            self.page = min(self.page, pages - 1)
            chunk = people[self.page * _SG_PAGE:(self.page + 1) * _SG_PAGE]
            names = ", ".join(m.display_name for m in people if m.id in self.selected)
            e.description = ("**👥 Who do you want to invite?**\n\nTap a name to invite them (**green = invited**). Tap again to remove. You don't need to pick yourself: you are the host.\n"
                             "Invited people get a private message with **Accept / Decline** and can join **without the password**.\n"
                             "You can also invite nobody and just share the password.\n\n"
                             f"Page **{self.page + 1}/{pages}** · invited **{len(self.selected)}**: " + (names[:700] if names else "nobody yet"))
            for k, m in enumerate(chunk):
                self._add((m.display_name or str(m.id))[:20], self._toggle(m.id), k // 5, discord.ButtonStyle.success if m.id in self.selected else discord.ButtonStyle.secondary)
            self._add("Clear", self._clear, 3, emoji="🧹", disabled=not self.selected)
            self._add("Previous people", self._page_move(-1), 3, emoji="⬅️", disabled=self.page == 0)
            self._add("More people", self._page_move(1), 3, emoji="➡️", disabled=self.page >= pages - 1)
            self._nav(4)
        elif self.step == "secret":
            e.description = ("**🔑 Password and size**\n\nPeople who are **not** invited need a password to get in. "
                             f"Right now: **{'I make a random one for you' if not self.pw else 'your own password (hidden)'}**.\n"
                             "• 🎲 **Make one for me** — a random 6-letter password. I show it to you **once**, when you confirm.\n"
                             "• ✏️ **I'll type my own** — 4 to 20 letters or numbers.\n\n"
                             f"**How many people at most?** (you + invited + people who use the password) — now **{self.max}**.")
            self._add("Make one for me", self._auto_pw, 0, discord.ButtonStyle.success if not self.pw else discord.ButtonStyle.secondary, emoji="🎲")
            self._add("I'll type my own", self._pw_modal, 0, discord.ButtonStyle.success if self.pw else discord.ButtonStyle.secondary, emoji="✏️")
            for mx in _MT_MAXES:
                self._add(f"{mx} people", self._pick_max(mx), 1, discord.ButtonStyle.success if mx == self.max else discord.ButtonStyle.secondary)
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
        await interaction.response.send_modal(_MtTimeModal(self))

    async def _pw_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_MtPasswordModal(self))

    async def _pick_now(self, interaction: discord.Interaction) -> None:
        self.start = 0
        await self._show(interaction)

    async def _auto_pw(self, interaction: discord.Interaction) -> None:
        self.pw = ""
        await self._show(interaction)

    def _pick_minutes(self, mins: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.minutes = mins
            await self._show(interaction)
        return cb

    def _pick_max(self, mx: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.max = mx
            await self._show(interaction)
        return cb

    def _toggle(self, uid: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.selected.symmetric_difference_update({uid})
            await self._show(interaction)
        return cb

    async def _clear(self, interaction: discord.Interaction) -> None:
        self.selected.clear()
        await self._show(interaction)

    def _page_move(self, delta: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.page += delta
            await self._show(interaction)
        return cb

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


class MeetPanel(discord.ui.View):
    """/meet: schedule a new meeting, or manage the ones you have (cancel/end, new password)."""

    def __init__(self, owner_id: int, guild) -> None:
        super().__init__(timeout=600)
        self.owner_id, self.guild = owner_id, guild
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

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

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


async def _sg_resume() -> None:
    await bot.wait_until_ready()
    while not EXTRAS.ready:
        await asyncio.sleep(2)
    _sg_ensure_task()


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


class SurpriseConfirmView(discord.ui.View):
    """Preview → (pick the voting time) → Confirm / Cancel. Only the giver can press."""

    def __init__(self, owner_id: int, plan: dict) -> None:
        super().__init__(timeout=300)
        self.owner_id, self.plan, self.hours = owner_id, plan, SURPRISE_DEFAULT_HOURS
        self.message: discord.Message | None = None
        self.done = False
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

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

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
_SG_PAGE = 15                                                          # name buttons per page: 3 rows of 5 (the other 2 rows hold the controls)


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


class _SgTimeModal(discord.ui.Modal, title="When should it be sent?"):
    day = discord.ui.TextInput(label="Date (year-month-day)", placeholder="2026-12-25", min_length=8, max_length=10)
    clock = discord.ui.TextInput(label="Time (24-hour, hour:minute)", placeholder="00:00", min_length=3, max_length=5)

    def __init__(self, wiz: "SurpriseWizard") -> None:
        super().__init__()
        self.wiz = wiz
        ts = wiz.when_ts() or (int(time.time()) + 3600)
        local = datetime.fromtimestamp(ts, _LIMIT_TZ)
        self.day.default, self.clock.default = local.strftime("%Y-%m-%d"), local.strftime("%H:%M")

    async def on_submit(self, interaction: discord.Interaction) -> None:
        when = _parse_local_dt(f"{str(self.day.value).strip()} {str(self.clock.value).strip()}")
        now = int(time.time())
        if when is None:
            msg = "❌ I couldn't read that. Use a date like `2026-12-25` and a time like `00:00`. Press the 📅 button to try again."
        elif when < now + 60:
            msg = "❌ That time has already passed. Pick a time at least a minute from now."
        elif when > now + SURPRISE_MAX_DAYS_AHEAD * 86400:
            msg = f"❌ That is too far away (the limit is {SURPRISE_MAX_DAYS_AHEAD} days)."
        else:
            self.wiz.when_mode, self.wiz.when_custom = "custom", when
            await self.wiz._show(interaction)
            return
        await interaction.response.send_message(msg, ephemeral=True)


class SurpriseWizard(discord.ui.View):
    """The whole surprise set up with buttons, one screen at a time. Nothing is sent or taken until the very last Confirm."""

    def __init__(self, owner_id: int, guild) -> None:
        super().__init__(timeout=900)
        self.owner_id, self.guild = owner_id, guild
        self.step = "intro"
        self.amt = 100
        self.theme = "general"
        self.text, self.text_custom = SURPRISE_THEMES["general"]["default_text"], False
        self.find: bool | None = None
        self.hours = SURPRISE_DEFAULT_HOURS
        self.when_mode, self.when_custom = "default", 0                # default = the theme's own date (or right away if it has none)
        self.selected: set[int] = set()
        self.all_flag = False                                          # "Everyone" was pressed and nothing was changed since → @everyone
        self.page = 0
        self.gap = 0
        self.message: discord.Message | None = None
        self.done = False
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
    def _add(self, label: str, cb, row: int, style=discord.ButtonStyle.secondary, emoji: str | None = None, disabled: bool = False) -> None:
        btn = discord.ui.Button(label=label, style=style, emoji=emoji, row=row, disabled=disabled)
        btn.callback = cb
        self.add_item(btn)

    def _nav(self, row: int, next_ok: bool = True, next_label: str = "Next") -> None:
        i = _SG_STEPS.index(self.step)
        self._add("Back", lambda it: self._go(it, _SG_STEPS[i - 1]), row, emoji="◀️")
        self._add(next_label, lambda it: self._go(it, _SG_STEPS[i + 1]), row, discord.ButtonStyle.primary, emoji="▶️", disabled=not next_ok)
        self._add("Cancel", self._cancel, row, discord.ButtonStyle.danger, emoji="✖️")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    async def _go(self, interaction: discord.Interaction, step: str) -> None:
        self.step = step
        await self._show(interaction)

    async def _show(self, interaction: discord.Interaction) -> None:
        embed = self._render()
        await interaction.response.edit_message(content=None, embed=embed, view=self)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content="✖️ Setup cancelled. Nothing was sent and nothing was taken. Type `?surprise` any time to start again.", embed=None, view=None)

    async def on_timeout(self) -> None:
        if not self.done and self.message is not None:
            try:
                await self.message.edit(content="⌛ This setup timed out (15 minutes). Nothing was sent. Type `?surprise` to start again.", embed=None, view=None)
            except discord.HTTPException:
                pass

    def current_embed(self) -> discord.Embed:
        return self._render()

    # ---- one screen per step ----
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
            self._add("Yes — play the game", self._pick_find(True), 0, discord.ButtonStyle.success if self.find is True else discord.ButtonStyle.secondary, emoji="✅")
            self._add("No — just a gift", self._pick_find(False), 0, discord.ButtonStyle.success if self.find is False else discord.ButtonStyle.secondary, emoji="❌")
            if self.find:
                for h in SURPRISE_VOTE_HOURS:
                    self._add(f"{h} h" + (" (usual)" if h == SURPRISE_DEFAULT_HOURS else ""), self._pick_hours(h), 1,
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
            self._add("Right away", self._pick_when("now"), 0, discord.ButtonStyle.success if not ts else discord.ButtonStyle.secondary, emoji="▶️")
            if theme_ts:
                self._add(f"{th['name']} date", self._pick_when("default"), 0,
                          discord.ButtonStyle.success if (self.when_mode == "default" and ts) else discord.ButtonStyle.secondary, emoji=th["emoji"])
            self._add("Pick date & time", self._time_modal, 0, discord.ButtonStyle.success if self.when_mode == "custom" else discord.ButtonStyle.secondary, emoji="📅")
            self._nav(1, next_ok=not bad)
        elif self.step == "people":
            people = self.members()
            pages = max(1, -(-len(people) // _SG_PAGE))
            self.page = min(self.page, pages - 1)
            chunk = people[self.page * _SG_PAGE:(self.page + 1) * _SG_PAGE]
            sel_names = [m.display_name for m in people if m.id in self.selected]
            e.description = ("**👥 Who gets the gift?**\n\nTap a name to select it (**green = selected**). Tap again to un-select.\n"
                             "• **Everyone** selects all, **Clear** un-selects all. Use ◀️ ▶️ to see more people.\n\n"
                             "⚠️ **IMPORTANT: select YOURSELF too!** If you are the only one without a gift, everybody will guess it was you. "
                             "You don't lose anything for it: you only pay for the **other** people.\n\n"
                             f"Page **{self.page + 1}/{pages}** · selected **{len(self.selected)}**" + (" (everyone)" if self.all_flag else "") + ": "
                             + (", ".join(sel_names)[:700] if sel_names else "nobody yet")
                             + ("" if self.owner_id in self.selected or not self.selected else "\n\n⚠️ **You are not selected yet.**"))
            for k, m in enumerate(chunk):
                mine = m.id == self.owner_id
                self._add((m.display_name or str(m.id))[:20] + (" (you)" if mine else ""), self._toggle(m.id), k // 5,
                          discord.ButtonStyle.success if m.id in self.selected else discord.ButtonStyle.secondary)
            self._add("Everyone", self._select_all, 3, emoji="🌍")
            self._add("Clear", self._clear, 3, emoji="🧹", disabled=not self.selected)
            self._add("Previous people", self._page_move(-1), 3, emoji="⬅️", disabled=self.page == 0)
            self._add("More people", self._page_move(1), 3, emoji="➡️", disabled=self.page >= pages - 1)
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
                self._add(label, self._pick_gap(g), k // 3, discord.ButtonStyle.success if g == self.gap else discord.ButtonStyle.secondary)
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
        await interaction.response.send_modal(_SgTimeModal(self))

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

    def _pick_find(self, value: bool):
        async def cb(interaction: discord.Interaction) -> None:
            self.find = value
            await self._show(interaction)
        return cb

    def _pick_hours(self, hours: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.hours = hours
            await self._show(interaction)
        return cb

    def _pick_when(self, mode: str):
        async def cb(interaction: discord.Interaction) -> None:
            self.when_mode = mode
            await self._show(interaction)
        return cb

    def _pick_gap(self, gap: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.gap = gap
            await self._show(interaction)
        return cb

    def _toggle(self, uid: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.selected.symmetric_difference_update({uid})
            self.all_flag = False
            await self._show(interaction)
        return cb

    async def _select_all(self, interaction: discord.Interaction) -> None:
        self.selected = {m.id for m in self.members()}
        self.all_flag = True
        await self._show(interaction)

    async def _clear(self, interaction: discord.Interaction) -> None:
        self.selected.clear()
        self.all_flag = False
        await self._show(interaction)

    def _page_move(self, delta: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.page += delta
            await self._show(interaction)
        return cb


# ---- the guide ---------------------------------------------------------------------------------------------------------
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



@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    if message.guild is not None and not is_allowed_guild(message.guild.id):
        return

    if message.content.startswith("?send "):
        await _handle_send_command(message)
        return

    if message.content.strip().lower() == "?rolemenu":
        await _handle_rolemenu_command(message)
        return

    if message.content.strip().lower() == "?updatedb":
        await _handle_updatedb_command(message)
        return

    _first_word = message.content.strip().lower().split(None, 1)[0] if message.content.strip() else ""
    if _first_word in _SG_WORDS:                       # hidden: ?surprise / ?shelp / ?eventgive (work in DMs; allowed people only)
        if await _handle_surprise_message(message, _first_word) is not False:
            return
    if _first_word == "?gamblin":
        await _handle_gamblin_command(message)
        return
    if _first_word in _MGR_WORDS:
        if await _handle_manager_command(message, _first_word) is not False:
            return  # a Manager used it. Everyone else falls through, untouched.

    if not AUTO_RESPONSES:
        return
    content_lower = message.content.strip().lower()
    if content_lower in AUTO_RESPONSES:
        await message.channel.send(AUTO_RESPONSES[content_lower])


# ---------------------------------------------------------------------------
# Cat-themed welcome message for new members (no database -- posted live)
# ---------------------------------------------------------------------------
@bot.event
async def on_member_join(member: discord.Member):
    if not is_allowed_guild(member.guild.id):
        return
    if not WELCOME_CHANNEL_ID:
        return

    channel = member.guild.get_channel(WELCOME_CHANNEL_ID)
    if channel is None:
        logger.warning(
            "WELCOME_CHANNEL_ID %s not found in guild %s", WELCOME_CHANNEL_ID, member.guild.id
        )
        return

    text = random.choice(WELCOME_MESSAGES).format(emoji=MILO_EMOJI, user=member.mention)
    try:
        await channel.send(text)
    except discord.Forbidden:
        logger.warning("Missing permission to send welcome message in channel %s", WELCOME_CHANNEL_ID)


# ---------------------------------------------------------------------------
# Persistent button handling (no database)
#
# This raw on_interaction listener fires for every interaction the bot
# receives, regardless of whether a matching View object exists in memory,
# so it keeps working after restarts as long as the message + button exist.
# ---------------------------------------------------------------------------
async def _handle_join_interested_click(interaction: discord.Interaction, custom_id: str) -> None:
    if not is_allowed_guild(interaction.guild_id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    raw_id = custom_id[len(JOIN_BUTTON_PREFIX):]
    try:
        author_id = int(raw_id)
    except ValueError:
        logger.error("Received malformed join button custom_id: %r", custom_id)
        await interaction.response.send_message(
            "Sorry, I couldn't read who posted this request.", ephemeral=True
        )
        return

    clicker_id = interaction.user.id

    if clicker_id == author_id:
        await interaction.response.send_message(
            "You can't join your own request!", ephemeral=True
        )
        return

    await interaction.response.send_message(f"<@{clicker_id}> is joining <@{author_id}>")


async def _handle_self_role_click(interaction: discord.Interaction, custom_id: str) -> None:
    if not is_allowed_guild(interaction.guild_id):
        await interaction.response.send_message(
            "This bot is not configured for this server.", ephemeral=True
        )
        return

    raw_id = custom_id[len(SELF_ROLE_BUTTON_PREFIX):]
    try:
        role_id = int(raw_id)
    except ValueError:
        logger.error("Received malformed self-role button custom_id: %r", custom_id)
        await interaction.response.send_message(
            "Sorry, that role button looks broken.", ephemeral=True
        )
        return

    guild = interaction.guild
    member = interaction.user
    if guild is None or not isinstance(member, discord.Member):
        await interaction.response.send_message(
            "This only works inside a server.", ephemeral=True
        )
        return

    role = guild.get_role(role_id)
    if role is None:
        await interaction.response.send_message(
            "That role doesn't exist anymore.", ephemeral=True
        )
        return

    try:
        if role in member.roles:
            await member.remove_roles(role, reason="Self-assign role button (removed)")
            await interaction.response.send_message(f"➖ Removed **{role.name}**.", ephemeral=True)
        else:
            await member.add_roles(role, reason="Self-assign role button (added)")
            await interaction.response.send_message(f"➕ Gave you **{role.name}**! {MILO_EMOJI}", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message(
            "I don't have permission to manage that role -- make sure Milo's role "
            "is above it in Server Settings → Roles, and that Milo has the "
            "Manage Roles permission.",
            ephemeral=True,
        )


@bot.event
async def on_interaction(interaction: discord.Interaction):
    try:
        if interaction.type != discord.InteractionType.component:
            return  # Slash commands are handled by the tree, not here.

        data = interaction.data or {}
        custom_id = data.get("custom_id", "")

        if custom_id.startswith(JOIN_BUTTON_PREFIX):
            await _handle_join_interested_click(interaction, custom_id)
        elif custom_id.startswith(SELF_ROLE_BUTTON_PREFIX):
            await _handle_self_role_click(interaction, custom_id)
        elif custom_id.startswith(THINK_BUTTON_PREFIX):
            await _handle_think_click(interaction, custom_id)
        elif custom_id.startswith(GAMBLIN_PREFIX):
            await handle_gamblin_click(interaction, custom_id)
        elif custom_id.startswith(BJ_PREFIX):
            await handle_bj_click(interaction, custom_id)
        elif custom_id.startswith(DK_PREFIX):
            await handle_dk_click(interaction, custom_id)
        elif custom_id.startswith(RL_PREFIX):
            await handle_rl_click(interaction, custom_id)
        elif custom_id.startswith(LD_PREFIX):
            await handle_pick_click(interaction, custom_id, LuckyDiceSession)
        elif custom_id.startswith(HL_PREFIX):
            await handle_pick_click(interaction, custom_id, HiLoSession)
        elif custom_id.startswith(CR_PREFIX):
            await handle_cr_click(interaction, custom_id)
        elif custom_id.startswith(PD_PREFIX):
            await handle_pd_click(interaction, custom_id)
        elif custom_id.startswith(SV_PREFIX):
            await handle_sv_click(interaction, custom_id)
        elif custom_id.startswith(MT_PREFIX):
            await handle_mt_click(interaction, custom_id)
        # else: not a button we recognize -- ignore silently.

    except Exception:
        logger.exception("Unexpected error handling a button interaction")
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Something went wrong handling that button.", ephemeral=True
                )
        except Exception:
            # If we can't even send the error message, just swallow it --
            # we must never let a button click crash the bot.
            pass


# ---------------------------------------------------------------------------
# Lifecycle logging
# ---------------------------------------------------------------------------
@bot.event
async def on_ready():
    logger.info("Logged in as %s (ID: %s)", bot.user, bot.user.id)
    logger.info("Connected to %d guild(s).", len(bot.guilds))
    if ALLOWED_GUILD_ID:
        logger.info("Restricted to guild ID: %s", ALLOWED_GUILD_ID)
    else:
        logger.info("ALLOWED_GUILD_ID not set -- bot will respond in any guild it's in.")

    # Set an online status with a custom status message, so the bot shows
    # up as online with a bio-like line under its name in the member list.
    # Safe to call again on every reconnect (idempotent).
    try:
        await bot.change_presence(
            status=discord.Status.online,
            activity=discord.CustomActivity(name=BOT_CUSTOM_STATUS),
        )
    except Exception:
        logger.exception("Failed to set bot presence/status")

    logger.info("Milo is ready.")


@bot.event
async def on_disconnect():
    logger.warning("Disconnected from Discord Gateway. discord.py will try to reconnect.")


@bot.event
async def on_resumed():
    logger.info("Discord Gateway session resumed.")


# ---------------------------------------------------------------------------
# Tiny HTTP server so Render's Free Web Service sees an open port.
# Runs concurrently with the Discord Gateway connection in the same process.
# ---------------------------------------------------------------------------
async def handle_root(request: web.Request) -> web.Response:
    return web.Response(text="Milo is running.")


async def handle_health(request: web.Request) -> web.Response:
    return web.Response(text="OK", status=200)


async def start_http_server() -> None:
    app = web.Application()
    app.add_routes(
        [
            web.get("/", handle_root),
            web.get("/health", handle_health),
        ]
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("HTTP health server listening on 0.0.0.0:%d", PORT)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
_background_tasks: set[asyncio.Task] = set()


async def main() -> None:
    logger.info("Starting Milo...")
    await start_http_server()

    # Render stops a service with SIGTERM and kills it ~30 seconds later. By
    # default Python would just die on SIGTERM; instead, close() so unsaved
    # points are written to Upstash first.
    loop = asyncio.get_running_loop()

    def _request_shutdown() -> None:
        logger.info("Shutdown requested -- saving points, then closing.")
        task = loop.create_task(bot.close())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_shutdown)
        except (NotImplementedError, RuntimeError):
            pass  # e.g. Windows: Ctrl+C raises KeyboardInterrupt instead, which also closes cleanly

    logger.info("Connecting to Discord...")
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Shutting down Milo (KeyboardInterrupt).")
