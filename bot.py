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
from pathlib import Path
import random
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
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
# The rest of the bot lives in the milo/ folder. Each file is one PART: they are loaded below, in this order, into THIS module's namespace
# (so every function sees every other one, exactly like when it was a single file, and tests can patch `bot.<name>`).
# Run the checks with `python tools/lint.py` (it joins the parts and runs pyflakes) and `python -m pytest tests -q`.
# ---------------------------------------------------------------------------
PARTS = ("core", "ui_common", "basic_commands", "points", "text_commands", "gamblin_core", "games", "daily_pay_stats", "backup_schedule", "daily_schedule", "catalog_shop", "extras", "economy_quests", "buffs", "solo", "perks", "events", "profile", "manager", "host", "meetings", "surprise", "lifecycle",)
SOURCE_FILES = [Path(__file__).resolve()] + [Path(__file__).resolve().parent / "milo" / f"{name}.py" for name in PARTS]


def _load_parts() -> None:
    for path in SOURCE_FILES[1:]:
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), globals())


_load_parts()
