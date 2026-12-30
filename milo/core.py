# Milo / core.py: logging, settings (env), the points name/emoji, the game token name, content pools, guild/blocked helpers, the Discord client.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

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
BOT_VERSION = "v8.3"                                 # shown by ?status; bump it when you deliver a new zip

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
            _spawn("startup log + daily snapshots", _log_startup_and_daily_snapshots())
        else:
            logger.info("LOG_CHANNEL_ID not set -- the manager log channel is disabled.")
        _spawn("manager-scheduled games", _gamblin_scheduler())
        _spawn("daily games", _daily_games_loop())                     # the ONE daily-games scheduler
        _spawn("drop, bonus and surprise timers", _resume_timers())   # carries on what was running before a restart
        _spawn("private meetings", _meeting_loop())                    # starts, warns about and ends private voice meetings (/meet)
        _spawn("hosted games", _host_loop())                           # starts player-hosted games (/host) when the table is free
        _spawn("economy report", _weekly_economy_loop())               # posts the weekly economy report to the log channel
        _spawn("reaction refresher", _react_refresher())
        _spawn("lottery", _lottery_loop())
        if RESET_ANNOUNCE_CHANNEL_ID:
            _spawn("midnight announcement", _daily_reset_announcer())
        else:
            logger.info("RESET_ANNOUNCE_CHANNEL_ID not set -- the midnight announcement is disabled.")

    async def close(self) -> None:
        # Last chance to save: Render gives ~30 seconds after SIGTERM. The save
        # needs the HTTP session, so it must happen BEFORE the session closes.
        POINTS.stop()
        await _gamblin_shutdown()
        solo_refund_all()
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

