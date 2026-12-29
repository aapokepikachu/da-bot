# Milo / catalog_shop.py: the cosmetics catalog and /shop.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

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
    # --- New Year set ("sale" = the price ?limitedshop season uses) ---
    "quick_newyear": {"cat": "quick", "name": "Midnight Countdown", "price": None, "listed": False, "season": "New Year", "blurb": "Every spin counted down, fireworks on wins."},
    "win_newyear": {"cat": "win", "name": "Fireworks Finale", "price": None, "listed": False, "season": "New Year", "blurb": "The midnight show is for the winner."},
    "jp777_newyear": {"cat": "jackpot", "name": "Midnight 777", "price": None, "listed": False, "season": "New Year", "blurb": "Ring in the year with a triple seven."},
    "card_newyear": {"cat": "inspect", "name": "Midnight Gala", "price": None, "listed": False, "season": "New Year", "blurb": "Gold confetti on a midnight card."},
    "tag_newyear": {"cat": "tag", "name": "Class of 2027", "price": None, "listed": False, "season": "New Year", "emoji": "🎆", "blurb": "You were here when 2027 began."},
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


for _id, _sale in (("slots_newyear", 2500), ("quick_newyear", 2500), ("daily_newyear", 2000), ("win_newyear", 3000),
                   ("jp777_newyear", 2500), ("card_newyear", 1500), ("tag_newyear", 4000)):
    CATALOG[_id]["sale"] = _sale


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

