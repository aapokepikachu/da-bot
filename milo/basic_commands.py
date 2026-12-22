# Milo / basic_commands.py: slash commands: join, cat corner, rps/trivia, reactions, lookups, utility, fun, /ask, /help.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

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

