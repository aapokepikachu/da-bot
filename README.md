# Milo

A single-server, **cat-themed** Discord bot written in **Python 3.12+** with **discord.py 2.6+** (it needs Components V2). It runs as one process on a **Render Free Web Service** (the Discord Gateway plus a tiny health server) and keeps its data in a free **Upstash Redis** database, memory first.

## What it does

- **53 slash commands** across group management, cat-themed fun, games, points, shop and profile, party/social, AI, lookups and utility (Section 6).
- **A points economy** (this server calls the currency *Yarns*): `/slots` with 25 free spins a day, `/daily` with streak insurance, daily and weekly **`/quest`s**, `/pay`, a one-winner `/lottery`, and a seasonal `/leaderboard` (Sections 7–10).
- **Gamblin:** button-only betting events: Slots, Blackjack (with **split**), Duck Race, Roulette, Crash, Lucky Dice and Higher or Lower, started by a manager or by the daily schedule (Sections 14–18).
- **A cosmetic shop and profiles:** designs for Milo's messages, **Inspect Cards**, **Player tags**, `/inventory`, `/inspect`, `/customize`, redeem codes and a limited-time shop (Sections 11–12).
- **Events:** the **Present Drop** (a themed, time-limited gift for everybody), **bonus events** (a manager switches extra daily points, free spins and lottery pot on and off), scheduled daily games and the midnight "everything has reset" post (Sections 19–21).
- **A hidden manager toolbox** of `?` commands: points, items, tags, `?status` and `?economy` reports, full backups, drops, bonus events and more (Sections 22–23).
- **Utility and fun:** a persistent ✔️ Interested button on `/join`, self-assign roles, a welcome message, `/ask` (AI, via Groq) with thinking buttons, and many commands that use free, keyless public APIs with graceful fallbacks (Sections 24–28).
- **Safe by default:** secrets stay in environment variables, never in code; points are virtual only.

## Contents

**Part 1 · Getting started**

- [1. File overview](#1-file-overview)
- [2. Local setup](#2-local-setup)
- [3. Discord Developer Portal setup](#3-discord-developer-portal-setup)
- [4. Render setup (Free Web Service)](#4-render-setup-free-web-service)
- [5. Environment variables](#5-environment-variables)

**Part 2 · Using Milo: commands, points and the shop**

- [6. Command reference](#6-command-reference)
- [7. Points and `/slots`](#7-points-and-slots)
- [8. Daily rewards, paying friends, stats, and safety tools](#8-daily-rewards-paying-friends-stats-and-safety-tools)
- [9. Daily lottery (`/lottery`)](#9-daily-lottery-lottery)
- [10. Leaderboard and seasons](#10-leaderboard-and-seasons)
- [11. The shop, Inspect Cards, Player tags and /inventory](#11-the-shop-inspect-cards-player-tags-and-inventory)
- [12. Redeem codes, the limited shop and discounts](#12-redeem-codes-the-limited-shop-and-discounts)
- [13. Naming the currency (`POINTS_NAME`, `POINTS_EMOJI`)](#13-naming-the-currency-points_name-points_emoji)

**Part 3 · Games and events**

- [14. Gamblin (button-only betting events)](#14-gamblin-button-only-betting-events)
- [15. Blackjack Gamblin 🃏](#15-blackjack-gamblin-)
- [16. Duck Race 🦆](#16-duck-race-)
- [17. Roulette 🎡](#17-roulette-)
- [18. Crash 🚀, Lucky Dice 🎲 and Higher or Lower 🎴](#18-crash--lucky-dice--and-higher-or-lower-)
- [19. Present Drop (time-limited gifts for everyone)](#19-present-drop-time-limited-gifts-for-everyone)
- [20. Bonus events (extra rewards on demand)](#20-bonus-events-extra-rewards-on-demand)
- [21. The midnight "everything has reset" announcement](#21-the-midnight-everything-has-reset-announcement)

**Part 4 · Manager guide**

- [22. Hidden `?` commands (the manager guide)](#22-hidden--commands-the-manager-guide)
- [23. Log channel, backups and the safety net](#23-log-channel-backups-and-the-safety-net)
- [24. Self-assign roles with `?rolemenu`](#24-self-assign-roles-with-rolemenu)
- [25. The /join games (`JOIN_GAMES`) and the Interested button](#25-the-join-games-join_games-and-the-interested-button)

**Part 5 · AI and lookups**

- [26. `/ask` in plain English (copy this into a rules/info channel if you like)](#26-ask-in-plain-english-copy-this-into-a-rulesinfo-channel-if-you-like)
- [27. The thinking buttons (🧠 Think harder / 🔮 Second opinion)](#27-the-thinking-buttons--think-harder---second-opinion)
- [28. `/react` sources, safety, and what to do if one misbehaves](#28-react-sources-safety-and-what-to-do-if-one-misbehaves)

**Part 6 · Running it**

- [29. Where data lives, saving and redeploying](#29-where-data-lives-saving-and-redeploying)
- [30. Troubleshooting](#30-troubleshooting)
- [31. Testing](#31-testing)
- [32. Limitations and assumptions](#32-limitations-and-assumptions)

---

# Part 1 · Getting started

## 1. File overview

```
da-bot/
├── bot.py             # The entry point: imports, then loads every part in milo/ (see section 36). Start command: python bot.py
├── milo/              # The bot itself, split into 20 parts by topic (section 36)
├── tools/lint.py      # Joins the parts and runs pyflakes on them: python tools/lint.py
├── requirements.txt   # Python dependencies
├── .env.example       # Placeholder environment variables (safe to commit)
├── .gitignore         # Keeps .env and local junk out of git
├── README.md          # This file
└── tests/
    └── test_milo.py   # Offline test-suite (fake Upstash, mocked Discord; needs no network)
```
*(Where this README says "in `bot.py`", the code is now in one of the files in `milo/`: search the folder, or see the table in section 36.)*

## 2. Local setup

### 2.1 Install Python
Install **Python 3.12 or newer** from [python.org](https://www.python.org/downloads/). Confirm with:

```bash
python3 --version
```

### 2.2 Create a virtual environment

```bash
cd da-bot
python3 -m venv .venv
source .venv/bin/activate     # On Windows: .venv\Scripts\activate
```

### 2.3 Install dependencies

```bash
pip install -r requirements.txt
```

### 2.4 Create your `.env` file

```bash
cp .env.example .env
```

Then fill in real values — see **Section 5** for what every variable does.

### 2.5 Run the bot

```bash
python bot.py
```

You should see log lines like `Logged in as Milo#1234`, `Connected to 1 guild(s).`, and `HTTP health server listening on 0.0.0.0:10000`.

## 3. Discord Developer Portal setup

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and create a **New Application** (or open your existing Milo application).
2. Open the **Bot** tab → click **Add Bot** (skip if already added).
3. Under **Privileged Gateway Intents**, enable **both**:
   - **Message Content Intent** — required so the hidden `?send` command can read its message text.
   - **Server Members Intent** — required so `on_member_join` fires reliably for the welcome message.

   (Slash commands and buttons themselves don't need either — these two are only needed because of `?send` and the welcome feature.)
4. Click **Reset Token** (or **Copy**) to get your bot token. Put it in `.env` / Render as `DISCORD_TOKEN`. **Never share this token or commit it to GitHub.**
5. Go to **OAuth2 → URL Generator**:
   - Scopes: check **bot** and **applications.commands**.
   - Bot Permissions: at minimum **Send Messages**, **Embed Links**, **Add Reactions** (for `/poll`), **Manage Messages** (so `?send` can delete the triggering message), **Manage Roles** (for `?rolemenu` to grant/remove self-assign roles), **Read Message History** (for `/firstmessage`).
   - If you invited Milo before adding **Manage Roles**, regenerate the URL with it checked and re-invite — re-inviting with added permissions doesn't remove the bot or reset anything, it just grants the new permission.
6. Copy the generated URL, open it in your browser, and invite the bot to your one server.
7. After the bot logs in for the first time, it registers its slash commands automatically. If `ALLOWED_GUILD_ID` is set, they appear in that server almost instantly; without it, a global sync can take up to an hour.

## 4. Render setup (Free Web Service)

1. Push this project to a **GitHub repository**.
2. Go to [Render](https://render.com/) and create a **New Web Service**.
3. **Connect your GitHub repository**.
4. Select the **Free** instance plan.
5. **Build command:** `pip install -r requirements.txt`
6. **Start command:** `python bot.py`
7. Add every variable from **Section 5** in Render's Environment tab. Render provides `PORT` automatically.
8. Click **Deploy**, then watch **Logs** for `Logged in as ...` and `Milo is ready.`
9. Check that the bot shows as **online** in your Discord server's member list.

### Free tier realities (please read)

- Render Free Web Services can **spin down after ~15 minutes** of no incoming HTTP/WebSocket traffic, and take roughly a minute to spin back up.
- Render can restart the service at any time; Free services get **750 instance hours per calendar month**.
- The filesystem is **ephemeral** — nothing written to disk survives a restart, redeploy, or spin-down. That is why Milo keeps its data in a free Upstash Redis database (Section 29) and writes nothing to disk.
- This bot is **not guaranteed to be online 24/7** on the Free plan, and it does not use any hacky "keep-alive" tricks to fake that.

## 5. Environment variables

Set these in `.env` locally or in Render's Environment tab. `.env.example` has a ready-to-copy version with comments. Everything is optional except `DISCORD_TOKEN`; features whose variables are blank are simply off.

### Essentials

| Variable | Required? | Purpose |
|---|---|---|
| `DISCORD_TOKEN` | **Required** | Your bot's token. Never commit this. |
| `CREATOR_USER_ID` | Recommended | Your Discord user ID, used to build the `/aboutme` link. |
| `ALLOWED_GUILD_ID` | Recommended | Restricts the bot to one server and makes slash commands sync instantly. |
| `MILO_EMOJI` | Optional | The server's `:Milo:` emoji code. Defaults to `<:Milo:1554818642804482078>`. |
| `PORT` | Managed by Render | HTTP port for the health server. Don't set this yourself on Render. |

### Database and time

| Variable | Required? | Purpose |
|---|---|---|
| `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN` | Recommended | A free [Upstash](https://upstash.com) Redis database. It stores **everything that must survive a restart** (points, shop, seasons, codes, drops, limits). Without it Milo still works but lives in memory only and is **wiped on every restart/redeploy** (Milo logs a loud warning). The token is a secret — treat it like `DISCORD_TOKEN`. |
| `POINTS_SAVE_MINUTES` | Optional | How often changed points are saved to Upstash. Default `5`. |
| `LIMIT_RESET_TZ` | Optional | Timezone (IANA name) whose midnight resets the daily limits, `/daily`, the lottery and the leaderboard day. Default `Asia/Kolkata`. |

### Roles and channels

| Variable | Required? | Purpose |
|---|---|---|
| `MANAGER_ROLE_ID` | Optional | The Manager role: every hidden `?` command. `?rolemenu` and the whole manager toolbox are disabled if blank. |
| `MILO_ROLE_ID` | Optional | A limited role. Can use only `?send`, `?announce`, `?snapshot`, `?check`, `?balances` and `?gamblin schedule list` (see `?mmhelp`). Everything that changes data needs `MANAGER_ROLE_ID`. |
| `SELF_ROLES` | Optional | Self-assignable roles for `?rolemenu`, as `ROLE_ID\|Label\|Emoji,...`. `?rolemenu` has nothing to post if blank (Section 24). |
| `JOIN_GAMES` | Optional | The games `/join` offers: `ROLE_ID\|Name\|Emoji\|Call to action,...` (emoji and call-to-action optional). Unset = VBL + Minecraft. See Section 25. |
| `WELCOME_CHANNEL_ID` | Optional | Channel where new-member welcome messages post. Welcome feature is skipped if blank. |
| `LOG_CHANNEL_ID` | Optional | A private staff channel where Milo logs manager actions, Gamblin results, drops, save problems, online/offline notices, nightly backups and everyone's points at the reset. See Section 23. |
| `RESET_ANNOUNCE_CHANNEL_ID` | Optional | Your #general (or any channel). At 12:00 AM `LIMIT_RESET_TZ` Milo posts "everything has reset" with an @everyone ping; 777 shout-outs also go here. Off if unset. See Section 21. |
| `ASK_CHANNEL_IDS` | Optional | Channel ID(s) where `/ask` is allowed, comma-separated. Anywhere else, `/ask` politely points people to the allowed channel(s) and uses no AI budget. Threads inside an allowed channel count. Blank = every channel. To get an ID: Discord Settings → Advanced → Developer Mode on, then right-click the channel → Copy Channel ID. |
| `SLOTS_CHANNEL_IDS` | Optional | Channel ID(s) where `/slots` is allowed, comma-separated. Anywhere else `/slots` points people to the right channel and spends nothing. Blank = every channel. |
| `GAMBLIN_CHANNEL_ID` | Needed for Gamblin | The channel Gamblin runs in. Without it `?gamblin` just tells the manager to set it. See Section 14. |
| `LOTTERY_CHANNEL_ID` | Optional | Where the nightly lottery results post. Falls back to `RESET_ANNOUNCE_CHANNEL_ID`. If neither is set, results only go to the log channel and `/lottery`. |

### Currency, slots and daily rewards

| Variable | Required? | Purpose |
|---|---|---|
| `POINTS_NAME` | Optional | What the currency is called everywhere in Discord, e.g. `Milo Chips` (this server uses `Yarns`). Default `points`. See Section 13. |
| `POINTS_EMOJI` | Optional | An emoji shown with the name: a custom emoji **ID** (just the digits), a full `<:name:id>` / `<a:name:id>`, or a normal emoji like 🪙. Default none. |
| `POINTS_NAME_SINGULAR` | Optional | Only if the automatic "1 chip" (it drops a trailing `s`) is wrong for your name, e.g. `Gas`. |
| `SLOTS_FREE_SPINS` / `SLOTS_PAID_SPINS` | Optional | Free spins per person per day (default `25`) and most bonus spins per day (default `20`, rounded down to whole packs). |
| `SLOTS_PACK_COST` / `SLOTS_PACK_SPINS` | Optional | A bonus pack: points it costs (default `5`) and spins it gives (default `10`). **Replaces the old `SLOTS_SPIN_COST`, which is now ignored.** |
| `SLOTS_JACKPOT_PITY_AT` | Optional | The spin number (since your last 777) that is guaranteed to be a 777. Default `200`. |
| `DAILY_BASE` / `DAILY_STREAK_BONUS` / `DAILY_STREAK_CAP` / `DAILY_WEEK_BONUS` | Optional | `/daily`: day-1 reward (default `15`), extra per streak day (`5`), streak days that count (`7`), and the bonus on every 7th day (`50`). |
| `STREAK_INSURANCE_PERCENT` / `STREAK_INSURANCE_MAX_MISSED_DAYS` | Optional | Fee to restore a broken `/daily` streak, as a percent of the current balance (default `5`; `0` turns it off), and the most missed days that can be insured (default `7`). |
| `QUEST_REWARD_PERCENT` | Optional | Scales every `/quest` reward and bonus (default `100`; `50` = half, `200` = double). See Section 8. |
| `PAY_FEE_PERCENT` | Optional | The fee on every `/pay`, in percent, burned (default `5`; `0` turns it off; max 50). |
| `PAY_DAILY_CAP` | Optional | Most points one person can `/pay` per day. Default `200`. |
| `LEADERBOARD_MIN_POINTS` | Optional | Points a person must have *earned this season* to appear on `/leaderboard`. Default `1000`. |
| `LOTTERY_TICKET_COST` / `LOTTERY_MAX_TICKETS` / `LOTTERY_JACKPOT_SEED` / `LOTTERY_NOWIN_MAX_PERCENT` / `LOTTERY_MIN_PLAYERS` | Optional | Ticket price (default `10`), most tickets per person per draw (`5`), where a rolled-over pot restarts after a win (`0`), the highest chance that nobody wins because an empty ticket came up (`15`%), and the fewest players needed to run a draw (`2`). See Section 9. |

### Shop

| Variable | Required? | Purpose |
|---|---|---|
| `SHOP_PRICE_PERCENT` | Optional | Scales every `/shop` price (default `100`). `10` makes a 10,000-point design cost 1,000; `200` doubles everything. |
| `SHOP_DISCOUNT` | Optional | A sale, as `percent, reason`, e.g. `5, Happy New Year`. Blank = no sale. See Section 12. |
| `SHOP_DISCOUNT_IDS` | Optional | Which items the sale covers: `0` = every item on sale (default), or a comma-separated list of item IDs (see `?customid`). |

### Gamblin and scheduled games

| Variable | Required? | Purpose |
|---|---|---|
| `GAMBLIN_LOBBY_SECONDS` / `GAMBLIN_ROUNDS` | Optional | Join window (default `90`) and rounds per event (default `3`). |
| `GAMBLIN_BET_SECONDS` | Optional | Time to pick reels and bet each Slots Gamblin round (default `45`). |
| `GAMBLIN_MIN_BET` / `GAMBLIN_MAX_BET` | Optional | Smallest and largest single bet. Defaults `5` and `1000`. |
| `GAMBLIN_MAX_PLAYERS` / `GAMBLIN_MAX_MULT` | Optional | Table size (default `25`) and the cap on 3-of-a-kind multipliers (default `500`). |
| `GAMBLIN_BJ_ROUNDS` / `GAMBLIN_BJ_BET_SECONDS` / `GAMBLIN_BJ_TURN_SECONDS` | Optional | Blackjack: rounds (default `5`), betting window (`30`), and time to play your hand (`40`). |
| `GAMBLIN_DUCK_ROUNDS` / `GAMBLIN_DUCK_BET_SECONDS` | Optional | Duck Race: races (default `3`) and betting window (`30`). |
| `GAMBLIN_RL_ROUNDS` / `GAMBLIN_RL_BET_SECONDS` | Optional | Roulette: spins (default `4`) and betting window (`40`). |
| `GAMBLIN_CRASH_ROUNDS` / `GAMBLIN_CRASH_BET_SECONDS` / `GAMBLIN_CRASH_TICK_SECONDS` | Optional | Crash: rounds (default `4`), betting window (`30`) and seconds between rocket updates (`1.25`, minimum `0.8`; Discord rate-limits message edits). |
| `GAMBLIN_DICE_ROUNDS` / `GAMBLIN_DICE_BET_SECONDS` | Optional | Lucky Dice: rounds (default `4`) and betting window (`30`). |
| `GAMBLIN_HILO_ROUNDS` / `GAMBLIN_HILO_BET_SECONDS` | Optional | Higher or Lower: rounds (default `5`) and betting window (`30`). |
| `DAILY_RANDOM_GAMES` | Optional | Random Gamblin games scheduled each day (default `3`, at most 8). |
| `DAILY_GAMES_START_TIME` / `DAILY_GAMES_END_TIME` | Optional | The window for the random games, 24-hour `HH:MM` (defaults `10:50` and `23:45`). |
| `DAILY_FIXED_GAME_TIME` | Optional | The guaranteed extra game each day (default `23:00`; `off` disables it). |
| `DAILY_GAMES_TZ` | Optional | Timezone for the schedule. Default `LIMIT_RESET_TZ`. |

### Events

| Variable | Required? | Purpose |
|---|---|---|
| `PRESENT_MAX_AMOUNT` | Optional | The most points one person can get from one Present Drop (a typo guard). Default `100000`. See Section 19. |
| `PRESENT_MAX_MINUTES` | Optional | The longest a Present Drop may run. Default `120`. |

### AI and lookups

| Variable | Required? | Purpose |
|---|---|---|
| `GROQ_API_KEY` | Optional | Free key from [console.groq.com](https://console.groq.com), needed for `/ask`. The command is disabled with a clear message if blank. Groq is unrelated to xAI/Grok or SpaceX despite the similar-sounding name. |
| `GROQ_MODEL` | Optional | Which Groq model `/ask` uses. Defaults to `openai/gpt-oss-20b`. Groq retires models over time — if `/ask` suddenly fails with a 404 (`model_not_found` in the Render logs), set this to a current model from [console.groq.com/docs/models](https://console.groq.com/docs/models) instead of editing code. |
| `GROQ_THINK_MODEL` | Optional | Turns on the 🧠 **Think harder** button using this Groq model. Recommended: `openai/gpt-oss-120b`. Same `GROQ_API_KEY`. Blank = no button. |
| `GROQ_SECOND_MODEL` | Optional | Turns on the 🔮 **Second opinion** button using a different model. Recommended: `qwen/qwen3.8-27b` (a *preview* model — can be withdrawn at short notice). Blank = no button. |
| `THINK_USER_DAILY` / `THINK_GLOBAL_DAILY` | Optional | Tries per person / for the whole server per day on 🧠. Defaults `3` / `40` (sized for ~10 people). |
| `SECOND_USER_DAILY` / `SECOND_GLOBAL_DAILY` | Optional | Same, for 🔮. Defaults `2` / `25`. |
| `CAT_API_KEY` | Optional | Free key from [thecatapi.com/signup](https://thecatapi.com/signup), needed for `/catbreed`. The command is disabled with a clear message if blank. |
| `API_USER_AGENT` | Optional | The name Milo gives the gif sites when it asks them for a gif (nekos.best insists on a real one). The default is fine; set something like `MiloBot/1.0 (https://github.com/you/da-bot)` to be tidy. |
| `REACT_DISABLE` / `REACT_BLOCK` | Optional | `REACT_DISABLE=purrbot` switches whole gif sources off (names: `otakugifs`, `nekosbest`, `gifukai`, `purrbot`). `REACT_BLOCK=bully,glomp` hides individual reactions. See Section 28. |

---

# Part 2 · Using Milo: commands, points and the shop

## 6. Command reference

### Group & server

| Command | Description |
|---|---|
| `/join game:<name>` | Posts a looking-for-players message with a green ✔️ Interested button and pings that game's role. The games, their roles and their wording come from the `JOIN_GAMES` env var (Section 25). Out of the box it's **VBL** and **Minecraft**, exactly as before. Add `message:<text>` for a custom note. |
| `/join game:<choice> message:your text` | Same as above, with an optional custom message appended. Rate-limited to once per 30s per user. |
| `/serverinfo` | Shows info about the current server. |
| `/userinfo user:<member>` | Shows info about a member (defaults to yourself). |
| `/ping` | Latency check with several readings: **gateway** (Milo's live connection to Discord), **Discord API** called as Milo, **Discord API** over plain public HTTP, **message round trip**, **command delivery** (how long Discord took to hand Milo your command), and **Milo's own web server**. Shows an **average** of the Discord-facing pings plus Milo's **uptime**. 🟢 under 150 ms · 🟡 under 350 ms · 🔴 slower · ⚪ unavailable. |

### Cat Corner

| Command | Description |
|---|---|
| `/aboutme` | Milo's intro: who it is, what it does, and a clickable "AAPoke" link to its creator. |
| `/hi` | One of 25 random cat-themed greetings. |
| `/purr` | A random cat-ism (pun or ASCII cat). |
| `/catfact` | A random cat fact, via [catfact.ninja](https://catfact.ninja). |
| `/meow` | A random cat photo, via [cataas.com](https://cataas.com). |
| `/catbreed` | A random cat breed, its temperament, origin, and life span, via [TheCatAPI](https://thecatapi.com). **Requires `CAT_API_KEY`** (free signup) — see Section 5. |

### Fun & games

| Command | Description |
|---|---|
| `/8ball question:<text>` | Ask the magic 8-ball a question. |
| `/poll question option1 option2 ...` | Posts a poll (2–5 options) with number-emoji reactions for voting. |
| `/coinflip` | Flips a coin. |
| `/roll sides:<n> count:<n>` | Rolls dice (defaults: 1 die, 6 sides). |
| `/rps choice:rock` | Rock-paper-scissors against Milo, instant result. |
| `/trivia` | A random trivia question with answer buttons (60s to answer, nothing persisted). |
| `/riddle` | A random riddle; the answer is hidden behind a "Reveal Answer" button (ephemeral, only you see it). |
| `/yesno` | A random yes/no answer with a reaction gif, via [yesno.wtf](https://yesno.wtf). |
| `/reactions` | Shows the full list of every reaction `/react` knows (only you see it), because the dropdown can only show 25 suggestions at a time. |
| `/react reaction:<search> user:<member>` | An anime reaction gif aimed at someone: hug, slap, pat, wave, handhold, cry, dance, punch, wink and **100+ more** (108 right now). Milo picks **randomly between 4 sources** (otakugifs, nekos.best, Gifukai, PurrBot) and quietly switches to another if one is down. Start typing in the `reaction` field to search (with nothing typed it shows the 25 most popular; Discord can't show more than 25 at once, so use `/reactions` for the full list); a 🖼️ marks reactions that are still pictures. Section 28. |
| `/throw user:<member>` | Throw a random absurdly-specific item at someone (or a random nearby person if left blank) — a Roomba fighting a cat, a Nokia 3310, a printer jam of biblical proportions, etc. Mirrors YAGPDB's own `/fun throw`: 5% chance of a triple throw, 10% chance of a double, otherwise a single. |
| `/grouptrivia` | A live group round: everyone in the channel can answer the same question. What each person picked stays secret, but their name appears in a visibly growing "answered so far" list the moment they lock one in. After 60 seconds, the correct answer and everyone who got it right are revealed. No database — all state lives in memory for that 60-second window only. |

### Points, shop and profile

| Command | Description |
|---|---|
| `/slots` | Spin a 3-reel slot machine for points. **25 free spins a day**, then up to **20 bonus spins** in packs: **5 points buys a pack of 10 spins**. **Buying a pack only adds the spins** — nothing spins until you press *Spin once* or *Spin all*, and if another pack is left today a *Buy another pack* button appears. Match all three of any symbol to win; every 200th spin without a 777 is a 777. |
| `/daily` | Claim free points once a day. Day 1 gives 15 and each consecutive day adds 5 (up to day 7), and **every 7th day in a row adds a +50 bonus**. Miss a day and you are offered **streak insurance**. Works out to roughly 37 points a day for a perfect streak (Section 8). |
| `/pay @user amount` | Send some of your points to another member. You confirm first. A **5% fee is burned** on every payment (rounded up, at least 1), so you pay the amount plus the fee and they get the full amount. There's also a **daily limit of 200 points sent** per person (`PAY_DAILY_CAP`, the fee doesn't count towards it). Not allowed to yourself, to bots, to or from frozen people, or while a Gamblin game runs. |
| `/shop` | **Buy designs** with your points in 7 independent categories (spin designs, daily cards, win cards, 777 announcements, **Inspect Cards**, **Player tags**), from 2,500 points. Seasonal items appear only during a limited-time listing. **Preview any of them for free before buying.** Cosmetic only (Section 11). |
| `/quest` | Your **daily and weekly quests** with progress bars and a **Claim** button (Section 8). |
| `/inventory` | Everything you own, by category. Pick an item and press **Equip** (or **Use default**, or **Preview**) without opening the shop. |
| `/inspect [user]` | A profile card: balance, rank, lifetime earned, streak, Gamblin record, favourite game, equipped designs, your Player tag and past season ranks. Its look is your equipped Inspect Card. |
| `/customize` | Shape your `/inspect` card in four pages: **Look** (colour, hex colour, divider, avatar), **Content** (parts shown, big number, favourite game), **Past ranks** (up to 3 old seasons) and **About me** (a short line and an emoji by your name). Saves the moment you pick. |
| `/redeem code:<code>` | Redeem a code for points and/or designs, once per person per code (Section 12). Default codes: `MILO_GIFTS` = +50, `MILO_TAG` = the ❤️‍🔥 Zealous tag. |
| `/lottery` | **Daily lottery (raffle).** Buy tickets (10 points each, up to 5 a night). At midnight **one ticket is drawn and its owner wins the whole pot** — every ticket sold, plus any rollover. More tickets = better odds. 2–3 empty tickets are mixed in, so rarely nobody wins and the pot rolls over. |
| `/gamblinstats [user]` | Your Gamblin record (games, total profit, biggest win, best game, favourite) plus the **hall of fame**: biggest single win, best single game, most games, highest total profit. |
| `/points user:<member>` | Your balance, total points earned, leaderboard rank (or progress toward it), and spins left today. Private to you. Add a member to peek at theirs (spins hidden). |
| `/leaderboard [season]` | The top 10 by **points earned this season** (you need `LEADERBOARD_MIN_POINTS` earned to appear; until then it shows who's closest) and, below it, the top 5 **richest right now**. Pick `season:` to see an archived season. Every name is followed by that player's **Player tag** (Section 10). |

### Party & social

| Command | Description |
|---|---|
| `/emojify text:<text>` | Converts letters to 🇦🇧🇨-style regional-indicator emoji and digits to keycap emoji. Discord markup tokens (custom emoji, mentions, timestamps — anything in `<...>`) pass through untouched instead of getting shredded. |
| `/mock text:<text>` | sPoNgEbOb CaSe converter. |
| `/fortune` | A random fortune-cookie-style message. |
| `/compliment user:<member>` | A random compliment, aimed at someone (defaults to yourself). |
| `/icebreaker` | A random conversation-starter question. |
| `/tableflip` | `(╯°□°)╯︵ ┻━┻` |
| `/unflip` | `┬─┬ ノ( ゜-゜ノ)` |

### Lookups (free public APIs)

| Command | Description |
|---|---|
| `/quote` | A random inspirational quote, via [zenquotes.io](https://zenquotes.io). |
| `/weather location:<place>` | Current temperature & wind speed. Add a country after a comma to be precise — `Bengaluru, India`. Tries [Open-Meteo](https://open-meteo.com) first, then [MET Norway](https://api.met.no) if Open-Meteo is rate-limiting Milo's shared IP; results are cached for 10 minutes. The footer says which one answered. |
| `/joke` | A random dad joke, via [icanhazdadjoke.com](https://icanhazdadjoke.com). |
| `/advice` | A random piece of life advice, via [api.adviceslip.com](https://api.adviceslip.com). |
| `/comic` | A random xkcd comic, via xkcd's own official API. |
| `/meme` | A random meme pulled from Reddit, via [meme-api.com](https://meme-api.com). |

### AI

| Command | Description |
|---|---|
| `/ask question:<text>` | Ask Milo a quick question (up to 300 characters), answered by `openai/gpt-oss-20b` via [Groq](https://console.groq.com) in Milo's cat-themed voice. **Requires `GROQ_API_KEY`** (free, no credit card). Can be limited to certain channels (`ASK_CHANNEL_IDS`), has a 15-second per-person cooldown, and shows an "AI can be wrong" footer. Under each answer, optional **🧠 Think harder** / **🔮 Second opinion** buttons re-ask the question with a smarter model — only the asker can press them, for 10 minutes, with daily limits (see Section 27). Milo knows his own birthday and, if asked, that he's male. |

### Utility

| Command | Description |
|---|---|
| `/avatar user:<member>` | Shows a member's full-size avatar (defaults to yourself). |
| `/firstmessage channel:<#channel>` | Jump-link to the first message ever posted in a channel (defaults to the current one). |
| `/color hex_code:<code>` | Shows a swatch and the Discord embed-color value for a hex code. |

### Everything else

| Command | Description |
|---|---|
| `/help` | Shows the full command list (minus all the hidden `?` commands). |

The hidden `?` commands (Manager and Milo role) are not slash commands, never appear in the `/` picker or in `/help`, and are all listed in **Section 22**.

## 7. Points and `/slots`

### The rules

| | |
|---|---|
| Free spins | **25 per person per day** (`SLOTS_FREE_SPINS`) |
| Bonus spins | up to **20 more per day** in **packs**: **5 points buys 10 spins** (`SLOTS_PACK_COST`, `SLOTS_PACK_SPINS`, `SLOTS_PAID_SPINS`). Only the first spin of each pack costs anything and asks you to confirm; the next 9 are already paid for. Unused spins in a pack expire at the daily reset. |
| Cooldown | 5 seconds between your spins |
| Wins (all 3 reels match; each is 1-in-216) | 7️⃣ **100** · ⭐ **25** · 🍇 **12** · 🍉 **8** · 🍋 **6** · 🍒 **4** |
| Pity (small) | the **20th** spin since your last win of any kind is a guaranteed 🍒 or 🍋 triple (low tier only). Memory only, resets on redeploy. |
| Pity (jackpot) | the **200th** spin since your last 7️⃣7️⃣7️⃣ **is** a 7️⃣7️⃣7️⃣, whatever else you won in between. Free and bonus spins both count. **Saved to the database**, so redeploys don't reset it. A 777 you win naturally resets the count. **`/points` shows your progress** (it is not on `/inspect`). |
| Reset | midnight in `LIMIT_RESET_TZ` (default IST) |
| Leaderboard | ranked by **points earned this season** (spending never lowers it); you need `LEADERBOARD_MIN_POINTS` (default 1,000) to appear (Section 10) |

Points are **virtual only** — they can't be bought or cashed out. Keep it that way: once real money or valuable prizes are involved, a slot machine becomes a gambling feature, which means legal and Discord-policy trouble.

### The numbers (simulated with the real code)

- **Income per spin averages about 1.18 points** (simulated over 1.5 million spins), so free spins give roughly **30 points per person per day**. Adding the 200-spin guarantee would have raised that by about a quarter, so the ⭐🍇🍉🍋🍒 payouts were trimmed to cancel it out: the daily income is the same as before, with the jackpot now landing on average every **133 spins** instead of every 216.
- **A bonus pack is now a good deal, on purpose:** 10 spins cost 5 and return about 11.8 on average, roughly **+7 points per pack, +14 a day** if someone buys both. The old price (5 per single spin) returned only about 24% and nobody would buy it. If you'd rather make packs break-even, set `SLOTS_PACK_COST=12`; for a sink, raise it more.
- **Rule of thumb:** a 10-spin pack is worth about 12 points, so any price under 12 is profit for the player and any price over 12 burns points.
- **The leaderboard is quicker now:** slots winnings (about 30 a day free, plus about 24 from two packs) plus `/daily` (about 37) is roughly 90 points earned a day, so the first person reaches 1,000 in about **11 days** (`LEADERBOARD_MIN_POINTS` changes the target).

### `/slots` in plain English (for members)

> You get **25 free spins a day** (they reset at midnight IST). Match all three symbols to win points — 7️⃣ pays the most. After your free spins you can buy up to 10 bonus spins for 5 points each. If you go a long time without winning, Milo gives you a small guaranteed win. Check `/points` for your balance and `/leaderboard` for the top 10 — earn 1,000 points in total to get on it. Points are just for fun.

### Spin all: how the results are shown
Pressing **Spin all N** takes every spin that is ready (up to 60) in one go and posts the result in the channel, in the **spin-all design** you equipped (Classic, Receipt Roll, Scoreboard or Galaxy Grid).
- **20 spins per message.** 50 spins arrive as three messages (20 + 20 + 10), one second apart so Discord's rate limits are respected. Fewer than 20 spins is one message that looks exactly as it always did.
- **The last message has everything else:** the totals (wins, total won, best spin) and a **Highlights** list with every win and its spin number and reels, for example `spin #3 · 🍒 🍒 🍒 · triple cherries · +4`. **777s come first** (💥 JACKPOT) and pity wins are marked. These used to be separate follow-up messages; they are now part of the final result.
- **Nothing is cut off.** Each message is checked against Discord's size limits (emoji count as two characters) and the pages get smaller if a design would otherwise be too long. Every spin is listed exactly once.
- **If Discord has a problem:** each message is sent on its own, temporary errors (network hiccups, Discord 5xx) are retried, and an embed Discord refuses is sent as plain text instead. If even that fails, the totals and your wins are shown in your private `/slots` panel. The points are applied **before** anything is posted, so a posting problem can never lose them.
- **777s** are still announced in `RESET_ANNOUNCE_CHANNEL_ID` in your 777 design, and now also appear at the top of Highlights in the channel you spun in.

*How points are saved, and how to redeploy safely: Section 29.*

## 8. Daily rewards, paying friends, stats, and safety tools

### `/daily`
Once a day (resets at midnight in `LIMIT_RESET_TZ`). Reward = `DAILY_BASE` + `DAILY_STREAK_BONUS` for each extra streak day up to `DAILY_STREAK_CAP`, and a `DAILY_WEEK_BONUS` on every 7th day in a row. With the defaults the first week pays 15, 20, 25, 30, 35, 40, **95**, then 45 a day with another +50 every 7th day. Skip a day and the streak starts over at 1 unless you buy **streak insurance** (below). Daily points count as **earned**, so they count towards the leaderboard. The streak is saved to the database.

### `/pay @user amount`
Private confirm step first, then a public "X sent N points to Y" message that pings the receiver. Each person can send up to `PAY_DAILY_CAP` (default 200) a day; the amount sent today is saved, so restarting Milo doesn't reset it. Moving points between people never changes anyone's "total earned". A **5% fee** (`PAY_FEE_PERCENT`, rounded up, at least 1) is added on top and burned, so friends can't just shuffle points around for free; the receiver always gets the full amount you typed. Every payment is written to the log channel. It's refused for frozen people, bots, yourself, and while a Gamblin game is running (balances are held during games).

### `/gamblinstats`
Gamblin results are tallied when a game ends and saved: games played, total profit, points wagered, biggest single win, best single game, and favourite game. The hall of fame shows the record holders. People with no games yet just see a note.

### The safety net, in order of how often you'll need it
1. **Mistake with `?give`/`?set`?** `?undo`.
2. **Someone abusing something?** `?freeze @user`.
3. **A bad deploy or a data mix-up?** `?restore` with last night's backup file from the log channel. (Upstash's free plan has no backups of its own, so this file is your copy.)
4. **Want a copy right now?** `?backup`.

Keep the log channel private: backup files contain member IDs and point totals.

### Streak insurance
Miss a day and `/daily` shows a private offer: the exact fee (`STREAK_INSURANCE_PERCENT`% of your current balance, rounded up, at least 1) and what you get. Nothing is charged unless you press **Restore**. **Start fresh** (or ignoring it) resets the streak with no charge. The fee is re-checked when you press the button; if your balance changed it shows the new fee instead of charging. Gaps longer than `STREAK_INSURANCE_MAX_MISSED_DAYS` can't be insured.

### The "what's left today" reminder
After `/daily`, `/slots` or a `/lottery` purchase, Milo sends a small **private** message listing what you haven't done yet today (the daily reward, your free spins, a lottery ticket) and never lists the thing you just did. It **always ends with a nudge to check `/quest`**, whatever else is left. Each reminder is sent at most once a day per person and command, and if it can't be sent nothing else is affected. Nothing is stored.

### Quests (`/quest`)
`/quest` shows your **daily** and **weekly** quests with progress bars. Progress counts automatically as you play; when a quest is finished, press **Claim** to collect its points (a private message, nobody else sees it).

**Daily quests** (new ones at midnight `LIMIT_RESET_TZ`; the same list for everybody that day). Normally 5 quests, up to 7 on days with scheduled Gamblin games:
| Quest | Reward |
|---|---|
| Spin the slots 10 times | +15 |
| Buy a lottery ticket | +10 |
| Claim your `/daily` reward | +10 |
| **Two different quests drawn from a pool of eight** (the draw changes every day): win 3 slots spins (+15) · win 100 points from slots (+15) · play any Gamblin game (+20) · win a Gamblin game (+25) · bet 100 points in Gamblin games (+20) · send a friend points with `/pay` (+10) · buy a bonus spin pack (+10) · spend 50 points on the shop, packs or lottery (+15) | +10 to +25 each |
| **Up to two "Play today's <game>" quests**, taken from the Gamblin games Milo scheduled for today (missed games don't count; you must play a session of that game) | +20 each |

Finish **every** daily quest and claim them all for a **+25 bonus**.

**Weekly quests** (Monday to Sunday, `LIMIT_RESET_TZ`). Every week has **6 quests**: the standing one plus **5 different ones drawn from a pool of ten**. The draw is the same for everybody all week and **changes every Monday**, so no two weeks look alike. Progress keeps counting even after a daily quest with the same name is done.
| Quest | Reward | In the weekly draw? |
|---|---|---|
| Claim `/daily` on 7 days | +100 | **Every week** |
| Spin the slots 150 times | +100 | pool |
| Play 5 Gamblin games | +75 | pool |
| Win 3 Gamblin games | +75 | pool |
| **Spend 450 points in total** (shop, bonus spin packs, lottery tickets, streak insurance) | +60 | pool |
| **Win 400 points from slots in total** (the wins of your spins added up) | +60 | pool |
| **Bet 500 points in Gamblin games in total** (everything you stake, win or lose) | +60 | pool |
| Win 30 slots spins | +60 | pool |
| Buy 10 lottery tickets | +40 | pool |
| Send friends points with `/pay` 3 times | +40 | pool |
| Buy 3 bonus spin packs | +30 | pool |

Finish all six weekly quests for a **+200 bonus**.

**What counts, exactly**
- **Spending** is points you choose to pay for something: shop purchases, bonus spin packs, lottery tickets and streak insurance. `/pay` transfers and fees, manager changes and Gamblin losses are **not** spending.
- **Slots winnings** is the total of what your `/slots` spins paid out (a spin that pays 0 adds nothing).
- **Gamblin bets** is the total you staked in a Gamblin game, counted when that game ends (also when a manager stops it early).
- The bar always stops at the goal, and the quest list for a day or a week is fixed by the date, so it never changes while you play.

- **Paying:** a finished quest is paid once, when you press Claim (a double press can't pay twice). Quest rewards go to your balance only: they do **not** count towards the leaderboard's earned total. Frozen people can't claim.
- **Saving:** progress is saved with the normal 5-minute save and claims are saved at once, in `milo:quests` (one small record per player). Old days and weeks are deleted automatically.
- **Tuning:** set **`QUEST_REWARD_PERCENT`** (default `100`) to scale every quest reward and bonus at once (`50` = half, `200` = double; rewards never round below 1). Use `?economy` to see what quests add. The quests, goals and rewards themselves are tables at the top of the quests section in `bot.py` (`QUEST_DAILY_BASE`, `QUEST_DAILY_POOL`, `QUEST_DAILY_PICKS`, `QUEST_WEEKLY_BASE`, `QUEST_WEEKLY_POOL`, `QUEST_WEEKLY_PICKS`, `QUEST_DAILY_BONUS`, `QUEST_WEEKLY_BONUS`, `QUEST_GAME_REWARD`); to add a quest, add one line to a pool.
- **Safe by design:** quests only *read* things that already happen (a spin, a purchase, a finished game). The bookkeeping is wrapped so that **even a bug in it can never break a spin, a bet, a purchase or a payment**: the error is logged and the action goes through. Nothing in any game's rules, odds or payouts reads quest data.

## 9. Daily lottery (`/lottery`)

A raffle. Everybody buys tickets (**10 points** each, `LOTTERY_TICKET_COST`; up to **5** per person per night, `LOTTERY_MAX_TICKETS`) with the **Buy 1 / Buy 5 / Buy max** buttons. At the daily reset (12:00 AM, `LIMIT_RESET_TZ`) Milo draws **one ticket**; its owner wins the **whole pot** = tickets sold × ticket price + any rollover. The more tickets you hold, the better your chance, and `/lottery` shows your exact odds.

- **Empty tickets:** 2 or 3 empty tickets are mixed into every draw. If one comes up, **nobody wins** and the whole pot rolls over to the next night. That chance is capped at `LOTTERY_NOWIN_MAX_PERCENT` (default **15%**), so with a normal number of tickets it stays rare.
- **Not enough players:** with fewer than `LOTTERY_MIN_PLAYERS` (default **2**) different players there is no draw and everybody is refunded.
- **Rollover:** a night with no winner adds its pot to the next one. After a win the rollover restarts at `LOTTERY_JACKPOT_SEED` (default **0**). Any rollover that existed before this change goes to the next winner.
- **Results:** posted as an embed (no pings) in `LOTTERY_CHANNEL_ID`, or `RESET_ANNOUNCE_CHANNEL_ID`, and summarised in the log channel. If Milo is offline at midnight, the draw happens when it comes back.
- **Leaderboard:** lottery prizes change balances but not "total earned".
- **Saved tickets:** tickets from before this change (which had 3 numbers) still count as one entry each.
- **Backups:** `?backup` / `?restore` don't include lottery tickets.

## 10. Leaderboard and seasons

`/leaderboard` has two boards, both built from memory (0 Upstash commands):

- **Top earners (this season):** ranked by points *earned* since the season started. Spending never lowers it. You need `LEADERBOARD_MIN_POINTS` (default 1,000) earned this season to appear; until then the board shows who is closest.
- **Richest right now:** the top 5 by current balance, no minimum.

**Player tags on every board.** Each name is followed by that player's equipped **Player tag**, e.g. `@Archo · 💎 Luxurious`. This applies to the current season, to archived seasons (the tag they wear *now*) and to the richest board.

### Seasons
The board ranks "earned since the season started" (lifetime earned minus a snapshot taken at the reset). **Lifetime earnings, balances and stats are never touched.** The first season is called `SEASON 0`.

- A Manager ends a season with `?resetleaderboard sname:Christmas snum:Season 01` (after a confirm button). The old board is archived (the last 24 are kept) and a fresh one named "Christmas · Season 01" starts. It is blocked while a Gamblin game runs.
- Anyone can view an archived season with `/leaderboard season:<name>`.
- Players can show their finish in up to **3 old seasons** on their `/inspect` card: `/customize` → **Past ranks**. Each archived season keeps its **top 25**, so anyone lower shows as "unranked".
- Stored in `milo:season:state` and `milo:season:history`.

### Where earned points come from
Slots wins, `/daily`, and the positive session profit of each Gamblin game. Redeem codes, Present Drops, `?give`, `?set`, `/pay` and lottery prizes change balances but **never** the earned total, so the board stays fair.

## 11. The shop, Inspect Cards, Player tags and /inventory

Instead of roles (Discord caps a server at 250), the shop sells **designs**. There are seven independent categories. You can own and equip **one item per category**, mixing them freely. Everything is **cosmetic only**: nothing changes odds or payouts.

| Category | Where it shows | Items (default price) |
|---|---|---|
| 🎰 `/slots` single spin | the result when you spin once | **Neon Arcade** 10,000 · **Royal Casino** 20,000 · **Cosmic Milo** 35,000 |
| ⚡ `/slots` spin all | the long result when you spin everything at once | **Receipt Roll** 12,000 · **Scoreboard** 22,000 · **Galaxy Grid** 40,000 |
| 🎁 `/daily` | your daily reward card | **Sunrise Card** 10,000 · **Treasure Chest** 18,000 · **Milo's Gift Box** 30,000 |
| 🏆 Gamblin win card | a separate message when you have the **biggest win of a Gamblin game** | **Champion Banner** 15,000 · **Fireworks** 30,000 · **Hall of Legends** 50,000 |
| 💥 777 announcement | the public message when you hit 777 in `/slots` | **Neon Overload** 12,000 · **Vault Cracker** 18,000 · **Royal Decree** 25,000 · **Supernova** 40,000 |
| 🪪 Inspect Cards | how your `/inspect` profile looks | **Lucky Paw** 2,500 · **Night Owl** 5,000 · **High Roller** 8,000 · **Yarn Tycoon** 15,000 · **Jackpot Hunter** 20,000 |
| 🎖️ Player tags | a badge after your name on `/inspect` and on every leaderboard | **💎 Luxurious** 100,000 · **👑 Majestic** 175,000 · **🌌 Immortal** 250,000 |

Seasonal designs (`daily_christmas`, `daily_newyear`, `slots_christmas`, `slots_newyear`) exist but are **not sold** until a manager lists them (Section 12). The ❤️‍🔥 **Zealous** tag is redeem-only.

### Buying and equipping
- `/shop` is private. Pick a category, pick an item, then **👀 Preview** to see exactly how it will look with sample data (an Inspect Card previews **your own real profile** in that design). Previewing costs nothing and changes nothing.
- **Buy** asks you to confirm, takes the points and equips it right away.
- **`/inventory`** is the place to switch later: it lists everything you own per category, with **Equip**, **Use default** and **Preview**. Items given by `?giveitem`, redeem codes or `?newplayertag` are equipped here too.
- Buying is blocked while a Gamblin game is running and for frozen people. Every purchase is written to the log channel.
- **Gamblin win card:** when a Gamblin game ends, the player with the biggest profit gets their own card in the design they bought (Classic is a plain one-liner). The three paid designs show the win, **your best win ever**, **games played** and a **new personal best** badge. Pity wins are always called out in every design.

**Prices and your economy.** Prices are long-term goals. For scale: slots and `/daily` bring in roughly 90 points a day per active person, so a 10,000 design is a few months of normal play and Gamblin wins make it faster. Change **`SHOP_PRICE_PERCENT`** (for example `25` = a quarter of the price) and redeploy if that feels wrong. Saved data: what each person owns and has equipped (one command per purchase or equip, with the normal 5-minute save), included in `?backup` / `?restore`.

### Inspect Cards
Each card changes the layout, colour, header, divider line and big number of `/inspect`. None uses a code box (bold and custom emoji don't render inside one).

| Card | Look |
|---|---|
| Classic (free) | The plain stat grid in your colour |
| 🍀 Lucky Paw | Green clover list, balance as the big number |
| 🌙 Night Owl | Indigo quote block, your streak as the big number |
| ♠️ High Roller | Red, suit-marked stat fields, balance big |
| 🧶 Yarn Tycoon | Gold, large portrait at the bottom, lifetime earned big |
| 🎰 Jackpot Hunter | Purple 777 header and quote block, best win big |

The stat shown as the big number is not repeated in the list below it. The old profile **titles** no longer exist: the five old titles became these cards with the **same names and prices**, and anyone who owned one keeps it (old `title_*` IDs still work as aliases of the new `card_*` IDs).

### /inspect and /customize
`/inspect` shows balance, rank, lifetime earned, the daily streak as just **🔥 18**, Gamblin games / profit / best win, your favourite game, equipped designs, your Player tag, an optional About me line and optional past season ranks. (The 777 guarantee counter lives in `/points` only.)

`/customize` has four pages and saves the moment you pick:

| Page | Options |
|---|---|
| 🎨 **Look** | Preset colour (10), **Hex colour** (`#FF8800` or `#f80`), divider line (paw prints, stars, hearts, waves, plain line, none, or the card's own), avatar size (small, large, hidden) |
| 📋 **Content** | Which parts show (balance, rank, lifetime earned, streak, Gamblin, favourite game, equipped designs, server join date), the **big number** at the top (balance, lifetime earned, streak, best win, Gamblin profit, rank, none or the card's own), favourite game (automatic = most played) |
| 🏆 **Past ranks** | Show your finish (top 25) in up to 3 archived seasons |
| ✏️ **About me** | A 100-character line, and an emoji in front of your name (12 to choose from) |

Colour order: a **hex colour** beats a **preset colour**, which beats the **colour of your Inspect Card**. Everything is stored in `milo:profile:color`, `milo:profile:fav` and `milo:profile:opts`; only people who changed something are stored, and putting everything back to default stores nothing.

### Player tags
A tag is a badge such as `💎 Luxurious` shown after your name on `/inspect` and on **every leaderboard**. Equip one in `/inventory`. Three can be bought (see the table); `❤️‍🔥 Zealous` comes from the `MILO_TAG` code.

**Custom tags (managers).**
- `?newplayertag "🥇 S00 Rank 1" @user` makes a one-off tag for that person (2–41 characters, one line, emoji welcome) and equips it if they wear no tag yet. Giving the same text to a second person reuses the same tag.
- `?getplayertag @user` lists every tag they own (shop, reward and custom) with IDs, and which one is equipped.
- `?takeitem @user item_id` removes one. When the **last owner** of a custom tag loses it, nothing is left in the database.
- A custom tag's text lives inside each owner's own shop record, so it is saved and backed up (`?backup` / `?restore`) with that player.

Managers can also use `?giveitem`, `?takeitem` and `?preview item_id` (see any design, even seasonal ones, on yourself without buying) — Section 22.

## 12. Redeem codes, the limited shop and discounts

### Redeem codes
`/redeem code:<code>` gives the rewards of a code once per person per code, guaranteed by the database (an atomic `SADD`, even with two Milo instances running). Default codes: `MILO_GIFTS` = +50 points, `MILO_TAG` = the ❤️‍🔥 Zealous tag. Designs you receive are **not** equipped automatically: Milo tells you to equip them in `/inventory`.

Managers create their own: `?addredeem CODE +50,daily_christmas [expires:2026-12-31]` (rewards are `+points` and/or item IDs; the brackets around `expires:` are optional, and a time such as `[expires:2026-12-31 18:00]` is allowed), `?removeredeem CODE`, `?redeems` (list), `?customid` (every item ID). Codes are saved in `milo:redeem:codes`; who used what in `milo:redeem:used:<CODE>`.

### Limited shop
Seasonal designs are not sold until you list them: `?limitedshop add slots_christmas 250 2026-12-01 2026-12-31`. Dates are `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` in `LIMIT_RESET_TZ`; an end date with no time lasts to the end of that day. Other sub-commands: `price`, `time`, `remove`, `list`. When the end passes the item disappears from `/shop` by itself; owners keep it. Stored in `milo:shop:limited`.

### Shop discounts
`SHOP_DISCOUNT=5, Happy New Year` and `SHOP_DISCOUNT_IDS=0` (all items) or `slots_cosmic,daily_sunrise` (just those). The price shown and the price charged come from the same function.

## 13. Naming the currency (`POINTS_NAME`, `POINTS_EMOJI`)

By default the currency is called **points**. Set these in Render and Milo says it everywhere (balances, `/daily`, `/pay`, slots, Gamblin, the lottery, leaderboards, drops, `/help`, manager messages, announcements):

| Env var | Example | What it does |
|---|---|---|
| `POINTS_NAME` | `Milo Chips` | The plural name (max 24 characters). `1` uses the singular automatically: "1 Milo Chip", "5 Milo Chips". |
| `POINTS_EMOJI` | `1554818642804482078` | Your custom emoji ID, or `<:chip:1554818642804482078>`, or `<a:chip:...>` for an animated one, or any normal emoji like `🪙`. |
| `POINTS_NAME_SINGULAR` | `Gas` | Optional. Only needed if dropping the trailing "s" gives nonsense (for "Gas" it would say "Ga"). |

**Where the emoji shows:** in normal messages it goes after the name ("sent 5 Milo Chips 🪙 to @Archo!"). In tight spots like the leaderboards and balances it shows **instead of** the name ("**1,200** 🪙"). In **footers, button labels and popup titles** Discord can't display custom emoji, so only the plain name is used there.

**Getting an emoji ID:** upload the emoji to your server, then in any channel type a backslash before it, like `\:chip:`, and Discord shows `<:chip:1234567890>`; the digits are the ID. For an animated emoji copy the whole `<a:chip:1234567890>`.

**What does *not* change:** the slash command names (`/points`, `/pay`, `/daily`…) stay as they are, and so do the database keys, so nothing saved is affected. Leave both variables empty and everything reads exactly as before.

If you change `POINTS_NAME` later, just redeploy. Nothing else needs touching.

---

# Part 3 · Games and events

## 14. Gamblin (button-only betting events)

A Manager types **`?gamblin`** (from anywhere). Milo shows a short-lived button picker: **🎰 Slots · 🃏 Blackjack · 🦆 Duck Race · 🎡 Roulette · 🚀 Crash · 🎲 Lucky Dice · 🎴 Higher or Lower**. Only the manager who typed it can press. Pick one and Milo pings @everyone and starts it in `GAMBLIN_CHANNEL_ID`. **`?gamblin stop`** ends whichever game is running. Shortcuts skip the picker: `?gamblin slots`, `?gamblin bj`, `?gamblin duck`, `?gamblin roulette`. All of it is silent to everyone without the Manager role. Shortcuts also exist for the newer games: `?gamblin crash`, `?gamblin dice`, `?gamblin hilo`. (`?gamblinbj` no longer exists; it's `?gamblin bj`.)

**Scheduling:** `?gamblin schedule duck 8pm` announces the game with an @everyone ping and **starts it by itself** at that time. `?gamblin schedule 8pm` lets you pick the game with buttons. Times: `in 30m`, `in 1h30m`, `8pm`, `8:30pm`, `20:00` (clock times are in `LIMIT_RESET_TZ`, and mean the *next* time that clock shows; up to 24 hours ahead, up to 5 games). `?gamblin schedule list` shows what's coming and `?gamblin schedule cancel` clears it. The schedule is **saved to the database**, so a redeploy won't lose it. If another game is still running at the start time, the scheduled one waits and is dropped after 10 minutes (and logged).

All the games share the same rules of the house: button-only betting in private panels, stakes held until each result lands, `/slots` + `/ask` + `/grouptrivia` + autosave paused while a game runs (back automatically when it ends or is stopped), one game at a time, and one batched save to Upstash at the end. The sections below describe each game: Slots (here), Blackjack (15), Duck Race (16), Roulette (17) and Crash, Lucky Dice and Higher or Lower (18).

**Leaderboard (every Gamblin game):** a player's *positive* session profit is added to their all-time "total earned" when the game ends (even if it's stopped early). Losses never reduce it, and a losing session adds nothing. It's counted per session so winning and losing back and forth can't inflate the board.

### Channel setup (so nobody can type)
In the Gamblin channel: deny **Send Messages** (and Create Threads) for `@everyone`, keep **View Channel**, **Read Message History** and **Use Application Commands**. Give **Milo** Send Messages, Embed Links, Manage Messages and **Mention Everyone** (needed for the `@everyone` ping). Buttons and the custom-bet popup still work for members; they just can't chat.

### Slots Gamblin: how an event runs
1. **Lobby.** Milo posts `@everyone`, three empty reels `[ ❔ | ❔ | ❔ ]`, a **Join** button and a countdown. Each join gets a "`@name` is participating!" line. You need at least `GAMBLIN_MIN_BET` points to join. When the timer ends the lobby message is deleted.
2. **Rounds** (`GAMBLIN_ROUNDS`, default 3). Each round has one betting window (`GAMBLIN_BET_SECONDS`, default 45). Tap **🎰 Pick your reels** and a private panel opens (it looks like this, with headings between rows of buttons):
   - **REEL 1 / REEL 2 / REEL 3** — one row of symbol buttons each (🍒 🍋 🍉 🍇 ⭐ 7️⃣, two rows of three). Press one symbol per reel; it turns green. Press it again to un-pick, or press another to switch.
   - **QUICK SELECT** — 🍒🍒🍒, 🍋🍋🍋, 🍉🍉🍉, 🍇🍇🍇, ⭐⭐⭐, 7️⃣7️⃣7️⃣ picks all three reels at once. While one is on, the reel buttons and the other quick buttons are locked; press the green one again (or **Clear**) to undo.
   - **Proceed to bet** — enabled once every reel has a pick. Then choose the amount (fixed bets 5, 10, 25, 30, 40, 50, 75, 100% of the max bet, then All-in-or-Max if it isn't one of them, and ✏️ Custom popup) → see your exact payouts → 🔒 Lock. A bet can't be changed once locked.
   - **The spin:** when betting closes, Milo spins reel 1, reel 2 and reel 3 one at a time. You win if **any** of your picks match their reel: **1 match** pays at least x1.2, **2 matches** pay more, and **all 3** pay a big bonus. The exact multipliers are shown for your picks before you lock in.
3. **Betting is private** (panels only you can see). Bets are `GAMBLIN_MIN_BET`–`GAMBLIN_MAX_BET`; one bet per round.
4. **Results** are posted after the spin, then standings at the end.

### What Milo pauses while it runs
`/slots`, `/ask` (+ the think buttons), `/grouptrivia` and the 5-minute autosave. `?updateDB` tells the manager to wait (or use `?gamblin stop`). Everything resumes automatically when it ends.

### The odds (computed from the real reel weights)
The Gamblin reels are weighted: 🍒 24% · 🍋 21% · 🍉 18% · 🍇 16% · ⭐ 12% · 7️⃣ 9%. Your payouts are worked out from the exact chances of the three symbols you picked (rarer picks pay more), so the house keeps about 8% over a long time and a winning bet is always a real profit (at least x1.2).

### Points and saving
- A stake is only *held* until the round's spin finishes (it still shows in your balance, but you can't bet it twice). Then your real balance changes in memory.
- Balances move as each bet lands. Your positive session profit also counts towards the all-time leaderboard (see the Leaderboard note in the intro of this section); everything shows on **Richest right now**.
- When the event ends, Milo does **one batched save** to Upstash: about **1 command per player whose balance changed** (10 players ≈ 10 commands, a few % of 1 day's normal use). Nothing is written during the event.
- If Milo crashes mid-event, Upstash still holds the pre-event balances, so at worst the event's results are lost, never half-applied. On a normal shutdown (SIGTERM) Milo stops Gamblin, never charges unresolved bets, and saves what already landed.

### Limits (honest)
- A session lives only in memory: a restart ends it (buttons then say "that Gamblin session is over").
- Only one Gamblin at a time. Late joiners wait for the next one.
- Points are virtual only — never cash or prizes.

### The bet panel (every game)
When you place a bet, the private panel offers the fixed bets **5, 10, 25, 30, 40, 50, 75 and 100% of the max bet** (only the ones you can afford and that fit `GAMBLIN_MIN_BET`–`GAMBLIN_MAX_BET`), then an **All-in** or **Max bet** button if your limit isn't one of those, and **✏️ Custom** for any amount.

### Daily scheduled games
Each day Milo schedules `DAILY_RANDOM_GAMES` random games between `DAILY_GAMES_START_TIME` and `DAILY_GAMES_END_TIME`, at least 25 minutes apart, plus one guaranteed game at `DAILY_FIXED_GAME_TIME`. The schedule is saved (`milo:gamblin:daily`), shown in the midnight and lottery messages, survives restarts, and a game more than 10 minutes late is skipped. When one ends, Milo announces the next one (no @everyone; only the real game start pings). Changed env values apply from the **next** day's schedule.

### Win cards
The player with the biggest profit in a game can get a card in the design they bought in `/shop` (Section 11).

## 15. Blackjack Gamblin 🃏

Start it with **`?gamblin`** and pick **🃏 Blackjack** (or type `?gamblin bj`). `?gamblin stop` ends it. It runs in `GAMBLIN_CHANNEL_ID`, button-only, with the same channel setup as Section 14, and pauses exactly what every Gamblin game pauses. Only one game runs at a time.

### How a game runs
1. **Lobby:** `@everyone` ping, Join button, countdown (same as Gamblin).
2. **Rounds** (`GAMBLIN_BJ_ROUNDS`, default 5), each against the dealer:
   - **Betting window** (30s): press **💰 Place bet**, pick a stake privately (fixed bets 5, 10, 25, 30, 40, 50, 75, 100% of the max bet, All-in or Max, ✏️ Custom popup), confirm, 🔒 lock. Late joiners can sit down any round.
   - **Deal:** everyone's cards are public on the table message; the dealer shows one card.
   - **Your move** (40s): press **🃏 My hand** for a private panel with **Hit**, **Stand**, **Double** (first two cards of a hand only) and **Split** (a pair on your first two cards). Idle players auto-stand. The round moves on as soon as everyone has finished.
   - **Dealer** reveals and draws to 17, then every bet is settled and shown on the table.
3. After the last round (or if nobody bets for two rounds in a row) you get the final standings.

### Rules and payouts
6 decks, fresh shoe every round. Dealer **stands on all 17s**. Win pays **1:1**, **blackjack pays 3:2** (rounded down), push returns your stake, bust loses. If the dealer has blackjack the round ends immediately (you can't double into it; your own blackjack pushes). You can **split a pair once** per round (see below). **No insurance or surrender.** Bets use the same `GAMBLIN_MIN_BET` / `GAMBLIN_MAX_BET` as Gamblin. Doubling can go over the max bet (it just doubles your stake).

### Splitting a pair
- **When:** your first two cards are a pair (two cards of the same value, so a King and a Queen count), you have **not** split this round, and you have enough free points to cover a second bet of the same size. The **✂️ Split** button only appears when all of that is true.
- **What happens:** the pair becomes **two hands**, each with the original bet and one new card. You play **Hand 1 first**, then Hand 2; Hit, Stand and Double go to the hand marked ▶. The table message shows both hands under your name.
- **Split aces** get **one card each** and then stand, as at a real table.
- **A 21 after a split is just 21**, not a blackjack: it pays 1:1 (not 3:2) and pushes a dealer 21.
- **Double after split** is allowed on a hand's first two cards (if you can cover it).
- **No re-split:** one split per round, so at most two hands.
- **Settling:** every hand is settled on its own against the dealer, so you can win one hand and lose the other. A dealer blackjack beats both (a split hand is never a blackjack).
- Both bets are held (not deducted) until the hands settle, like every Gamblin stake.

### Leaderboard
Your **positive session profit is added to your all-time "total earned"** when the game ends (even if it's stopped early). Same rule as every Gamblin game (see Section 14).

### Points and saving
Same as Gamblin: stakes are held (not deducted) until the hand settles, nothing is written to Upstash during the game, and one batched save happens at the end (about 1 command per player whose balance or earned changed). A crash mid-game means Upstash still has the pre-game numbers. A redeploy stops the table cleanly and never charges unsettled hands.

### Limits
Sessions live in memory (a restart ends it). Points are virtual only.

## 16. Duck Race 🦆

Pick **🦆 Duck Race** in `?gamblin`. **3 races** by default (`GAMBLIN_DUCK_ROUNDS`).

**Each race:**
1. **Betting (30s):** Milo posts the line-up of six ducks 🟥 Quackers · 🟦 Sir Waddles · 🟩 Puddles · 🟨 Drake · 🟪 Beaky · 🟧 Feathers with each one's payout and win chance. The odds are **shuffled between ducks every race**, so yesterday's favourite isn't always today's. Press **💰 Place bet**, pick a duck, pick a stake (fixed bets 5, 10, 25, 30, 40, 50, 75, 100% of the max bet, All-in or Max, ✏️ Custom popup), confirm, 🔒 lock. **One bet per race.** Newcomers can join any race.
2. **The race:** the message animates with ducks waddling across the track to the 🏁 (about 15 seconds).
3. **Results:** podium, then every bet with its win or loss.

**The odds:** win chances are 28% / 22% / 18% / 14% / 10% / 8% (shuffled across the ducks). Payout is about `0.92 ÷ chance`, shown in the line-up (roughly x3.2 up to x11.5). The race is drawn so each duck's chance of winning is *exactly* the stated chance (I tested it with 60,000 simulated races). If nobody bets for two races in a row, the track closes early.

**Settings:** `GAMBLIN_DUCK_ROUNDS`, `GAMBLIN_DUCK_BET_SECONDS`, plus the shared `GAMBLIN_MIN_BET` / `GAMBLIN_MAX_BET` / `GAMBLIN_MAX_PLAYERS`.

## 17. Roulette 🎡

Pick **🎡 Roulette** in `?gamblin`. **4 spins** by default (`GAMBLIN_RL_ROUNDS`). It's a real **European wheel**: numbers 0–37, one green 0.

**Each spin:**
1. **Betting (40s):** press **💰 Place bets**. You can place **up to 5 bets per spin**, one after another (the panel has an **➕ Add another bet** button).
2. **Bet types and payouts:**

| Bet | Wins on | Pays |
|---|---|---|
| 🔴 Red / ⚫ Black | red / black numbers | **x2** |
| Odd / Even | odd / even numbers | **x2** |
| 1–18 / 19–37 | low / high | **x2** |
| 1st / 2nd / 3rd dozen | 1–12 / 13–25 / 25–37 | **x3** |
| 🎯 Number | one exact number 0–37 (you type it in a popup) | **x36** |

3. **Spin:** the wheel animates, the ball lands, and every bet is settled and shown. The last 10 numbers are shown on the table.

**The odds are the real ones**, not tuned: every bet returns 36/37 = **97.3%** in the long run (the house edge is the green 0, and 0 loses all red/black/odd/even/low/high/dozen bets). I checked all 37 numbers for every bet type.

**Settings:** `GAMBLIN_RL_ROUNDS`, `GAMBLIN_RL_BET_SECONDS`, plus the shared bet limits. The most you can have staked in one spin is limited by your free points (each bet is capped by `GAMBLIN_MAX_BET`, up to 5 bets).

## 18. Crash 🚀, Lucky Dice 🎲 and Higher or Lower 🎴

Start them like any other game: `?gamblin` (pick with buttons), `?gamblin crash`, `?gamblin dice` or `?gamblin hilo`. They use the same table as the others: join in the lobby or tap **Place bet** any time, bets `GAMBLIN_MIN_BET`–`GAMBLIN_MAX_BET`, stakes held until the result, winnings count towards the leaderboard, `/slots` and `/ask` pause while it runs, one game at a time. They can also be picked by the **daily scheduled games**. All payouts come from the real odds with the same 92% long-run return as the other games, so the odds shown are the odds you get.

- **🚀 Crash** (`GAMBLIN_CRASH_ROUNDS`=4, `GAMBLIN_CRASH_BET_SECONDS`=30, `GAMBLIN_CRASH_TICK_SECONDS`=1.25). Bet, then watch the rocket climb from x1.00. Press **Cash out** to lock in the multiplier it shows, or choose **Auto x1.1 / 1.2 / 1.3 / 1.4 / 1.5 / 2 / 2.5 / 3 / 5 / 10** when you bet (Milo cashes you out at exactly that multiplier, so latency doesn't matter; you get it only if the rocket gets there). Cash-outs are rounded to the nearest point and never pay less than the stake. The crash point is drawn before take-off so the chance of getting past x is exactly 0.92/x (instant crash about 8%), which means cashing out at any multiplier is worth the same in the long run. Max x100: the rocket stops there and everyone still in cashes out.
- **🎲 Lucky Dice** (`GAMBLIN_DICE_ROUNDS`=4, `GAMBLIN_DICE_BET_SECONDS`=30). Two dice, one bet per round: **Under 7** (x2.2), **Lucky 7** (x5.5), **Over 7** (x2.2), **Doubles** (x5.5), **Snake eyes** 1+1 (x33.1) or **Boxcars** 6+6 (x33.1).
- **🎴 Higher or Lower** (`GAMBLIN_HILO_ROUNDS`=5, `GAMBLIN_HILO_BET_SECONDS`=30). A card is shown; bet that the next one (from the rest of the deck, Ace high) is **Higher**, **Lower** or the **Same** rank. The odds depend on the card shown and are displayed on the buttons; ties lose for Higher and Lower, and only Same wins them. The card shown is always **5 to Jack**, so both sides pay a real profit: any bet that would pay less than x1.2 is never offered (an Ace-high card used to make "Lower" pay x0.9, a win that lost money).
- **Favourite game:** all three appear in `/customize`. Stats are recorded under "Crash", "Lucky Dice" and "Higher or Lower".

## 19. Present Drop (time-limited gifts for everyone)

A **Present Drop** is a manager-started, time-limited gift that **everybody** can grab once. There is no cap on how many people can claim; the only limit is the clock. When time is up the claim button is disabled by itself and the message shows how many people grabbed it. One mechanism covers every occasion: the **theme** only changes the emoji, title and colour.

### Starting one (managers)
```
?presentdrop <points each> <minutes> [theme] [ping] [your message]
```
Examples:
- `?presentdrop 50 10 christmas ping Merry Christmas, Yarn fam!`
- `?presentdrop 25 5 newyear Happy New Year!`
- `?presentdrop 100 15 birthday It's Milo's birthday!`
- `?presentdrop 20 10` (a plain 🎁 drop)

| Part | Meaning |
|---|---|
| points each | What every claimer gets, `1` to `PRESENT_MAX_AMOUNT` (default 100,000) |
| minutes | How long it runs, `1` to `PRESENT_MAX_MINUTES` (default 120); `10m` also works |
| theme | `gift` (default), `christmas`, `newyear`, `birthday`, `halloween`, `valentine`, `easter`, `party` |
| `ping` | Adds an `@everyone` ping |
| message | Your own line, shown on the message (up to 300 characters) |

Milo posts the drop in the channel where you typed the command, with a live countdown, and the button's text matches the theme. Up to **3 drops** can run at once. For `ping`, Milo needs the **Mention Everyone** permission in that channel (and **Send Messages** + **Embed Links** to post at all).

- `?presentdrop list` shows the running drops (ID, amount, time left, how many claimed, a link to the message).
- `?presentdrop end [id]` closes a drop early. The ID is only needed when more than one is running.
- Only full managers (`MANAGER_ROLE_ID`) can use it.

### What players see
- Pressing the button gives a private "You grabbed **+50**! Balance: …". A second press says they already grabbed it.
- After the end time the button says **Closed** and is disabled, and any late press gets "This drop is over".
- Frozen people can't claim. The points go to the **balance only** (like a redeem code): they do **not** count towards the leaderboard's "earned" total, so gifts can't be used to climb the board.

### How it stays safe
- **One claim per person is enforced by the database** (an atomic `SADD` in `milo:drop:claimed:<id>`), so it also holds if Milo restarts or two copies run during a deploy.
- A running drop is saved in `milo:drops`. **If Milo restarts, the drop carries on** and still closes on time; if the end passed while Milo was offline, it is closed (button disabled, totals shown) when Milo comes back.
- When a drop ends, **both keys are deleted**, so nothing is left in the database.
- If a claim can't be recorded (database trouble), the player is told to try again and **nothing is paid**.
- The drop closes by itself even if its message was deleted. Start and end are written to the log channel.

### Ideas
Christmas, New Year, a birthday, a server milestone, a thank-you after downtime, or a surprise "first 10 minutes of the weekend" gift.

## 20. Bonus events (extra rewards on demand)

A **bonus event** is a set of extra rewards that a manager switches on and off. It is one common mechanism, so the same command serves Christmas, New Year, a birthday, a server milestone or a "sorry for the downtime" day. Nothing has to be claimed: the bonuses apply by themselves while the event runs.

### What can be boosted
| Kind | What it adds | Where players see it | Most per event |
|---|---|---|---|
| `daily` | extra points on **every `/daily` claim** | the daily card footer says "event bonus +20 included" | 10,000 |
| `slots` | extra **free `/slots` spins** per person per day | `/slots`, `/points` and the spin panel show the new total (e.g. 30 free spins instead of 25) | 500 |
| `lottery` | extra points **added to the pot** at each draw | `/lottery` shows a "Bonus event" line; the draw result says a bonus event added it | 100,000 |

### Starting and stopping (managers)
```
?bonus start "Christmas Boost" daily +20 slots +5 lottery +200 days 1
```
- The name goes in quotes (optional, up to 40 characters; default "Bonus event"). Give **at least one** kind; any mix is fine.
- **End time (optional):** `hours 12`, `days 2` or `until 2026-12-26` (an end date with no time lasts to the end of that day). With **no end time the event runs until you stop it**. The longest is 30 days. An end time Milo can't read is refused, so a typo can never start an event with no end by accident.
- `ping` adds an `@everyone` ping to the announcement; `silent` starts it with no announcement at all.
- Milo posts an announcement in the channel where you typed the command, with the bonuses and a live "ends in…" time. When the event ends, that message is edited to say it ended.
- `?bonus list` shows running events (ID, bonuses, end time).
- `?bonus stop` ends the only running event; with several use `?bonus stop <id>` or `?bonus stop all`. The bonuses stop applying immediately.
- Up to **3 events** can run at once and they **add together** (two events with `daily +10` give +20). Only full managers (`MANAGER_ROLE_ID`) can use it.

### How each bonus works
- **daily:** added to the reward of every claim during the event, including restored-streak and fresh-start claims. It counts as part of the daily reward, so it also counts towards the leaderboard's earned total. The "come back tomorrow for…" line shows the normal reward, because tomorrow may not have the bonus.
- **slots:** the daily free-spin limit becomes 25 + N for as long as the event runs. If the event stops after someone has already used more than the normal 25 free spins today, they simply have no free spins left (the next spin needs a bonus pack); nothing is taken back.
- **lottery:** at each draw while the event runs, N is added to the pot (**every night** the event is active, not just once). It is added only when a draw really happens: a night with fewer than `LOTTERY_MIN_PLAYERS` players is refunded with no bonus, and a night with no tickets adds nothing. If an empty ticket comes up, the bonus rolls over with the rest of the pot. The bonus is paid out of thin air like any event reward, so it is not taken from anyone.

### Safety
- A running event is saved in `milo:bonusevents` and **survives a restart**. A timed event keeps its timer; one that ran out while Milo was offline is closed when Milo comes back, and an expired event never gives a bonus even before it is cleaned up.
- When an event ends, it is **deleted from the database**, so nothing is left stored.
- If the database can't be reached when you start one, nothing starts (and the announcement is removed).
- Start and end are written to the log channel.

### Adding a new kind of bonus (for the developer)
Add it to `BONUS_KINDS` in `bot.py` (emoji, wording, maximum) and call `EXTRAS.event_bonus("<kind>")` wherever it should apply; the command, announcement, list, limits, storage and timers all work for it with no further change.

## 21. The midnight "everything has reset" announcement

Set **`RESET_ANNOUNCE_CHANNEL_ID`** to your #general channel ID and, **at 12:00 AM sharp** (`LIMIT_RESET_TZ`, default India time, the same moment the daily limits actually reset), Milo posts one message that pings `@everyone`:

> 🌅 **New day — everything has reset!**
> 🎁 `/daily` — claim your free points and keep your streak going 🔥
> 🎰 `/slots` — your 25 free spins are back (bonus packs too)
> 🤖 `/ask` — your daily limits are fresh again: 🧠 Think harder ×3 · 🔮 Second opinion ×2
> 💸 `/pay` — your 200-point sending limit is back

The numbers come from your settings, so it stays correct if you change `SLOTS_FREE_SPINS`, `THINK_USER_DAILY` and so on.

**777 shout-outs:** (1) The moment anyone hits 777 in `/slots`, Milo posts "💥 JACKPOT! @Archo just hit 7️⃣7️⃣7️⃣ and won 100 …" in this same channel (`RESET_ANNOUNCE_CHANNEL_ID`), **without** an @everyone ping. (2) At midnight the announcement also gets a **💥 Yesterday's 777 winners** line, e.g. "@Archo ×2". 777 wins are counted per day and saved, so a redeploy doesn't lose them.

- **Permissions:** Milo needs **Send Messages, Embed Links and Mention Everyone** in that channel. If it can't post, it tells the log channel.
- **Preview it:** the Manager command **`?resetpreview`** shows the exact message without pinging anyone and deletes itself after a minute.
- **If Milo is offline at midnight** (for example a redeploy at 11:59 PM), that day's announcement is skipped; it doesn't make up for it later.
- **It's a lot of pings.** An @everyone every night can annoy people. Members can mute the channel, or tell me and I can switch it to a role ping instead.
- **Cost:** 0 Upstash commands.

---

# Part 4 · Manager guide

## 22. Hidden `?` commands (the manager guide)

All `?` commands are **hidden, plain-text** commands: they never appear in Discord's `/` picker or in `/help`, and anyone without the right role gets silence. Most delete your command message so chat stays clean. Type `?mhelp` (Manager) or `?mmhelp` (Milo role) for a short version in Discord.

**Two roles.** The **Manager role** (`MANAGER_ROLE_ID`) can use every command below. The **Milo role** (`MILO_ROLE_ID`) can use only `?send`, `?announce`, `?snapshot`, `?check`, `?balances` and `?gamblin schedule list`. Everyone else: nothing. Permissions are checked on the server side in each handler.

| Role | `?send` | `?rolemenu` | `?updateDB` | the rest |
|---|---|---|---|---|
| Manager | ✅ | ✅ | ✅ | ✅ all |
| Milo | ✅ | ❌ | ❌ | only the six above |
| Everyone else | ❌ | ❌ | ❌ | ❌ |

If neither role is configured `?send` is disabled; if `MANAGER_ROLE_ID` isn't set the manager commands are disabled.

### Messages and roles
| Command | What it does |
|---|---|
| `?send <message>` | Posts `<message>` as Milo, then deletes your command. (Manager or Milo role.) |
| `?announce Title \| message` | Posts a tidy embed as Milo. Add `--ping` to ping @everyone and/or a `#channel` to post elsewhere: `?announce --ping #general Movie night \| 8pm in voice!`. Without a `\|` the whole text is the message. (Manager or Milo role.) |
| `?rolemenu` | Posts the self-assign roles embed + buttons in this channel (Section 24). |

### Games and events
| Command | What it does |
|---|---|
| `?gamblin` / `?gamblin stop` / `?gamblin slots\|bj\|duck\|roulette\|crash\|dice\|hilo` | Starts (button picker or shortcut) or ends a Gamblin game in `GAMBLIN_CHANNEL_ID` (Section 14). |
| `?gamblin schedule <game> <time>` / `schedule list` / `schedule cancel` | Announces and auto-starts a game at a time (`in 30m`, `8pm`, `20:00`). `list` is also open to the Milo role. |
| `?presentdrop <points> <minutes> [theme] [ping] [message]` · `?presentdrop list` · `?presentdrop end [id]` | The time-limited gift for everyone (Section 19). |
| `?bonus start "Name" daily +20 slots +5 lottery +200 [hours N\|days N\|until DATE] [ping] [silent]` · `?bonus list` · `?bonus stop [id\|all]` | Starts and stops extra rewards for an event: more `/daily` points, more free `/slots` spins, more in the lottery pot (Section 20). |
| `?resetleaderboard sname:<name> snum:<number>` | Archives the season and starts a new one (Section 10). |
| `?resetpreview` | Shows the midnight announcement without pinging anyone (Section 21). |

### Points and people
| Command | What it does |
|---|---|
| `?give @user +300 pts` | Adds points; `-40 pts` removes them (it stops at 0). An optional note goes in the log: `?give @Archo -40 pts typo fix`. A user ID works instead of a mention. Limit 1,000,000 per command. |
| `?set @user 500` | Sets someone's balance to an exact number. |
| `?undo` | Reverses the most recent `?give` / `?set`. Run it again to step back further (the last 25 changes since Milo started). |
| `?check @user` | Balance, total earned, rank, spins used today and whether they have unsaved changes. (Manager or Milo role.) |
| `?balances` | Everyone's current points, richest first; disappears after 2 minutes. (Manager or Milo role.) |
| `?freeze @user [reason]` / `?unfreeze @user` / `?frozen` | A frozen person can't earn, gamble or trade (`/slots`, `/daily`, `/pay`, Gamblin, drops, the shop). Saved to the database. `?frozen` lists them. |
| `?resetspins @user` | Gives someone today's free + bonus spins back (and clears their cooldown/pity). |
| `?snapshot` | Posts everyone's points to the log channel right now. (Manager or Milo role.) |
| `?updateDB` | **Saves everyone's points to Upstash right now** and replies `✅ Saved N people's points… Safe to redeploy`, or `❌ NOT saved… Don't redeploy yet`. Run it before every redeploy (Section 29). |
| `?backup` / `?restore` | Post / load a backup file (Section 23). |

### Items, tags and codes
| Command | What it does |
|---|---|
| `?customid` | Every item ID (designs, inspect cards, tags, 777 styles), including seasonal and unlisted ones. |
| `?preview item_id` | Shows any design **on yourself** (an Inspect Card shows your own profile in it). Nothing is bought, granted or equipped. A wrong ID suggests the closest ones. |
| `?giveitem @user item_id` / `?takeitem @user item_id` | Gives or removes a design, inspect card or tag. A given item isn't equipped automatically (the player equips it in `/inventory`). |
| `?newplayertag "🥇 S00 Rank 1" @user` | Makes a custom player tag for one person (Section 11). |
| `?getplayertag @user` | Lists every player tag they own, with IDs. Remove one with `?takeitem`. |
| `?addredeem` · `?removeredeem` · `?redeems` | Custom redeem codes (Section 12). |
| `?limitedshop add\|price\|time\|remove\|list` | Time-limited shop listings (Section 12). |

### Reports
| Command | What it does |
|---|---|
| `?status` | One message to check that Milo is healthy: version, uptime, whether **Upstash answers** (and how fast), points and extras loaded, **when the last save happened** and how much is **still unsaved**, what is running now (Gamblin game, scheduled games left today, Present Drops, bonus events, lottery tickets), player / frozen / code counts, and which settings are filled in (a ⚠️ just means that feature is off). Use it after every deploy and when something feels wrong. |
| `?economy` | Where the points came from and where they went (see below). |

**Reading `?economy`.** Milo keeps a ledger of every point **created** and **removed**, by category, in `milo:economy` (all-time totals plus the last 15 days). The report shows the points **in circulation** (all balances), how many are held in the lottery pot, and for each side the all-time total, the **last 7 days** and **today**:
- **Created:** slots wins, `/daily` rewards, bonus events, Present Drops, redeem codes, quests, Gamblin wins, lottery prizes and refunds, manager grants.
- **Removed:** shop purchases, bonus spin packs, `/pay` fees (burned), streak insurance, lottery tickets, Gamblin losses, manager removals.
- **Net** (created minus removed) for all tracked time, 7 days and today. Gambling and the lottery mostly move points between players, so only part of the net is new money.
- **Is the shop priced right?** It counts the players who claimed `/daily` in the last 7 days, works out how much each creates and keeps per day, and shows how many days of average saving the cheapest, a middle and the most expensive shop item cost. If the cheapest design takes weeks, lower `SHOP_PRICE_PERCENT`; if everything takes a day or two, raise it.
- **Limits:** the ledger starts empty on the day you deploy it (the report says since when), and points changed by `?restore` or by `?set` are only counted as manager changes. It is a guide, not an accounting audit.

**What these change:** balances only. `?give` / `?set` never touch the all-time "total earned", so the top-earners board stays fair. Changes are saved with the normal 5-minute autosave (or instantly with `?updateDB`). The points commands are blocked while Gamblin is running so held bets can't be disturbed.

## 23. Log channel, backups and the safety net

### The log channel (`LOG_CHANNEL_ID`, optional)
Make a private staff channel, give Milo **Send Messages + Embed Links** there, and set `LOG_CHANNEL_ID`. If it's empty, logging is simply off. Milo posts there:
- 🧾 every `?give` / `?set` / `?undo` (who did it, who got it, before → after, your note), plus `?resetspins`, `?updateDB`, item and tag changes, and Present Drop start/end
- 🌙 **every night at the daily reset** (`LIMIT_RESET_TZ`, default IST): everyone's points, richest first, with earned totals and the grand total (split across several messages if there are many people)
- 🎰 Gamblin started / finished, with each player's profit or loss
- 🟢 / 🔴 Milo online (after points load) and shutting down
- ⚠️ if saving to Upstash fails twice in a row (and ✅ when it works again)

Cost: the log channel uses **0 Upstash commands** — it's all from memory.

### Backups and the safety net
- **`?backup`** posts a backup file to the log channel. It holds the points data (balances, earned, 777 counters, streaks, Gamblin stats, frozen list, shop ownership **including custom tags**) **and** the extras: redeem codes and who used them, the limited shop, the leaderboard season and its history, the daily game schedule, profile options (favourite game, colour, about me ...), slot packs, quests, the economy ledger, **running Present Drops and bonus events**, and the **lottery pot and tickets**. Milo also posts one **every night** next to the points snapshot. Needs `LOG_CHANNEL_ID`.
- **`?restore`**: attach a backup file to your `?restore` message. Milo checks the file, shows what's in it and asks you to confirm, then sets those numbers, saves immediately and logs it. Only people *in the file* are changed; the frozen list is set to match. Blocked while a Gamblin game runs. Run `?backup` first if you're unsure.
- **What `?restore` does with the extras** (the confirmation message lists them): redeem codes, limited-shop items, profile options, quest records, still-running drops and bonus events are **added or overwritten**, so nothing newer is deleted; redeem-history is **merged**; the **season, its history, today's game schedule and today's slot packs are replaced** by the file's; the economy counters **only go up**; lottery tickets in the file are added (others are kept) and the pot is set to the file's. A drop or bonus event that already ended is **not** brought back.
- **Older backups** (made before the extras existed) still restore: the points data is restored and the extras are left as they are, and the confirmation says so.
- A damaged file is refused before anything changes, and a database error during the restore is reported instead of hidden.

In order of how often you'll need them:
1. **Mistake with `?give`/`?set`?** `?undo`.
2. **Someone abusing something?** `?freeze @user`.
3. **A bad deploy or a data mix-up?** `?restore` with last night's backup file from the log channel (Upstash's free plan has no backups of its own, so this file is your copy).
4. **Want a copy right now?** `?backup`.

Keep the log channel private: backup files contain member IDs and point totals.

## 24. Self-assign roles with `?rolemenu`

This works exactly like the Interested button — no database. Each role button's `custom_id` encodes the role ID directly (e.g. `self_role:123456789012345678`), so clicking it keeps working forever, even after a restart, because the ID lives in the button itself rather than in memory.

`?rolemenu` is a **plain text command, not a slash command** — just like `?send` (see Section 22), it never appears in Discord's `/` picker and is deliberately left out of `/help`. It's documented here in the README only.

### How to set it up

1. **Decide which roles you want self-assignable**, and get each role's ID (Discord Settings → Advanced → turn on Developer Mode, then right-click a role in Server Settings → Roles → "Copy Role ID").
2. **Set `SELF_ROLES`** in your `.env` / Render environment, using the format:
   ```
   SELF_ROLES=ROLE_ID|Label|Emoji,ROLE_ID|Label|Emoji,...
   ```
   Emoji is optional per entry. Example:
   ```
   SELF_ROLES=111111111111111111|Gamer|🎮,222222222222222222|Artist|🎨,333333333333333333|Night Owl|🦉
   ```
3. **Give Milo the Manage Roles permission**, and in **Server Settings → Roles**, drag Milo's own role **above** every role listed in `SELF_ROLES` — Discord won't let a bot grant or remove a role ranked higher than its own, no matter what permission it has.
4. Restart the bot so it picks up the new `SELF_ROLES` value.

### How to use it in Discord

1. Go to whichever channel you want the role-picker to live in (commonly `#roles`).
2. A member with the **Manager role** (`MANAGER_ROLE_ID`) types `?rolemenu` in that channel and sends it, exactly like typing any normal message. Milo deletes that trigger message and posts an embed listing every configured role, each with its own button.
3. Anyone in the server can now click a button to **add** that role to themselves, and click it again to **remove** it — it toggles, and only they can see the ephemeral "Gave you..." / "Removed..." confirmation.
4. The message stays there permanently. You don't need to send `?rolemenu` again after a bot restart — the buttons keep working as-is. Only send it again if you want to post a *fresh* menu (e.g. after changing `SELF_ROLES`).
5. Anyone who isn't a Manager typing `?rolemenu` gets completely ignored — no reply, no error, no hint the command exists.

## 25. The /join games (`JOIN_GAMES`) and the Interested button

`/join` used to be hard-wired to VBL and Minecraft. Now it reads the list from one env var, the same style as `SELF_ROLES`:

```
JOIN_GAMES=ROLE_ID|Name|Emoji|Call to action,ROLE_ID|Name|Emoji|Call to action
```

- **ROLE_ID** and **Name** are required. The name is what members see in the `/join` dropdown (and in `/help`).
- **Emoji** (optional) appears before the ping, e.g. `🏐`. Custom emoji like `<:gg:123456789012345678>` work.
- **Call to action** (optional) is the last line, default `Join now!`. Don't put commas in it.
- Up to 25 games. Example: `JOIN_GAMES=1532265584069185597|VBL|🏐|Join the lobby now!,1536962762952146944|Minecraft||Join the Server now!,123456789012345678|Valorant|🎯|Queue up!`
- **Leave it unset and nothing changes**: you still get VBL and Minecraft with the exact same messages.

Only the list changed. The ping rules are the same as before (roles and users can be pinged, never `@everyone`), the 30-second cooldown is the same, and the ✔️ Interested button works the same way. After changing `JOIN_GAMES`, redeploy so Discord's dropdown refreshes. Each role still needs "Allow anyone to @mention this role" on (Section 30).

### The ✔️ Interested button
When someone runs `/join`, the bot attaches an **✔️ Interested** button (green, Discord's "success" style) whose `custom_id` is `join_interested:<AUTHOR_USER_ID>` (well under Discord's 100-character limit). A global `on_interaction` listener reads that ID back out whenever *anyone* clicks the button — including after the bot has restarted — and mentions both the clicker and the original author. No state is ever stored outside the message itself.

---

# Part 5 · AI and lookups

## 26. `/ask` in plain English (copy this into a rules/info channel if you like)

**Where does Milo's AI brain come from?** A free service called Groq. The key point: the server shares **one** allowance — it isn't per person. Think of it like a single prepaid phone card that everyone in the server uses.

**Two things can run out:**

1. **The "too many at once" limit.** If lots of people ask in the same minute, Milo says he needs a minute. Nothing is broken — wait about a minute and ask again.
2. **The daily limit.** The card only holds so much per day (roughly 400–551 questions for the whole server). When it's empty, Milo says he's out of brainpower, and it refills later (usually the next day). Short questions use less of the card than long ones.

**Why the rules?**
- **15 seconds between your own questions** so one person can't use up everyone's share.
- **`/ask` only works in the chosen channel(s)** (set by the server owner) so the allowance isn't burned in spam channels.
- **Milo can be wrong.** He's an AI with a cat's personality — double-check anything important.

**If Milo ever says "my brain's napping":** the AI service had a hiccup. Just try again in a bit.

## 27. The thinking buttons (🧠 Think harder / 🔮 Second opinion)

Under a normal `/ask` answer, optional buttons re-ask **the same question** with a smarter model. They're switched on by environment variables — **the same `GROQ_API_KEY` works for every model**, you only name the extra models.

### Which Groq models are free right now

Checked against Groq's docs (October 2026). Every free chat model gets the same allowance, and **each model has its own separate allowance** — using one never uses up another's:

| Model | Role in Milo | Free allowance (per model) |
|---|---|---|
| `openai/gpt-oss-20b` | **Fast** — plain `/ask` (`GROQ_MODEL`) | 30 requests/min · 1,000/day · 8,000 tokens/min · 200,000 tokens/day |
| `openai/gpt-oss-120b` | **Smart** — 🧠 (`GROQ_THINK_MODEL`) | same |
| `qwen/qwen3.8-27b` *(preview)* | **Second opinion** — 🔮 (`GROQ_SECOND_MODEL`) | same |

Not usable on a free account: `llama-3.3-70b-versatile`, `llama-3.1-8b-instant` and `minimaxai/minimax-m2.7` are listed as Enterprise-only; `openai/gpt-oss-safeguard-20b`, the Prompt Guard models, Whisper and Orpheus are safety/audio/speech models, not chat models. Groq's docs say the exact numbers for *your* account are on [console.groq.com/settings/limits](https://console.groq.com/settings/limits) — check there if anything looks off. Qwen3.8-27B isn't necessarily "smarter" than the 120B, which is why its button says *Second opinion*.

### Default limits, sized for ~10 people

A think uses roughly 2,000–3,500 tokens (hidden reasoning + the answer), against 200,000 tokens/day per model.

| Button | Per person / day | Whole server / day | Cooldown | Worst-case daily token use |
|---|---|---|---|---|
| 🧠 Think harder | 3 | 40 | 60 s | 10 people × 3 = 30 thinks ≈ 60–106K (of 200K) |
| 🔮 Second opinion | 2 | 25 | 60 s | 10 people × 2 = 20 thinks ≈ 40–71K (of 200K) |

The server-wide cap is a safety net, not the normal limit: with 10 people it only matters if they all max out *and* the server grows. If it grows, raise `THINK_GLOBAL_DAILY`, but keep (cap × ~3,500) under 200,000. Only **one think runs at a time per button**, which also keeps Groq's 8,000-tokens-per-minute cap from being tripped.

### Why people can't skip the limits

| Attempt | What happens |
|---|---|
| Someone else presses your button | Private "only @you can use this" message. Nothing is counted. |
| Pressing a button on an old answer | Buttons last **10 minutes**; after that: private "too old" message, and the buttons are removed. The timestamp rides inside the button itself, so it also works across restarts. |
| Pressing twice on the same answer | "Already got its…" — one press per answer per button. |
| Running `/ask` over and over to get more buttons | Limits are per **person per day**, not per answer. A new answer doesn't add tries. |
| Spamming the button | 60-second cooldown, and one think at a time. |
| A button edited/forged to claim someone else's answer | Milo cross-checks it against Discord's own record of who ran the `/ask`. |
| Using up everyone's budget | The server-wide daily cap stops it; everyone else keeps their own tries. |

Every refusal has its own message (not yours / too old / already used / your daily limit with a countdown / server limit / cooldown / Milo busy / Groq's per-minute limit / Groq's daily limit / model unavailable / limit tracker down). **A think that fails for any reason is refunded** — errors never cost a try.

What these rules can't stop: a person using a second Discord account. That's what the server-wide cap is for.

### Making the daily limit permanent (Upstash)

> The same Upstash database also stores Milo's **points** (Section 29), so setting it up once covers both.

By default the counters live in Milo's memory, so **a restart or redeploy hands everyone fresh tries** (Milo logs a warning about this at startup). For a limit that actually survives restarts:

1. Make a free account at [upstash.com](https://upstash.com) and create a **Redis** database (free plan, pick the region nearest your Render region).
2. On the database page, open the **REST API** section and copy the URL and token.
3. In Render → Environment add `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN`, then redeploy.
4. The startup log should now say *"Think limits are stored in Upstash Redis (survive restarts)"*.

Upstash's free plan is far more than this needs (a button press costs a handful of Redis commands). If Upstash is ever unreachable, the thinking buttons pause with a friendly message (they **fail closed** rather than letting everyone through) and normal `/ask` keeps working.

> **Note:** the Upstash code follows Upstash's documented REST format and is tested against a simulated server, but it couldn't be tried against a real Upstash database when it was written — so watch the first startup log and try one button press after adding the variables.

### `/ask` limits in plain English (for members)

> There's a **fast brain** for normal questions, and two **deeper brains** behind the 🧠 and 🔮 buttons. Each brain has its own daily allowance that the whole server shares. You get a few deeper tries per day (they come back at midnight IST), only you can press the buttons on your answer, and they stop working after 10 minutes. If Milo says he's busy or out of brainpower, nothing is lost — try again later.

## 28. `/react` sources, safety, and what to do if one misbehaves

`/react` has four sources. For each use, Milo **picks randomly among the sources that have that reaction**; a reaction only one source offers still works (it just always uses that one).

| Source | Reactions | Notes |
|---|---|---|
| otakugifs.xyz | 69 | the original list (`angrystare`, `nosebleed`, `airkiss`, `evillaugh`…) |
| nekos.best | ~63 | `kabedon`, `lappillow`, `blowkiss`, `tableflip`, `teehee`… plus 4 still pictures (`neko`, `waifu`, `husbando`, `kitsune`). Credits the anime / artist. |
| gifukai.com | 7+ | `pat`, `hug`, `kiss`, `cry`, `sleep`, `blush`, `pout`; the rest are discovered automatically |
| purrbot.site | ~26 | `comfy`, `fluff`, `lay`, `eevee`, `tail` (shown as `wag`)… plus a few pictures |

Together that's **108 reactions** and growing: Milo reads nekos.best's and Gifukai's own category lists when it starts and every 6 hours, so new categories appear without a redeploy. Reactions that are still pictures (not gifs) show a 🖼️ in the dropdown and say "sends a *neko* pic to…".

**If a source fails**, Milo tries up to two others. A source that keeps failing for one reaction is paused for that reaction for 30 minutes, and one that fails 6 times in a row is paused entirely for 10 minutes. If every source is down, the message still posts as plain text.

**Keeping it SFW**
- Only the *safe-for-work* part of each API is ever used (PurrBot's `sfw` path; nekos.best and Gifukai are SFW-only services). The NSFW parts aren't wired in at all.
- Any category name Milo discovers at runtime is checked against a blocklist of NSFW and violent words (such as `kill`) before it's offered.
- Nobody can guarantee a third-party site never serves an odd image. If one does, `REACT_BLOCK=name` hides that reaction immediately and `REACT_DISABLE=source` removes a whole source. Both take effect on the next redeploy.

**Good to know:** nekos.best requires a descriptive `User-Agent` (the name Milo introduces itself with). The default works; `API_USER_AGENT` lets you set your own, ideally with a link to your repo. None of these services needs a key.

---

# Part 6 · Running it

## 29. Where data lives, saving and redeploying

Everything persistent lives in **one Upstash Redis** (no second database, no SQL). New features just add keys, created on first use; nothing existing is ever altered. Almost everything is loaded into memory at startup and changed in memory first, so commands cost zero Upstash commands.

| Key | Type | What |
|---|---|---|
| `milo:points:balance` | hash | current balance per user |
| `milo:points:earned` | sorted set | lifetime points earned per user |
| `milo:points:day:<date>` | hash | spins used and points `/pay`'d that day |
| `milo:points:daily` | hash | `/daily` last claim and streak |
| `milo:points:stats` | hash | Gamblin stats (JSON) |
| `milo:points:jackpot` | hash | spins since the last 777 (the 200-spin guarantee) |
| `milo:points:frozen` | set | frozen user ids |
| `milo:points:shop` | hash | per user `{own, eq}` plus `ct` for custom tag texts (JSON) |
| `milo:gamblin:schedule` | string | manually scheduled Gamblin games |
| `milo:gamblin:daily` | string | today's scheduled daily games |
| `milo:lottery:state` / `milo:lottery:t:<date>` | string / hash | lottery pot and that day's tickets |
| `milo:redeem:codes` / `milo:redeem:used:<CODE>` | hash / set | custom redeem codes / who redeemed (atomic `SADD`) |
| `milo:shop:limited` | hash | limited-time listings |
| `milo:season:state` / `milo:season:history` | string | current and archived leaderboard seasons |
| `milo:profile:fav` / `milo:profile:color` / `milo:profile:opts` | hash | `/customize` choices (opts = about me, hidden parts, avatar, hex colour, big number, divider, emoji, past seasons) |
| `milo:slots:packs` | string | bonus spins bought today |
| `milo:drops` / `milo:drop:claimed:<id>` | hash / set | a **running** Present Drop and who claimed it (both deleted when it ends) |
| `milo:bonusevents` | hash | **running** bonus events (deleted one by one as they end) |
| `milo:economy` | hash | the economy ledger: `a\|in\|<category>` all-time and `d\|<day>\|in\|<category>` per day (days older than 15 are deleted) |
| `milo:quests` | hash | each player's quest progress for today and this week (old ones are deleted) |
| 🧠/🔮 limit counters | strings | the thinking-button daily limits |

Designs themselves (the catalog) live in `bot.py` under `CATALOG`; players only own **IDs**, so editing a design updates it for every owner. The Upstash code follows Upstash's documented REST format and is tested against a simulated server, but has not been tried against a real database: after adding the variables, check the first startup log, run `?updateDB` and look for `milo:points:*` keys in Upstash's Data Browser.

### How saving works: memory first, saved in the background

Everything — spins, balances, rank — is read and changed in Milo's **memory**, so commands are instant and cost **zero** Upstash commands. Spamming `/slots`, `/points` or `/leaderboard` cannot touch your database budget.

Changed points are written to Upstash:

1. **every 5 minutes** (`POINTS_SAVE_MINUTES`), only for people who changed,
2. **when Render shuts Milo down** (it sends a stop signal, then waits ~30 seconds before killing it — a save takes about a second), and
3. **on demand with `?updateDB`**.

Two details make this safe:

- **Deltas, not totals.** Milo saves "+40 since last save", never "balance = 140". Render runs the old and new Milo side by side for about a minute during a deploy; saving totals could let one overwrite the other with a stale number, but adding deltas can't.
- **Load before opening.** On startup Milo loads everyone's points, today's spins used, and the leaderboard from Upstash *before* `/slots` works (until then it says "my points book isn't open" — it never starts everyone at zero and then overwrites the real data). If the load fails it retries every minute. It does one more re-sync about two minutes after boot, to catch anything the old copy saved during the overlap.

| Thing | Where it lives |
|---|---|
| Balances, total earned, today's spins used | Memory, saved to Upstash (every 5 min / shutdown / `?updateDB`) |
| 🧠/🔮 daily limits | Upstash immediately (strict limits shouldn't wait for a timer) |
| `/daily` streaks, 777-pity counters, Gamblin stats, frozen list, shop ownership, scheduled games | Memory, saved to Upstash with the same 5-minute save |
| What each person has `/pay`'d today | Memory, saved to Upstash (so the daily limit survives restarts) |
| Pity counter, 5-second cooldown | Memory only — fine to lose |
| `/points` and `/leaderboard` | Computed from memory (0 Upstash commands) |

### Redeploying safely

1. Type **`?updateDB`** (Manager only).
2. Wait for **`✅ … Safe to redeploy`**. If you get **`❌ NOT saved`**, don't redeploy — try again in a minute.
3. Redeploy. Milo saves again on shutdown automatically, so even if you forget step 1 you only risk the last few minutes. After it boots, Render's log should say `Points loaded from Upstash: N people`.

### Does it fit the free limits? (measured, 10 members)

Measured by running the actual save and limit code through simulated days. Upstash's free plan allows **500,000 commands a month** (about 16,700 a day); reads and writes both count, and batching doesn't reduce the count.

| Day type | Upstash commands/day | /month | Share of 500K |
|---|---|---|---|
| Normal — 2 play sessions each, ~35 spins, 2 think presses | 170 | 5,100 | 1.0% |
| Busy — play spread over 12 time-slots, all 5 think presses each | 386 | 11,580 | 2.3% |
| Extreme — every member spinning non-stop all day, all think presses | 564 | 16,920 | 3.4% |

A successful 🧠/🔮 press costs about 4.4 commands. Each active member costs roughly 16 commands a day, so the free plan only runs out at around **1,000 daily-active members**. Render usage is unaffected: the save is a tiny background task in the same process, so it uses no extra instance hours.

**Added later (measured the same way, 10 members):** `/daily`, `/pay`, the saved 777 counter, Gamblin stats and the schedule add roughly **60–101 commands a day** on top of the table above (a quiet day measured 77 in total, a busy Gamblin day 222, including 16 for the two startup loads). Everything together stays under about **4%** of the free plan.

### What can still go wrong (honestly)

- **A hard crash with no warning** loses at most the last save interval (default 5 minutes) of play. Render's normal redeploy/restart sends a stop signal first, which triggers a save.
- **A save whose reply gets lost on the way back** may be retried and credited twice. Rare, and at most one save's worth.
- **During a deploy**, both Milo copies answer for about a minute. Totals stay correct (deltas), but someone could squeeze in a couple of extra spins in that window.
- **If Upstash is down:** spins keep working from memory and saves retry every 5 minutes. If it's still down when Milo *restarts*, points stay paused until it returns.
- **No backups.** `?updateDB` is a save, not a backup, and the free plan shouldn't be assumed to keep backups.
- **Alt accounts** can't be stopped — each account gets its own daily spins. The daily cap bounds it.
- **Not tried against a real Upstash database** when written — the commands follow Upstash's documented REST format and were tested against a simulated server. After adding the variables, check the first startup log, run `?updateDB`, and look for `milo:points:*` keys in Upstash's Data Browser.

## 30. Troubleshooting

### A `/join` role isn't notifying anyone

The bot's code already sends the role mention with `allowed_mentions=discord.AllowedMentions(roles=True, ...)`, so it isn't being suppressed on the code side. If the role still shows up as a mention but doesn't actually ping/notify members, it's almost always one of these **server-side settings**, not a code problem:

1. **The role isn't mentionable.** Go to **Server Settings → Roles → (the role you set for that game in `JOIN_GAMES`)**, and toggle **"Allow anyone to @mention this role"** ON.
2. **Or, give Milo's own role the permission to bypass that.** Go to **Server Settings → Roles → Milo's role**, and enable **"Mention @everyone, @here, and All Roles"**.

Either fixes it — you don't need both. Option 2 is usually cleaner since it doesn't open the role up to being pinged by everyone else too.

### "429 … blocked from accessing our API" in the logs

```
HTTPException: 429 Too Many Requests (error code: 0): You are being blocked from accessing our API
temporarily due to exceeding global rate limits.
```

**This is not caused by spam from your members, and it isn't a Milo bug.** It's Cloudflare (Discord's front door) temporarily blocking the *IP address your host uses*. Render's free tier shares outgoing IP addresses between many customers, so another customer's bot can get the address blocked and your bot gets caught in it. Telltale signs: it comes and goes, some commands work while others fail, and the gateway connection ("Discord Gateway session resumed") stays healthy because only the web requests are blocked.

**What Milo does now**
- Logs one short warning instead of a long traceback, and backs off for 2 minutes.
- Doesn't try to send "something went wrong" replies while blocked (they'd just be blocked too).
- **Retries the important nightly posts** (the midnight announcement, the lottery result, the backup) after 1, 3 and 7 minutes, so a block at midnight doesn't lose them.
- Applies slots/lottery/Gamblin changes in memory *before* sending any message, so points are never lost because a message couldn't be sent.

**What can't be fixed in code:** the block itself. It usually clears within minutes to an hour. If it keeps happening, the real fix is a host whose IP address isn't shared with lots of other bots (for example a small always-free cloud VM, a home server or Raspberry Pi). Moving hosts is a bigger job; ask me and I'll help.

## 31. Testing

### Automated tests
```bash
DISCORD_TOKEN=x python -m pytest tests -q     # offline: fake Upstash, mocked Discord, no network needed
python tools/lint.py                          # pyflakes over bot.py + every part in milo/ (a part alone would show every other part's names as undefined)
```
The suite (`tests/test_milo.py`) covers the economy, the shop and catalog, Inspect Cards and `/customize`, tags and `/inventory`, the manager commands, redeem codes, seasons, the lottery, all Gamblin games' logic and Present Drops. It does **not** cover real Discord (how layouts render, rate limits, Crash edit speed) or a real Upstash database.

### Manual checklist
- [ ] `/aboutme` replies with an embed: Milo's intro, a bullet list of what it does, and a clickable "AAPoke" link.
- [ ] `/join game:<a game>` posts the message with the correct role mention (and members of that role actually get notified) plus a green ✔️ Interested button.
- [ ] `/join game:VBL message:Need 2 more players` appends the custom message on its own line.
- [ ] `/join game:<another game>` posts that game's message with the correct role mention and notification.
- [ ] Using `/join` twice within 30 seconds gives a "please wait" reply the second time.
- [ ] `/hi` gives a cat-themed reply with the Milo emoji.
- [ ] `/8ball question:Will it rain tomorrow?` gives a random classic 8-ball answer.
- [ ] `/poll question:Pizza? option1:Yes option2:No` posts an embed with 1️⃣ and 2️⃣ reactions already added.
- [ ] `/coinflip` and `/roll` reply with random results.
- [ ] `/serverinfo` and `/userinfo` show accurate live data.
- [ ] `/ping` replies with a latency in milliseconds.
- [ ] Clicking **✔️ Interested** posts `<@clicker> is joining <@author>` using real mentions.
- [ ] Restart the bot process, then click **Interested** on an *old* message — it still works correctly.
- [ ] A new member joining posts a cat-themed welcome message in `WELCOME_CHANNEL_ID`.
- [ ] `?send Hello everyone` from a Manager-role member deletes their message and posts "Hello everyone" as Milo.
- [ ] `?send Hello everyone` from a member with **only** the Milo role (`MILO_ROLE_ID`) does the same.
- [ ] `?rolemenu` from a member with **only** the Milo role does nothing at all (it's Manager-only).
- [ ] `?send Hello everyone` from a non-Manager does nothing at all (no reply, no error).
- [ ] `/help` lists every command **except** `?send`.
- [ ] Typing `?send` doesn't show up anywhere in Discord's `/` command picker.
- [ ] `?rolemenu` from a Manager deletes their message and posts the role-picker embed with one button per `SELF_ROLES` entry.
- [ ] `?rolemenu` from a non-Manager does nothing at all (no reply, no error).
- [ ] Typing `?rolemenu` or `?send` doesn't show up anywhere in Discord's `/` command picker, and neither appears in `/help`.
- [ ] Clicking a role button gives you that role and an ephemeral "Gave you..." confirmation; clicking it again removes the role.
- [ ] Restart the bot, then click a role button on an *old* `?rolemenu` message — it still works.
- [ ] `/catfact` and `/meow` return a fact and a cat photo respectively.
- [ ] `/purr` gives a random cat-themed one-liner.
- [ ] `/avatar` shows your own avatar; `/avatar user:<someone>` shows theirs.
- [ ] `/rps choice:rock` gives an instant win/lose/tie result.
- [ ] `/trivia` posts a question with 4 answer buttons; clicking one gives an ephemeral correct/incorrect reply.
- [ ] `/react reaction:hug user:<someone>` posts a reaction gif (or falls back to text-only if the gif API is briefly down).
- [ ] `/react` — typing a few letters in the `reaction` field (e.g. `cr`) shows matching suggestions (e.g. `cry`, `celebrate`); picking one and a user posts that reaction's gif.
- [ ] `/quote` and `/weather location:London` each return live results.
- [ ] With `GROQ_THINK_MODEL` set, an `/ask` answer shows a 🧠 **Think harder** button. Pressing it as the asker posts a longer answer as a reply (footer shows the model and `1/3 used today`), and the button disappears from the original.
- [ ] Someone **else** pressing the button gets a private "only <@asker> can use this" message. Pressing a button on an answer older than 10 minutes gets a private "too old" message. Pressing twice on the same answer gets "already got its…".
- [ ] After your daily tries are spent, the button says so privately and tells you how long until it resets.
- [ ] Redeploy Milo, then press a button on a *recent* answer: it still works (the buttons carry their own data). If you've set Upstash, your used-up daily tries are still used up; without Upstash they reset.
- [ ] `/firstmessage` jump-links to the oldest message in the current channel.
- [ ] `/color hex_code:ff6600` shows a swatch; an invalid code like `/color hex_code:zzz` gives a friendly error instead of crashing.
- [ ] `/riddle` posts a question; clicking "Reveal Answer" shows the answer only to you (ephemeral).
- [ ] `/slots` spins and gives a jackpot, near-miss, or no-match result.
- [ ] `/emojify text:hi 5` shows individual boxed letters (🇭 🇮) followed by a keycap 5️⃣ — **not** a country flag. If you see an actual flag, the zero-width-space fix didn't make it into your deployed copy.
- [ ] `/emojify text:hi <:Milo:1554818642804482078>` (or any custom emoji/mention your server has) leaves the `<...>` part completely untouched instead of shredding its letters and digits into more emoji.
- [ ] `/yesno` returns a yes/no/maybe answer with an image.
- [ ] With `GROQ_API_KEY` set, `/ask question:Why is the sky blue?` returns a short answer in an embed. Without it set, `/ask` gives a clear "needs a free Groq API key" message.
- [ ] `/ask question:Are you Milo?` answers in a cat-like voice and confirms it's Milo. `/ask question:When is your birthday?` gives the date from `MILO_BIRTHDAY`; `/ask question:Are you a boy or a girl?` answers male.
- [ ] `/aboutme` shows the birthday line (27 September 2026).
- [ ] With `ASK_CHANNEL_IDS` set, `/ask` in an allowed channel (and in a thread inside it) works; in any other channel it replies privately telling you where to go.
- [ ] Using `/ask` twice within 15 seconds gives a "ask again in Ns" message the second time; a different person isn't affected.
- [ ] `/ping` shows all six readings, an average, and an uptime; nothing says `unavailable` on a healthy deploy (if one does, that specific path is the one having trouble).
- [ ] If `/ask` ever fails, check the Render logs: a line like `Groq returned status 404: ...model_not_found...` now says exactly why.
- [ ] With `CAT_API_KEY` set, `/catbreed` returns a random breed's name, temperament, origin, life span, and photo. Without it set, `/catbreed` gives a clear "needs an API key" message instead of a generic failure.
- [ ] `/weather location:Sao Paulo` and `/weather location:Bengaluru, India` work; the title shows the full match (e.g. `Bengaluru, Karnataka, India`). If Open-Meteo is rate-limiting, the footer reads `Source: MET Norway` instead of failing. Asking the same place twice within 10 minutes is instant.
- [ ] `/mock text:hello world` returns `HeLlO WoRlD`-style alternating case.
- [ ] `/fortune`, `/compliment`, `/icebreaker`, `/tableflip`, `/unflip` each respond instantly (no network call, so no way for these to be slow or fail).
- [ ] `/joke`, `/advice`, `/comic`, `/meme` each return live results.
- [ ] `/throw` and `/throw user:<someone>` both work; roughly 1 in 20 throws should be a "TRIPLE THROW", 1 in 10 a "DOUBLE THROW".
- [ ] `/grouptrivia`: have 2+ people click different answer buttons. Confirm everyone who answered shows up by name in the embed, but nobody can see what anyone else picked. After 60 seconds, confirm the correct answer reveals and only the people who picked right get mentioned as winners.
- [ ] `/slots` shows the reels, the result, your balance, and spins left. A win adds points; a loss doesn't take any (free spins are free). Spinning twice within 5 seconds gives a private "reels are still spinning".
- [ ] After 25 free spins, the next `/slots` is a **bonus spin** that costs 5 points; with fewer than 5 points it explains why it can't. After 10 bonus spins it says you're done until midnight.
- [ ] With `SLOTS_CHANNEL_IDS` set, `/slots` in another channel replies privately with the right channel and spends nothing.
- [ ] `/points` shows balance, total earned, leaderboard progress, spins left. `/leaderboard` says nobody's on it until someone has earned 1,000.
- [ ] `?updateDB` from a Manager replies `✅ Saved … Safe to redeploy`; from anyone else, nothing happens at all. Check Upstash's Data Browser: keys starting `milo:points:` should appear.
- [ ] **Redeploy test:** win a few points, run `?updateDB`, redeploy, then `/points` — the same balance and spins-left come back. Render's log should say `Points loaded from Upstash: N people`.
- [ ] Visiting `https://your-render-url.onrender.com/` shows `Milo is running.`
- [ ] `/shop` shows seven categories; **Preview** on an Inspect Card shows your own profile in that card; **Buy** equips it; `/inventory` can switch back to the default.
- [ ] `/customize`: pick a colour, a hex colour (`#FF8800`), a divider, hide a part, choose a big number, pick a past season, set About me and an emoji; `/inspect` shows each change.
- [ ] A player tag shows after the name on `/inspect` and on every `/leaderboard` board.
- [ ] `?newplayertag "🥇 S00 Rank 1" @user`, then `?getplayertag @user`, then `?takeitem @user <id>`.
- [ ] `?preview slots_newyear` shows the design without buying it.
- [ ] `/daily`, then check the private "still on today's list" message appears once.
- [ ] `?presentdrop 10 2 christmas Hello!`: several people claim once each; after 2 minutes the button is disabled and the totals show; `?presentdrop list` is then empty. Redeploy mid-drop and confirm it still closes on time.
- [ ] A Gamblin bet panel shows 5, 10, 25, 30, 40, 50, 75, 100% of the max bet (no percentages).
- [ ] `/quest`: spin 10 times, press **Claim** and confirm +15 arrives; claim again and see "Nothing to claim"; check the weekly bars grew too.
- [ ] Blackjack: when you are dealt a pair, **✂️ Split** appears; both hands show on the table, Hit/Stand go to the ▶ hand, and both are settled separately.
- [ ] `/slots` → **Spin all** with 40 or more spins ready (use `?bonus start slots 25 silent` to get them): the result arrives as 2-3 messages of 20 spins, every spin number is there (none missing at the end), the last message has the totals and the **Highlights** list, and no separate "you won on spin #3" messages appear. Try it once in each spin-all design.
- [ ] `?economy` shows numbers after some play; `?status` shows ✅ for the database.
- [ ] `?backup`: open the posted file and check it has `extras` and `lottery` blocks.
- [ ] `?bonus start "Test" daily +20 slots +5 lottery +200 hours 1`: `/daily` pays 20 more (footer says so), `/slots` shows 5 more free spins, `/lottery` shows the bonus line; `?bonus list` shows it; `?bonus stop` ends it and the announcement is edited to "ended".

### First 10 minutes after a deploy (smoke test)
The automated tests can't see real Discord, so run this short list on the live server after **every** deploy that changed cards, menus or buttons. It takes about ten minutes and catches layout problems early. Use a second account (or a helper) for the steps that need another player.

1. **`?status`** — the database line says ✅, both "loaded" flags are ✅, the version is the one you just shipped, and the Settings line shows ✅ for everything you use.
2. **`?updateDB`** — it replies "Saved…". (If you redeployed, points were saved at shutdown; this just proves saving works.)
3. **Slash commands** — type `/` and check the new ones are listed (`/quest`, `/inventory`, `/customize`…). Wait up to a minute or two if you didn't set `ALLOWED_GUILD_ID` (global commands sync slowly).
4. **`/daily`** then **`/slots`** — the daily card shows, and a small private "still on today's list" message arrives and ends with the `/quest` line.
5. **`/quest`** — daily and weekly lists show with bars. Spin 10 times, refresh, press **Claim**: the balance goes up and the button greys out.
6. **`/shop` → Inspect Cards → 👀 Preview**, then `/inspect` with a card equipped (use `?giveitem @you card_high_roller`, then `/inventory`). Look at it on **mobile and desktop**: no raw `#` / `**` text, no empty boxes, the custom points emoji shows, the big number looks like a heading.
7. **`/customize`** — open all four pages; change a colour, set a hex colour, hide a part, pick a past season, set About me; press **Preview my card** each time.
8. **`?presentdrop 10 2 gift test`** in a test channel — a second account presses the button (gets +10), a second press says "already grabbed"; after 2 minutes the button reads **Closed** and is disabled; `?presentdrop list` is empty.
9. **`?bonus start "Test" daily +5 hours 1`** — a second account's `/daily` shows "event bonus +5 included"; then `?bonus stop` and the announcement says ended.
10. **Gamblin** (only if you changed games): `?gamblin bj`, join, bet, press **🃏 My hand**. With a pair, **✂️ Split** appears and both hands play. `?gamblin stop` when done.
11. **`?backup`** — open the file: it must contain `"extras"` and `"lottery"`.
12. **Redeploy once** with a drop or bonus event running: after Milo is back, `?status` shows a fresh uptime and the event is still listed and still ends on time. Check the log channel for the online notice.

**If something looks wrong:** a card shows raw markdown → the Discord client is old (update it) or a design uses a code box; a button says "This interaction failed" → read the Render log for the traceback and check the custom_id prefix is handled in `on_interaction`; the database line is ❌ → check `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN` and Upstash's status; commands missing → see the sync notes in Section 3.

## 32. Limitations and assumptions

- Discord only renders `[text](url)` markdown as a clickable link **inside embeds**, not in plain message content, so `/aboutme` sends a small embed to make "AAPoke" clickable.
- `/poll` supports up to 5 options because Discord slash commands need fixed, named parameters rather than an open-ended list — `option3`–`option5` are optional.
- `?send` accepts either `MANAGER_ROLE_ID` or `MILO_ROLE_ID`; `?rolemenu` accepts only `MANAGER_ROLE_ID`. `MILO_ROLE_ID` members get exactly six commands (Section 22).
- `?rolemenu` can offer at most 25 roles (Discord's hard limit on buttons in one message); if `SELF_ROLES` has more, the extras are dropped with a log warning.
- `?send` requires at least one of `MANAGER_ROLE_ID` / `MILO_ROLE_ID` to be set, plus the Message Content intent to be enabled — without those, it silently does nothing.
- Clicking your own **Interested** button is blocked with a friendly ephemeral message — remove that check in `bot.py` if you'd rather allow it.
- Custom `/join` messages are capped at 300 characters; Discord's own per-message limit is 2000.
- `/catfact`, `/meow`, `/quote`, `/weather`, `/yesno`, and `/react` all call free, keyless public APIs (catfact.ninja, cataas.com, zenquotes.io, Open-Meteo, yesno.wtf, and for `/react`: otakugifs.xyz, nekos.best, gifukai.com, purrbot.site). None of them need an API key or env var, but they're third-party services outside your control — if one is briefly down, slow, or rate-limits you, the command replies with a friendly fallback message instead of crashing (and the reaction commands still post as plain text without the gif).
- **How `/ask`'s rate limit works.** `/ask` uses `openai/gpt-oss-20b` on Groq's free tier, which allows **30 requests/minute, 1,000 requests/day, 8,000 tokens/minute, and 200,000 tokens/day** — and you're held to whichever limit you hit *first*. These belong to your **Groq account, not to individual Discord users**: everyone on the server shares one pool. A "token" is roughly a small piece of a word, and every question spends some on Milo's personality prompt (~170), your question, the model's brief hidden "thinking", and the answer — roughly 350–551 in total. That means the **token limits bite long before the request limits do**: expect about **400–551 questions a day** (not 1,000) and about **10–15 a minute** across the whole server. (These are estimates, not guarantees.) When a limit is hit, Groq replies 429 and `/ask` answers with a friendly in-character message instead of crashing, telling a per-minute limit ("give me a minute") apart from a daily one ("I've used up my brainpower for today"). To protect the shared pool, `/ask` also has a 15-second per-person cooldown (a failed question doesn't count against it) and can be restricted to specific channels with `ASK_CHANNEL_IDS`. Groq's free-tier numbers change over time — see console.groq.com/docs/rate-limits.
- **Why `/ask` uses `GROQ_MODEL` instead of a hard-coded name.** The first version of `/ask` used `llama-3.1-8b-instant`, which Groq shut down for regular accounts on August 16, 2026 (its model page now lists it as Enterprise-only) — every request then failed with a 404. The model name is now an overridable env var (default `openai/gpt-oss-20b`) so the next retirement is a one-line change in Render, not a code fix. `gpt-oss` models are *reasoning* models whose hidden thinking tokens count against the response budget, so `/ask` requests low reasoning effort and a 500-token budget; if the budget ever runs out, Groq returns an empty answer, which `/ask` detects and logs (`finish_reason=length`) rather than posting a blank embed.
- `/ask` caps each question at 300 characters and each answer at roughly 300 tokens (and hard-truncates anything over 1000 characters) so one reply can never exceed Discord's embed field limits. It has no memory — every question is answered independently, with no conversation history carried over.
- `/catbreed` is the one exception that **does** need a key: TheCatAPI started requiring `x-api-key` on its breeds endpoint in late September 2026 (previously it worked unauthenticated). A free account at thecatapi.com/signup gives you one. If TheCatAPI changes its policy again in the future, this is the place in `bot.py` to look (`CAT_API_KEY` and the `catbreed_slash` function).
- Every `_fetch_json` call (used by every API-backed command) automatically retries once on a timeout before giving up, since free public APIs occasionally drop a single request without actually being down. Other failures (404, 429, connection refused) fail immediately without retrying.
- **Why `/weather` sometimes said "can't get" (HTTP 429).** Open-Meteo's free API limits by *IP address*, and on shared hosting like Render every app on the same IP shares one quota — so it can answer 429 ("too many requests") even though neither Milo nor Open-Meteo is broken. Milo now falls back to MET Norway (Norway's national weather service; free, no key, asks clients to identify themselves — Milo's User-Agent includes your Discord profile link) and caches each place for 10 minutes. Geocoding (turning "Bengaluru" into coordinates) also goes through Open-Meteo and is cached for 24 hours; if *that* is rate-limited Milo says the map service is busy rather than pretending the place doesn't exist. Typos matter: `Banglore` fuzzy-matched somewhere in Pakistan once — use `Bengaluru`.
- `/weather` properly percent-encodes its input (via aiohttp's `params`) before building the request URL. An earlier version inserted raw user text directly into the URL string, so a city name with a space or accented letter could hang the request instead of cleanly failing.
- `/react` covers every reaction from all its sources via autocomplete in one command rather than a dedicated slash command per reaction — Discord caps a fixed dropdown at 25 choices and there are 100+ reactions.
- `/define` was removed entirely: it depended on dictionaryapi.dev, which had a confirmed, chronic multi-week outage pattern (independently verified via third-party uptime monitoring) rather than an occasional blip. No reliable free, keyless alternative was found — every "no signup" option that turned up was either the same broken service under a different URL, or an unverified hobby project. A paid-free-tier option like Wordnik (free account, no card) would fix this properly if you want dictionary lookups back someday.
- `/riddle`'s question bank, like `/trivia`'s, is a fixed local list in `bot.py` (`RIDDLES`) — add more by editing it directly.
- `/emojify` only converts letters a–z and digits 0–9; punctuation and other characters are left as-is. Long input is capped at 80 characters since very long emoji strings render poorly in Discord. Each letter emoji is followed by an invisible zero-width space — without it, two adjacent regional-indicator letters (e.g. "H" + "I") get auto-merged into a country flag by Discord's renderer instead of showing as two separate boxed letters.
- `/emojify` also leaves any Discord markup token (`<...>`) completely untouched — custom emoji (`<:name:id>`), user/role/channel mentions, and timestamps. An earlier version shredded these: a custom emoji's name and numeric ID would get converted into boxed letters and keycap digits like everything else, breaking the code so Discord could no longer recognize it.
- `/joke`, `/advice`, `/comic`, and `/meme` were deliberately picked for having long, stable track records (icanhazdadjoke.com, adviceslip.com, xkcd's own official API, meme-api.com) rather than smaller/newer services, after `/define`'s removal over a chronically unreliable upstream. None of them need an API key.
- `/numberfact` was removed for the same reason as `/define`: `numbersapi.com` is confirmed dead (TLS certificate mismatch on HTTPS, and independent automated link-checkers from unrelated projects confirming a hard 404 on the bare domain as recently as 13 days before this was written). Not fixable by changing the request format -- the root domain itself is down.
- `/grouptrivia`'s per-round state (who answered, what they picked) lives only in memory for the duration of that one 60-second round, scoped to that specific message's View object. It is **not** shared between rounds and does not survive a bot restart mid-round -- if Milo restarts while a group trivia round is in progress, that round's buttons stop working and it never reveals a winner. This matches the same tradeoff `/trivia` and `/riddle` already make for their own short-lived views.
- `/fortune`, `/compliment`, `/icebreaker`, `/mock`, `/tableflip`, and `/unflip` are pure local logic with no network calls at all, so none of them can ever fail the way an external API can.
- `/trivia`'s question bank is a fixed local list in `bot.py` — add more by editing the `TRIVIA_QUESTIONS` list.
- `/firstmessage` needs the **Read Message History** permission; without it, it replies with a clear "I don't have permission" message rather than failing silently.
- The `/join` cooldown (30s per user) and `?send`'s message-delete step both need no persistence — they're either in-memory or one-shot actions.
- On Render's Free plan, expect spin-down after ~15 minutes of inactivity and a slower "cold start" reconnect afterward — a Render platform limitation, not a bug in the bot.

## 33. Surprise (anonymous gifts + "find the giver" game)

A hidden feature for people a manager allows. They secretly give the **same amount of their own points** to people. Everything is done **in a DM with Milo**. If a command is typed in a server channel, Milo deletes it at once and answers in DMs, so the giver is never seen.

**Commands (all hidden, nothing shows in the public help)**

| Command | Who | What it does |
|---|---|---|
| `?eventgive @name` | Manager | Lets that person use `?surprise`. Milo DMs them "use `?shelp`". Replies come by DM. |
| `?eventgive remove @name` / `list` | Manager | Takes it away (also cancels their surprise if it has not started) / shows who has it. |
| `?surprise` (nothing after it) | Giver or manager | The **button-by-button setup** (below). |
| `?surprise <points each> "<message>" <yes/no> [theme] [at DATE TIME \| in 2h] <everyone \| specific names>` | Giver or manager | The **quick way**: one command, then a preview with Confirm / Cancel. Everything is sent at once. |
| `?surprise status` / `cancel` | Giver | See it / cancel it before it starts. |
| `?surprise stop` | Manager | Ends the running surprise now (gifts stay given, no bonus is paid, points are visible again, gifts not yet delivered go back to the giver). |
| `?shelp` | Giver or manager | A guide for beginners: what it is, how to use the buttons, the quick command, examples (Christmas on 25 Dec 00:00, and one without a schedule), and the game. |

**The button setup** (`SurpriseWizard`; one message that is edited screen by screen; every screen has **Back** and **Cancel**, the chosen button turns green; nothing is sent or taken until the last **Confirm**):
1. Intro, **Start the setup**.
2. **Amount**: ✏️ opens a window to type a number (default 100).
3. **Theme**: Christmas, New Year, Birthday, Halloween, General. Each has its own wording (`SURPRISE_THEMES`), default message and (some) default date.
4. **Message**: a default message for the theme is already filled in; ✏️ edits it, 🔄 puts the default back. Your own words survive a theme change.
5. **Game**: Yes / No, and for Yes the voting time (1, 6, 12, **24**, 48 h).
6. **Time**: right away, the theme's date (Christmas = 25 Dec 00:00, New Year 1 Jan 00:00, Halloween 31 Oct 00:00; the next one coming up), or 📅 type a date and time. Uses `LIMIT_RESET_TZ`; up to 370 days ahead.
7. **People**: one button per member (15 per page, **More people** / **Previous people**), **Everyone**, **Clear**, 👥 Names. The giver is told to **select themselves** too.
8. **Delivery**: all at once, or one person every 10 / 20 / 30 / 40 min / 1 hour.
9. **Review**: summary, the two 👀 buttons show the private message and the server message, then **Confirm**. Problems (not enough points, nobody eligible, bad time) disable Confirm.

The setup lives in memory only: it expires after 15 minutes without a click, and a restart of Milo ends an open setup (nothing has been taken at that point). Once **Confirm** is pressed the surprise is saved and survives restarts.

**The giver is on the list too.** If the giver were the only one without a gift, everybody would guess. `everyone` always includes the giver; with named people, the giver must name themselves (the preview and the review warn when they did not). The giver gets the same private message and mention but is not paid: they pay `points x number of OTHER people`, and need no minimum balance. They cannot vote.

**What happens**
- Needs `RESET_ANNOUNCE_CHANNEL_ID` (the announcement; `@everyone` when everyone was chosen with the Everyone button / the `everyone` word, otherwise mentions of the chosen people). The voting message goes to `LOTTERY_CHANNEL_ID` (falls back to the announcement channel).
- Only people with at least `SURPRISE_MIN_BALANCE` (50) points get a gift. Bots and frozen players never do. Managers get it too but cannot vote.
- The price is taken **when the surprise starts** (so a scheduled one is checked again then, and cancelled with a DM to the giver if they can no longer pay). It is a pure transfer: no points are created, and it is not "earned".
- **All at once:** everybody is credited together, one announcement, and every recipient gets a DM (one every 2 seconds, so Discord does not flag the bot; people with DMs closed still get the points and the announcement).
- **Spread out:** the whole price is taken at the start; then, in a shuffled order and at `start + n x delay`, each person gets their points, their DM and a small line in the announcement channel ("Kiki has received a gift from the Santa!"). Nobody is pinged with `@everyone`. Every step is saved first, so a restart carries on without paying anyone twice. Someone who left the server gets nothing and their gift goes back to the giver. With the game, **voting opens after the last gift**; the voting time starts then.
- `specific` in the quick command: Milo makes short names (`archo`, `kiki`; duplicates become `archo2`). The 👥 **Names** button (only for allowed people) lists them. A username, a pasted `<@id>` or a user id also works.
- Only **one** surprise can wait or run at a time.

**The game (`yes`)**
- Milo posts "Find the person who gave you this surprise to get +30 more!" in the announcement and in every DM, and a voting message with a **user-select menu** (real names, no 10-option poll limit).
- One vote each, can't be changed (asks "Lock my vote?" first). Only recipients who are not managers and not the giver can vote. You can vote for anyone, so managers appear as options.
- While it runs, **other people's points are hidden**: `/points @other`, the "Richest" part of `/leaderboard`, `/inspect` cards, Gamblin result lists and the balance in `/slots` footers. Your own `/points` still shows. It ends at the reveal, by `?surprise stop`, or by a hard time limit (all deliveries + voting time + 6m40s + 1 hour), so a crash can never hide points forever.
- When voting closes: the result (vote counts by name, how many guessed right), then "...and the real Santa was...", and after **6 minutes 40 seconds** "It was @giver". Every right guess gets `SURPRISE_BONUS_PERCENT` (30)% of the gift **from Milo** (not from the giver). It is recorded in the economy ledger (`?economy`, "Surprise find-the-giver bonus").

**Log:** every step (permission, setup opened, preview, confirm, start, each delivery problem, DM report, each vote, result, reveal, stop) goes to `LOG_CHANNEL_ID`, which only managers should see.

**Settings (all optional):** `SURPRISE_MIN_BALANCE` (50), `SURPRISE_BONUS_PERCENT` (30), `SURPRISE_MAX_AMOUNT` (100000 per person).

**Data:** Redis hash `milo:surprise` (`g:<user id>` = allowed givers, `event` = the one waiting/running surprise, deleted when it ends). It is saved at every step, survives a restart (`_sg_resume`), and is part of `?backup` / `?restore` (givers are added, a running event is restored only if none is running).

**Not verified on real Discord:** the look of the setup screens and the typing windows, the user-select voting menu, DM delivery, and real timing of spread-out gifts. Smoke test: grant yourself, run the setup with "All at once", amount 5, no game, to one test account; then try "Yes" with 1 h and "10 min" delivery.


## 34. Golden Paw (game token), `/host`, shop Misc, Christmas items

**The token.** Its name and emoji come from `HOST_TOKEN_NAME` ("Golden Paw"), `HOST_TOKEN_NAME_PLURAL` (optional, otherwise "s" is added) and `HOST_TOKEN_EMOJI` (default 🐾; a custom emoji ID or `<:name:id>` also works). Change them any time. Everything in the bot is written from these.

**How people get it**
- **1 free every week** (ISO week, Monday-Sunday). It expires on Sunday night; free tokens do not pile up.
- **+1 more** the first time they claim `HOST_TOKEN_QUEST_NEED` (default 1) weekly quest(s) in `/quest` that week. So 2 free in a week for now.
- **Buy it in `/shop` -> Misc** for `HOST_TOKEN_PRICE` (default 1,000,000 points). Bought tokens never expire. The price goes into the economy ledger as a "shop" spend, and counts for "spend" quests.
- Spending takes a free token first (it expires), then a bought one.

**`/host`** (two windows, everything is buttons, only the player sees it)
1. Pick a game (the first window explains every rule).
2. "Start as soon as possible" or "Pick a date & time" (a window to type the date and time, up to 7 days ahead). The screen shows the real start time, the queue position and warnings, then **Confirm**.

Rules shown to the player: costs 1 token; the host earns `HOST_REWARD_PER_PLAYER` (25) points for every OTHER player who joined and played, up to `HOST_REWARD_MAX` (250), paid by Milo (balance only, "host" in the ledger); it does **not** count as "today's game" for the "Play today's <game>" quests (it still counts for "play any Gamblin game" and the weekly Gamblin quests); one game at a time; daily games always go first.

**Guards**
- One game runs at a time (the same slot as the daily games). `_host_plan` never overlaps the daily games, manager-scheduled games (`?gamblin schedule`) or other hosted games (each takes a 20-minute slot): if one is in the way, the start moves to right after it and the player is told which game is on and when.
- `_host_loop` (every 20 s) starts the next hosted game only when no game is running, no daily/scheduled game is due within 20 minutes, and the cooldown is over. A daily or scheduled game that is due always wins.
- `HOST_COOLDOWN_MIN` (30) minutes between two hosted games, `HOST_MAX_PER_DAY` (3) hosted games a day for the whole server, one booking per person, at most 5 bookings in the queue.
- A booking that cannot start for an hour is cancelled and the token refunded; a game that fails to start 5 times is refunded too. Cancelling yourself (`/host` shows your booking) refunds your token (a free token of an earlier week becomes a bought one).
- A game far in the future is announced in the Gamblin channel (no ping); when it starts Milo says who hosts it.
- Data: Redis hash `milo:host` (`t:<user id>` tokens, `q:<id>` bookings, `meta` = last start and games per day). Saved at every change, survives restarts, part of `?backup`/`?restore` (bought tokens never go down on restore, spent free tokens stay spent).

**Settings (all optional):** `HOST_TOKEN_NAME`, `HOST_TOKEN_NAME_PLURAL`, `HOST_TOKEN_EMOJI`, `HOST_TOKEN_PRICE`, `HOST_TOKEN_QUEST_NEED`, `HOST_COOLDOWN_MIN`, `HOST_MAX_PER_DAY`, `HOST_REWARD_PER_PLAYER`, `HOST_REWARD_MAX`.

**Christmas items** (not sold until a manager lists them, like `slots_christmas` and `daily_christmas`): `quick_christmas` Wrapping Paper (/slots spin all), `win_christmas` Santa's Sleigh (Gamblin win card), `jp777_christmas` Ho Ho 777 (777 announcement), `card_christmas` Winter Wonderland (Inspect Card). Sell them with `?limitedshop` and/or hand them out with `?addredeem`. Not verified on real Discord: how the new cards look.

**Added in v7.7**
- **Host bonus wording.** The message after a hosted game now says *"3 joined in all, 1 other player placed a bet"*. Only OTHER players whose bet was settled count (someone who only pressed "participate" does not). With no such player Milo says so instead of staying silent.
- **`/queue`** (and a **See the queue** button in `/host`) shows what is running, what is coming (daily games, manager-scheduled games, hosted games, in time order) and the **top host this week**.
- **Games hosted** counter: counted when a hosted game starts (all time + this ISO week), shown as a part of the `/inspect` card ("Games hosted", with 👑 for this week's top host; `/customize` can hide it). Stored in the token record `h` / `hw`.
- **`/points`** shows your Golden Paws (free + bought) on your own view only.
- **`/quest`** footer tells whether this week's bonus token was already claimed.
- **`/nleaderboard`**: the biggest total Gamblin losses (the most negative total profit first, only players in the red, top 10 + your place). `/gamblinstats` hall of fame got a "Biggest total loss" line, `/leaderboard` links to `/nleaderboard`. It uses the lifetime Gamblin profit that `/gamblinstats` shows.


## 35. Private voice meetings (`/meet`, `/meetjoin`, `?meeting`)

Someone schedules a **private voice meeting** with a password. Milo does not create channels: you already have a few private voice rooms (`MEETING_ROOM_IDS`, e.g. 3). Milo **locks** a room (`@everyone` cannot connect or speak) and, when the meeting starts, gives **only the right people** access with a **per-person permission** on that room (no roles). When it ends he removes those permissions and disconnects everyone who is still inside (managers are never disconnected). Because there are only as many rooms as IDs you list, **at most that many meetings can overlap**, with `5` minutes between two meetings in the same room.

**Commands**

| Command | Who | What |
|---|---|---|
| `/meet` | everyone | A panel: **Schedule a meeting**, and your own meetings (pick one -> **Cancel it / End it now**, **New password**). |
| `/meetjoin` | everyone | A window for the meeting **code** and the **password**. The same window opens from the 🔑 button on the announcement. |
| `?meeting list` | Manager | All scheduled/running meetings (code, host, time, room, people). Never shows passwords. |
| `?meeting end <code\|all>` | Manager | Ends (or cancels) any meeting now. |
| `?meeting join <code>` | Manager | Gives you access to that meeting's room right now. |
| `?meeting setup` | Manager | Locks all rooms for `@everyone` and allows the manager role (run it once after setting `MEETING_ROOM_IDS`). |

**The scheduling windows** (buttons only, Back and Cancel everywhere, nothing happens until **Confirm**): 1. title + length (30 min to 4 h), 2. start now or a date and time (shows if a room is free, or when the next one is), 3. who to invite (a name button each, 15 per page), 4. password (🎲 random, or your own 4-20 letters/numbers) and the people limit (5/10/15/25), 5. check everything.

**What people see**
- A public **announcement** in `MEETING_ANNOUNCE_CHANNEL_ID` (default: the midnight announcement channel): title, host, time, length, room, how many are invited, the **code**, and a 🔑 button. It turns green when live and grey when over. No password and no invited names are shown. No ping.
- Invited people get a **DM with Accept / Decline** (they do not need the password). The host gets a DM for each answer. When it starts everyone with access gets a "it's live" DM with the room link. Someone who declined and later presses Accept while it is live gets in right away.
- Other people enter with the **code + password**. Wrong password: 3 tries, then a 10-minute lock for that person and meeting. Managers need no password. The host can make a **new password** any time (people already in stay in).
- The password is stored only as a **salted PBKDF2 hash** (never in plain text, never logged). It is shown to the host **once**, after Confirm. It is not case-sensitive.

**Guards:** `MEETING_MAX_PER_USER` (2) meetings per person, `MEETING_MAX_MINUTES` (240), `MEETING_MAX_DAYS_AHEAD` (30), at most 25 people per meeting, one meeting per room at a time. Everything is logged to the manager log channel (names, times, room, who joined, never the password).

**Needs on the server:** the bot needs **Manage Channels** (or Manage Permissions) on the meeting rooms and **Move Members** to disconnect people. If Discord refuses, the host and the log get a clear message.

**Settings:** `MEETING_ROOM_IDS` (comma-separated voice channel IDs), `MEETING_ANNOUNCE_CHANNEL_ID`, `MEETING_MAX_PER_USER`, `MEETING_MAX_MINUTES`, `MEETING_MAX_DAYS_AHEAD`.

**Data:** Redis hash `milo:meetings` (`m:<code>`). Saved at every change, survives restarts, part of `?backup` / `?restore` (only meetings that have not ended). A background task checks every 20 seconds, so start and end can be up to ~20 seconds late; after downtime it catches up (a meeting whose time fully passed is cleaned up without opening the room).

**Not verified on real Discord:** the permission changes and disconnecting (the tests use fake channels), the look of the screens, and DM delivery. Test with one room first: set `MEETING_ROOM_IDS`, run `?meeting setup`, then schedule a 15-minute meeting for yourself and a friend.


## 36. Code layout: `bot.py` and the `milo/` parts

`bot.py` used to be one 17,000-line file. It is now a small entry file plus **20 parts** in `milo/`, grouped by topic. `bot.py` holds the imports and, at the end, a loader that runs every part **in order into the one shared namespace of the `bot` module**. That means:
- every function can still see every other function, exactly like before, and `python bot.py` (the Render start command) is unchanged;
- the tests still patch `bot.<name>` and it still works;
- a part is **not** a normal importable module (it is run, not imported). To lint, use `python tools/lint.py`, which joins the parts first.

| Part (`milo/…`) | What is in it |
|---|---|
| `core` | logging, all settings read from the environment, the points name/emoji, the game-token name/emoji (`HOST_TOKEN_*`), content pools, the Discord client and `setup_hook` (starts the background loops with `_spawn`) |
| `ui_common` | the shared base of every button-by-button screen (`OwnerView`: owner check, `_add`, `_setter`, steps, picking people with pages) and the one date-and-time window (`DateTimeModal`) |
| `basic_commands` | `/join`, the cat corner, `/rps`, trivia, reactions, lookups, utility, fun, `/ask` |
| `points` | `PointsManager`, `/slots`, `/points` (with the inventory/shop buttons), `/leaderboard`, `/help` (built from the command tree, so it never goes stale) |
| `text_commands` | slash-command error handling, `?send`, `?rolemenu` |
| `gamblin_core` | the Gamblin session base class and shared buttons (`_gb`, `_gview`: at most 4 buttons per row) |
| `games` | Blackjack, Duck Race, Roulette, Lucky Dice, Higher or Lower, Crash |
| `daily_pay_stats` | `/daily`, `/pay`, `/gamblinstats`, `/nleaderboard` |
| `backup_schedule` | `?backup` / `?restore` (with the "compared with now" preview), the data cleaners, `?announce`, scheduled Gamblin |
| `daily_schedule` | the daily Gamblin schedule, the midnight announcement, the lottery |
| `catalog_shop` | the cosmetics catalog and `/shop` |
| `extras` | `ExtraData`: codes, limited shop, seasons, drops, bonus events, quests, game tokens, hosted games, meetings, surprise (all saved in Redis) |
| `economy_quests` | the economy ledger and `/quest` |
| `events` | Present Drops, bonus events (running **and scheduled**), `?economy`, the **weekly economy report**, `?status`, `_restart_timers` |
| `profile` | `/inventory`, `/inspect`, `/customize`, `/redeem` |
| `manager` | the hidden manager `?` commands |
| `host` | the Golden Paw token, `/host`, `/queue`, the shop's Misc screen |
| `meetings` | `/meet`, `/meetjoin`, `?meeting`, the meeting loop (start, 5-minute warning, extend, end) |
| `surprise` | `?surprise`, `?shelp`, `?eventgive` |
| `lifecycle` | `on_message` (the `?` commands, **"did you mean" for managers**, the reply when someone tags Milo), the persistent button router, lifecycle logging, the HTTP server, the entry point |

**Rules that keep it tidy** (the tests enforce the first two): no name is defined twice in the whole bot (the tests list any duplicate); every file in `milo/` must be in `PARTS` in `bot.py`; a new screen with buttons should extend `OwnerView`, a new date question should use `DateTimeModal`, and a long-running loop should be started with `_spawn(name, coro)` (then `?status` shows it).

### Added in v7.9
- **Mobile buttons:** Gamblin buttons are at most 4 per row (the duck picker 3) and long labels were shortened ("🔒 Lock 50", "🖐 Manual 50", "Bet →", "← Amount", "⏫ Double", "✂️ Split") so Discord does not cut them to "…". The relative times (`<t:…:R>`) stay live, which is how Discord draws them.
- **`/help`** lists every command (built from the command tree) and explains hosting and meetings.
- **"Did you mean"**: when a manager mistypes a `?command`, Milo suggests the closest ones (only to managers; hidden commands are never suggested). **Tagging Milo** with nothing else (or "help") points to `/help` (once per person every 20 seconds).
- **`?status`** now also shows every background loop (✅ running / ❌ stopped, with the error) and the hosting, meeting and surprise state.
- **Scheduled bonus events:** `?bonus start "Name" daily +20 … at 2026-12-25 00:00` or `in 2h`. The hours/days of the end count from the start, the event is announced when it starts, it shows in `?bonus list`, `?bonus stop` cancels it, and it survives a restart and a restore.
- **Weekly economy report:** every new ISO week Milo posts last week's ledger (created/removed by category) to the log channel (managers only). The first run after deploying only remembers the week. It is the same report as `?economy`, over the 7 full days before today.
- **Backup / restore:** backups say which Milo version made them; the `?restore` confirmation says how many players are new, changed, the same, or only in the current data; everything added since v7.3 (game tokens, hosted games, meetings, surprise, scheduled bonuses, the weekly-report marker) is in the file and restored by the same rules.
- **Meeting extras:** 5 minutes before the end Milo posts a notice in the announcement channel and DMs the host with an **Extend 30 min** button; the host (or a manager) can extend twice, only if the room is free for that time; `/meet` also has an Extend button.

## 37. Potions, automatic quests, lottery pity, New Year set (v8.0)

**Potions** (`/shop` → Buffs, `/potions`, or **🧪 Use potion** next to Join in the lobby, before the game starts: it shows your potions, or quick buy if you have none). Gamblin only. Drinking is blocked from game start until the game ends. One active at a time, none while your bet is waiting, at most 5 of each. Games' draws are shared and never change; potions act when your bet settles. Potion bonuses change the balance only (no leaderboard, no game stats). Pushes use nothing. Potions work on at most 100 of a bet (a bigger bet counts its first 100).

| Potion | Price | Effect |
|---|---|---|
| 🍀 Lucky Paw | 30 | Next bet: if lost, 20% chance of a full refund |
| 💰 Golden Tonic | 40 | Next bet: if won, +30% profit (max 500) |
| 🛡️ Safety Net | 45 | Next lost bet returns 40% |
| ⏳ Lucky Hour | 150 | 1 hour: each lost bet has an 8% refund chance |
| 🌟 Golden Hour | 150 | 1 hour: +10% profit on wins |

**Quests** are paid as soon as they are finished (`QUEST_AUTO_CLAIM=off` restores the Claim button). Players are told after `/slots`, `/daily`, `/lottery`, in `/quest`, or when a game ends.

**Lottery pity** (`LOTTERY_PITY_MAX`, default 3, 0 = off): each draw you enter and lose (including an empty-ticket night) adds one free entry next time, never more than the tickets you buy that night. Winning resets it. Free entries add nothing to the pot.

**Daily games**: no repeat within a day, and every game gets a turn before any game comes round again (kept from day to day; a skipped game still counts as its turn).

**New Year set**: `?limitedshop season newyear <start> <end>` lists all seven designs. For codes: `?addredeem CODE card_newyear,tag_newyear`.

Data: Redis hash `milo:buffs` (potions and pity), included in `?backup`. A restore only adds potion records for players who have none.

## 38. Solo games and the 1000 bet cap (v8.2)

`/solo`: any Gamblin game, one round, alone. `SOLO_DAILY_LIMIT` plays a day in total (default 10, resets at midnight). The same odds and payouts as Gamblin. Blackjack has hit, stand, double and split; Crash uses auto cash-out; Slots picks each reel from a menu.

- Counts for the leaderboard and `/gamblinstats`, not for Gamblin quests.
- Paused while a group game runs.
- The stake leaves the balance when the round starts and is returned if Milo shuts down mid-round. A hard crash of the host can lose a stake that was saved mid-round.

**Bets:** `GAMBLIN_MAX_BET` default is now 1000 (an env value you set still wins).  Minimum stays 5.

## 39. Solo limits, safety, Auto Daily (v8.3)

- **Solo:** max bet `SOLO_MAX_BET` (100), `SOLO_MAX_PLAYERS` (4) seats; a seat frees on **Done** or after 2 idle minutes. `SOLO_CHANNEL_ID` limits `/solo` to one channel. No animations, one message edit per action.
- **Bet buttons:** 5, 10, 25, 30, 40, 50, 75, 100% of that table's max (solo 5 to 100, team 50 to 1000), your balance in red if lower, and Custom.
- **Repeat** (solo): same amount and pick. Not for Higher or Lower.
- **Daily loss limit** (`DAILY_LOSS_LIMIT` 3000): net loss over team and solo games. A Blackjack double or split in the team game can pass it.
- **Max win** (`MAX_WIN_CAP` 10000 profit per bet). **Big win** posts (`BIG_WIN_SHOUT` 1000). Solo plays left appear after `/daily`.
- **Potions:** 💎 Diamond Tonic 70 (next win +60% profit), 🍯 Honey Hour 100 (lost bets return 5%).
- **Auto Daily** (`/shop` → Misc, `AUTO_DAILY_PRICE` 3000, off until switched on in `/inventory`): on `/daily` buys up to 5 lottery tickets, buys all bonus packs and spins everything.
