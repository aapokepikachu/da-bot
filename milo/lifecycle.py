# Milo / lifecycle.py: welcome message, the persistent button router, lifecycle logging, the HTTP server, the entry point.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# 💬 Text messages: the ? commands, auto-responses, "did you mean", tagging Milo
# ---------------------------------------------------------------------------
_HIDDEN_BY_DEFAULT = {"?send", "?rolemenu", "?updatedb", "?gamblin"}            # handled before the manager dispatcher
MENTION_COOLDOWN = 20                                                           # seconds before Milo answers the same person's tag again
_mention_seen: dict[int, float] = {}


def _known_text_words() -> set[str]:
    """Every ?command Milo has, so a typo can be told apart from a real command."""
    return _MGR_WORDS | _SG_WORDS | _HIDDEN_BY_DEFAULT


async def _suggest_command(message: discord.Message, word: str) -> bool:
    """A manager typed a ?command Milo doesn't know: suggest the closest real ones. Everyone else gets nothing, because many ?commands are
    hidden on purpose. Returns True when Milo answered."""
    member = message.author
    if not isinstance(member, discord.Member) or not re.fullmatch(r"\?[a-z]{2,20}", word) or word in _known_text_words():
        return False
    if is_full_manager(member):
        pool = (_MGR_WORDS | _HIDDEN_BY_DEFAULT) - {"?mmhelp"}                   # the hidden ?surprise commands are never suggested
    elif is_limited_manager(member):
        pool = _LIMITED_WORDS | {"?send"}
    else:
        return False
    close = difflib.get_close_matches(word, sorted(pool), n=3, cutoff=0.6)
    if not close:
        return False
    await message.channel.send(f"🤔 I don't know `{word}`. Did you mean " + " or ".join(f"`{c}`" for c in close) + "? (`?mhelp` lists them all.)",
                               delete_after=20, allowed_mentions=discord.AllowedMentions.none())
    return True


async def _reply_to_tag(message: discord.Message) -> bool:
    """Someone tagged Milo with nothing else (or 'help'): point them to /help. Answers each person at most once every 20 seconds."""
    if bot.user is None or bot.user not in message.mentions:
        return False
    rest = re.sub(rf"<@!?{bot.user.id}>", "", message.content).strip().lower()
    if rest not in ("", "help", "?", "commands", "hi", "hello"):
        return False
    now = time.time()
    if now - _mention_seen.get(message.author.id, 0) < MENTION_COOLDOWN:
        return True
    _mention_seen[message.author.id] = now
    extra = " (Managers: `?mhelp`.)" if isinstance(message.author, discord.Member) and (is_full_manager(message.author) or is_limited_manager(message.author)) else ""
    await message.reply(f"Meow! 🐾 I'm Milo {MILO_EMOJI}. Type `/help` to see everything I can do.{extra}", mention_author=False)
    return True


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

    word = message.content.strip().lower().split(None, 1)[0] if message.content.strip() else ""
    if word in _SG_WORDS:                              # hidden: ?surprise / ?shelp / ?eventgive (work in DMs; allowed people only)
        if await _handle_surprise_message(message, word) is not False:
            return
    if word == "?gamblin":
        await _handle_gamblin_command(message)
        return
    if word in _MGR_WORDS:
        if await _handle_manager_command(message, word) is not False:
            return  # a Manager used it. Everyone else falls through, untouched.
    elif word.startswith("?") and await _suggest_command(message, word):
        return
    if await _reply_to_tag(message):
        return

    if AUTO_RESPONSES:
        reply = AUTO_RESPONSES.get(message.content.strip().lower())
        if reply:
            await message.channel.send(reply)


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
        elif custom_id.startswith(POTION_PREFIX):
            await _send_potions(interaction, lobby=True)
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
_loops: dict[str, asyncio.Task] = {}                    # the long-running background loops by a readable name (?status shows whether each is alive)


def _spawn(name: str, coro) -> asyncio.Task:
    """Start a background task that must be kept alive (the set keeps a reference so Python doesn't drop it)."""
    task = asyncio.create_task(coro, name=name)
    _loops[name] = task
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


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
