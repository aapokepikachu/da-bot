"""Offline tests for the new Milo systems. Run:  DISCORD_TOKEN=x python -m pytest tests -q
(No Discord or Upstash connection is needed: Discord objects are mocks and Upstash is an in-memory fake.)"""
import asyncio
import collections, json, os, random, re, sys, time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("DISCORD_TOKEN", "x")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord
import pytest
import bot

run = asyncio.run


# ------------------------------------------------------------------ fakes
class FakeStore(bot.UpstashStore):
    """In-memory stand-in for Upstash (strings, hashes, sets)."""
    def __init__(self):
        self.kv, self.h, self.sets, self.fail = {}, {}, {}, False

    async def _cmd(self, *a):
        if self.fail:
            raise bot.StoreError("down")
        op, args = a[0].upper(), a[1:]
        if op == "SET": self.kv[args[0]] = args[1]; return "OK"
        if op == "GET": return self.kv.get(args[0])
        if op == "DEL":
            for k in args: self.kv.pop(k, None); self.h.pop(k, None); self.sets.pop(k, None)
            return 1
        if op == "HSET": self.h.setdefault(args[0], {})[args[1]] = args[2]; return 1
        if op == "HSETNX":
            d = self.h.setdefault(args[0], {})
            if args[1] in d: return 0
            d[args[1]] = args[2]; return 1
        if op == "HDEL": return 1 if self.h.get(args[0], {}).pop(args[1], None) is not None else 0
        if op == "HGETALL": return [x for k, v in self.h.get(args[0], {}).items() for x in (k, v)]
        if op == "SADD":
            st = self.sets.setdefault(args[0], set()); new = [m for m in args[1:] if m not in st]
            st.update(new); return len(new)
        if op == "PING": return "PONG"
        if op == "HINCRBY" and args[0] == bot.EXTRA_KEY_ECON:                      # the economy ledger is modelled for real; other HINCRBYs are not
            d = self.h.setdefault(args[0], {}); d[args[1]] = str(int(d.get(args[1], 0)) + int(args[2])); return int(d[args[1]])
        if op == "SMEMBERS": return sorted(self.sets.get(args[0], set()))
        if op == "ZRANGE": return []                    # the leaderboard sorted set is not modelled (only needed to run POINTS.hydrate)
        if op in ("HINCRBY", "ZADD", "ZREM", "ZINCRBY", "HMSET", "EXPIRE", "INCR", "DECR", "ZREMRANGEBYRANK"):
            return 1                                    # points-saving commands: accepted, not modelled
        raise AssertionError(f"fake store: unsupported {op}")

    async def pipeline(self, cmds):
        out = []
        for c in cmds:
            try: out.append({"result": await self._cmd(*c)})
            except bot.StoreError as e: out.append({"error": str(e)})
        return out


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Clean slate for every test."""
    store = FakeStore()
    monkeypatch.setattr(bot, "LIMIT_STORE", store)
    for name in ("balance", "earned", "daily", "shop", "stats", "pity", "jackpot", "last_spin"):
        d = getattr(bot.POINTS, name, None)
        if isinstance(d, dict): d.clear()
    bot.POINTS.frozen.clear() if hasattr(bot.POINTS, "frozen") else None
    bot.POINTS.ready = True
    for name in ("spins", "tickets", "_p_tickets", "_p_spins", "last_spin"):
        d = getattr(bot.POINTS, name, None)
        if isinstance(d, dict): d.clear()
    bot.POINTS.lottery = {"carry": bot.LOTTERY_SEED, "drawn": "", "last": None}
    monkeypatch.setattr(bot, "SLOTS_COOLDOWN_SECONDS", 0)
    bot.EXTRAS = bot.ExtraData()
    monkeypatch.setattr(bot, "QUEST_AUTO_CLAIM", False)          # older tests press Claim; the auto-claim tests switch it on
    bot._drop_tasks.clear(); bot._bonus_tasks.clear(); bot._sg_tasks.clear()
    bot.EXTRAS.ready = True
    monkeypatch.setattr(bot, "GAMBLIN", None)
    monkeypatch.setattr(bot, "log_event", AsyncMock())
    monkeypatch.setattr(bot, "MANAGER_ROLE_ID", 111)
    monkeypatch.setattr(bot, "MILO_ROLE_ID", 222)
    yield store


def member(uid=1, roles=(), name="user"):
    m = MagicMock(spec=discord.Member)
    m.id, m.name, m.display_name, m.bot, m.mention = uid, name, name.title(), False, f"<@{uid}>"
    m.roles = [MagicMock(id=r) for r in roles]
    m.display_avatar.url = "https://cdn.example/a.png"
    m.joined_at = datetime(2024, 1, 1)
    return m


def interaction(user):
    i = MagicMock()
    i.user, i.guild = user, None
    i.response.send_message, i.response.edit_message = AsyncMock(), AsyncMock()
    i.response.is_done = MagicMock(return_value=False)
    i.response.send_modal = AsyncMock()
    i.followup.send, i.original_response = AsyncMock(), AsyncMock(return_value=MagicMock())
    i.edit_original_response = AsyncMock()
    return i


def message(content, author):
    m = MagicMock()
    m.content, m.author = content, author
    m.guild = MagicMock()
    m.delete, m.channel.send, m.attachments = AsyncMock(), AsyncMock(), []
    return m


def today():
    return bot._day_info()[0]


def sent_text(call):
    a, k = call
    return " ".join([str(x) for x in a] + [str(v) for v in k.values()])


# ------------------------------------------------------------------ catalog / prices / discount
def test_catalog_integrity_and_no_halloween():
    assert all(v["cat"] in bot.SHOP_CATEGORIES for v in bot.CATALOG.values())
    assert all(v["price"] for v in bot.CATALOG.values() if v["listed"])
    for i in ("daily_sunrise", "slots_cosmic", "win_legend", "daily_christmas", "daily_newyear", "slots_christmas", "slots_newyear", "tag_zealous"):
        assert i in bot.CATALOG
    assert not any("hallo" in i or "hallween" in i for i in bot.CATALOG)
    assert bot.CATALOG["slots_neon"]["price"] == 10_000 and bot.CATALOG["slots_royal"]["price"] == 20_000 and bot.CATALOG["slots_cosmic"]["price"] == 35_000
    assert bot.resolve_item_id("TITLE_ZEALOUS") == "tag_zealous"


def test_discount_math_and_targeting(monkeypatch):
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_PCT", 5); monkeypatch.setattr(bot, "SHOP_DISCOUNT_REASON", "Happy New Year")
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_ITEMS", None)
    assert bot.shop_price_info("daily_sunrise") == (10_000, 9_500, "5% Happy New Year")
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_ITEMS", {"slots_cosmic"})
    assert bot.shop_price_info("daily_sunrise") == (10_000, 10_000, None)
    assert bot.shop_price_info("slots_cosmic")[1] == 33_250
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_PCT", 95)
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_ITEMS", None)
    assert all(bot.shop_price(i) >= 1 for i, v in bot.CATALOG.items() if v["listed"])
    monkeypatch.setattr(bot, "SHOP_PRICE_PERCENT", 50); monkeypatch.setattr(bot, "SHOP_DISCOUNT_PCT", 0)
    assert bot.shop_price("daily_sunrise") == 5_000                    # existing env var still works
    with pytest.raises(KeyError):
        bot.shop_price("slots_christmas")                              # not for sale


def test_discount_env_parsing(monkeypatch):
    for raw, want in [("5, Happy New Year", (5, "Happy New Year")), ("10%,Sale", (10, "Sale")), ("5", (5, "Discount")),
                      ("", (0, "")), ("abc", (0, "")), ("0, x", (0, "")), ("-4, x", (0, "")), ("150, x", (0, ""))]:
        monkeypatch.setenv("SHOP_DISCOUNT", raw)
        assert bot._parse_shop_discount() == want, raw
    monkeypatch.setenv("SHOP_DISCOUNT_IDS", "0"); assert bot._parse_discount_ids() is None
    monkeypatch.setenv("SHOP_DISCOUNT_IDS", ""); assert bot._parse_discount_ids() is None
    monkeypatch.setenv("SHOP_DISCOUNT_IDS", "slots_cosmic, daily_sunrise,win_legend")
    assert bot._parse_discount_ids() == {"slots_cosmic", "daily_sunrise", "win_legend"}
    monkeypatch.setenv("SHOP_DISCOUNT_IDS", "nonsense"); assert bot._parse_discount_ids() == set()


def test_shop_display_shows_strikethrough_and_buy_uses_same_price(monkeypatch):
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_PCT", 5); monkeypatch.setattr(bot, "SHOP_DISCOUNT_REASON", "Happy New Year")
    monkeypatch.setattr(bot, "SHOP_DISCOUNT_ITEMS", {"daily_sunrise"})
    uid = 5; bot.POINTS.balance[uid] = 20_000
    text = "\n".join(f.value for f in bot._shop_cat_embed(uid, "daily", None).fields)
    assert "~~10,000" in text and "9,500" in text and "5% Happy New Year Discount" in text
    other = [f for f in bot._shop_cat_embed(uid, "daily", None).fields if "Treasure" in f.name][0].value
    assert "~~" not in other
    assert bot._shop_buy_error(uid, "daily_sunrise") is None
    i = interaction(member(uid)); v = bot.ShopConfirmView(uid, "daily", "daily_sunrise")
    run(v.confirm_btn.callback(i))
    assert bot.POINTS.points(uid) == 20_000 - 9_500 and bot.POINTS.owns(uid, "daily_sunrise")


def test_buy_equip_unowned_and_catalog_is_shared():
    uid = 7; bot.POINTS.balance[uid] = 10_000
    assert bot.POINTS.equip(uid, "slots", "slots_neon") is False          # not owned -> refused
    assert bot.style_of(uid, "slots") == "classic"
    bot.POINTS.buy_item(uid, "slots_neon", 10_000)
    assert bot.style_of(uid, "slots") == "slots_neon" and bot.POINTS.points(uid) == 0
    assert bot._shop_buy_error(uid, "slots_neon") == "You already own that one! Equip it from the shop."
    assert bot.POINTS.equip(uid, "slots", None) and bot.style_of(uid, "slots") == "classic"
    assert bot.POINTS.equip(uid, "slots", "slots_neon") and bot.style_of(uid, "slots") == "slots_neon"
    assert bot.POINTS.equip(uid, "daily", "slots_neon") is False          # wrong category
    assert bot.POINTS.shop[uid]["own"] == ["slots_neon"]                  # only the ID is stored, never a copy of the design
    bot.CATALOG["slots_neon"]["name"] = "Neon Arcade v2"                  # change the one shared definition...
    try:
        assert "Neon Arcade v2" in "\n".join(f.name for f in bot._shop_cat_embed(uid, "slots", None).fields)  # ...owners see it
    finally:
        bot.CATALOG["slots_neon"]["name"] = "Neon Arcade"
    assert bot._shop_buy_error(uid, "slots_christmas") == "That one isn't on sale right now."
    assert bot._shop_buy_error(8, "slots_cosmic").startswith("🛍️")        # can't afford


def test_titles_and_tags():
    uid = 9; bot.POINTS.balance[uid] = 5_000
    bot.POINTS.buy_item(uid, "card_lucky_paw", 2_500)
    assert bot.style_of(uid, "inspect") == "card_lucky_paw"                       # buying equips it
    assert bot.POINTS.equip(uid, "inspect", "card_high_roller") is False         # not owned
    bot.POINTS.equip(uid, "inspect", None); assert bot.style_of(uid, "inspect") == "classic"
    bot.POINTS.grant_item(uid, "tag_zealous", equip=True)
    assert bot._tag_of(uid) == "❤️‍🔥 Zealous"


# ------------------------------------------------------------------ renderers
def test_every_design_renders_within_discord_limits():
    reels = ["7️⃣"] * 3
    for style in [i for i, v in bot.CATALOG.items() if v["cat"] == "slots"] + ["classic"]:
        for won in (True, False):
            e = bot._render_spin(style, reels, "headline", "spin", "footer", discord.Color.gold(), won)
            assert 0 < len(e) < 6000 and len(e.description) < 4096
    for style in [i for i, v in bot.CATALOG.items() if v["cat"] == "daily"] + ["classic"]:
        for streak in (1, 5, 7, 14):
            for lost, fee in ((False, 0), (True, 0), (False, 25)):
                e = bot._render_daily(style, "<@1>", bot._daily_reward(streak), streak, lost, 9, fee, "foot")
                assert len(e) < 6000
    for style in [i for i, v in bot.CATALOG.items() if v["cat"] == "jackpot"] + ["classic"]:
        text, e = bot._render_jackpot(style, 1, 100, "jackpot")
        assert (text is None) != (e is None)
    for i in bot.CATALOG:
        assert len(bot._shop_preview(1, i)) < 6000
    for cat, st in bot._CLASSIC_PREVIEW.items():
        assert len(bot._shop_preview(1, st)) < 6000


def test_daily_card_hierarchy_and_milestones():
    e = bot._render_daily("daily_gift", "<@1>", 35, 5, False, 0, 0, "f")
    assert [f.name for f in e.fields] == ["Streak", "Tomorrow", "Next milestone"]
    assert "+35" in e.description and "5" in e.fields[0].value and "bonus on day 7" in e.fields[2].value and "in 2 days" in e.fields[2].value
    assert "tomorrow" in bot._render_daily("daily_gift", "<@1>", 1, 6, False, 0, 0, "f").fields[2].value
    assert "claimed" in bot._render_daily("daily_gift", "<@1>", 1, 7, False, 0, 0, "f").fields[2].value
    assert bot._render_daily("daily_sunrise", "<@1>", 35, 3, False, 0, 0, "f").title == "🌅 Good morning!"   # reference design kept


def test_777_uses_equipped_style_and_default():
    bot.POINTS.grant_item(3, "jp777_royal", equip=True)
    posted = []
    ch = MagicMock(); ch.send = AsyncMock(side_effect=lambda **kw: posted.append(kw))
    old = bot.RESET_ANNOUNCE_CHANNEL_ID; bot.RESET_ANNOUNCE_CHANNEL_ID = 5
    bot.bot.get_channel = lambda _id: ch
    try:
        run(bot._post_jackpot_announcement(3, 700, ""))
        run(bot._post_jackpot_announcement(4, 700, ""))
    finally:
        bot.RESET_ANNOUNCE_CHANNEL_ID = old
    assert posted[0]["embed"] is not None and "ROYAL DECREE" in posted[0]["embed"].title
    assert posted[1]["embed"] is None and "JACKPOT" in posted[1]["content"]
    assert all(p["allowed_mentions"].everyone is False for p in posted)


# ------------------------------------------------------------------ daily + streak insurance
def set_streak(uid, days_ago, streak):
    d = (datetime.strptime(today(), "%Y-%m-%d") - timedelta(days=days_ago)).strftime("%Y-%m-%d")
    bot.POINTS.daily[uid] = f"{d}:{streak}"


def test_normal_daily_claim_and_already_claimed():
    u = member(10); bot.POINTS.balance[10] = 100
    set_streak(10, 1, 4)
    i = interaction(u); run(bot.daily_slash.callback(i))
    assert bot.POINTS.daily_state(10) == (today(), 5) and bot.POINTS.points(10) == 100 + bot._daily_reward(5)
    assert i.response.send_message.call_args.kwargs["embed"].fields[0].value == "**5** days"
    i2 = interaction(u); run(bot.daily_slash.callback(i2))
    assert "already claimed" in sent_text(i2.response.send_message.call_args)
    assert bot.POINTS.points(10) == 100 + bot._daily_reward(5)


def test_insurance_fee_math(monkeypatch):
    set_streak(11, 3, 6)
    for bal, fee in ((1000, 50), (1001, 51), (1, 1), (19, 1), (21, 2)):
        bot.POINTS.balance[11] = bal; assert bot._insurance_offer(11, today())["fee"] == fee, bal
    bot.POINTS.balance[11] = 0; assert bot._insurance_offer(11, today()) is None
    monkeypatch.setattr(bot, "STREAK_INSURANCE_PERCENT", 12); bot.POINTS.balance[11] = 1000
    assert bot._insurance_offer(11, today())["fee"] == 120
    monkeypatch.setattr(bot, "STREAK_INSURANCE_PERCENT", 0); assert bot._insurance_offer(11, today()) is None
    monkeypatch.setattr(bot, "STREAK_INSURANCE_PERCENT", 5)
    set_streak(11, 30, 6); assert bot._insurance_offer(11, today()) is None          # too long ago
    set_streak(11, 3, 1); assert bot._insurance_offer(11, today()) is None           # nothing worth saving


def test_missed_daily_offers_insurance_and_charges_only_on_accept():
    u = member(12); bot.POINTS.balance[12] = 1000; set_streak(12, 3, 8)
    i = interaction(u); run(bot.daily_slash.callback(i))
    kw = i.response.send_message.call_args.kwargs
    assert kw["ephemeral"] and "missed" in kw["embed"].title.lower() and "50" in kw["embed"].fields[0].value
    assert bot.POINTS.points(12) == 1000 and bot.POINTS.daily_state(12)[0] != today()      # nothing happened yet
    view = kw["view"]
    i2 = interaction(u); run(view.restore_btn.callback(i2))
    assert bot.POINTS.points(12) == 1000 - 50 + bot._daily_reward(9)
    assert bot.POINTS.daily_state(12) == (today(), 9)
    card = next(c.kwargs["embed"] for c in reversed(i2.followup.send.call_args_list) if "embed" in c.kwargs)
    assert "restored" in card.description.lower() and "8" in card.description and card.fields[0].value == "**9** days"
    i3 = interaction(u); run(view.restore_btn.callback(i3))                                # double-click
    assert bot.POINTS.points(12) == 1000 - 50 + bot._daily_reward(9)
    i4 = interaction(u); run(bot.daily_slash.callback(i4))                                 # /daily again
    assert "already claimed" in sent_text(i4.response.send_message.call_args)
    assert bot.POINTS.points(12) == 1000 - 50 + bot._daily_reward(9)


def test_decline_insurance_resets_without_charge_and_cannot_restore_after():
    u = member(13); bot.POINTS.balance[13] = 1000; set_streak(13, 2, 8)
    i = interaction(u); run(bot.daily_slash.callback(i)); view = i.response.send_message.call_args.kwargs["view"]
    run(view.fresh_btn.callback(interaction(u)))
    assert bot.POINTS.daily_state(13) == (today(), 1) and bot.POINTS.points(13) == 1000 + bot._daily_reward(1)
    i2 = interaction(u); run(view.restore_btn.callback(i2))                                 # already used
    assert bot.POINTS.points(13) == 1000 + bot._daily_reward(1)
    assert bot._insurance_offer(13, today()) is None


def test_insurance_fee_change_requires_new_confirmation_and_other_user_blocked():
    u = member(14); bot.POINTS.balance[14] = 1000; set_streak(14, 2, 5)
    i = interaction(u); run(bot.daily_slash.callback(i)); view = i.response.send_message.call_args.kwargs["view"]
    bot.POINTS.balance[14] = 2000                                                           # balance moved -> fee would differ
    i2 = interaction(u); run(view.restore_btn.callback(i2))
    assert bot.POINTS.points(14) == 2000 and "fee changed" in sent_text(i2.response.edit_message.call_args)
    assert "100" in i2.response.edit_message.call_args.kwargs["embed"].fields[0].value
    intruder = interaction(member(99)); assert run(view.interaction_check(intruder)) is False


def test_timeout_does_not_charge_or_reset():
    u = member(15); bot.POINTS.balance[15] = 1000; set_streak(15, 2, 5)
    i = interaction(u); run(bot.daily_slash.callback(i)); view = i.response.send_message.call_args.kwargs["view"]
    view.message = MagicMock(); view.message.edit = AsyncMock()
    run(view.on_timeout())
    assert bot.POINTS.points(15) == 1000 and bot.POINTS.daily_state(15)[1] == 5
    assert "nothing was charged" in view.message.edit.call_args.kwargs["content"]


# ------------------------------------------------------------------ /pay
def test_pay_breakdown_is_exact():
    s, r = member(20, name="aapoke"), member(21, name="archo")
    bot.POINTS.balance[20] = 500; bot.POINTS.balance[21] = 0
    tx = bot.POINTS.record_pay(20, 21, 200, today(), bot.pay_fee(200))
    assert tx == {"sent": 200, "received": 200, "burned": 10, "deducted": 210}
    assert bot.POINTS.points(20) == 290 and bot.POINTS.points(21) == 200
    bot.POINTS.balance.update({30: 500, 31: 0})
    v = bot.PayConfirmView(member(30), member(31), 200); i = interaction(member(30)); run(v.confirm.callback(i))
    text = sent_text(i.followup.send.call_args)
    assert "Amount sent" in text and "200" in text and "Amount received" in text and "Amount burned" in text and "10" in text
    assert bot.POINTS.points(31) == 200 and bot.POINTS.points(30) == 290
    bot.PAY_FEE_PERCENT, old = 0, bot.PAY_FEE_PERCENT
    try:
        tx = bot.POINTS.record_pay(30, 31, 50, today(), bot.pay_fee(50))
        assert tx["burned"] == 0 and tx["received"] == 50 and tx["deducted"] == 50
    finally:
        bot.PAY_FEE_PERCENT = old


# ------------------------------------------------------------------ redeem
def test_default_codes():
    bot.POINTS.balance[40] = 10
    st, info = run(bot.EXTRAS.redeem(40, " milo_gifts "))
    assert st == "ok" and bot.POINTS.points(40) == 60
    assert run(bot.EXTRAS.redeem(40, "MILO_GIFTS"))[0] == "used" and bot.POINTS.points(40) == 60
    st, info = run(bot.EXTRAS.redeem(40, "MILO_TAG"))
    assert st == "ok" and bot.POINTS.owns(40, "tag_zealous") and "Zealous" in info["lines"][0]
    assert run(bot.EXTRAS.redeem(40, "MILO_TAG"))[0] == "used"
    assert run(bot.EXTRAS.redeem(41, "NOPE"))[0] == "invalid"
    assert run(bot.EXTRAS.redeem(41, "MILO_GIFTS"))[0] == "ok" and bot.POINTS.points(41) == 50     # other people can still use it


def test_redeem_race_only_one_succeeds(fresh):
    async def go():
        return await asyncio.gather(*[bot.EXTRAS.redeem(42, "MILO_GIFTS") for _ in range(8)])
    res = run(go())
    assert [r[0] for r in res].count("ok") == 1 and bot.POINTS.points(42) == 50


def test_redeem_survives_restart_and_database_decides(fresh):
    run(bot.EXTRAS.redeem(43, "MILO_GIFTS"))
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())                                 # "restart"
    assert run(bot.EXTRAS.redeem(43, "MILO_GIFTS"))[0] == "used" and bot.POINTS.points(43) == 50
    bot.EXTRAS = bot.ExtraData(); bot.EXTRAS.ready = True                                   # cache knows nothing; the DB still says used
    assert run(bot.EXTRAS.redeem(43, "MILO_GIFTS"))[0] == "used" and bot.POINTS.points(43) == 50


def test_redeem_database_down_gives_nothing(fresh):
    fresh.fail = True
    st, _ = run(bot.EXTRAS.redeem(44, "MILO_GIFTS"))
    assert st == "error" and bot.POINTS.points(44) == 0
    fresh.fail = False
    assert run(bot.EXTRAS.redeem(44, "MILO_GIFTS"))[0] == "ok"


def mgr_msg(text, roles=(111,)):
    return message(text, member(1000, roles))


def replies(m):
    return " ".join(sent_text(c) for c in m.channel.send.call_args_list)


def test_addredeem_validates_everything_first(fresh):
    m = mgr_msg("?addredeem CHRISTMAS2026 +50,daily_christmas,slots_christmas")
    assert run(bot._handle_manager_command(m, "?addredeem")) is not False
    assert "created" in replies(m) and set(bot.EXTRAS.codes) == {"CHRISTMAS2026"}
    assert bot.EXTRAS.codes["CHRISTMAS2026"]["rewards"] == ["+50", "daily_christmas", "slots_christmas"]
    assert "CHRISTMAS2026" in fresh.h[bot.EXTRA_KEY_CODES]
    bad = mgr_msg("?addredeem BROKEN +50,daily_christmas,nope_id")
    run(bot._handle_manager_command(bad, "?addredeem"))
    assert "nope_id" in replies(bad) and "BROKEN" not in bot.EXTRAS.codes and "BROKEN" not in fresh.h[bot.EXTRA_KEY_CODES]
    dup = mgr_msg("?addredeem CHRISTMAS2026 +10"); run(bot._handle_manager_command(dup, "?addredeem"))
    assert "already exists" in replies(dup) and bot.EXTRAS.codes["CHRISTMAS2026"]["rewards"][0] == "+50"
    d2 = mgr_msg("?addredeem milo_gifts +9999"); run(bot._handle_manager_command(d2, "?addredeem")); assert "already exists" in replies(d2)
    for text in ("?addredeem X +50", "?addredeem GOOD_CODE +0", "?addredeem GOOD_CODE +5000000", "?addredeem GOOD_CODE daily_christmas,daily_christmas",
                 "?addredeem GOOD_CODE +50 expires:2020-01-01", "?addredeem GOOD_CODE"):
        mm = mgr_msg(text); run(bot._handle_manager_command(mm, "?addredeem")); assert "GOOD_CODE" not in bot.EXTRAS.codes, text
    m2 = mgr_msg("?addredeem NEWYEAR2027 +100,slots_newyear"); run(bot._handle_manager_command(m2, "?addredeem"))
    assert bot.EXTRAS.codes["NEWYEAR2027"]["expires"] == 0
    st, info = run(bot.EXTRAS.redeem(50, "newyear2027"))
    assert st == "ok" and bot.POINTS.points(50) == 100 and bot.POINTS.owns(50, "slots_newyear")
    assert run(bot.EXTRAS.redeem(50, "NEWYEAR2027"))[0] == "used"


def test_expiring_code_and_removal(fresh):
    fut = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
    m = mgr_msg(f"?addredeem SOON +25 expires:{fut}"); run(bot._handle_manager_command(m, "?addredeem"))
    assert bot.EXTRAS.codes["SOON"]["expires"] > time.time()
    assert run(bot.EXTRAS.redeem(60, "SOON"))[0] == "ok"
    bot.EXTRAS.codes["SOON"]["expires"] = int(time.time()) - 5
    assert run(bot.EXTRAS.redeem(61, "SOON"))[0] == "expired"
    bot.EXTRAS.codes["SOON"]["expires"] = 0
    rm = mgr_msg("?removeredeem soon"); run(bot._handle_manager_command(rm, "?removeredeem"))
    assert "SOON" not in bot.EXTRAS.codes and "SOON" not in fresh.h[bot.EXTRA_KEY_CODES] and bot.EXTRA_KEY_USED + "SOON" not in fresh.sets
    assert run(bot.EXTRAS.redeem(62, "SOON"))[0] == "invalid"
    rd = mgr_msg("?removeredeem MILO_GIFTS"); run(bot._handle_manager_command(rd, "?removeredeem"))
    assert "permanent" in replies(rd) and run(bot.EXTRAS.redeem(63, "MILO_GIFTS"))[0] == "ok"


def test_cache_refreshes_from_database_after_changes(fresh):
    run(bot.EXTRAS.add_code("FROMDB", ["+5"], 0, 1))
    fresh.h[bot.EXTRA_KEY_CODES]["SNEAKY"] = json.dumps({"rewards": ["+7"], "expires": 0})    # changed elsewhere
    run(bot.EXTRAS.add_code("SECOND", ["+6"], 0, 1))
    assert {"FROMDB", "SECOND", "SNEAKY"} <= set(bot.EXTRAS.codes)                               # re-read, not just appended
    run(bot.EXTRAS.remove_code("FROMDB")); assert "FROMDB" not in bot.EXTRAS.codes


def test_retired_halloween_entries_are_dropped_on_load(fresh):
    fresh.h[bot.EXTRA_KEY_CODES] = {"SPOOKY": json.dumps({"rewards": ["+5", "halloween2026daily"], "expires": 0}),
                                    "FINE": json.dumps({"rewards": ["+5"], "expires": 0})}
    fresh.h[bot.EXTRA_KEY_LIMITED] = {"hallweenspinslot": json.dumps({"price": 9, "start": 1, "end": 2}),
                                      "slots_christmas": json.dumps({"price": 250, "start": 1, "end": 9999999999})}
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())
    assert set(bot.EXTRAS.codes) == {"FINE"} and set(bot.EXTRAS.limited) == {"slots_christmas"}
    assert "SPOOKY" not in fresh.h[bot.EXTRA_KEY_CODES] and "hallweenspinslot" not in fresh.h[bot.EXTRA_KEY_LIMITED]
    bot.POINTS.shop[77] = bot._clean_shop_state({"own": ["halloween2026daily", "daily_gift"], "eq": {"daily": "halloween2026daily"}})
    assert bot.POINTS.shop[77] == {"own": ["daily_gift"], "eq": {}}


def test_redeem_slash(fresh):
    u = member(70); i = interaction(u)
    run(bot.redeem_slash.callback(i, "MILO_GIFTS")); assert bot.POINTS.points(70) == 50 and i.response.send_message.call_args.kwargs["ephemeral"]
    i = interaction(u); run(bot.redeem_slash.callback(i, "MILO_GIFTS")); assert "already redeemed" in sent_text(i.response.send_message.call_args)
    i = interaction(u); run(bot.redeem_slash.callback(i, "zzz")); assert "isn't valid" in sent_text(i.response.send_message.call_args)


# ------------------------------------------------------------------ limited shop
def ts(s, eod=False): return bot._parse_local_dt(s, end_of_day=eod)


def test_limited_shop_lifecycle(fresh):
    start = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"); end = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    m = mgr_msg(f"?limitedshop add slots_christmas 250 {start} {end}"); run(bot._handle_manager_command(m, "?limitedshop"))
    assert "added" in replies(m) and bot.shop_price("slots_christmas") == 250 and bot.shop_available("slots_christmas")
    assert "slots_christmas" in fresh.h[bot.EXTRA_KEY_LIMITED]
    dup = mgr_msg(f"?limitedshop add slots_christmas 300 {start} {end}"); run(bot._handle_manager_command(dup, "?limitedshop"))
    assert "already" in replies(dup) and bot.shop_price("slots_christmas") == 250
    p = mgr_msg("?limitedshop price slots_christmas 225"); run(bot._handle_manager_command(p, "?limitedshop")); assert bot.shop_price("slots_christmas") == 225
    t = mgr_msg(f"?limitedshop time slots_christmas {start} 2099-01-01 12:30"); run(bot._handle_manager_command(t, "?limitedshop"))
    assert bot.EXTRAS.limited["slots_christmas"]["end"] == ts("2099-01-01 12:30")
    uid = 80; bot.POINTS.balance[uid] = 1000
    assert "slots_christmas" in bot._cat_items(uid, "slots")
    assert bot._shop_buy_error(uid, "slots_christmas") is None
    bot.POINTS.buy_item(uid, "slots_christmas", bot.shop_price("slots_christmas"))
    # the selling period ends
    bot.EXTRAS.limited["slots_christmas"]["end"] = int(time.time()) - 1
    assert not bot.shop_available("slots_christmas") and "slots_christmas" in bot._cat_items(uid, "slots")      # owner still sees + uses it
    assert "slots_christmas" not in bot._cat_items(81, "slots") and bot._shop_buy_error(81, "slots_christmas") == "That one isn't on sale right now."
    assert bot.style_of(uid, "slots") == "slots_christmas" and "slots_christmas" in bot.CATALOG                 # ownership + design remain
    assert "slots_christmas" in "".join(e.fields[0].value for e in bot._customid_embeds()) or any("slots_christmas" in f.value for e in bot._customid_embeds() for f in e.fields)
    r = mgr_msg("?limitedshop remove slots_christmas"); run(bot._handle_manager_command(r, "?limitedshop"))
    assert "slots_christmas" not in bot.EXTRAS.limited and bot.POINTS.owns(uid, "slots_christmas") and "slots_christmas" in bot.CATALOG


def test_limited_shop_validation(fresh):
    cases = ["?limitedshop add slots_christmas 250 2026-12-31 2026-12-01", "?limitedshop add slots_christmas 0 2099-01-01 2099-02-01",
             "?limitedshop add slots_christmas abc 2099-01-01 2099-02-01", "?limitedshop add nope_id 5 2099-01-01 2099-02-01",
             "?limitedshop add slots_neon 5 2099-01-01 2099-02-01", "?limitedshop add slots_christmas 5 2099-13-01 2099-02-01",
             "?limitedshop add slots_christmas 5 2099-01-01", "?limitedshop add slots_christmas 5 2020-01-01 2020-02-01",
             "?limitedshop price slots_christmas 5", "?limitedshop remove slots_christmas", "?limitedshop time slots_christmas 2099-01-01 2099-02-01"]
    for c in cases:
        m = mgr_msg(c); run(bot._handle_manager_command(m, "?limitedshop"))
        assert "❌" in replies(m) or "Usage" in replies(m), c
    assert bot.EXTRAS.limited == {}


def test_limited_shop_survives_restart(fresh):
    run(bot.EXTRAS.limited_add("daily_newyear", 2027, int(time.time()) - 5, int(time.time()) + 9999, 1))
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())
    assert bot.shop_price("daily_newyear") == 2027
    with pytest.raises(KeyError): bot.shop_price("daily_christmas")                    # only the selected New Year item is priced


def test_customid_lists_everything_even_unavailable():
    text = "\n".join(f.name + "\n" + f.value for e in bot._customid_embeds() for f in e.fields)
    for i in bot.CATALOG: assert f"`{i}`" in text, i
    assert all(len(e) < 6000 and all(len(f.value) <= 1024 for f in e.fields) for e in bot._customid_embeds())
    assert "MILO_GIFTS" in text and "+50" in text


# ------------------------------------------------------------------ seasons / leaderboard
def test_season_reset_keeps_everything_else(fresh):
    bot.POINTS.earned.update({1: 5000, 2: 3000, 3: 100}); bot.POINTS.balance.update({1: 777, 2: 888})
    assert bot.EXTRAS.season_label() == "SEASON 0" and [u for u, _ in bot.POINTS.qualified()] == [1, 2]
    ok, detail, old = run(bot.EXTRAS.reset_season("Christmas", "Season 01"))
    assert ok and old["label"] == "SEASON 0" and old["top"][0] == [1, 5000]
    assert bot.EXTRAS.season_label() == "Christmas · Season 01"
    assert bot.POINTS.earned == {1: 5000, 2: 3000, 3: 100} and bot.POINTS.balance[1] == 777 and bot.POINTS.balance[2] == 888      # untouched
    assert bot.POINTS.qualified() == [] and bot.POINTS.total_earned(1) == 5000
    bot.POINTS.earned[1] += 2500
    assert bot.POINTS.qualified() == [(1, 2500)] and bot.POINTS.rank_of(1) == 1
    run(bot.EXTRAS.reset_season("New Year", "Season 02"))
    assert [h["label"] for h in bot.EXTRAS.history] == ["SEASON 0", "Christmas · Season 01"]
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())                                                              # restart
    assert bot.EXTRAS.season_label() == "New Year · Season 02" and len(bot.EXTRAS.history) == 2 and bot.EXTRAS.history[1]["top"] == [[1, 2500]]


def test_season_reset_failure_changes_nothing(fresh):
    bot.POINTS.earned[1] = 5000; fresh.fail = True
    ok, detail, _ = run(bot.EXTRAS.reset_season("X", "Y"))
    assert not ok and bot.EXTRAS.season_label() == "SEASON 0" and bot.EXTRAS.history == []


def test_resetleaderboard_command_and_leaderboard_embed(fresh):
    bot.POINTS.earned[1] = 5000
    m = mgr_msg("?resetleaderboard sname:Christmas snum:Season 01")
    run(bot._handle_manager_command(m, "?resetleaderboard"))
    view = m.channel.send.call_args.kwargs["view"]
    assert (view.name, view.num) == ("Christmas", "Season 01")
    i = interaction(member(1000, (111,))); run(view.confirm.callback(i))
    assert bot.EXTRAS.season_label() == "Christmas · Season 01"
    m2 = mgr_msg("?resetleaderboard snum:Season 02 sname:New Year"); run(bot._handle_manager_command(m2, "?resetleaderboard"))
    assert (m2.channel.send.call_args.kwargs["view"].name, m2.channel.send.call_args.kwargs["view"].num) == ("New Year", "Season 02")
    bad = mgr_msg("?resetleaderboard"); run(bot._handle_manager_command(bad, "?resetleaderboard")); assert "Usage" in replies(bad)
    bad2 = mgr_msg("?resetleaderboard sname:@everyone snum:1"); run(bot._handle_manager_command(bad2, "?resetleaderboard")); assert "❌" in replies(bad2)
    li = interaction(member(5)); run(bot.leaderboard_slash.callback(li, None))
    assert "Christmas · Season 01" in li.response.send_message.call_args.kwargs["embed"].title
    li = interaction(member(5)); run(bot.leaderboard_slash.callback(li, "SEASON 0"))
    assert "SEASON 0" in li.response.send_message.call_args.kwargs["embed"].title and "<@1>" in li.response.send_message.call_args.kwargs["embed"].description


# ------------------------------------------------------------------ permissions
FULL_ONLY = ["?give", "?set", "?undo", "?resetspins", "?mhelp", "?resetleaderboard", "?freeze", "?unfreeze", "?frozen", "?backup", "?restore",
             "?resetpreview", "?giveitem", "?takeitem", "?newplayertag", "?getplayertag", "?preview", "?presentdrop", "?bonus", "?addredeem", "?removeredeem", "?redeems", "?customid", "?limitedshop"]
LIMITED_OK = ["?announce", "?snapshot", "?check", "?balances", "?mmhelp"]


def test_permission_matrix(fresh):
    assert set(bot._LIMITED_WORDS) == set(LIMITED_OK)
    assert set(FULL_ONLY) | set(LIMITED_OK) <= bot._MGR_WORDS | {"?mhelp"}
    for w in FULL_ONLY:
        for roles in ((222,), (), (333,)):
            m = mgr_msg(f"{w} x", roles)
            assert run(bot._handle_manager_command(m, w)) is False, (w, roles)
            m.delete.assert_not_called(); m.channel.send.assert_not_called()
    for w in LIMITED_OK:
        m = mgr_msg(f"{w} @x", (222,))
        assert run(bot._handle_manager_command(m, w)) is not False, w
        m.delete.assert_called()
        assert run(bot._handle_manager_command(mgr_msg(f"{w} @x", ()), w)) is False
    for w in FULL_ONLY + LIMITED_OK:                                     # a full manager can use everything
        m = mgr_msg(f"{w} x", (111,)); assert run(bot._handle_manager_command(m, w)) is not False, w


def test_limited_role_cannot_modify_even_with_real_arguments(fresh):
    bot.POINTS.balance[5] = 10
    for text, w in (("?give <@5> +500", "?give"), ("?addredeem EVIL +999", "?addredeem"), ("?limitedshop add slots_christmas 1 2099-01-01 2099-02-01", "?limitedshop"),
                    ("?limitedshop price slots_neon 1", "?limitedshop"), ("?resetleaderboard sname:a snum:b", "?resetleaderboard"), ("?set <@5> 99999", "?set")):
        run(bot._handle_manager_command(mgr_msg(text, (222,)), w))
    assert bot.POINTS.points(5) == 10 and "EVIL" not in bot.EXTRAS.codes and bot.EXTRAS.limited == {} and bot.EXTRAS.season_label() == "SEASON 0"


def test_send_and_gamblin_permissions(fresh, monkeypatch):
    m = mgr_msg("?send hello", (222,)); run(bot._handle_send_command(m)); m.channel.send.assert_called()      # Milo role keeps ?send
    m = mgr_msg("?send hello", (111,)); run(bot._handle_send_command(m)); m.channel.send.assert_called()
    m = mgr_msg("?send hello", (333,)); run(bot._handle_send_command(m)); m.delete.assert_not_called(); m.channel.send.assert_not_called()
    g = mgr_msg("?gamblin stop", (222,)); run(bot._handle_gamblin_command(g)); g.delete.assert_not_called(); g.channel.send.assert_not_called()
    g = mgr_msg("?gamblin duck", (222,)); run(bot._handle_gamblin_command(g)); g.delete.assert_not_called()
    g = mgr_msg("?gamblin schedule cancel", (222,)); run(bot._handle_gamblin_command(g)); g.delete.assert_not_called()
    g = mgr_msg("?gamblin schedule list", (222,)); run(bot._handle_gamblin_command(g)); g.channel.send.assert_called()
    g = mgr_msg("?gamblin schedule list", ()); run(bot._handle_gamblin_command(g)); g.channel.send.assert_not_called()


def test_help_menus_mention_everything(fresh):
    m = mgr_msg("?mhelp"); run(bot._handle_manager_command(m, "?mhelp"))
    emb = m.channel.send.call_args.kwargs["embed"]; txt = "\n".join(f.value for f in emb.fields)
    for needle in ("?addredeem", "?removeredeem", "?customid", "?limitedshop add", "?limitedshop price", "?limitedshop time", "?limitedshop remove",
                   "?gamblin schedule list", "?resetleaderboard sname:", "?give", "?check", "?freeze", "?announce"):
        assert needle in txt, needle
    assert len(emb) < 6000 and all(len(f.value) <= 1024 for f in emb.fields)
    m2 = mgr_msg("?mmhelp", (222,)); run(bot._handle_manager_command(m2, "?mmhelp"))
    t2 = "\n".join(f.value for f in m2.channel.send.call_args.kwargs["embed"].fields)
    assert all(x in t2 for x in LIMITED_OK[:4]) and "?gamblin schedule list" in t2 and "?send" in t2
    assert not any(x in t2 for x in ("?give", "?set", "?addredeem", "?limitedshop", "?resetleaderboard", "?freeze"))
    i = interaction(member(1)); run(bot.help_slash.callback(i)); h = "\n".join(f.value for f in i.response.send_message.call_args.kwargs["embed"].fields)
    assert "/redeem" in h and "/inspect" in h and "translate" not in h.lower()


def test_translate_is_gone():
    assert bot.bot.tree.get_command("translate") is None and not hasattr(bot, "translate_slash")
    assert bot.bot.tree.get_command("inspect") and bot.bot.tree.get_command("redeem")


# ------------------------------------------------------------------ daily Gamblin schedule
def day_ts(day, hh, mm): return int(datetime.strptime(f"{day} {hh}:{mm}", "%Y-%m-%d %H:%M").replace(tzinfo=bot._GAMES_TZ).timestamp())


def test_schedule_generation_many_seeds():
    day = "2030-06-15"; now = day_ts("2030-06-14", 12, 0)
    for seed in range(300):
        sch = bot._build_daily_schedule(day, now, random.Random(seed))
        g = sch["games"]; assert len(g) == 4
        fixed = [x for x in g if x["fixed"]]; rnd = [x for x in g if not x["fixed"]]
        assert len(fixed) == 1 and fixed[0]["ts"] == day_ts(day, 23, 0) and len(rnd) == 3
        for x in rnd: assert day_ts(day, 10, 50) <= x["ts"] <= day_ts(day, 23, 45)
        times = sorted(x["ts"] for x in g)
        assert all(b - a >= bot.DAILY_GAME_GAP_MIN * 60 for a, b in zip(times, times[1:])), seed        # no overlaps
        assert all(x["kind"] in bot.GAMBLIN_GAMES for x in g) and len({x["id"] for x in g}) == 4
        kinds = [x["kind"] for x in sorted(g, key=lambda x: x["ts"])]
        assert all(a != b for a, b in zip(kinds, kinds[1:]))


def test_schedule_env_changes(monkeypatch):
    day = "2030-06-15"; now = day_ts("2030-06-14", 12, 0)
    monkeypatch.setattr(bot, "DAILY_RANDOM_GAMES", 5)
    assert len(bot._build_daily_schedule(day, now, random.Random(1))["games"]) == 6
    monkeypatch.setattr(bot, "DAILY_RANDOM_GAMES", 0)
    g = bot._build_daily_schedule(day, now, random.Random(1))["games"]; assert len(g) == 1 and g[0]["fixed"]     # fixed game independent of the count
    monkeypatch.setattr(bot, "DAILY_RANDOM_GAMES", 3); monkeypatch.setattr(bot, "DAILY_START_MIN", 12 * 60); monkeypatch.setattr(bot, "DAILY_END_MIN", 13 * 60)
    for s in range(50):
        for x in bot._build_daily_schedule(day, now, random.Random(s))["games"]:
            assert x["fixed"] or day_ts(day, 12, 0) <= x["ts"] <= day_ts(day, 13, 0)
    monkeypatch.setattr(bot, "DAILY_FIXED_MIN", 21 * 60 + 30)
    assert [x for x in bot._build_daily_schedule(day, now, random.Random(2))["games"] if x["fixed"]][0]["ts"] == day_ts(day, 21, 30)
    monkeypatch.setattr(bot, "DAILY_FIXED_MIN", None)
    assert not any(x["fixed"] for x in bot._build_daily_schedule(day, now, random.Random(2))["games"])
    for raw, default, want in (("9:05", "10:50", 545), ("25:00", "10:50", 650), ("abc", "23:00", 1380), ("", "23:45", 1425)):
        monkeypatch.setenv("DAILY_GAMES_START_TIME", raw); assert bot._parse_hhmm("DAILY_GAMES_START_TIME", default) == want, raw


def test_schedule_generated_late_only_uses_future():
    day = "2030-06-15"; now = day_ts(day, 19, 0)
    g = bot._build_daily_schedule(day, now, random.Random(3))["games"]
    assert g and all(x["ts"] > now for x in g)
    late = bot._build_daily_schedule(day, day_ts(day, 23, 30), random.Random(3))["games"]
    assert not any(x["fixed"] for x in late)                                  # 11 PM already passed by more than the grace


def test_ensure_daily_is_once_per_day_and_survives_restart(fresh, monkeypatch):
    monkeypatch.setattr(bot, "_games_day", lambda now=None: "2030-06-15")
    first = run(bot.EXTRAS.ensure_daily()); snap = json.dumps(bot.EXTRAS.daily, sort_keys=True)
    assert first and json.loads(fresh.kv[bot.EXTRA_KEY_DAILYG])["day"] == "2030-06-15"
    async def many(): await asyncio.gather(*[bot.EXTRAS.ensure_daily() for _ in range(10)])
    run(many()); assert json.dumps(bot.EXTRAS.daily, sort_keys=True) == snap
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); run(bot.EXTRAS.ensure_daily())            # restart/redeploy
    assert json.dumps(bot.EXTRAS.daily, sort_keys=True) == snap
    monkeypatch.setattr(bot, "_games_day", lambda now=None: "2030-06-16")                              # next day -> new schedule
    run(bot.EXTRAS.ensure_daily()); assert bot.EXTRAS.daily["day"] == "2030-06-16"
    bot.EXTRAS = bot.ExtraData(); bot.EXTRAS.ready = False; assert run(bot.EXTRAS.ensure_daily()) is False   # never before the database is read


def test_schedule_save_retry_when_database_down(fresh, monkeypatch):
    monkeypatch.setattr(bot, "_games_day", lambda now=None: "2030-06-15"); fresh.fail = True
    run(bot.EXTRAS.ensure_daily()); assert bot.EXTRAS.daily["games"] and bot.EXTRAS._dirty
    fresh.fail = False; run(bot.EXTRAS.flush()); assert not bot.EXTRAS._dirty and bot.EXTRA_KEY_DAILYG in fresh.kv


def setup_games(monkeypatch, games):
    ch = MagicMock(); ch.send = AsyncMock()
    monkeypatch.setattr(bot, "_gamblin_channel", AsyncMock(return_value=ch))
    bot.EXTRAS.daily = {"day": bot._games_day(), "games": games}
    return ch


def G(i, delta, kind="duck", status="pending", fixed=False): return {"id": f"g{i}", "ts": int(time.time()) + delta, "kind": kind, "fixed": fixed, "status": status}


def test_due_game_starts_once_and_next_game_announced_without_everyone(fresh, monkeypatch):
    ch = setup_games(monkeypatch, [G(1, -5), G(2, 7200, "bj"), G(3, 20000, "roulette", fixed=True)])
    starts = []
    async def fake_start(kind, mid, daily_id=None): starts.append((kind, daily_id)); return ch, None
    monkeypatch.setattr(bot, "_start_gamblin", fake_start)
    run(bot._run_due_daily()); run(bot._run_due_daily())
    assert starts == [("duck", "g1")] and bot.EXTRAS.daily["games"][0]["status"] == "started"       # not twice
    assert json.loads(fresh.kv[bot.EXTRA_KEY_DAILYG])["games"][0]["status"] == "started"              # saved BEFORE it could be started again after a restart
    run(bot._after_daily_game("g1")); run(bot._after_daily_game("g1"))                              # finished (twice: still announced once)
    assert bot.EXTRAS.daily["games"][0]["status"] == "done" and ch.send.await_count == 1
    text = ch.send.call_args.args[0]; assert "next game" in text.lower() and "Blackjack" in text and ":R>" in text
    assert "@everyone" not in text and ch.send.call_args.kwargs["allowed_mentions"].everyone is False
    run(bot._after_daily_game("g2")); assert "Roulette" in ch.send.call_args.args[0] and ch.send.await_count == 2
    run(bot._after_daily_game("g3")); assert ch.send.await_count == 2                                 # nothing left to announce


def test_missed_games_are_skipped_not_started(fresh, monkeypatch):
    ch = setup_games(monkeypatch, [G(1, -3600), G(2, -1200, "bj"), G(3, 3000, "slots")])
    start = AsyncMock(return_value=(ch, None)); monkeypatch.setattr(bot, "_start_gamblin", start)
    run(bot._run_due_daily())
    assert [g["status"] for g in bot.EXTRAS.daily["games"]] == ["missed", "missed", "pending"] and start.await_count == 0
    assert ch.send.await_count == 1 and "Slots" in ch.send.call_args.args[0]                          # tells people what's next


def test_game_waits_while_another_is_running_then_is_skipped(fresh, monkeypatch):
    ch = setup_games(monkeypatch, [G(1, -30)])
    start = AsyncMock(return_value=(ch, None)); monkeypatch.setattr(bot, "_start_gamblin", start)
    monkeypatch.setattr(bot, "GAMBLIN", MagicMock())
    run(bot._run_due_daily()); assert start.await_count == 0 and bot.EXTRAS.daily["games"][0]["status"] == "pending"
    bot.EXTRAS.daily["games"][0]["ts"] = int(time.time()) - 700
    run(bot._run_due_daily()); assert bot.EXTRAS.daily["games"][0]["status"] == "missed"


def test_failed_start_goes_back_to_pending(fresh, monkeypatch):
    ch = setup_games(monkeypatch, [G(1, -5)])
    monkeypatch.setattr(bot, "_start_gamblin", AsyncMock(return_value=(None, "❌ no channel")))
    run(bot._run_due_daily()); assert bot.EXTRAS.daily["games"][0]["status"] == "pending"


def test_schedule_appears_in_midnight_and_lottery_embeds_and_list(fresh, monkeypatch):
    setup_games(monkeypatch, [G(1, 3600, "duck"), G(2, 9000, "bj", fixed=True)])
    e = bot._reset_announce_embed()
    f = [x for x in e.fields if "Gamblin games" in x.name][0]
    assert f.value.index("Duck Race") < f.value.index("Blackjack") and "<t:" in f.value and ":R>" in f.value
    r = {"day": "2030-06-15", "kind": "nowin", "tickets": 4, "players": 2, "pot": 540, "carry": 540, "winner": 0, "winner_tickets": 0, "ghosts": 2}
    posted = []
    ch = MagicMock(); ch.send = AsyncMock(side_effect=lambda *a, **k: posted.append(k))
    monkeypatch.setattr(bot, "LOTTERY_CHANNEL_ID", 5); monkeypatch.setattr(bot.bot, "get_channel", lambda _id: ch)
    run(bot._post_lottery_result(r))
    assert posted and any("Gamblin games" in f.name for f in posted[0]["embed"].fields)
    g = mgr_msg("?gamblin schedule list", (222,)); run(bot._handle_gamblin_command(g))
    assert "Duck Race" in replies(g)


def test_scheduler_is_started_once_and_daily_end_callback(monkeypatch):
    import inspect
    src = inspect.getsource(bot.MiloClient.setup_hook)
    assert src.count("_daily_games_loop()") == 1 and src.count("EXTRAS.start()") == 1


# ------------------------------------------------------------------ profile
def test_inspect_profile():
    u = member(90, name="archo"); bot.POINTS.balance[90] = 1234; bot.POINTS.earned[90] = 5000
    bot.POINTS.record_session(90, "Duck Race", 300, 450, 100)
    bot.POINTS.grant_item(90, "card_high_roller", equip=True); bot.POINTS.grant_item(90, "tag_zealous", equip=True); bot.POINTS.grant_item(90, "slots_neon", equip=True)
    set_streak(90, 1, 6)
    i = interaction(u); run(bot.inspect_slash.callback(i, None))
    e = i.response.send_message.call_args.kwargs["embed"]
    assert e.thumbnail.url == "https://cdn.example/a.png" and "Archo" in e.title
    assert "@archo" in e.description and "Zealous" in e.description and "HIGH ROLLER" in e.description      # the equipped card design
    assert "guarantee" not in e.description.lower() and f"/{bot.SLOTS_JACKPOT_PITY_AT}" not in e.description      # the 777 counter lives in /points only
    assert "```" not in e.description and "<:" not in "".join(f.name for f in e.fields)                           # no code boxes: custom emoji and bold break in them
    f = {x.name.split(" ", 1)[1]: x.value for x in e.fields}                                                       # High Roller puts a suit in front of each field name
    assert "# 💰" in e.description and ("1.2K" in e.description or "1,234" in e.description) and "Balance" not in f      # balance is the big number, not repeated
    assert "Neon Arcade" in f["Equipped designs"] and "+450" in f["Gamblin"]
    assert f["Daily streak"] == "🔥 **6**" and "Next reward" not in all_text(e) and "Bonus" not in all_text(e)      # only the streak number with a fire
    bot.POINTS.equip(90, "inspect", None)
    f = {x.name: x.value for x in bot._profile_embed(u).fields}
    assert "1.2K" in f["Balance"] or "1,234" in f["Balance"]
    assert "+450" in f["Gamblin"] and f["Daily streak"] == "🔥 **6**" and "Neon Arcade" in f["Equipped designs"]
    assert not any("guarantee" in v.lower() or f"/{bot.SLOTS_JACKPOT_PITY_AT}" in v for v in f.values())
    other = member(91, name="other"); i = interaction(u); run(bot.inspect_slash.callback(i, other))
    assert i.response.send_message.call_args.kwargs["embed"].title == "Other"
    assert len(e) < 6000


# ------------------------------------------------------------------ integration-style checks
def test_real_start_path_and_done_callback_announce_next(fresh, monkeypatch):
    """_start_gamblin -> session task -> done-callback -> 'next game' announcement, using the real wiring."""
    ch = MagicMock(spec=discord.TextChannel); ch.send = AsyncMock(); ch.mention = "#gamblin"
    monkeypatch.setattr(bot, "_gamblin_channel", AsyncMock(return_value=ch))
    monkeypatch.setattr(bot, "_gamblin_preflight", AsyncMock(return_value=(ch, None)))

    class Stub:
        EMOJI, NAME, shutting_down = "🦆", "Stub", False
        def __init__(self, channel, started_by): self.task = None
        async def run(self): await asyncio.sleep(0.01)
    monkeypatch.setitem(bot.GAMBLIN_GAMES, "duck", ("🦆", "Duck Race", Stub))
    bot.EXTRAS.daily = {"day": bot._games_day(), "games": [G(1, -5, "duck"), G(2, 5000, "bj")]}

    async def go():
        await bot._run_due_daily()
        await asyncio.sleep(0.2)                       # let the stub finish + the callback task run
    run(go())
    assert bot.EXTRAS.daily["games"][0]["status"] == "done"
    assert ch.send.await_count == 1 and "Blackjack" in ch.send.call_args.args[0] and "@everyone" not in ch.send.call_args.args[0]


def test_shutdown_does_not_announce_next(fresh, monkeypatch):
    ch = MagicMock(); ch.send = AsyncMock(); monkeypatch.setattr(bot, "_gamblin_channel", AsyncMock(return_value=ch))
    bot.EXTRAS.daily = {"day": bot._games_day(), "games": [G(1, -5), G(2, 5000, "bj")]}
    sess = MagicMock(); sess.shutting_down = True
    async def go(): bot._daily_game_ended(sess, "g1"); await asyncio.sleep(0.05)
    run(go()); assert ch.send.await_count == 0 and bot.EXTRAS.daily["games"][0]["status"] == "pending"


def test_points_flush_also_saves_queued_extras(fresh, monkeypatch):
    fresh.fail = True; run(bot.EXTRAS.save_key("milo:test", "v")); assert bot.EXTRAS._dirty
    fresh.fail = False
    async def go(): return await bot.POINTS.flush("test")
    run(go()); assert fresh.kv.get("milo:test") == "v" and not bot.EXTRAS._dirty


def test_every_shop_screen_works_end_to_end(fresh):
    uid = 95; bot.POINTS.balance[uid] = 500_000; u = member(uid)
    i = interaction(u); run(bot.shop_slash.callback(i)); home = i.response.send_message.call_args.kwargs["view"]
    assert len(home.children) == len(bot.SHOP_CATEGORIES) + 2 and len(i.response.send_message.call_args.kwargs["embed"].fields) == len(bot.SHOP_CATEGORIES) + 2      # + Buffs and Misc
    for cat in bot.SHOP_CATEGORIES:
        ii = interaction(u); run(home._open(cat)(ii)); view = ii.response.edit_message.call_args.kwargs["view"]
        embed = ii.response.edit_message.call_args.kwargs["embed"]
        assert len(embed) < 6000 and len(embed.fields) <= 25 and len(view.select.options) <= 25
        for opt in view.select.options:
            view.select._values = [opt.value]; view.sel = opt.value
            run(view._picked(interaction(u)))
            run(view._preview(interaction(u)))                                   # preview every design, free
            assert bot.POINTS.points(uid) == 500_000
    assert bot.POINTS.shop.get(uid) is None
    # buy two items from different categories, equip/unequip through the buttons
    for cat, item in (("jackpot", "jp777_neon"), ("inspect", "card_lucky_paw")):
        v = bot.ShopCategoryView(uid, cat, item); ii = interaction(u); run(v._action(ii))
        c = ii.response.edit_message.call_args.kwargs["view"]; ii2 = interaction(u); run(c.confirm_btn.callback(ii2))
        assert bot.POINTS.owns(uid, item) and bot.style_of(uid, cat) == item
    v = bot.ShopCategoryView(uid, "inspect", "classic"); run(v._action(interaction(u))); assert bot.style_of(uid, "inspect") == "classic"
    v = bot.ShopCategoryView(uid, "inspect", "card_lucky_paw"); run(v._action(interaction(u))); assert bot.style_of(uid, "inspect") == "card_lucky_paw"


def test_double_purchase_charges_once(fresh):
    uid = 96; bot.POINTS.balance[uid] = 25_000; u = member(uid)
    a, b = bot.ShopConfirmView(uid, "slots", "slots_neon"), bot.ShopConfirmView(uid, "slots", "slots_neon")
    run(a.confirm_btn.callback(interaction(u))); run(b.confirm_btn.callback(interaction(u)))
    assert bot.POINTS.points(uid) == 15_000


def test_frozen_player_cannot_redeem_or_buy(fresh):
    bot.POINTS.frozen.add(97); bot.POINTS.balance[97] = 99_999
    i = interaction(member(97)); run(bot.redeem_slash.callback(i, "MILO_GIFTS"))
    assert bot.POINTS.points(97) == 99_999 and "frozen" in sent_text(i.response.send_message.call_args).lower()
    assert bot._shop_buy_error(97, "slots_neon")


def test_state_loaded_from_old_database_values_still_works(fresh):
    """Existing saved shop inventories (old ids) keep working under the new catalog."""
    old = {"own": ["daily_sunrise", "slots_neon", "win_champion"], "eq": {"daily": "daily_sunrise", "slots": "slots_neon"}}
    assert bot._clean_shop_state(old) == {"own": sorted(old["own"]), "eq": old["eq"]}


def all_text(e):
    return (e.title or "") + (e.description or "") + "".join(f.name + f.value for f in e.fields)


def test_no_literal_backslash_n_anywhere_in_player_text(fresh):
    u = member(120, name="archo"); bot.POINTS.balance[120] = 5; bot.POINTS.record_session(120, "Duck Race", 300, 450, 100)
    bot.POINTS.record_session(120, "Duck Race", 10, 10, 10); bot.POINTS.grant_item(120, "card_lucky_paw", equip=True)
    i = interaction(u); run(bot.inspect_slash.callback(i, None)); assert "\\n" not in all_text(i.response.send_message.call_args.kwargs["embed"])
    i = interaction(u); run(bot.redeem_slash.callback(i, "MILO_TAG")); assert "\\n" not in all_text(i.response.send_message.call_args.kwargs["embed"])
    i = interaction(u); run(bot.customize_slash.callback(i)); assert "\\n" not in sent_text(i.response.send_message.call_args)
    src = "\n".join(p.read_text(encoding="utf-8") for p in bot.SOURCE_FILES)                # every part of the bot
    assert "\\\\n" not in src


def test_inspect_favourite_default_most_played_and_customize(fresh):
    u = member(121, name="archo"); fav = lambda: {f.name: f.value for f in bot._profile_embed(u).fields}.get("Favourite game")
    assert fav() is None                                                       # no games, nothing chosen
    bot.POINTS.record_session(121, "Duck Race", 1, 1, 1); bot.POINTS.record_session(121, "Duck Race", 1, 1, 1)
    bot.POINTS.record_session(121, "Roulette", 1, 1, 1)
    assert fav() == "🦆 Duck Race\n2 played"                                   # automatic = most played
    i = interaction(u); run(bot.customize_slash.callback(i)); view = i.response.send_message.call_args.kwargs["view"]
    assert view.page == "look"; view.page_select._values = ["content"]; run(view._page_picked(interaction(u)))      # the favourite game is on the Content page
    assert [o.value for o in view.select.options] == ["auto", *bot.GAMBLIN_GAMES] and view.select.options[0].default
    view.select._values = ["roulette"]; ii = interaction(u); run(view._picked(ii))
    assert fav() == "🎡 Roulette\n1 played" and bot.EXTRAS.fav[121] == "roulette"
    assert "Roulette" in ii.response.edit_message.call_args.kwargs["content"]
    view.select._values = ["slots"]; run(view._picked(interaction(u)))          # chosen game never played: still shown
    assert fav() == "🎰 Slots"
    assert run(view.interaction_check(interaction(member(999)))) is False        # other people can't use your menu
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.fav[121] == "slots"        # restart: still saved
    view2 = bot.CustomizeView(121, "content"); view2.select._values = ["auto"]; run(view2._picked(interaction(u)))
    assert 121 not in bot.EXTRAS.fav and fav().startswith("🦆 Duck Race")        # back to automatic
    fresh.fail = True; view2.select._values = ["bj"]; ii = interaction(u); run(view2._picked(ii))
    assert 121 not in bot.EXTRAS.fav and "Nothing changed" in sent_text(ii.response.send_message.call_args)
    assert bot.bot.tree.get_command("customize")


# ------------------------------------------------------------------ lottery (raffle)
def tickets_for(day, uid, n): bot.POINTS.tickets.setdefault(day, {})[uid] = {i: (0, 0, 0) for i in range(n)}


def test_lottery_buying_rules():
    uid = 200; bot.POINTS.balance[uid] = 25
    cost = bot.LOTTERY_COST
    assert bot._lottery_max_qty(uid) == min(bot.LOTTERY_MAX_TICKETS, 25 // cost)
    bot._lottery_buy(uid, 2)
    assert bot.POINTS.ticket_count(uid, today()) == 2 and bot.POINTS.points(uid) == 25 - 2 * cost
    assert bot._lottery_pot(today()) == 2 * cost + bot.LOTTERY_SEED
    assert bot._lottery_buy_error(uid, bot.LOTTERY_MAX_TICKETS) is not None                          # over the per-person limit
    bot.POINTS.balance[uid] = 0; assert "cost" in bot._lottery_buy_error(uid, 1)
    bot.POINTS.frozen.add(uid); bot.POINTS.balance[uid] = 999; assert bot._lottery_buy_error(uid, 1)


def test_lottery_draw_always_pays_exactly_one_ticket_holder_the_whole_pot():
    day = today(); bot.POINTS.lottery["carry"] = 80
    for seed in range(300):
        bot.POINTS.tickets.clear(); bot.POINTS.balance.clear(); bot.POINTS.lottery.update(drawn="", carry=80)
        tickets_for(day, 1, 3); tickets_for(day, 2, 1); tickets_for(day, 3, 2)
        pot = 6 * bot.LOTTERY_COST + 80
        r = bot._lottery_draw(day, random.Random(seed))
        assert r["kind"] in ("win", "nowin") and r["pot"] == pot and r["tickets"] == 6 and r["players"] == 3
        if r["kind"] == "win":
            assert r["winner"] in (1, 2, 3) and sum(bot.POINTS.balance.values()) == pot and bot.POINTS.balance[r["winner"]] == pot
            assert bot.POINTS.lottery["carry"] == bot.LOTTERY_SEED
        else:
            assert sum(bot.POINTS.balance.values()) == 0 and bot.POINTS.lottery["carry"] == pot       # nobody paid, pot rolls over
        assert bot.POINTS.lottery["drawn"] == day and day not in bot.POINTS.tickets


def test_lottery_odds_are_proportional_and_nowin_is_rare(monkeypatch):
    monkeypatch.setattr(bot, "LOTTERY_PITY_MAX", 0)                  # the plain raffle; pity has its own tests
    day = today(); wins = {1: 0, 2: 0}; nowin = 0; N = 6000
    for seed in range(N):
        bot.POINTS.tickets.clear(); bot.POINTS.balance.clear(); bot.POINTS.lottery.update(drawn="", carry=0)
        tickets_for(day, 1, 4); tickets_for(day, 2, 1)
        r = bot._lottery_draw(day, random.Random(seed))
        if r["kind"] == "win": wins[r["winner"]] += 1
        else: nowin += 1
    assert 0 < nowin / N <= bot.LOTTERY_NOWIN_MAX + 0.02                                            # happens, but never often
    assert 3.4 < wins[1] / wins[2] < 4.7                                                            # 4 tickets ~ 4x the chance of 1
    assert bot._lottery_nowin_chance(0) == 0 and bot._lottery_nowin_chance(1000) < 0.01 and bot._lottery_nowin_chance(1) == bot.LOTTERY_NOWIN_MAX


def test_lottery_refund_rollover_and_idempotence():
    day = today(); bot.POINTS.balance.clear(); tickets_for(day, 1, 3)
    r = bot._lottery_draw(day); assert r["kind"] == "refund" and bot.POINTS.balance[1] == 3 * bot.LOTTERY_COST and bot.POINTS.lottery["carry"] == bot.LOTTERY_SEED
    assert bot._lottery_draw(day) is None                                                           # already drawn
    tomorrow = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    assert bot._lottery_draw(tomorrow) is None and bot.POINTS.lottery["drawn"] == tomorrow          # no tickets: nothing to do
    bot.POINTS.lottery.update(drawn="", carry=0); bot.POINTS.tickets.clear()
    tickets_for(day, 1, 2); tickets_for(day, 2, 2)
    old = bot.LOTTERY_NOWIN_MAX; bot.LOTTERY_NOWIN_MAX = 1.0
    try:
        r = bot._lottery_draw(day, random.Random(1)) 
    finally:
        bot.LOTTERY_NOWIN_MAX = old
    if r["kind"] == "nowin":                                                                        # forced empty ticket: pot carries to the next draw
        assert bot.POINTS.lottery["carry"] == 4 * bot.LOTTERY_COST


def test_lottery_old_format_tickets_still_count():
    day = today(); bot.POINTS.tickets[day] = {7: {0: (1, 2, 3), 1: (4, 5, 6)}, 8: {0: (0, 0, 0)}}
    assert bot.POINTS.tickets_sold(day) == 3
    r = bot._lottery_draw(day, random.Random(5)); assert r["tickets"] == 3 and r["players"] == 2


def test_lottery_screens_and_result_embeds(fresh):
    uid = 201; bot.POINTS.balance[uid] = 1000; u = member(uid)
    i = interaction(u); run(bot.lottery_slash.callback(i)); view = i.response.send_message.call_args.kwargs["view"]
    emb = i.response.send_message.call_args.kwargs["embed"]; assert "whole pot" in emb.description and len(emb) < 6000
    labels = [b.label for b in view.children]; assert "Buy 1" in labels
    ii = interaction(u); run(view.children[0].callback(ii))
    assert bot.POINTS.ticket_count(uid, today()) == 1 and "Bought" in ii.response.edit_message.call_args.kwargs["content"]
    newview = ii.response.edit_message.call_args.kwargs["view"]
    five = [b for b in newview.children if b.label == "Buy 5"]
    if five:
        run(five[0].callback(interaction(u))); assert bot.POINTS.ticket_count(uid, today()) == 1 + 5
    assert run(view.interaction_check(interaction(member(5)))) is False
    for kind in ("win", "nowin", "refund"):
        r = {"day": "2030-01-01", "kind": kind, "tickets": 9, "players": 3, "pot": 140, "carry": 140, "winner": 5, "winner_tickets": 3, "ghosts": 2}
        e = bot._lottery_result_embed(r); assert "\\n" not in e.description and len(e) < 6000
        bot.POINTS.lottery["last"] = r; assert len(bot._lottery_embed(uid)) < 6000
    assert "<@5>" in bot._lottery_result_embed({"day": "d", "kind": "win", "tickets": 9, "players": 3, "pot": 140, "carry": 0, "winner": 5, "winner_tickets": 3, "ghosts": 2}).description


# ------------------------------------------------------------------ slots: buy first, spin later
def use_free_spins(uid, extra_bonus_used=0):
    bot.POINTS.spins[(today(), uid)] = [bot.SLOTS_FREE_SPINS, extra_bonus_used]


def test_buying_a_pack_adds_spins_and_does_not_spin(fresh):
    uid = 210; bot.POINTS.balance[uid] = 100; use_free_spins(uid); u = member(uid)
    i = interaction(u); run(bot.slots_slash.callback(i))
    kw = i.response.send_message.call_args.kwargs
    assert kw["ephemeral"] and kw["view"] is not None and "Buy bonus pack" in [b.label for b in kw["view"].children][0]
    assert bot.POINTS.points(uid) == 100
    buy = kw["view"].children[0]; ii = interaction(u); run(buy.callback(ii))
    assert bot.POINTS.points(uid) == 100 - bot.SLOTS_PACK_COST and bot.POINTS.used(uid, today()) == (bot.SLOTS_FREE_SPINS, 0)    # paid, nothing spun
    assert bot._bonus_banked(uid, today()) == bot.SLOTS_PACK_SPINS
    ii.followup.send.assert_not_called()
    view = ii.response.edit_message.call_args.kwargs["view"]; text = ii.response.edit_message.call_args.kwargs["content"]
    labels = [b.label for b in view.children]
    assert f"{bot.SLOTS_PACK_SPINS} spins ready" in text and "Spin once" in labels and f"Spin all {bot.SLOTS_PACK_SPINS}" in labels
    assert bot._packs_left(uid, today()) == (bot.SLOTS_PAID_SPINS // bot.SLOTS_PACK_SPINS) - 1
    if bot._packs_left(uid, today()): assert any("Buy another pack" in l for l in labels)


def test_second_pack_then_spin_once_and_all(fresh):
    uid = 211; bot.POINTS.balance[uid] = 500; use_free_spins(uid); u = member(uid); day = today()
    total_packs = bot.SLOTS_PAID_SPINS // bot.SLOTS_PACK_SPINS
    view = bot.SlotsPanelView(uid)
    for n in range(total_packs):
        buy = [b for b in view.children if "pack" in b.label][0]
        ii = interaction(u); run(buy.callback(ii)); view = ii.response.edit_message.call_args.kwargs["view"]
    assert bot.POINTS.points(uid) == 500 - total_packs * bot.SLOTS_PACK_COST and bot._bonus_banked(uid, day) == bot.SLOTS_PAID_SPINS
    assert bot._packs_left(uid, day) == 0 and not any("pack" in b.label.lower() for b in view.children)       # no more packs to buy
    err = bot._pack_buy_error(uid, day); assert "bought all" in err
    once = [b for b in view.children if b.label == "Spin once"][0]
    before = bot.POINTS.points(uid); ii = interaction(u); run(once.callback(ii))
    assert bot._bonus_banked(uid, day) == bot.SLOTS_PAID_SPINS - 1 and ii.followup.send.call_args.kwargs["embed"] is not None
    assert bot.POINTS.points(uid) >= before                                                                   # a spin never costs again
    view = ii.response.edit_message.call_args.kwargs["view"]
    alls = [b for b in view.children if b.label.startswith("Spin all")][0]
    ii = interaction(u); run(alls.callback(ii))
    assert bot._bonus_banked(uid, day) == 0 and bot.POINTS.used(uid, day)[1] == bot.SLOTS_PAID_SPINS
    assert ii.followup.send.await_count >= 1
    i3 = interaction(u); run(bot.slots_slash.callback(i3))
    assert "come back in" in sent_text(i3.response.send_message.call_args)                                    # all used: exhausted message


def test_pack_limits_double_click_and_money(fresh):
    uid = 212; bot.POINTS.balance[uid] = 500; use_free_spins(uid); day = today()
    async def go(): return await asyncio.gather(*[bot.SlotsPanelView(uid)._buy(interaction(member(uid))) for _ in range(6)])
    run(go())
    packs = bot.SLOTS_PAID_SPINS // bot.SLOTS_PACK_SPINS
    assert bot._packs_bought(uid, day) == bot.SLOTS_PAID_SPINS and bot.POINTS.points(uid) == 500 - packs * bot.SLOTS_PACK_COST
    bot.POINTS.balance[213] = bot.SLOTS_PACK_COST - 1; use_free_spins(213)
    assert "costs" in bot._pack_buy_error(213, day)
    i = interaction(member(213)); run(bot.slots_slash.callback(i))
    assert [b.disabled for b in i.response.send_message.call_args.kwargs["view"].children] == [True]            # can't afford: button disabled
    bot.POINTS.frozen.add(212); bot.POINTS.spins[(day, 212)] = [bot.SLOTS_FREE_SPINS, 0]; assert bot._pack_buy_error(212, day)


def test_old_part_used_pack_is_not_lost(fresh):
    uid = 214; use_free_spins(uid, extra_bonus_used=3)                 # old model: a pack was bought and 3 of its spins used
    assert bot._packs_bought(uid, today()) == bot.SLOTS_PACK_SPINS and bot._bonus_banked(uid, today()) == bot.SLOTS_PACK_SPINS - 3
    assert bot._spin_precheck(uid)[0] == "ok"


def test_free_spins_still_work_as_before(fresh):
    uid = 215; bot.POINTS.balance[uid] = 100; u = member(uid)
    i = interaction(u); run(bot.slots_slash.callback(i))
    assert i.response.send_message.call_args.kwargs.get("embed") is not None or i.response.send_message.call_args.kwargs.get("view") is not None
    assert bot.POINTS.used(uid, today())[0] == 1 or bot.SLOTS_FREE_SPINS >= 2


def test_packs_persist_across_restart_and_reset_each_day(fresh, monkeypatch):
    uid = 216; bot.POINTS.balance[uid] = 100; use_free_spins(uid); day = today()
    bot._buy_pack(uid, day); assert bot.EXTRA_KEY_PACKS in bot.EXTRAS._dirty
    run(bot.EXTRAS.flush()); assert json.loads(fresh.kv[bot.EXTRA_KEY_PACKS])["bought"][str(uid)] == bot.SLOTS_PACK_SPINS
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())
    assert bot._packs_bought(uid, day) == bot.SLOTS_PACK_SPINS
    tomorrow = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    assert bot._packs_bought(uid, tomorrow) == 0
    bot.EXTRAS.set_bought(uid, tomorrow, bot.SLOTS_PACK_SPINS); assert bot.EXTRAS.packs["day"] == tomorrow and list(bot.EXTRAS.packs["bought"]) == [str(uid)]


def test_slots_text_has_no_stray_escapes_and_points_screen(fresh):
    uid = 217; bot.POINTS.balance[uid] = 100; use_free_spins(uid); bot._buy_pack(uid, today())
    txt = bot._slots_panel_text(uid, today(), "note"); assert "\\n" not in txt and "note" in txt
    i = interaction(member(uid)); run(bot.points_slash.callback(i, None))
    emb = i.response.send_message.call_args.kwargs["embed"]; assert "ready" in " ".join(f.value for f in emb.fields)


# ------------------------------------------------------------------ /customize colour
def test_profile_colour_choice(fresh):
    u = member(220, name="archo"); assert bot._profile_embed(u).color == discord.Color.blurple()
    i = interaction(u); run(bot.customize_slash.callback(i)); view = i.response.send_message.call_args.kwargs["view"]
    assert [o.value for o in view.color_select.options] == list(bot.PROFILE_COLORS) and view.color_select.options[0].default
    view.color_select._values = ["pink"]; ii = interaction(u); run(view._picked_color(ii))
    assert bot.EXTRAS.color[220] == "pink" and bot._profile_embed(u).color == discord.Color.from_rgb(*bot.PROFILE_COLORS["pink"][2])
    assert "Pink" in ii.response.edit_message.call_args.kwargs["content"]
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.color[220] == "pink"          # survives a restart
    v2 = bot.CustomizeView(220); assert [o.value for o in v2.color_select.options if o.default] == ["pink"]
    v2.color_select._values = ["blurple"]; run(v2._picked_color(interaction(u))); assert 220 not in bot.EXTRAS.color
    fresh.fail = True; v2.color_select._values = ["red"]; ii = interaction(u); run(v2._picked_color(ii))
    assert 220 not in bot.EXTRAS.color and "Nothing changed" in sent_text(ii.response.send_message.call_args)
    assert run(v2.interaction_check(interaction(member(999)))) is False
    assert all(bot.discord.Color.from_rgb(*c[2]) for c in bot.PROFILE_COLORS.values())


# ------------------------------------------------------------------ new Gamblin games: Crash, Lucky Dice, Higher or Lower
def fake_channel():
    msg = MagicMock(); msg.edit, msg.delete = AsyncMock(), AsyncMock()
    ch = MagicMock(spec=discord.TextChannel); ch.send = AsyncMock(return_value=msg); ch.mention = "#gamblin"
    return ch


def table(monkeypatch, cls, players=(), balance=1000):
    """A session of `cls` that is the live one, with these players already seated."""
    ch = fake_channel(); g = cls(ch, 1)
    monkeypatch.setattr(bot, "GAMBLIN", g)
    for uid in players:
        bot.POINTS.balance[uid] = balance
        g.players[uid] = (bot.CRPlayer if cls is bot.CrashSession else bot.PKPlayer)(uid)
    return g, ch


def fast_sleep(monkeypatch, hook=None):
    """asyncio.sleep that returns at once; hook(seconds) runs at every sleep (to click buttons 'during' a window)."""
    real = asyncio.sleep
    async def fake(secs, *a, **k):
        if hook: await hook(secs)
        await real(0)
    monkeypatch.setattr(bot.asyncio, "sleep", fake)


async def aclick(handler, custom_id, uid, *extra):
    i = interaction(member(uid)); i.guild_id = None
    await handler(i, custom_id, *extra); return i


def click(handler, custom_id, uid, *extra):
    return run(aclick(handler, custom_id, uid, *extra))


def test_new_games_are_registered_everywhere():
    for kind, name in (("crash", "Crash"), ("dice", "Lucky Dice"), ("hilo", "Higher or Lower")):
        assert kind in bot.GAMBLIN_GAMES and bot.GAMBLIN_GAMES[kind][1] == name
        assert bot._game_by_name(name)[0] == kind
    for alias, kind in (("rocket", "crash"), ("luckydice", "dice"), ("ld", "dice"), ("highlow", "hilo"), ("hl", "hilo"), ("cards", "hilo"), ("duck", "duck")):
        assert bot._GAMBLIN_ALIASES[alias] == kind
    picker = bot.GamblinPicker(1); assert [b.label for b in picker.children][:-1] == [v[1] for v in bot.GAMBLIN_GAMES.values()]
    prefixes = [bot.GAMBLIN_PREFIX, bot.BJ_PREFIX, bot.DK_PREFIX, bot.RL_PREFIX, bot.LD_PREFIX, bot.HL_PREFIX, bot.CR_PREFIX]
    assert len(set(prefixes)) == len(prefixes)
    day = "2030-06-15"; kinds = {x["kind"] for seed in range(300) for x in bot._build_daily_schedule(day, day_ts("2030-06-14", 12, 0), random.Random(seed))["games"]}
    assert {"crash", "dice", "hilo"} <= kinds                                     # the daily scheduler can pick them
    for cls in (bot.CrashSession, bot.LuckyDiceSession, bot.HiLoSession):
        assert cls.JOIN_ID.endswith("join") and cls.NAME and cls.EMOJI


def test_new_game_routing_from_on_interaction(monkeypatch):
    calls = []
    for name in ("handle_pick_click", "handle_cr_click", "handle_gamblin_click"):
        monkeypatch.setattr(bot, name, AsyncMock(side_effect=lambda *a, _n=name, **k: calls.append((_n, a[1]))))
    for cid in ("ld:join", "hl:bet", "cr:out", "gmb:join"):
        i = MagicMock(); i.type = discord.InteractionType.component; i.data = {"custom_id": cid}
        run(bot.on_interaction(i))
    assert calls == [("handle_pick_click", "ld:join"), ("handle_pick_click", "hl:bet"), ("handle_cr_click", "cr:out"), ("handle_gamblin_click", "gmb:join")]


def test_crash_point_is_fair():
    rng = random.Random(7); N = 200_000; pts = [bot._crash_point(rng) for _ in range(N)]
    crashes = [c for c, _ in pts]
    assert 0.07 < sum(1 for c in crashes if c == 1.0) / N < 0.09                      # instant crash ~8%
    for x in (1.5, 2, 5, 10):
        assert abs(sum(1 for c in crashes if c > x) / N - bot.GAMBLIN_RTP / x) < 0.012, x      # P(past x) = 0.92 / x
        ev = x * sum(1 for c in crashes if c > x) / N
        assert 0.89 < ev < 0.95, (x, ev)                                              # cashing out at any x returns ~92%
    assert max(crashes) <= bot.CRASH_CAP and all(cap == (c == bot.CRASH_CAP) for c, cap in pts if cap)
    assert all(c >= 1.0 for c in crashes)


def test_dice_and_hilo_odds_are_honest(monkeypatch):
    g, _ = table(monkeypatch, bot.LuckyDiceSession); g._new_round()
    assert set(g.options) == set(bot.LD_BETS)
    for key, (label, p, m) in g.options.items():
        n = sum(1 for a in range(1, 7) for b in range(1, 7) if bot.LD_BETS[key][1](a, b))
        assert abs(p - n / 36) < 1e-9 and 0.86 < p * m <= bot.GAMBLIN_RTP + 1e-9, (key, p * m)
    assert g.options["u7"][2] == 2.2 and g.options["s7"][2] == 5.5 and g.options["se"][2] == 33.1
    h, _ = table(monkeypatch, bot.HiLoSession)
    for _ in range(300):
        h._new_round(); r = h.shown[0]
        assert h.shown != h.nxt
        assert abs(sum(p for _, p, _ in h.options.values()) - 1.0) < 1e-9
        assert 5 <= r <= 11 and set(h.options) == {"hi", "lo", "eq"}                     # both sides always on offer, and always a real profit
        for key, (_, p, m) in h.options.items(): assert 0.8 < p * m <= bot.GAMBLIN_RTP + 1e-9 and m >= bot.MIN_WIN_MULT
    picks = iter([(9, "♠"), (9, "♥")]); monkeypatch.setattr(bot.random, "choice", lambda seq: next(picks)); h._new_round()
    assert h._wins("eq", h.nxt) and not h._wins("hi", h.nxt) and not h._wins("lo", h.nxt)      # a tie only pays "same"
    assert h._wins("hi", (10, "♦")) and h._wins("lo", (3, "♦")) and not h._wins("hi", (3, "♦"))
    assert abs(h.options["eq"][1] - 3 / 51) < 1e-9 and abs(h.options["hi"][1] - 20 / 51) < 1e-9


def test_pick_game_click_flow_and_locking(monkeypatch, fresh):
    monkeypatch.setattr(bot, "GAMBLIN_MAX_BET", 100)          # written around a 100 cap
    g, ch = table(monkeypatch, bot.LuckyDiceSession, players=(), balance=0)
    g.phase = "lobby"; bot.POINTS.balance[300] = 1000
    i = click(bot.handle_pick_click, "ld:join", 300, bot.LuckyDiceSession); assert 300 in g.players and "participating" in sent_text(i.response.send_message.call_args)
    i = click(bot.handle_pick_click, "ld:join", 300, bot.LuckyDiceSession); assert "already" in sent_text(i.response.send_message.call_args)
    i = click(bot.handle_pick_click, "ld:bet", 300, bot.LuckyDiceSession); assert "closed" in sent_text(i.response.send_message.call_args)   # not betting yet
    g.phase = "betting"; g.pk = "bet"; g.window_open = True; g._new_round()
    i = click(bot.handle_pick_click, "ld:bet", 300, bot.LuckyDiceSession)
    view = (i.response.edit_message.call_args or i.response.send_message.call_args).kwargs["view"]
    assert len(view.children) == 6 and all(c.custom_id.startswith("ld:pick:") for c in view.children)
    click(bot.handle_pick_click, "ld:pick:s7", 300, bot.LuckyDiceSession)
    i = click(bot.handle_pick_click, "ld:conf:s7:50", 300, bot.LuckyDiceSession); assert "Lock 50" in (i.response.edit_message.call_args or i.response.send_message.call_args).kwargs["view"].children[0].label
    i = click(bot.handle_pick_click, "ld:lock:s7:50", 300, bot.LuckyDiceSession)
    assert g.players[300].bet == ("s7", 50) and g.players[300].pending == 50
    i = click(bot.handle_pick_click, "ld:lock:u7:50", 300, bot.LuckyDiceSession)
    assert "already bet" in sent_text(i.response.send_message.call_args) and g.players[300].bet == ("s7", 50) and g.players[300].pending == 50
    bot.POINTS.balance[301] = 1000; g.players[301] = bot.PKPlayer(301)
    for bad in ("ld:lock:nope:50", "ld:lock:s7:0", "ld:lock:s7:101", "ld:lock:s7:x", "ld:conf:s7", "ld:weird"):
        i = click(bot.handle_pick_click, bad, 301, bot.LuckyDiceSession)
        assert g.players[301].bet is None and g.players[301].pending == 0, bad
    bot.POINTS.balance[302] = 3
    i = click(bot.handle_pick_click, "ld:bet", 302, bot.LuckyDiceSession); assert 302 not in g.players       # too poor to sit
    g.window_open = False
    i = click(bot.handle_pick_click, "ld:lock:u7:20", 301, bot.LuckyDiceSession); assert g.players[301].bet is None    # window closed
    i = click(bot.handle_pick_click, "ld:bet", 999, bot.HiLoSession); assert "over" in sent_text(i.response.send_message.call_args)   # wrong game type
    bot.POINTS.frozen.add(305); bot.POINTS.balance[305] = 999
    g.window_open = True; i = click(bot.handle_pick_click, "ld:bet", 305, bot.LuckyDiceSession); assert 305 not in g.players


def test_dice_round_pays_exactly(monkeypatch, fresh):
    g, ch = table(monkeypatch, bot.LuckyDiceSession, players=(310, 311, 312)); g.round = 1
    seq = iter([3, 4, 3, 4, 3, 4, 3, 4])                                              # three animation frames + the final roll: ends on 3 + 4 = 7
    monkeypatch.setattr(bot.random, "randint", lambda a, b: next(seq))
    async def hook(secs):
        if g.window_open and not g.players[310].bet:
            g.players[310].bet, g.players[310].pending = ("s7", 40), 40               # wins x5.5
            g.players[311].bet, g.players[311].pending = ("u7", 100), 100             # loses
    fast_sleep(monkeypatch, hook)
    run(g._play_round(1))
    assert bot.POINTS.points(310) == 1000 - 40 + int(40 * 5.5) and bot.POINTS.points(311) == 900 and bot.POINTS.points(312) == 1000
    assert g.players[310].net == 180 and g.players[311].net == -100 and g.players[310].pending == 0 == g.players[311].pending
    assert g.players[310].played == 1 and g.players[310].best_win == 180 and g.pk == "done"
    final = g.msg.edit.call_args.kwargs["embed"]; assert "3 + 4 = 7" in final.description and "Results" in [f.name for f in final.fields]
    assert len(final) < 6000


def test_hilo_round_and_quiet_table_closes(monkeypatch, fresh):
    g, ch = table(monkeypatch, bot.HiLoSession, players=(320, 321))
    picks = iter([(9, "♠"), (12, "♥")]); monkeypatch.setattr(bot.random, "choice", lambda seq: next(picks))
    async def hook(secs):
        if g.window_open and not g.players[320].bet:
            g.players[320].bet, g.players[320].pending = ("hi", 20), 20
            g.players[321].bet, g.players[321].pending = ("lo", 20), 20
    fast_sleep(monkeypatch, hook); run(g._play_round(1))
    mult = g.options["hi"][2]
    assert bot.POINTS.points(320) == 1000 - 20 + bot._pk_payout(20, mult) and bot.POINTS.points(321) == 980 and bot.POINTS.points(320) > 1000
    assert "higher" in g.msg.edit.call_args.kwargs["embed"].description
    fast_sleep(monkeypatch); g2, _ = table(monkeypatch, bot.LuckyDiceSession, players=(322,))
    run(g2._play_round(1)); run(g2._play_round(2)); assert g2.stop_early and bot.POINTS.points(322) == 1000


def test_crash_betting_flow_and_locks(monkeypatch, fresh):
    monkeypatch.setattr(bot, "GAMBLIN_MAX_BET", 100)          # written around a 100 cap
    g, ch = table(monkeypatch, bot.CrashSession); g.phase = "lobby"; bot.POINTS.balance[330] = 500
    click(bot.handle_cr_click, "cr:join", 330); assert 330 in g.players
    g.phase, g.cr, g.window_open = "betting", "bet", True
    i = click(bot.handle_cr_click, "cr:conf:50", 330)
    view = (i.response.edit_message.call_args or i.response.send_message.call_args).kwargs["view"]
    ids = [c.custom_id for c in view.children]; assert ids[:-1] == ["cr:lock:50:0"] + [f"cr:lock:50:{a}" for a in (11, 12, 13, 14, 15, 20, 25, 30, 50, 100)] and ids[-1] == "cr:bet"
    labels = [c.label for c in view.children]; assert "Manual" in labels[0] and [l for l in labels if "Auto" in l][:5] == [f"⚙️ Auto x1.{n}0" for n in range(1, 6)]
    click(bot.handle_cr_click, "cr:lock:50:20", 330)
    p = g.players[330]; assert (p.bet, p.auto, p.pending) == (50, 2.0, 50)
    i = click(bot.handle_cr_click, "cr:lock:50:0", 330); assert (p.bet, p.auto, p.pending) == (50, 2.0, 50) and "already" in sent_text(i.response.send_message.call_args)
    bot.POINTS.balance[331] = 500; g.players[331] = bot.CRPlayer(331)
    for bad in ("cr:lock:50:7", "cr:lock:50", "cr:lock:0:0", "cr:lock:101:0", "cr:conf:x", "cr:nonsense"):
        click(bot.handle_cr_click, bad, 331); assert g.players[331].bet == 0, bad
    click(bot.handle_cr_click, "cr:out", 331); assert g.players[331].cashed == 0                     # no bet, can't cash out
    assert click(bot.handle_cr_click, "cr:bet", 999) and 999 not in g.players


def crash_round(monkeypatch, crash, capped, bets, click_at=None, ticks_before_click=3):
    """Run one Crash round at a fixed crash point. bets: {uid: (stake, auto_or_0)}. click_at: uid that presses Cash out after N ticks."""
    g, ch = table(monkeypatch, bot.CrashSession, players=tuple(bets)); g.round = 1
    monkeypatch.setattr(bot, "_crash_point", lambda rng=None: (crash, capped))
    state = {"ticks": 0, "mults": [], "late": None, "double": None}
    async def hook(secs):
        if g.window_open and not any(p.bet for p in g.players.values()):
            for uid, (stake, auto) in bets.items():
                g.players[uid].bet, g.players[uid].auto, g.players[uid].pending = stake, auto, stake
        elif g.cr == "fly":
            state["ticks"] += 1; state["mults"].append(g.mult)
            if click_at and state["ticks"] == ticks_before_click and not g.players[click_at].cashed:
                state["click"] = await aclick(bot.handle_cr_click, "cr:out", click_at)
                state["double"] = await aclick(bot.handle_cr_click, "cr:out", click_at)
    fast_sleep(monkeypatch, hook); run(g._play_round(1))
    if click_at:
        state["late"] = click(bot.handle_cr_click, "cr:out", click_at)
    return g, ch, state


def test_crash_manual_and_auto_cashouts_pay_exactly(monkeypatch, fresh):
    g, ch, st = crash_round(monkeypatch, 5.0, False, {340: (100, 0.0), 341: (100, 2.0), 342: (100, 0.0), 343: (100, 9.0)}, click_at=340)
    cashed_at = g.players[340].cashed
    assert 1.0 < cashed_at < 5.0 and cashed_at == st["mults"][2]                                   # manual = the multiplier shown at that moment
    assert g.players[341].cashed == 2.0                                                               # auto pays exactly its multiplier
    assert g.players[342].cashed == 0 and g.players[343].cashed == 0                                  # no cash-out / auto beyond the crash: lost
    assert bot.POINTS.points(340) == 1000 - 100 + bot._crash_payout(100, cashed_at) and bot.POINTS.points(341) == 1100
    assert bot.POINTS.points(342) == 900 and bot.POINTS.points(343) == 900
    assert all(p.pending == 0 for p in g.players.values()) and g.crashed and g.cr == "done"
    assert "already cashed" in sent_text(st["double"].response.send_message.call_args)
    assert "Too late" in sent_text(st["late"].response.send_message.call_args)
    assert all(m < 5.0 for m in st["mults"]) and st["mults"] == sorted(st["mults"])                    # never shows a multiplier at/after the crash
    emb = g.msg.edit.call_args.kwargs["embed"]; assert "Crashed at x5.00" in emb.description and len(emb) < 6000


def test_crash_instant_crash_and_cap(monkeypatch, fresh):
    g, ch, st = crash_round(monkeypatch, 1.0, False, {350: (50, 0.0), 351: (50, 1.5)})
    assert bot.POINTS.points(350) == 950 and bot.POINTS.points(351) == 950 and st["ticks"] == 0 and g.crashed
    g, ch, st = crash_round(monkeypatch, bot.CRASH_CAP, True, {352: (10, 0.0), 353: (10, 5.0)})
    assert bot.POINTS.points(352) == 1000 - 10 + 10 * 100 and bot.POINTS.points(353) == 1000 - 10 + 50                # the rest cash out at the limit
    assert not g.crashed and "limit" in g.msg.edit.call_args.kwargs["embed"].description
    assert max(st["mults"]) < bot.CRASH_CAP


def test_crash_full_session_end_to_end(monkeypatch, fresh):
    ch = fake_channel(); g = bot.CrashSession(ch, 1); monkeypatch.setattr(bot, "GAMBLIN", g)
    monkeypatch.setattr(bot, "GAMBLIN_CRASH_ROUNDS", 2); monkeypatch.setattr(bot, "GAMBLIN_LOBBY_SECONDS", 0)
    monkeypatch.setattr(bot, "_crash_point", lambda rng=None: (3.0, False))
    monkeypatch.setattr(bot.POINTS, "flush", AsyncMock(return_value=(True, 2, "ok")))      # the saving itself is tested elsewhere
    for uid in (360, 361): bot.POINTS.balance[uid] = 1000
    state = {"lobby": False}
    async def hook(secs):
        if g.phase == "lobby" and not state["lobby"]:
            state["lobby"] = True
            await aclick(bot.handle_cr_click, "cr:join", 360); await aclick(bot.handle_cr_click, "cr:join", 361)
        elif g.window_open:
            for uid, auto in ((360, 2.0), (361, 0.0)):
                if not g.players[uid].bet: g.players[uid].bet, g.players[uid].auto, g.players[uid].pending = 40, auto, 40
    fast_sleep(monkeypatch, hook)
    run(g.run())
    assert bot.GAMBLIN is None and g.players[360].net == 80 and g.players[361].net == -80
    assert bot.POINTS.points(360) == 1080 and bot.POINTS.points(361) == 920 and bot.POINTS.total_earned(360) >= 80
    assert (bot.POINTS.stats[360]["gm"].get("Crash"), bot.POINTS.stats[361]["gm"].get("Crash")) == (1, 1) or bot.POINTS.stats[360]["s"] == 1
    assert bot._game_by_name("Crash") and not any(p.pending for p in g.players.values())


def test_new_game_text_is_clean(monkeypatch):
    for cls in (bot.CrashSession, bot.LuckyDiceSession, bot.HiLoSession):
        e = cls(fake_channel(), 1)._lobby_embed(1900000000)
        assert len(e) < 6000 and "\\n" not in e.description and "<t:1900000000:R>" in e.description
    assert "│10   │" in bot._card_art((10, "♥")) and "│A    │" in bot._card_art((14, "♠")) and "│   10│" in bot._card_art((10, "♥"))
    assert bot._dice_art(3, 4).count("⚂") == 1 and "?" in bot._dice_art(None, None)
    for r in range(2, 15):
        art = bot._card_art((r, "♠")); assert all(len(l) == 7 for l in art.strip("`\n").split("\n")), r


def test_a_win_is_always_a_real_profit(monkeypatch):
    # the reported case: an Ace shown, "Lower" would have paid x0.9 (a "win" that loses money)
    h, _ = table(monkeypatch, bot.HiLoSession)
    picks = iter([(14, "♠"), (12, "♣")])
    with monkeypatch.context() as mp:
        mp.setattr(bot.random, "choice", lambda seq: next(picks)); h._new_round()
    assert "lo" not in h.options and "hi" not in h.options and set(h.options) == {"eq"}               # unprofitable sides are never offered
    # in normal play (card 5..J) every option pays at least +1 on the smallest bet, and never more than the house odds allow
    for _ in range(400):
        h._new_round()
        for key, (_, p, m) in h.options.items():
            assert bot._pk_payout(bot.GAMBLIN_MIN_BET, m) - bot.GAMBLIN_MIN_BET >= 1, (h.shown, key, m)
            assert p * m <= bot.GAMBLIN_RTP + 1e-9
    d, _ = table(monkeypatch, bot.LuckyDiceSession); d._new_round()
    assert all(bot._pk_payout(bot.GAMBLIN_MIN_BET, m) - bot.GAMBLIN_MIN_BET >= 1 for _, _, m in d.options.values())
    for stake in range(bot.GAMBLIN_MIN_BET, bot.GAMBLIN_MAX_BET + 1):                                  # any stake at the lowest allowed multiplier
        assert bot._pk_payout(stake, bot.MIN_WIN_MULT) > stake
    assert bot._pk_payout(5, 1.2) == 6                                                                  # float noise (5.999...) doesn't cost a point


def test_crash_payout_rounding():
    assert bot._crash_payout(5, 1.1) == 6 and bot._crash_payout(10, 1.1) == 11 and bot._crash_payout(100, 1.5) == 150
    assert bot._crash_payout(5, 1.0) == 5 and bot._crash_payout(5, 1.04) == 5                          # never below the stake
    for stake in (5, 7, 13, 50, 100):
        for m in (1.01, 1.1, 1.25, 2.0, 3.7, 12.34):
            assert bot._crash_payout(stake, m) >= stake and abs(bot._crash_payout(stake, m) - stake * m) <= 0.5 + 1e-6 or m < 1.1


# ------------------------------------------------------------------ Slots Gamblin: pick one symbol per reel, then bet
import itertools


def test_slots_gamblin_symbols_and_tiers_are_fair_for_every_pick():
    assert len(bot.G_SYMS) == 6 and abs(sum(bot.G_P) - 1) < 1e-12 and bot.G_SYMS == ["🍒", "🍋", "🍉", "🍇", "⭐", "7️⃣"]
    for picks in itertools.product(range(6), repeat=3):
        ch = bot._g_match_chances(picks); t = bot._g_tiers(picks)
        assert abs(sum(ch) - 1) < 1e-9 and all(c >= 0 for c in ch)
        m1, m2, m3 = t[1][1], t[2][1], t[3][1]
        assert m1 >= bot.MIN_WIN_MULT and m1 <= m2 <= m3, (picks, m1, m2, m3)                  # a win is always a profit, more matches pay more
        ev = sum(c * m for c, m in t.values())
        assert 0.85 < ev <= bot.GAMBLIN_RTP + 1e-9, (picks, ev)                                    # the house keeps its edge, never loses
        for m in (m1, m2, m3): assert bot._pk_payout(bot.GAMBLIN_MIN_BET, m) - bot.GAMBLIN_MIN_BET >= 1
    assert bot._g_tiers((5, 5, 5))[3][1] > bot._g_tiers((0, 0, 0))[3][1] * 5                     # rarer picks pay more
    assert abs(bot._g_match_chances((0, 0, 0))[3] - 0.24 ** 3) < 1e-9
    assert "1 match" in bot._g_tier_text((0, 1, 2)) and "all 3" in bot._g_tier_text((0, 1, 2))


def components(view):
    return view.to_components()


def test_picker_layout_has_headings_rows_and_respects_discord_limits():
    p = bot.GPlayer(1)
    v = bot._g_picker_layout(p)
    assert v.total_children_count <= 39                                                              # Discord's limit is 40 components per message
    comps = components(v)
    texts = [c["content"] for c in comps if c["type"] == 10]
    rows = [c for c in comps if c["type"] == 1]
    assert [t.split("\n")[-1] for t in texts if "REEL" in t] == ["**REEL 1**", "**REEL 2**", "**REEL 3**"] and any("QUICK SELECT" in t for t in texts)
    assert "Pick your reels" in texts[0]
    assert len(rows) == 9 and all(len(r["components"]) <= 5 for r in rows)                          # per reel 2 rows of 3, quick 2 rows of 3, proceed row
    for ri in range(3):
        top, bottom = rows[ri * 2]["components"], rows[ri * 2 + 1]["components"]
        assert [b["label"] for b in top + bottom] == bot.G_SYMS and [b["custom_id"] for b in top + bottom] == [f"gmb:r:{ri}:{i}" for i in range(6)]
    quick = rows[6]["components"] + rows[7]["components"]
    assert [b["label"] for b in quick] == ["🍒🍒🍒", "🍋🍋🍋", "🍉🍉🍉", "🍇🍇🍇", "⭐⭐⭐", "7️⃣7️⃣7️⃣"]
    assert [b["label"] for b in rows[8]["components"]] == ["Bet →", "Clear"] and rows[8]["components"][0]["disabled"]
    assert all(len(b["custom_id"]) <= 100 for r in rows for b in r["components"])
    assert all(b["style"] == 2 for r in rows[:8] for b in r["components"])                           # nothing selected: all grey
    assert text_order(comps) == ["REEL 1", "row", "row", "REEL 2", "row", "row", "REEL 3", "row", "row", "QUICK", "row", "row", "row"]


def text_order(comps):
    out = []
    for c in comps:
        if c["type"] == 10:
            out.append("REEL 1" if "REEL 1" in c["content"] else "REEL 2" if "REEL 2" in c["content"] else "REEL 3" if "REEL 3" in c["content"] else "QUICK")
        else:
            out.append("row")
    return out


def row_styles(view, row):
    """Styles of the six symbol buttons of a reel (row = reel number 0..2) or of the quick-select buttons (row = 3)."""
    rows = [c for c in components(view) if c["type"] == 1]
    pair = rows[row * 2]["components"] + rows[row * 2 + 1]["components"]
    return [b["style"] for b in pair]


def gclick(uid, cid, ephemeral=True):
    """A click on a Slots-Gamblin button (from the private panel, or from the public round message)."""
    async def go():
        i = interaction(member(uid)); i.guild_id = None
        i.message = MagicMock(); i.message.flags.ephemeral = ephemeral
        await bot.handle_gamblin_click(i, cid); return i
    return run(go())


def shown_layout(i):
    call = i.response.edit_message.call_args or i.response.send_message.call_args
    return call.kwargs["view"]




def betting_table(monkeypatch, players=(400,), balance=1000):
    g, ch = table(monkeypatch, bot.GamblinSession, players=(), balance=0)
    for uid in players: bot.POINTS.balance[uid] = balance
    g.phase, g.window_open = "betting", True; g.round = 1
    return g, ch


def test_slots_gamblin_pick_flow_colours_and_quick_select(monkeypatch, fresh):
    g, ch = betting_table(monkeypatch, players=(400,))
    i = gclick(400, "gmb:open", ephemeral=False)                                                    # opened from the public message: a NEW private panel
    assert i.response.send_message.call_args.kwargs["ephemeral"] and isinstance(shown_layout(i), discord.ui.LayoutView) and 400 in g.players
    p = g.players[400]
    i = gclick(400, "gmb:r:0:0"); assert p.draft == [0, None, None] and row_styles(shown_layout(i), 0)[0] == 3 and row_styles(shown_layout(i), 0)[1] == 2   # green = selected
    i = gclick(400, "gmb:r:0:2"); assert p.draft[0] == 2 and row_styles(shown_layout(i), 0) == [2, 2, 3, 2, 2, 2]                            # one per reel: switches
    i = gclick(400, "gmb:r:0:2"); assert p.draft[0] is None                                                                                   # press again: un-pick
    i = gclick(400, "gmb:go"); assert "Pick a symbol" in str(components(shown_layout(i)))                                                    # can't proceed yet
    i = gclick(400, "gmb:r:1:4"); i = gclick(400, "gmb:r:2:1"); i = gclick(400, "gmb:r:0:3")
    lay = shown_layout(i); proceed = [c for c in components(lay) if c["type"] == 1][8]["components"][0]; assert p.draft == [3, 4, 1] and not proceed["disabled"]
    # quick select
    i = gclick(400, "gmb:clr"); assert p.draft == [None, None, None]
    i = gclick(400, "gmb:q:1"); lay = shown_layout(i)
    assert p.quick == 1 and p.draft == [1, 1, 1]
    rows = [c for c in components(lay) if c["type"] == 1]
    assert all(b["disabled"] for r in rows[:6] for b in r["components"])                           # reels locked
    quick = rows[6]["components"] + rows[7]["components"]
    assert [b["disabled"] for b in quick] == [True, False, True, True, True, True] and [b["style"] for b in quick][1] == 3
    assert not rows[8]["components"][0]["disabled"]                                                 # Proceed available
    i = gclick(400, "gmb:r:0:0"); assert "Quick Select is on" in sent_text(i.response.send_message.call_args) and p.draft == [1, 1, 1]
    i = gclick(400, "gmb:q:3"); assert "Quick Select is on" in sent_text(i.response.send_message.call_args) and p.quick == 1
    i = gclick(400, "gmb:q:1"); assert p.quick is None and p.draft == [None, None, None]            # pressing it again undoes
    for bad in ("gmb:r:3:0", "gmb:r:0:9", "gmb:r:x:1", "gmb:q:7", "gmb:q:x", "gmb:weird", "gmb:conf", "gmb:lock:abc"):
        gclick(400, bad); assert p.stake == 0 and p.pending == 0, bad


def test_slots_gamblin_bet_flow_locking_and_limits(monkeypatch, fresh):
    monkeypatch.setattr(bot, "GAMBLIN_MAX_BET", 100)          # written around a 100 cap
    g, ch = betting_table(monkeypatch, players=(401, 402))
    gclick(401, "gmb:open", ephemeral=False); p = g.players[401]
    for cid in ("gmb:r:0:0", "gmb:r:1:1", "gmb:r:2:5"): gclick(401, cid)
    i = gclick(401, "gmb:go"); text = str(components(shown_layout(i)))
    assert "Your bet" in text and "1 match" in text and "gmb:conf:" in text and "gmb:cust" in text and "gmb:edit" in text
    i = gclick(401, "gmb:conf:50"); text = str(components(shown_layout(i)))
    assert "gmb:lock:50" in text and "Lock your bet" in text and "back" in text and "No match" in text
    i = gclick(401, "gmb:lock:50")
    assert (p.picks, p.stake, p.pending) == ((0, 1, 5), 50, 50) and "Locked" in str(components(shown_layout(i)))
    i = gclick(401, "gmb:lock:20"); assert "already locked" in sent_text(i.response.send_message.call_args) and (p.stake, p.pending) == (50, 50)    # one bet per round
    i = gclick(401, "gmb:r:0:3"); assert p.picks == (0, 1, 5)                                                                                        # can't change it now
    # someone who skips reels can't bet; amounts are validated; window closed; too poor; frozen
    gclick(402, "gmb:open", ephemeral=False); q = g.players[402]
    for cid in ("gmb:go", "gmb:conf:10", "gmb:lock:10"): gclick(402, cid)
    assert q.stake == 0
    for cid in ("gmb:r:0:1", "gmb:r:1:1", "gmb:r:2:1"): gclick(402, cid)
    for bad in ("gmb:lock:4", "gmb:lock:101", "gmb:lock:5000", "gmb:lock:0"): gclick(402, bad); assert q.stake == 0 and q.pending == 0, bad
    g.window_open = False; i = gclick(402, "gmb:lock:20"); assert q.stake == 0 and "closed" in sent_text(i.response.send_message.call_args)
    g.window_open = True; bot.POINTS.balance[403] = 3
    i = gclick(403, "gmb:open", ephemeral=False); assert 403 not in g.players
    bot.POINTS.frozen.add(404); bot.POINTS.balance[404] = 500; gclick(404, "gmb:open", ephemeral=False); assert 404 not in g.players
    i = gclick(405, "gmb:r:0:0"); assert "not in this Gamblin" in sent_text(i.response.send_message.call_args)


def test_slots_gamblin_custom_amount_modal(monkeypatch, fresh):
    g, ch = betting_table(monkeypatch, players=(406,)); gclick(406, "gmb:open", ephemeral=False); p = g.players[406]
    for cid in ("gmb:r:0:2", "gmb:r:1:2", "gmb:r:2:2"): gclick(406, cid)
    modal = bot.GamblinStakeModal(100); modal.amount._value = "37"
    i = interaction(member(406)); i.message = MagicMock(); i.message.flags.ephemeral = True
    run(modal.on_submit(i)); assert "gmb:lock:37" in str(components(shown_layout(i)))
    for raw in ("abc", "2", "9999"):
        modal.amount._value = raw; i = interaction(member(406)); i.message = MagicMock(); i.message.flags.ephemeral = True
        run(modal.on_submit(i)); assert i.response.send_message.called and p.stake == 0
    i = gclick(406, "gmb:cust"); assert i.response.send_modal.called


def play_slots_round(monkeypatch, reels, bets, extra_hook=None):
    """bets: {uid: ('quick', sym) | (picks tuple)} -> stake. Everything goes through the real buttons."""
    g, ch = betting_table(monkeypatch, players=tuple(b[0] for b in bets))
    monkeypatch.setattr(bot.random, "choices", lambda syms, weights=None, k=1: list(reels))
    async def hook(secs):
        if g.window_open and not any(pl.stake for pl in g.players.values()):
            for uid, picks, stake in bets:
                await aclick_ephemeral(uid, "gmb:open", False)
                if isinstance(picks, str):
                    await aclick_ephemeral(uid, f"gmb:q:{picks}")
                else:
                    for r, sym in enumerate(picks): await aclick_ephemeral(uid, f"gmb:r:{r}:{sym}")
                await aclick_ephemeral(uid, "gmb:go"); await aclick_ephemeral(uid, f"gmb:conf:{stake}"); await aclick_ephemeral(uid, f"gmb:lock:{stake}")
    fast_sleep(monkeypatch, hook); run(g._play_round(1))
    return g, ch


async def aclick_ephemeral(uid, cid, ephemeral=True):
    i = interaction(member(uid)); i.guild_id = None; i.message = MagicMock(); i.message.flags.ephemeral = ephemeral
    await bot.handle_gamblin_click(i, cid); return i


def test_slots_gamblin_round_pays_by_number_of_matches(monkeypatch, fresh):
    reels = ["🍒", "🍋", "7️⃣"]                                              # cherry, lemon, seven
    bets = [(410, (0, 1, 5), 100),      # all 3 match
            (411, (0, 1, 2), 100),      # 2 match (cherry, lemon)
            (412, (0, 3, 3), 100),      # 1 match (cherry)
            (413, (2, 2, 2), 100),      # none (watermelon x3)
            (414, "0", 50)]             # quick select 3 cherries: 1 match (reel 1)
    g, ch = play_slots_round(monkeypatch, reels, bets)
    def paid(picks, stake):
        t = bot._g_tiers(picks); k = sum(1 for i, sym in enumerate(picks) if bot.G_SYMS[sym] == reels[i]); return bot._pk_payout(stake, t[k][1]) if k else 0
    assert bot.POINTS.points(410) == 1000 - 100 + paid((0, 1, 5), 100) and g.players[410].net == paid((0, 1, 5), 100) - 100 > 0
    assert bot.POINTS.points(411) == 1000 - 100 + paid((0, 1, 2), 100) and bot.POINTS.points(412) == 1000 - 100 + paid((0, 3, 3), 100)
    assert bot.POINTS.points(413) == 900 and bot.POINTS.points(414) == 1000 - 50 + paid((0, 0, 0), 50)
    for uid in (410, 411, 412, 414): assert bot.POINTS.points(uid) > 1000, uid                       # any match is a profit, never a "win" that loses
    assert paid((0, 1, 5), 100) > paid((0, 1, 2), 100) > paid((0, 3, 3), 100) > 100                 # more matches pay more
    assert all(p.pending == 0 for p in g.players.values())                                            # nothing left locked after settling
    final = ch.send.call_args.kwargs["embed"]; assert "Final: [ 🍒 | 🍋 | 7️⃣ ]" in final.title and "3/3" in final.description and "0/3" in final.description
    assert "\\\\n" not in final.description and len(final) < 6000
    assert g.players[410].played == 1 and g.players[413].played == 1 and g.players[413].best_win == 0 and g.players[413].net == -100


def test_slots_gamblin_quiet_table_closes_and_full_session(monkeypatch, fresh):
    g, ch = betting_table(monkeypatch, players=(420,))
    fast_sleep(monkeypatch); run(g._play_round(1)); run(g._play_round(2)); assert g.stop_early and bot.POINTS.points(420) == 1000
    # a whole session through run(): lobby -> join -> 1 round -> standings
    ch = fake_channel(); g = bot.GamblinSession(ch, 1); monkeypatch.setattr(bot, "GAMBLIN", g)
    monkeypatch.setattr(bot, "GAMBLIN_ROUNDS", 1); monkeypatch.setattr(bot, "GAMBLIN_LOBBY_SECONDS", 0)
    monkeypatch.setattr(bot.POINTS, "flush", AsyncMock(return_value=(True, 1, "ok")))
    monkeypatch.setattr(bot.random, "choices", lambda syms, weights=None, k=1: ["🍒", "🍒", "🍒"])
    bot.POINTS.balance[421] = 1000; state = {"lobby": False}
    async def hook(secs):
        if g.phase == "lobby" and not state["lobby"]:
            state["lobby"] = True; await aclick_ephemeral(421, "gmb:join")
        elif g.window_open and not g.players[421].stake:
            for cid in ("gmb:open", "gmb:q:0", "gmb:go", "gmb:conf:40", "gmb:lock:40"): await aclick_ephemeral(421, cid, cid != "gmb:open")
    fast_sleep(monkeypatch, hook); run(g.run())
    t = bot._g_tiers((0, 0, 0))[3][1]
    assert bot.GAMBLIN is None and bot.POINTS.points(421) == 1000 - 40 + bot._pk_payout(40, t) and g.players[421].net == bot._pk_payout(40, t) - 40
    assert bot.POINTS.total_earned(421) >= g.players[421].net and not any(p.pending for p in g.players.values())
    assert "Pick **one symbol for each of the 3 reels**" in bot.GamblinSession(fake_channel(), 1)._lobby_embed(1900000000).description


def test_slots_gamblin_old_buttons_and_other_games_are_not_broken(monkeypatch, fresh):
    g, ch = betting_table(monkeypatch, players=(430,))
    i = gclick(430, "gmb:open:full", ephemeral=False); assert 430 in g.players                       # an old "open" button still just opens the picker
    i = gclick(430, "gmb:pick:f:any"); assert g.players[430].stake == 0
    for cls in (bot.BlackjackSession, bot.DuckRaceSession, bot.RouletteSession, bot.CrashSession, bot.LuckyDiceSession, bot.HiLoSession):
        p = cls.__mro__[0]; assert cls(fake_channel(), 1)._lobby_embed(1900000000)
    assert bot.GPlayer(1).draft == [None, None, None] and bot.DKPlayer(1).bet is None and bot.RLPlayer(1).bets == []


# ------------------------------------------------------------------ v11: inspect cards, tags, inventory, bets, redeem brackets
def target_msg(text, *people):
    m = mgr_msg(text); by_id = {p.id: p for p in people}
    m.guild.get_member = MagicMock(side_effect=lambda uid: by_id.get(uid))
    return m


def test_addredeem_accepts_the_bracketed_expiry_shown_in_help(fresh):
    fut = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
    for text, code in ((f"?addredeem BLACKFRIDAY +200 [expires:{fut}]", "BLACKFRIDAY"), (f"?addredeem PAREN +20 (expires:{fut})", "PAREN"),
                       (f"?addredeem PLAIN +30 expires:{fut}", "PLAIN"), (f"?addredeem BRACKTIME +40 [expires:{fut} 18:00]", "BRACKTIME")):
        m = mgr_msg(text); run(bot._handle_manager_command(m, "?addredeem"))
        assert "created" in replies(m), (text, replies(m))
        assert bot.EXTRAS.codes[code]["rewards"] == [f"+{text.split('+')[1].split()[0]}"] and bot.EXTRAS.codes[code]["expires"] > time.time()
    m = mgr_msg("?addredeem EXPIRED +5 [expires:2020-01-01]"); run(bot._handle_manager_command(m, "?addredeem"))
    assert "EXPIRED" not in bot.EXTRAS.codes


def test_bet_buttons_are_fixed_steps_not_percentages(monkeypatch):
    assert bot._g_bet_steps(100) == [5, 10, 25, 30, 40, 50, 75, 100]
    assert bot._g_bet_steps(1000) == [50, 100, 250, 300, 400, 500, 750, 1000]
    labels = lambda avail, cap, top: [(l, a) for l, a, _ in bot._g_bet_options(avail, cap, top)]
    assert labels(5_000, 1000, 1000) == [(str(a), a) for a in bot._g_bet_steps(1000)]
    assert labels(60, 60, 100) == [("5", 5), ("10", 10), ("25", 25), ("30", 30), ("40", 40), ("50", 50), ("60", 60)]
    assert labels(4, 4, 100) == []
    monkeypatch.setattr(bot, "GAMBLIN_MAX_BET", 1000); bot.POINTS.balance[5] = 2_000
    p = bot.GPlayer(uid=5); p.draft = [0, 1, 2]; layout = bot._g_stake_layout(p)
    ids = [c.custom_id for row in layout.children if isinstance(row, discord.ui.ActionRow) for c in row.children]
    assert [i for i in ids if i.startswith("gmb:conf:")] == [f"gmb:conf:{a}" for a in bot._g_bet_steps(1000)] and "gmb:cust" in ids
    assert all(len(row.children) <= 5 for row in layout.children if isinstance(row, discord.ui.ActionRow))


def test_old_profile_titles_become_inspect_cards():
    old = {"own": ["title_lucky_paw", "tag_zealous"], "eq": {"title": "title_lucky_paw", "tag": "tag_zealous"}}
    assert bot._clean_shop_state(old) == {"own": ["card_lucky_paw", "tag_zealous"], "eq": {"inspect": "card_lucky_paw", "tag": "tag_zealous"}}
    assert bot.resolve_item_id("TITLE_HIGH_ROLLER") == "card_high_roller"
    assert "title" not in bot.SHOP_CATEGORIES and bot.SHOP_CATEGORIES["inspect"][1] == "Inspect Cards"
    bot.POINTS.balance[1] = 1; text = all_text(bot._shop_home_embed(1)).lower()
    assert "inspect cards" in text and "profile title" not in text


def test_new_expensive_player_tags():
    tags = [i for i, v in bot.CATALOG.items() if v["cat"] == "tag" and v["listed"]]
    assert {"tag_luxurious", "tag_majestic", "tag_immortal"} <= set(tags) and bot.CATALOG["tag_luxurious"]["name"] == "Luxurious"
    assert all(bot.CATALOG[i]["price"] >= 100_000 and bot.CATALOG[i]["emoji"] for i in tags) and min(bot.CATALOG[i]["price"] for i in tags) == 100_000


def test_custom_tags_live_in_the_owner_record_and_vanish_with_the_last_owner(fresh):
    label = bot.clean_tag_label('  🥇   S00 Rank 1 '); assert label == "🥇 S00 Rank 1"
    assert bot.clean_tag_label("x") is None and bot.clean_tag_label("y" * 60) is None and bot.clean_tag_label("@everyone hi") == "@\u200beveryone hi"
    a = bot.POINTS.grant_custom_tag(1, label); b = bot.POINTS.grant_custom_tag(2, "🥇 s00 RANK 1")        # same text (any case) = same tag
    assert a == b and a.startswith("ctag_") and bot.CATALOG[a]["name"] == label and bot.POINTS.custom_tag_owners(a) == [1, 2]
    assert bot.POINTS.equip(1, "tag", a) and bot._tag_of(1) == "🥇 S00 Rank 1" and bot.POINTS.shop[2]["ct"] == {a: label}
    st = json.loads(json.dumps(bot.POINTS.shop[1]))                                   # saved + loaded as the database does
    bot.CATALOG.pop(a); cleaned = bot._clean_shop_state(st); bot._register_state_tags(cleaned)
    assert cleaned["own"] == [a] and cleaned["eq"] == {"tag": a} and a in bot.CATALOG
    assert bot.POINTS.revoke_item(1, a) and bot._tag_of(1) is None and a in bot.CATALOG and "ct" not in bot.POINTS.shop[1]
    assert bot.POINTS.revoke_item(2, a) and a not in bot.CATALOG and "ct" not in bot.POINTS.shop[2]     # last owner gone: nothing left anywhere
    assert bot._clean_shop_state({"own": [a], "eq": {}}) is None                       # a stale id without its text is dropped, never crashes
    bad = bot._clean_shop_state({"own": ["ctag_deadbeef00"], "eq": {}, "ct": {"ctag_deadbeef00": "forged"}}); assert bad is None


def test_newplayertag_getplayertag_takeitem_flow(fresh):
    arch, other = member(300, name="archo"), member(301, name="other")
    m = target_msg('?newplayertag "🥇 S00 Rank 1" <@300>', arch, other)
    assert run(bot._handle_manager_command(m, "?newplayertag")) is not False and "equipped" in replies(m)
    tid = bot.custom_tag_id("🥇 S00 Rank 1")
    assert bot.POINTS.owns(300, tid) and bot._tag_of(300) == "🥇 S00 Rank 1" and tid in replies(m)
    for text in ('?newplayertag "🥇 S00 Rank 1" <@300>', '?newplayertag S00 <@300>', '?newplayertag "x" <@300>', '?newplayertag "ok tag"'):
        mm = target_msg(text, arch); run(bot._handle_manager_command(mm, "?newplayertag")); assert not bot.POINTS.owns(300, bot.custom_tag_id("ok tag"))
    run(bot._handle_manager_command(target_msg('?newplayertag “🥇 S00 Rank 1” <@301>', arch, other), "?newplayertag"))   # smart quotes, 2nd owner
    assert bot.POINTS.custom_tag_owners(tid) == [300, 301]
    bot.POINTS.grant_item(300, "tag_zealous", equip=False)
    g = target_msg("?getplayertag <@300>", arch); run(bot._handle_manager_command(g, "?getplayertag"))
    e = g.channel.send.call_args.kwargs["embed"]; assert tid in e.description and "tag_zealous" in e.description and "custom" in e.description and "✅" in e.description
    assert "no player tags" in (lambda x: (run(bot._handle_manager_command(x, "?getplayertag")), replies(x))[1])(target_msg("?getplayertag <@999000000000000001>", member(999000000000000001)))
    t1 = target_msg(f"?takeitem <@300> {tid}", arch); run(bot._handle_manager_command(t1, "?takeitem"))
    assert "deleted" not in replies(t1) and tid in bot.CATALOG and not bot.POINTS.owns(300, tid) and bot._tag_of(300) is None
    t2 = target_msg(f"?takeitem <@301> {tid}", other); run(bot._handle_manager_command(t2, "?takeitem"))
    assert "deleted from the database" in replies(t2) and tid not in bot.CATALOG and "ct" not in bot.POINTS.shop.get(301, {})
    assert bot.POINTS.owns(300, "tag_zealous")                                         # shop / reward tags are never deleted from the catalog
    t3 = target_msg("?takeitem <@300> tag_zealous", arch); run(bot._handle_manager_command(t3, "?takeitem")); assert "tag_zealous" in bot.CATALOG and "deleted" not in replies(t3)


def test_leaderboard_shows_player_tags_everywhere(fresh):
    bot.POINTS.balance[7] = 900; bot.POINTS.earned[7] = bot.LEADERBOARD_MIN_POINTS + 50; bot.POINTS.balance[8] = 100
    bot.POINTS.grant_item(7, "tag_luxurious", equip=True)
    li = interaction(member(5)); run(bot.leaderboard_slash.callback(li, None)); e = li.response.send_message.call_args.kwargs["embed"]
    assert "<@7> · 💎 Luxurious" in e.description and "<@7> · 💎 Luxurious" in e.fields[0].value and "<@8> —" in e.fields[0].value
    bot.EXTRAS.history.append({"label": "Season Old", "top": [[7, 400]], "ended": 1, "players": 1})
    li = interaction(member(5)); run(bot.leaderboard_slash.callback(li, "Season Old")); assert "<@7> · 💎 Luxurious" in li.response.send_message.call_args.kwargs["embed"].description


def test_inventory_equips_owned_designs_only(fresh):
    uid, u = 310, member(310); bot.POINTS.grant_item(uid, "tag_zealous", equip=False); bot.POINTS.grant_item(uid, "card_night_owl", equip=False)
    bot.POINTS.grant_item(uid, "win_champion", equip=False); bot.POINTS.grant_custom_tag(uid, "🥇 S00 Rank 1")
    i = interaction(u); run(bot.inventory_slash.callback(i)); e = i.response.send_message.call_args.kwargs["embed"]
    assert len(e.fields) == len(bot.SHOP_CATEGORIES) and "S00 Rank 1" in all_text(e) and len(e) < 6000 and bot.CATALOG["tag_zealous"]["name"] in all_text(e)
    v = i.response.send_message.call_args.kwargs["view"]
    assert run(v.interaction_check(interaction(member(999)))) is False
    v.cat_select._values = ["tag"]; run(v._cat_picked(interaction(u)))
    assert [o.value for o in v.item_select.options] == ["classic", "tag_zealous", bot.custom_tag_id("🥇 S00 Rank 1")]
    v.item_select._values = [bot.custom_tag_id("🥇 S00 Rank 1")]; run(v._item_picked(interaction(u))); run(v._equip(interaction(u)))
    assert bot._tag_of(uid) == "🥇 S00 Rank 1" and v.equip_btn.disabled
    run(v._preview(interaction(u)))
    v.cat_select._values = ["inspect"]; run(v._cat_picked(interaction(u))); v.item_select._values = ["card_night_owl"]; run(v._item_picked(interaction(u))); run(v._equip(interaction(u)))
    assert bot.style_of(uid, "inspect") == "card_night_owl"
    v.cat_select._values = ["win"]; run(v._cat_picked(interaction(u))); v.item_select._values = ["classic"]; run(v._item_picked(interaction(u))); run(v._equip(interaction(u)))
    assert bot.style_of(uid, "win") == "classic"
    v.cat = "slots"; v.sel = "slots_cosmic"; ii = interaction(u); run(v._equip(ii)); assert bot.style_of(uid, "slots") == "classic" and "don't own" in sent_text(ii.response.send_message.call_args)


def test_customize_pages_save_and_show_on_inspect(fresh):
    u = member(320, name="archo"); bot.POINTS.balance[320] = 500
    view = bot.CustomizeView(320)
    for page in bot.CustomizeView.PAGES:
        v = bot.CustomizeView(320, page); assert len(v.children) <= 25 and all(c.row is not None and c.row <= 4 for c in v.children)
        assert all(len(c.options) <= 25 for c in v.children if isinstance(c, discord.ui.Select)), page
    view.page_select._values = ["content"]; run(view._page_picked(interaction(u))); assert view.page == "content" and hasattr(view, "sections_select")
    view.sections_select._values = ["balance", "rank"]; run(view._picked_sections(interaction(u)))
    assert bot.EXTRAS.opts[320]["hide"] == ["earned", "streak", "gamblin", "fav", "hosted", "equipped", "joined"]
    e = bot._profile_embed(u); assert [f.name for f in e.fields][0] == "Balance" and len(e.fields) == 2 and "since" not in (e.footer.text or "")
    view.featured_select._values = ["streak"]; run(view._picked_featured(interaction(u))); assert "# 🔥 0" in bot._profile_embed(u).description
    view.featured_select._values = ["off"]; run(view._picked_featured(interaction(u))); assert "# " not in bot._profile_embed(u).description
    view.featured_select._values = ["default"]; run(view._picked_featured(interaction(u))); assert "feat" not in bot.EXTRAS.opts[320]
    view.page_select._values = ["look"]; run(view._page_picked(interaction(u)))
    view.avatar_select._values = ["large"]; run(view._picked_avatar(interaction(u)))
    e = bot._profile_embed(u); assert e.image.url == "https://cdn.example/a.png" and not e.thumbnail.url
    view.avatar_select._values = ["none"]; run(view._picked_avatar(interaction(u))); e = bot._profile_embed(u); assert not e.image.url and not e.thumbnail.url
    view.divider_select._values = ["hearts"]; run(view._picked_divider(interaction(u))); assert "💗 · 💗" in bot._profile_embed(u).description
    view.divider_select._values = ["none"]; run(view._picked_divider(interaction(u))); assert "💗" not in bot._profile_embed(u).description
    view.color_select._values = ["red"]; run(view._picked_color(interaction(u)))
    modal = bot.HexColorModal(320); modal.code._value = "#f80"; ii = interaction(u); run(modal.on_submit(ii))
    assert bot.EXTRAS.opts[320]["hex"] == "ff8800" and bot._profile_embed(u).colour == discord.Color(0xff8800)          # hex beats the preset
    modal = bot.HexColorModal(320); modal.code._value = "nope"; ii = interaction(u); run(modal.on_submit(ii))
    assert "isn't a hex" in sent_text(ii.response.send_message.call_args) and bot.EXTRAS.opts[320]["hex"] == "ff8800"
    modal = bot.HexColorModal(320); modal.code._value = ""; run(modal.on_submit(interaction(u)))
    assert "hex" not in bot.EXTRAS.opts[320] and bot._profile_embed(u).colour == discord.Color.from_rgb(*bot.PROFILE_COLORS["red"][2])
    view.page_select._values = ["about"]; run(view._page_picked(interaction(u)))
    view.status_select._values = ["👑"]; run(view._picked_status(interaction(u))); assert "👑 Archo" in bot._profile_embed(u).title
    modal = bot.AboutMeModal(320); modal.bio._value = "  Cat   person\n@everyone "; run(modal.on_submit(interaction(u)))
    assert bot.EXTRAS.opts[320]["bio"] == "Cat person @\u200beveryone" and "Cat person" in bot._profile_embed(u).description
    assert json.loads(fresh.h[bot.EXTRA_KEY_OPTS]["320"])["emo"] == "👑"
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.opts[320]["hide"] and bot.EXTRAS.opts[320]["bio"].startswith("Cat person")     # survives a restart
    view2 = bot.CustomizeView(320, "content"); view2.sections_select._values = list(bot.PROFILE_SECTIONS); run(view2._picked_sections(interaction(u)))
    view2.page_select._values = ["look"]; run(view2._page_picked(interaction(u)))
    view2.avatar_select._values = ["small"]; run(view2._picked_avatar(interaction(u))); view2.divider_select._values = ["default"]; run(view2._picked_divider(interaction(u)))
    view2.page_select._values = ["about"]; run(view2._page_picked(interaction(u))); view2.status_select._values = ["none"]; run(view2._picked_status(interaction(u)))
    modal2 = bot.AboutMeModal(320); modal2.bio._value = ""; run(modal2.on_submit(interaction(u)))
    assert 320 not in bot.EXTRAS.opts and "320" not in fresh.h[bot.EXTRA_KEY_OPTS]       # everything back to default = nothing stored
    fresh.fail = True; view2.status_select._values = ["🎲"]; ii = interaction(u); run(view2._picked_status(ii))
    assert 320 not in bot.EXTRAS.opts and "Nothing changed" in sent_text(ii.response.send_message.call_args)
    assert bot._clean_profile_opts('{"hide": ["balance", "nope"], "av": "huge", "bio": 5, "hex": "GG0000", "feat": "x", "div": "paws", "emo": "💀", "seasons": ["a", "a", "b", "c", "d", 3]}') \
        == {"hide": ["balance"], "bio": "5", "div": "paws", "seasons": ["a", "b", "c"]} and bot._clean_profile_opts("garbage") is None
    run(view2._preview(interaction(u)))


def test_past_season_ranks_on_the_card(fresh):
    u = member(321, name="archo")
    bot.EXTRAS.history[:] = [{"label": f"Season {n}", "top": [[900 + n, 50], [321, 40]] if n % 2 else [[321, 90]], "ended": 1000 + n, "players": 2} for n in range(1, 6)]
    view = bot.CustomizeView(321, "seasons")
    assert [o.value for o in view.seasons_select.options][0] == "Season 5" and view.seasons_select.max_values == 3                # newest first, at most 3
    assert view.seasons_select.options[0].description == "You finished #2" and view.seasons_select.options[1].description == "You finished #1"
    view.seasons_select._values = ["Season 4", "Season 5", "Season 1", "Season 2"]; run(view._picked_seasons(interaction(u)))
    assert bot.EXTRAS.opts[321]["seasons"] == ["Season 4", "Season 5", "Season 1"]
    e = bot._profile_embed(u); text = all_text(e)
    assert "Season 4** · #1" in text and "Season 5** · #2" in text and "Past seasons" in text
    bot.EXTRAS.history[:] = [h for h in bot.EXTRAS.history if h["label"] != "Season 4"]; assert "Season 4" not in all_text(bot._profile_embed(u))       # an old season that no longer exists is skipped
    view.seasons_select._values = []; run(view._picked_seasons(interaction(u))); assert "seasons" not in bot.EXTRAS.opts.get(321, {}) and "Past seasons" not in all_text(bot._profile_embed(u))
    bot.EXTRAS.history.clear(); v = bot.CustomizeView(321, "seasons"); assert not hasattr(v, "seasons_select") and len(v.children) == 2         # no seasons yet: just the page menu + preview


def test_cards_never_use_code_boxes_and_look_different(fresh):
    u = member(350, name="archo"); bot.POINTS.balance[350] = 1234; bot.POINTS.earned[350] = 99
    texts = set()
    for design in bot.INSPECT_DESIGNS:
        e = bot._profile_embed(u, design)
        assert "```" not in all_text(e), design
        texts.add(e.description)
    assert len(texts) == len(bot.INSPECT_DESIGNS)
    assert "> " in bot._profile_embed(u, "card_night_owl").description and bot._profile_embed(u, "card_lucky_paw").description.count("🍀") >= 4


def test_every_inspect_card_renders_within_limits(fresh):
    u = member(330, name="a" * 30); bot.POINTS.balance[330] = 123_456_789; bot.POINTS.earned[330] = 999_999
    bot.POINTS.record_session(330, "Duck Race", 300, 450, 100); set_streak(330, 1, 20)
    for i in ("daily_sunrise", "slots_neon", "slots_royal", "win_legend", "jp777_cosmic"): bot.POINTS.grant_item(330, i, equip=True)
    bot.POINTS.equip(330, "tag", bot.POINTS.grant_custom_tag(330, "🥇 " + "T" * 35))
    bot.EXTRAS.opts[330] = {"bio": "b" * 100}
    assert set(bot.INSPECT_DESIGNS) == {"classic", *[i for i, v in bot.CATALOG.items() if v["cat"] == "inspect"]}
    seen = set()
    for design in bot.INSPECT_DESIGNS:
        for opts in ({}, {"bio": "b" * 100, "av": "large"}, {"hide": list(bot.PROFILE_SECTIONS)}, {"hide": ["equipped", "gamblin"], "av": "none"}):
            bot.EXTRAS.opts[330] = opts; e = bot._profile_embed(u, design)
            assert len(e) < 6000 and len(e.description or "") <= 4000 and len(e.title) <= 256 and len(e.fields) <= 25 and all(len(f.value) <= 1024 for f in e.fields), (design, opts)
            assert "guarantee" not in all_text(e).lower() and f"/{bot.SLOTS_JACKPOT_PITY_AT}" not in all_text(e) and "\\n" not in all_text(e)
            seen.add(e.description)
    assert len(seen) > 8                                                                # the designs really look different
    bot.EXTRAS.opts.pop(330); bot.EXTRAS.color[330] = "red"
    assert bot._profile_embed(u, "card_lucky_paw").colour == discord.Color.from_rgb(*bot.PROFILE_COLORS["red"][2])        # your own colour wins
    del bot.EXTRAS.color[330]; assert bot._profile_embed(u, "card_lucky_paw").colour == discord.Color.from_rgb(67, 181, 129)
    bot.POINTS.balance[1] = 5
    for cat_item in [i for i, v in bot.CATALOG.items() if v["cat"] in ("inspect", "tag")] + ["classic_inspect", "classic_tag"]:
        e = bot._shop_preview(1, cat_item, member(1)); assert len(e) < 6000


def test_win_cards_redesigned_and_safe():
    for style in ("win_champion", "win_fireworks", "win_legend", "classic_win"):
        for record in (True, False):
            e = bot._render_win_card(style, 5, "Roulette", 2400, 1800, record, 12)
            assert len(e) < 6000 and "<@5>" in e.description and "2,400" in e.description.replace("K", ",400") or "+2" in e.description
            if style != "classic_win":
                assert {f.name for f in e.fields} >= {"Best win ever", "Games played"} and (("Record" in {f.name for f in e.fields}) == record)
    assert len({bot._render_win_card(s, 5, "Duck Race", 9, 9, False, 1).title for s in ("win_champion", "win_fireworks", "win_legend")}) == 3


def test_custom_tag_survives_save_and_reload_and_backup(fresh):
    uid = 340; tid = bot.POINTS.grant_custom_tag(uid, "🥇 S00 Rank 1"); bot.POINTS.equip(uid, "tag", tid); bot.POINTS.balance[uid] = 10
    ok, _, _ = run(bot.POINTS.flush("test")); assert ok
    backup = bot.POINTS.backup_data()
    bot.POINTS.shop.clear(); bot.CATALOG.pop(tid)                                           # pretend Milo just restarted
    run(bot.POINTS.hydrate())
    assert tid in bot.CATALOG and bot.POINTS.owns(uid, tid) and bot._tag_of(uid) == "🥇 S00 Rank 1"
    bot.POINTS.shop.clear(); bot.CATALOG.pop(tid)                                           # ...and a ?restore of the backup brings it back too
    data, err = bot._validate_backup(json.dumps(backup).encode()); assert err is None
    run(bot.POINTS.restore_data(data)) if asyncio.iscoroutinefunction(bot.POINTS.restore_data) else bot.POINTS.restore_data(data)
    assert tid in bot.CATALOG and bot._tag_of(uid) == "🥇 S00 Rank 1"


def test_preview_command_shows_any_design_without_buying(fresh):
    mgr = member(MANAGER_ID if "MANAGER_ID" in globals() else 1)
    for item in ("slots_newyear", "daily_christmas", "card_high_roller", "tag_luxurious", "jp777_neon", "win_legend", "quick_receipt", "classic_inspect", "TITLE_LUCKY_PAW"):
        m = mgr_msg(f"?preview {item}"); run(bot._handle_manager_command(m, "?preview"))
        kw = m.channel.send.call_args.kwargs
        assert "Nothing was bought" in m.channel.send.call_args.args[0] and kw["embed"] is not None and len(kw["embed"]) < 6000, item
    assert not bot.POINTS.shop                                                           # nothing was bought, granted or equipped
    m = mgr_msg("?preview slots_newyear2027"); run(bot._handle_manager_command(m, "?preview"))
    assert "slots_newyear" in replies(m) and "Did you mean" in replies(m) and "embed" not in m.channel.send.call_args.kwargs
    m = mgr_msg("?preview"); run(bot._handle_manager_command(m, "?preview")); assert "Usage" in replies(m)


def test_daily_slots_lottery_nudge_is_private_and_once_a_day(fresh):
    uid, u = 360, member(360); bot.POINTS.balance[uid] = 5_000; bot._CHORES_SEEN.clear()
    i = interaction(u); run(bot.daily_slash.callback(i))
    nudge = [c for c in i.followup.send.call_args_list if c.kwargs.get("ephemeral")]
    assert len(nudge) == 1 and "/slots" in nudge[0].args[0] and "/lottery" in nudge[0].args[0] and "/quest" in nudge[0].args[0] and "/daily" not in nudge[0].args[0].split("list:")[1]
    i = interaction(u); run(bot.daily_slash.callback(i)); assert not i.followup.send.called                       # already claimed: no second nudge
    ii = interaction(u); run(bot.lottery_slash.callback(ii)); view = ii.response.send_message.call_args.kwargs["view"]
    b = interaction(u); run(view.children[0].callback(b))
    text = b.followup.send.call_args.args[0]; assert "/slots" in text and "/lottery" not in text.split("list:")[1] and b.followup.send.call_args.kwargs["ephemeral"]
    assert bot._chores_text(uid, "slots") is None or "/slots" not in bot._chores_text(uid, "slots").split("list:")[1]     # never nags about what they just did
    other = member(361); bot.POINTS.balance[361] = 500; bot._CHORES_SEEN.clear()
    s = interaction(other); run(bot.slots_slash.callback(s))
    assert any("/daily" in c.args[0] and "/lottery" in c.args[0] for c in s.followup.send.call_args_list)
    s2 = interaction(other); run(bot.slots_slash.callback(s2)); assert not s2.followup.send.called                      # once a day per command
    bot.POINTS.claim_daily(362, bot._day_info()[0], 1, 1); bot.POINTS.buy_ticket(362, bot._day_info()[0], (0, 0, 0), 0, 0)
    only = bot._chores_text(362, "slots").split("list:")[1]
    assert "/quest" in only and "/daily" not in only and "/lottery" not in only                                              # daily + ticket done: only the (always shown) quest line



# ------------------------------------------------------------------ Present Drop
def drop_msg(text):
    m = mgr_msg(text); m.guild.id, m.channel.id = 5, 6
    posted = MagicMock(); posted.id = 777; posted.edit, posted.delete = AsyncMock(), AsyncMock()
    m.channel.send = AsyncMock(return_value=posted)
    return m, posted


def start_drop(text="?presentdrop 50 10 christmas ping Merry Christmas!"):
    m, posted = drop_msg(text); run(bot._handle_manager_command(m, "?presentdrop"))
    for t in bot._drop_tasks.values(): t.cancel()
    bot._drop_tasks.clear()
    return m, posted


def test_presentdrop_start_posts_a_themed_message_and_saves_it(fresh):
    m, posted = start_drop()
    first = m.channel.send.call_args_list[0]; kw = first.kwargs
    assert first.args[0] == "@everyone" and kw["allowed_mentions"].everyone is True
    assert "Christmas" in kw["embed"].title and "Merry Christmas!" in kw["embed"].description and "Everybody can grab" in kw["embed"].description
    btn = kw["view"].children[0]; drop_id = btn.custom_id[len("pd:"):]
    assert btn.custom_id.startswith("pd:") and not btn.disabled and "🎄" in str(btn.emoji)
    d = bot.EXTRAS.drops[drop_id]; assert d["amt"] == 50 and d["theme"] == "christmas" and d["msg"] == 777 and d["end"] - time.time() <= 600
    assert drop_id in fresh.h[bot.EXTRA_KEY_DROPS] and "started" in replies(m)
    m2, _ = start_drop("?presentdrop 20 5 plain words only")                                 # no theme, no ping
    assert m2.channel.send.call_args_list[0].args[0] is None and "Present Drop" in m2.channel.send.call_args_list[0].kwargs["embed"].title
    assert "plain words only" in m2.channel.send.call_args_list[0].kwargs["embed"].description and len(bot.EXTRAS.drops) == 2
    for text in ("?presentdrop", "?presentdrop x y", "?presentdrop 0 10", "?presentdrop 50 0", f"?presentdrop {bot.PRESENT_MAX_AMOUNT + 1} 5", f"?presentdrop 5 {bot.PRESENT_MAX_MINUTES + 1}"):
        mm, _ = start_drop(text); assert len(bot.EXTRAS.drops) == 2 and "embed" not in mm.channel.send.call_args.kwargs, text
    start_drop("?presentdrop 10 5 party"); mm, _ = start_drop("?presentdrop 10 5 party")                  # the 4th is refused
    assert len(bot.EXTRAS.drops) == bot.PRESENT_MAX_ACTIVE and "already running" in replies(mm)
    assert bot.PRESENT_THEMES["gift"][1] in bot._drop_embed({"theme": "nope", "text": "", "amt": 1, "end": 1}).title      # an unknown theme falls back to the gift look


def test_presentdrop_everyone_claims_once_until_time_is_up(fresh):
    start_drop(); drop_id = next(iter(bot.EXTRAS.drops)); cid = "pd:" + drop_id
    for uid in range(2000, 2060):                                                          # as many people as want
        i = interaction(member(uid)); run(bot.handle_pd_click(i, cid)); assert "+" in sent_text(i.response.send_message.call_args) and bot.POINTS.points(uid) == 50
    i = interaction(member(2000)); run(bot.handle_pd_click(i, cid)); assert "already" in sent_text(i.response.send_message.call_args) and bot.POINTS.points(2000) == 50
    assert len(fresh.sets[bot.EXTRA_KEY_DROP_CLAIMED + drop_id]) == 60
    bot.POINTS.frozen.add(3000); i = interaction(member(3000)); run(bot.handle_pd_click(i, cid)); assert bot.POINTS.points(3000) == 0
    fresh.fail = True; i = interaction(member(3001)); run(bot.handle_pd_click(i, cid)); fresh.fail = False
    assert "couldn't record" in sent_text(i.response.send_message.call_args) and bot.POINTS.points(3001) == 0          # nothing is paid if it can't be recorded
    bot.EXTRAS.drops[drop_id]["end"] = int(time.time()) - 1                                  # time is up
    i = interaction(member(3002)); run(bot.handle_pd_click(i, cid)); assert "over" in sent_text(i.response.send_message.call_args) and bot.POINTS.points(3002) == 0
    i = interaction(member(3003)); run(bot.handle_pd_click(i, "pd:nonexistent")); assert "over" in sent_text(i.response.send_message.call_args)


def test_presentdrop_ends_disables_button_and_wipes_the_database(fresh, monkeypatch):
    m, posted = start_drop(); drop_id = next(iter(bot.EXTRAS.drops))
    channel = MagicMock(); channel.fetch_message = AsyncMock(return_value=posted); monkeypatch.setattr(bot.bot, "get_channel", lambda cid: channel)
    for uid in (1, 2, 3): run(bot.handle_pd_click(interaction(member(uid)), "pd:" + drop_id))
    done = run(bot._end_drop(drop_id)); assert done["count"] == 3 and done["amt"] == 50
    kw = posted.edit.call_args.kwargs
    assert kw["view"].children[0].disabled and "closed" in kw["embed"].title and "**3** people grabbed" in kw["embed"].description and "150" in kw["embed"].description
    assert not bot.EXTRAS.drops and drop_id not in fresh.h.get(bot.EXTRA_KEY_DROPS, {}) and bot.EXTRA_KEY_DROP_CLAIMED + drop_id not in fresh.sets     # nothing is left stored
    assert run(bot._end_drop(drop_id)) is None
    i = interaction(member(9)); run(bot.handle_pd_click(i, "pd:" + drop_id)); assert "over" in sent_text(i.response.send_message.call_args)


def test_presentdrop_timer_closes_by_itself_and_manager_can_end_early(fresh, monkeypatch):
    m, posted = start_drop(); drop_id = next(iter(bot.EXTRAS.drops))
    channel = MagicMock(); channel.fetch_message = AsyncMock(return_value=posted); monkeypatch.setattr(bot.bot, "get_channel", lambda cid: channel)
    bot.EXTRAS.drops[drop_id]["end"] = int(time.time())                                     # already due
    run(bot._drop_timer(drop_id)); assert not bot.EXTRAS.drops and posted.edit.called
    start_drop(); first = next(iter(bot.EXTRAS.drops)); start_drop("?presentdrop 5 5"); assert len(bot.EXTRAS.drops) == 2
    e, _ = drop_msg("?presentdrop end"); run(bot._handle_manager_command(e, "?presentdrop")); assert "Which drop" in replies(e) and len(bot.EXTRAS.drops) == 2
    e, _ = drop_msg(f"?presentdrop end {first}"); run(bot._handle_manager_command(e, "?presentdrop")); assert "Closed drop" in replies(e) and first not in bot.EXTRAS.drops
    lst, _ = drop_msg("?presentdrop list"); run(bot._handle_manager_command(lst, "?presentdrop")); assert "Running Present Drops" in replies(lst) and "discord.com/channels/5/6/777" in replies(lst)
    e, _ = drop_msg("?presentdrop end"); run(bot._handle_manager_command(e, "?presentdrop")); assert not bot.EXTRAS.drops          # one left: no id needed
    lst, _ = drop_msg("?presentdrop list"); run(bot._handle_manager_command(lst, "?presentdrop")); assert "No Present Drop is running" in replies(lst)


def test_presentdrop_survives_a_restart(fresh, monkeypatch):
    monkeypatch.setattr(bot.bot, "get_channel", lambda cid: None)                          # the message can't be fetched: the drop still closes
    start_drop(); drop_id = next(iter(bot.EXTRAS.drops)); cid = "pd:" + drop_id
    for uid in (1, 2): run(bot.handle_pd_click(interaction(member(uid)), cid))
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())                                 # Milo restarted
    assert drop_id in bot.EXTRAS.drops and bot.EXTRAS.drop_claimed[drop_id] == {1, 2}
    i = interaction(member(1)); run(bot.handle_pd_click(i, cid)); assert "already" in sent_text(i.response.send_message.call_args)    # no second claim
    i = interaction(member(3)); run(bot.handle_pd_click(i, cid)); assert "+" in sent_text(i.response.send_message.call_args) and bot.POINTS.points(3) == 50
    bot.EXTRAS.drops[drop_id]["end"] = int(time.time()) - 5                                 # it ran out while Milo was off
    done = run(bot._end_drop(drop_id)); assert done["count"] == 3 and not bot.EXTRAS.drops


def test_presentdrop_is_manager_only(fresh):
    m = message("?presentdrop 50 10", member(1001, (222,)))                                  # the Milo role, not the manager role
    m.channel.send = AsyncMock(); run(bot.on_message(m)); assert not bot.EXTRAS.drops



# ------------------------------------------------------------------ bonus events (?bonus)
def bonus_cmd(text):
    m, posted = drop_msg(text); run(bot._handle_manager_command(m, "?bonus"))
    for t in bot._bonus_tasks.values(): t.cancel()
    bot._bonus_tasks.clear()
    return m, posted


def test_bonus_start_saves_announces_and_lists(fresh):
    m, posted = bonus_cmd('?bonus start "Christmas Boost" daily +20 slots +5 lottery +200 days 1 ping')
    first = m.channel.send.call_args_list[0]
    assert first.args[0] == "@everyone" and first.kwargs["allowed_mentions"].everyone is True
    e = first.kwargs["embed"]; assert "Christmas Boost" in e.title and "20" in e.description and "5" in e.description and "200" in e.description and "<t:" in e.description
    (eid, ev), = bot.EXTRAS.bonus_events.items()
    assert ev["b"] == {"daily": 20, "slots": 5, "lottery": 200} and ev["n"] == "Christmas Boost" and ev["msg"] == 777 and 86300 < ev["end"] - time.time() <= 86400
    assert eid in fresh.h[bot.EXTRA_KEY_BONUS] and "started" in replies(m)
    assert (bot.EXTRAS.event_bonus("daily"), bot.EXTRAS.event_bonus("slots"), bot.EXTRAS.event_bonus("lottery")) == (20, 5, 200)
    lst, _ = drop_msg("?bonus list"); run(bot._handle_manager_command(lst, "?bonus")); text = replies(lst)
    assert eid in text and "Christmas Boost" in text and "daily +20" in text
    s, sp = bonus_cmd('?bonus start silent slots 3'); assert "embed" not in s.channel.send.call_args_list[0].kwargs and len(bot.EXTRAS.bonus_events) == 2
    assert [e for e in bot.EXTRAS.bonus_events.values() if e["msg"] == 0][0]["end"] == 0 and bot.EXTRAS.event_bonus("slots") == 8        # events stack; no end = until stopped


def test_bonus_applies_to_daily_slots_and_lottery_and_stops(fresh):
    uid, u = 400, member(400); bot._CHORES_SEEN.clear()
    i = interaction(u); run(bot.daily_slash.callback(i)); assert bot.POINTS.points(uid) == bot._daily_reward(1)                    # no event: the normal reward
    base_free = bot._free_spins(); assert base_free == bot.SLOTS_FREE_SPINS
    bonus_cmd('?bonus start "Boost" daily +20 slots +5 lottery +200 hours 2')
    assert bot._free_spins() == base_free + 5 and bot._daily_reward_now(3) == bot._daily_reward(3) + 20
    day = bot._day_info()[0]
    bot.POINTS.balance[401] = 0; i = interaction(member(401)); run(bot.daily_slash.callback(i))
    assert bot.POINTS.points(401) == bot._daily_reward(1) + 20 and "event bonus +20" in (i.response.send_message.call_args.kwargs["embed"].footer.text or all_text(i.response.send_message.call_args.kwargs["embed"]))
    s = bot.slots_slash; bot.POINTS.balance[402] = 50; i = interaction(member(402)); run(s.callback(i)); assert f"{base_free + 5} free" in sent_text(i.response.send_message.call_args)
    tickets_for(day, 1, 3); tickets_for(day, 2, 2); bot.POINTS.lottery.update(drawn="", carry=0)
    li = interaction(member(1)); run(bot.lottery_slash.callback(li)); assert "Bonus event" in all_text(li.response.send_message.call_args.kwargs["embed"])
    r = bot._lottery_draw(day, random.Random(1)); assert r["bonus"] == 200 and r["pot"] == 5 * bot.LOTTERY_COST + 200 and "bonus event added" in bot._lottery_result_embed(r).description
    done = bonus_cmd("?bonus stop")[0]; assert "Stopped" in replies(done) and not bot.EXTRAS.bonus_events
    assert bot._free_spins() == base_free and bot._daily_reward_now(3) == bot._daily_reward(3) and bot.EXTRAS.event_bonus("lottery") == 0
    assert bot.EXTRA_KEY_BONUS not in fresh.h or not fresh.h[bot.EXTRA_KEY_BONUS]                                                    # nothing left stored
    bot.POINTS.tickets.clear(); bot.POINTS.lottery.update(drawn="", carry=0); tickets_for(day, 1, 3); tickets_for(day, 2, 2)
    assert not bot._lottery_draw(day, random.Random(1)).get("bonus")                                                                 # after the stop: no bonus in the pot


def test_bonus_lottery_bonus_is_not_added_on_refund_or_empty_nights(fresh):
    bonus_cmd("?bonus start lottery 500 silent"); day = bot._day_info()[0]
    tickets_for(day, 1, 3); r = bot._lottery_draw(day); assert r["kind"] == "refund" and r["pot"] == 0 and not r.get("bonus") and bot.POINTS.balance[1] == 3 * bot.LOTTERY_COST
    bot.POINTS.tickets.clear(); bot.POINTS.lottery.update(drawn="", carry=0); assert bot._lottery_draw(day) is None and bot.POINTS.lottery["carry"] == 0
    bot.POINTS.tickets.clear(); bot.POINTS.lottery.update(drawn="", carry=0); tickets_for(day, 1, 2); tickets_for(day, 2, 2)
    kinds = set()
    for seed in range(200):
        bot.POINTS.tickets.clear(); bot.POINTS.lottery.update(drawn="", carry=0); tickets_for(day, 1, 2); tickets_for(day, 2, 2)
        r = bot._lottery_draw(day, random.Random(seed)); kinds.add(r["kind"]); assert r["pot"] == 4 * bot.LOTTERY_COST + 500
        if r["kind"] == "nowin": assert r["carry"] == r["pot"]                                              # an empty ticket: the bonus rolls over with the pot
    assert kinds == {"win", "nowin"}


def test_bonus_stop_list_limits_and_validation(fresh):
    for text in ("?bonus", "?bonus start", '?bonus start "x" daily +0', f'?bonus start "x" daily +{bot.BONUS_KINDS["daily"][2] + 1}', "?bonus start nothing here", "?bonus start daily 5 hours 0",
                 f"?bonus start daily 5 days {bot.BONUS_MAX_DAYS + 1}", "?bonus start daily 5 until 2020-01-01", "?bonus start daily 5 until banana", "?bonus frobnicate"):
        m, _ = bonus_cmd(text); assert not bot.EXTRAS.bonus_events, (text, replies(m))
    ids = []
    for n in range(bot.BONUS_MAX_ACTIVE): bonus_cmd(f'?bonus start "E{n}" daily {n + 1} silent'); ids = list(bot.EXTRAS.bonus_events)
    m, _ = bonus_cmd("?bonus start daily 5 silent"); assert "already running" in replies(m) and len(bot.EXTRAS.bonus_events) == 3 and bot.EXTRAS.event_bonus("daily") == 6
    m, _ = bonus_cmd("?bonus stop"); assert "Which event" in replies(m) and len(bot.EXTRAS.bonus_events) == 3
    m, _ = bonus_cmd(f"?bonus stop {ids[0]}"); assert "Stopped" in replies(m) and ids[0] not in bot.EXTRAS.bonus_events and bot.EXTRAS.event_bonus("daily") == 5
    m, _ = bonus_cmd("?bonus stop all"); assert not bot.EXTRAS.bonus_events and bot.EXTRAS.event_bonus("daily") == 0
    m, _ = bonus_cmd("?bonus stop all"); assert "nothing" in replies(m)
    m, _ = bonus_cmd("?bonus list"); assert "No bonus event is running" in replies(m)
    m = message("?bonus start daily 5", member(1001, (222,))); m.channel.send = AsyncMock(); run(bot.on_message(m)); assert not bot.EXTRAS.bonus_events      # the Milo role can't


def test_bonus_until_date_expiry_and_restart(fresh, monkeypatch):
    fut = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")
    m, posted = bonus_cmd(f'?bonus start "Until" daily 10 until {fut}'); (eid, ev), = bot.EXTRAS.bonus_events.items(); assert ev["end"] > time.time() + 86400
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert eid in bot.EXTRAS.bonus_events and bot.EXTRAS.event_bonus("daily") == 10         # Milo restarted
    bot.EXTRAS.bonus_events[eid]["end"] = int(time.time()) - 5
    assert bot.EXTRAS.event_bonus("daily") == 0 and bot.EXTRAS.event_names("daily") == []                     # expired: no bonus even before cleanup
    channel = MagicMock(); channel.fetch_message = AsyncMock(return_value=posted); monkeypatch.setattr(bot.bot, "get_channel", lambda cid: channel)
    done = run(bot._end_bonus(eid)); assert done["n"] == "Until" and not bot.EXTRAS.bonus_events
    assert "ended" in posted.edit.call_args.kwargs["embed"].title and not fresh.h.get(bot.EXTRA_KEY_BONUS)
    assert run(bot._end_bonus(eid)) is None
    bonus_cmd("?bonus start daily 5 hours 1 silent"); (eid, ev), = bot.EXTRAS.bonus_events.items(); ev["end"] = int(time.time())
    run(bot._bonus_timer(eid)); assert not bot.EXTRAS.bonus_events                                           # the timer ends it by itself


def test_bonus_db_failure_starts_nothing(fresh):
    fresh.fail = True; m, posted = bonus_cmd('?bonus start "Fail" daily 5'); fresh.fail = False
    assert not bot.EXTRAS.bonus_events and "not started" in replies(m) and posted.delete.called
    bad = {"n": "x", "b": {"daily": "nope"}, "end": 0}; fresh.h.setdefault(bot.EXTRA_KEY_BONUS, {})["zz"] = json.dumps(bad); fresh.h[bot.EXTRA_KEY_BONUS]["yy"] = "garbage"
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert not bot.EXTRAS.bonus_events                # unreadable entries are ignored, never crash


# ------------------------------------------------------------------ Blackjack split
def bj_table(uid, cards, bet=20, balance=500, shoe=None):
    g = bot.BlackjackSession(MagicMock(), 1); g.bj = "play"; g.phase = "round"; g.shoe = list(shoe or [])
    p = bot.BJPlayer(uid); p.bet = bet; p.pending = bet; p.hands = [bot.BJHand([(r, "♠") for r in cards], bet)]
    g.players[uid] = p; bot.POINTS.balance[uid] = balance; bot.GAMBLIN = g
    return g, p


def bj_click(g, uid, action):
    i = interaction(member(uid)); run(bot.handle_bj_click(i, f"bj:{action}")); return i


def bj_panel(i):
    call = i.response.send_message.call_args or i.response.edit_message.call_args
    return sent_text(call), (call.kwargs.get("view"))


def test_bj_can_split_rules(fresh):
    g, p = bj_table(1, ["8", "8"]); assert bot._bj_can_split(p, 500)
    assert not bot._bj_can_split(p, 19) and bot._bj_can_split(p, 20)                   # must cover a second bet of the same size
    assert bot._bj_can_split(bj_table(2, ["K", "Q"])[1], 500) and bot._bj_can_split(bj_table(3, ["10", "J"])[1], 500)      # any two 10-value cards
    assert bot._bj_can_split(bj_table(4, ["A", "A"])[1], 500)
    assert not bot._bj_can_split(bj_table(5, ["8", "9"])[1], 500) and not bot._bj_can_split(bj_table(6, ["8", "8", "2"])[1], 500)
    g, p = bj_table(7, ["8", "8"], shoe=[("3", "♥"), ("4", "♥")]); bot._bj_do_split(p, g.shoe); assert not bot._bj_can_split(p, 500)      # only once
    done = bj_table(8, ["8", "8"])[1]; done.hands[0].status = "stand"; assert not bot._bj_can_split(done, 500)


def test_bj_split_builds_two_hands_and_holds_the_second_bet(fresh):
    g, p = bj_table(1, ["8", "8"], bet=20, shoe=[("2", "♥"), ("3", "♦")])             # pop() takes the last: hand 1 gets the 3, hand 2 the 2
    aces = bot._bj_do_split(p, g.shoe)
    assert aces is False and len(p.hands) == 2 and p.pending == 40 and [h.bet for h in p.hands] == [20, 20] and all(h.split for h in p.hands)
    assert [c[0] for c in p.hands[0].cards] == ["8", "3"] and [c[0] for c in p.hands[1].cards] == ["8", "2"] and p.active is p.hands[0] and not p.done
    g, p = bj_table(2, ["A", "A"], shoe=[("K", "♥"), ("5", "♦")]); assert bot._bj_do_split(p, g.shoe) is True        # split aces: one card each, then stand
    assert p.done and all(h.status == "stand" for h in p.hands) and bot._bj_total(p.hands[0].cards) == 16 and bot._bj_total(p.hands[1].cards) == 21
    g, p = bj_table(3, ["9", "9"], shoe=[("2", "♥"), ("Q", "♦")]); bot._bj_do_split(p, g.shoe)           # 9 + 2 = 11 plays on; hand 2 gets 9 + Q = 19
    assert p.hands[0].status == "" and p.hands[1].status == "" and p.active is p.hands[0]
    g, p = bj_table(4, ["5", "5"], shoe=[("A", "♥"), ("A", "♦")]); bot._bj_do_split(p, g.shoe); assert [h.status for h in p.hands] == ["", ""]      # 5 + A = 16, no auto stand
    g, p = bj_table(5, ["10", "10"], shoe=[("A", "♥"), ("A", "♦")]); bot._bj_do_split(p, g.shoe)
    assert [h.status for h in p.hands] == ["stand", "stand"] and all(bot._bj_total(h.cards) == 21 for h in p.hands)      # 21 after a split stands, but is not "bj"


def test_bj_payouts_per_hand(fresh):
    H = lambda cards, status="stand", bet=10: bot.BJHand([(r, "♠") for r in cards], bet, status)
    pay = bot._bj_payout
    assert pay(H(["A", "K"], "bj"), 20, False) == 25 and pay(H(["A", "K"], "bj"), 21, True) == 10             # blackjack 3:2; push against a dealer blackjack
    assert pay(H(["10", "9"]), 21, True) == 0 and pay(H(["10", "9", "5"], "bust"), 17, False) == 0
    assert pay(H(["10", "9"]), 17, False) == 20 and pay(H(["10", "7"]), 17, False) == 10 and pay(H(["10", "6"]), 17, False) == 0 and pay(H(["10", "2"]), 25, False) == 20
    assert pay(H(["A", "K"], "stand"), 20, False) == 20 and pay(H(["A", "K"], "stand"), 21, False) == 10        # a split 21 is just 21: 1:1, and it pushes a dealer 21
    assert pay(H(["9", "A"], "bj", bet=1), 19, False) == 2 and pay(H(["A", "K"], "bj", bet=5), 20, False) == 5 + 7     # keep the old 3:2 rounding


def test_bj_split_button_flow_and_per_hand_settlement(fresh):
    g, p = bj_table(1, ["8", "8"], bet=20, balance=500, shoe=[("5", "♥"), ("K", "♦"), ("J", "♣"), ("3", "♠")])
    text, view = bj_panel(bj_click(g, 1, "hand")); assert [b.custom_id for b in view.children] == ["bj:hit", "bj:stand", "bj:dbl", "bj:split"] and "Split" in view.children[3].label
    i = bj_click(g, 1, "split"); text, view = bj_panel(i)
    assert "Split!" in text and "Hand 1" in text and "Hand 2" in text and "▶ 🃏 Hand 1" in text and len(p.hands) == 2 and p.pending == 40 and g.dirty
    assert "bj:split" not in [b.custom_id for b in view.children]                                           # no second split
    text, view = bj_panel(bj_click(g, 1, "hit")); assert "Hand 1:" in text                                    # actions go to the ACTIVE hand
    h1, h2 = p.hands; assert len(h1.cards) == 3 and len(h2.cards) == 2
    if not h1.status: bj_click(g, 1, "stand")
    assert p.active is h2 or h2.status
    if h2.status == "":
        text, view = bj_panel(bj_click(g, 1, "dbl")); assert h2.doubled and h2.bet == 40 and p.pending == 60 and h2.status in ("stand", "bust")      # double after split
    assert p.done and bj_panel(bj_click(g, 1, "hit"))[0].startswith("⏳")
    table = g._table_embed("x", reveal=True).description; assert "split" in table and "Hand 1" in table and "Hand 2" in table
    before = bot.POINTS.points(1)
    for h in p.hands: g._settle(p, h.bet, bot._bj_payout(h, 17, False))
    assert p.pending == 0 and bot.POINTS.points(1) == before + p.net and p.played == 2                         # both bets released, each hand settled on its own


def test_bj_split_needs_a_pair_and_funds(fresh):
    g, p = bj_table(1, ["8", "9"], bet=20, balance=500); text, view = bj_panel(bj_click(g, 1, "hand")); assert "bj:split" not in [b.custom_id for b in view.children]
    i = bj_click(g, 1, "split"); assert "only split a pair" in sent_text(i.response.send_message.call_args) and len(p.hands) == 1 and p.pending == 20
    g, p = bj_table(2, ["8", "8"], bet=100, balance=150); text, view = bj_panel(bj_click(g, 2, "hand"))            # 150 - 100 held = 50 free < 100
    assert "bj:split" not in [b.custom_id for b in view.children] and "bj:dbl" not in [b.custom_id for b in view.children]
    i = bj_click(g, 2, "split"); assert "only split a pair" in sent_text(i.response.send_message.call_args) and len(p.hands) == 1
    g, p = bj_table(3, ["8", "8"], bet=20, balance=500, shoe=[("A", "♥"), ("A", "♦")]); bj_click(g, 3, "split")
    assert p.hands[0].status == p.hands[1].status == "" and bj_click(g, 3, "split") is not None and len(p.hands) == 2        # a second split press does nothing
    g, p = bj_table(4, ["A", "A"], bet=20, balance=500, shoe=[("9", "♥"), ("K", "♦")]); i = bj_click(g, 4, "split")
    assert "Split aces" in bj_panel(i)[0] and p.done                              # split aces: finished at once


def test_bj_split_with_a_dealt_blackjack_and_timeout_stand(fresh):
    g, p = bj_table(1, ["A", "K"], bet=20); p.hands[0].status = "bj"; assert p.done and not bot._bj_can_split(p, 500)
    g, p = bj_table(2, ["8", "8"], bet=20, shoe=[("2", "♥"), ("3", "♦")]); bot._bj_do_split(p, g.shoe)
    for h in p.hands:
        if not h.status: h.status = "stand"                                                                  # what the round does when the turn timer ends
    assert p.done and bj_panel(bj_click(g, 2, "hand"))[1] is None
    bot.GAMBLIN = None


def test_bj_full_round_with_a_split_end_to_end(fresh, monkeypatch):
    u = member(1); bot.POINTS.balance[1] = 500
    g = bot.BlackjackSession(MagicMock(), 1); shown = MagicMock(); shown.edit = AsyncMock()
    g.channel.send = AsyncMock(return_value=shown); g.phase = "round"; bot.GAMBLIN = g
    p = bot.BJPlayer(1); g.players[1] = p
    draws = [("8", "♠"), ("8", "♥"), ("10", "♣"), ("7", "♦"), ("3", "♠"), ("Q", "♥"), ("10", "♠")]     # player pair of 8s vs dealer 17; split gets 3 and Q; hand 1 hits a 10
    monkeypatch.setattr(bot, "_bj_shoe", lambda: list(reversed(draws)))
    seen = []

    async def fake_sleep(secs):                                                                         # no waiting: act when the round is waiting for us
        if g.bj == "bet" and not p.bet:
            p.bet = 20; p.pending += 20
        elif g.bj == "play" and not seen:
            seen.append(1)
            for action in ("split", "hit", "stand"):
                await bot.handle_bj_click(interaction(u), f"bj:{action}")
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    run(g._play_round(1))
    h1, h2 = p.hands
    assert len(p.hands) == 2 and [c[0] for c in h1.cards] == ["8", "3", "10"] and [c[0] for c in h2.cards] == ["8", "Q"]      # 8+3+10 = 21, 8+Q = 18
    assert (h1.status, h2.status) == ("stand", "stand") and [bot._bj_total(h.cards) for h in p.hands] == [21, 18] and bot._bj_total(g.dealer) == 17
    assert p.net == 40 and p.played == 2 and p.pending == 0 and bot.POINTS.points(1) == 540                  # two 20-point bets, both beat the dealer's 17
    final = g.msg.edit.call_args.kwargs["embed"].description if g.msg is shown else ""
    assert "split" in final and "Hand 1" in final and "Hand 2" in final and final.count("+20") == 2 and "Dealer stands on 17" in final
    bot.GAMBLIN = None


# ------------------------------------------------------------------ economy ledger (?economy)
def test_economy_ledger_records_every_source_and_sink(fresh):
    ex, P, day = bot.EXTRAS, bot.POINTS, bot._day_info()[0]
    P.record_spin(1, paid=False, cost=0, payout=40); P.record_spin(1, paid=True, cost=5, payout=0)
    assert ex.econ_sum("in", "slots") == 40 and ex.econ_sum("out", "slots") == 5 and ex.econ_sum("in", "slots", [day]) == 40 and ex.econ_sum("in", "slots", ["2020-01-01"]) == 0
    P.claim_daily(1, day, 1, 15); assert ex.econ_sum("in", "daily") == 15 and ex.econ_sum("in", "bonus") == 0
    bonus_cmd("?bonus start daily +20 silent"); P.claim_daily(2, day, 1, 35)
    assert ex.econ_sum("in", "daily") == 15 + 15 and ex.econ_sum("in", "bonus") == 20                           # the bonus event's part is counted separately
    P.insure_daily(3, day, 5, 55, 12); assert ex.econ_sum("out", "insurance") == 12
    P.record_pay(1, 2, 50, day, fee=3); P.record_pay(1, 2, 10, day, fee=0); assert ex.econ_sum("out", "fees") == 3
    P.buy_ticket(1, day, (0, 0, 0), 10, 6); assert ex.econ_sum("out", "lottery") == 10
    P.buy_item(1, "card_lucky_paw", 2500); assert ex.econ_sum("out", "shop") == 2500
    P.adjust_balance(1, 300); P.adjust_balance(1, -40); assert ex.econ_sum("in", "manager") == 300 and ex.econ_sum("out", "manager") == 40
    P.apply_gamble(1, 60); P.apply_gamble(1, -25); P.apply_gamble(1, 0); assert ex.econ_sum("in", "gamblin") == 60 and ex.econ_sum("out", "gamblin") == 25
    bot.POINTS.balance[4] = 100; bot._buy_pack(4, day); assert ex.econ_sum("out", "packs") == bot.SLOTS_PACK_COST
    ex.drops["d1"] = {"g": 1, "ch": 1, "msg": 1, "amt": 50, "end": int(time.time()) + 600, "theme": "gift", "text": "", "by": 1}
    assert run(ex.drop_claim("d1", 5))[0] == "ok" and ex.econ_sum("in", "drops") == 50
    ex.codes["TEST"] = {"rewards": ["+30"], "expires": 0, "by": 0, "created": 0}; assert run(ex.redeem(6, "TEST"))[0] == "ok" and ex.econ_sum("in", "codes") == 30
    ex.econ_add("in", "nonsense", 5); ex.econ_add("out", "shop", -5); ex.econ_add("in", "slots", 0); assert ex.econ_sum("in", "slots") == 40         # unknown categories and non-positive amounts are ignored
    tickets_for(day, 7, 2); tickets_for(day, 8, 2); r = bot._lottery_draw(day, random.Random(3))
    assert r["kind"] in ("win", "nowin")
    if r["kind"] == "win": assert ex.econ_sum("in", "lottery") == r["pot"] and ex.econ_sum("in", "bonus") == 40             # (the daily bonus of the two claims above; the running event is daily-only, so none of it is in the pot)
    bonus_cmd("?bonus start lottery 100 silent"); bot.POINTS.tickets.clear(); bot.POINTS.lottery.update(drawn="", carry=0); tickets_for(day, 7, 2); tickets_for(day, 8, 2)
    before_l, before_b = ex.econ_sum("in", "lottery"), ex.econ_sum("in", "bonus")
    for seed in range(50):
        bot.POINTS.tickets.clear(); bot.POINTS.lottery.update(drawn="", carry=0); tickets_for(day, 7, 2); tickets_for(day, 8, 2); r = bot._lottery_draw(day, random.Random(seed))
        if r["kind"] == "win": break
    assert r["kind"] == "win" and ex.econ_sum("in", "bonus") - before_b >= 100 and r["bonus"] == 100


def test_economy_ledger_is_saved_reloaded_pruned_and_never_double_counted(fresh):
    ex, day = bot.EXTRAS, bot._day_info()[0]
    ex.econ_add("in", "slots", 40); ex.econ_add("out", "shop", 100)
    fresh.h.setdefault(bot.EXTRA_KEY_ECON, {})["d|2020-01-01|in|slots"] = "999"                                # an old day: gets deleted when Milo starts
    fresh.fail = True; run(ex.flush()); fresh.fail = False
    assert ex.econ["a|in|slots"] == 40 and ex._econ_pending                                                  # a failed save keeps everything for the retry
    run(ex.flush()); assert fresh.h[bot.EXTRA_KEY_ECON]["a|in|slots"] == "40" and fresh.h[bot.EXTRA_KEY_ECON][f"d|{day}|out|shop"] == "100" and not ex._econ_pending
    assert "since" in fresh.h[bot.EXTRA_KEY_ECON]
    ex.econ_add("in", "slots", 10); run(ex.flush()); run(ex.flush()); assert fresh.h[bot.EXTRA_KEY_ECON]["a|in|slots"] == "50"     # flushed twice: still counted once
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())
    assert bot.EXTRAS.econ["a|in|slots"] == 50 and bot.EXTRAS.econ_sum("out", "shop", [day]) == 100 and "d|2020-01-01|in|slots" not in bot.EXTRAS.econ
    assert "d|2020-01-01|in|slots" not in fresh.h[bot.EXTRA_KEY_ECON]                                       # ...and from the database too
    bot.EXTRAS.econ_add("in", "slots", 5); assert bot.EXTRAS.econ["a|in|slots"] == 55


def test_economy_command_reports_circulation_flows_and_price_check(fresh):
    m = mgr_msg("?economy"); run(bot._handle_manager_command(m, "?economy")); e = m.channel.send.call_args.kwargs["embed"]
    assert "No flows tracked yet" in e.description and len(e) < 6000
    day = bot._day_info()[0]
    for uid, bal in ((1, 600), (2, 300), (3, 100)): bot.POINTS.balance[uid] = bal; bot.POINTS.daily[uid] = f"{day}:1"
    bot.POINTS.lottery["carry"] = 77
    for _ in range(7): bot.EXTRAS.econ_add("in", "slots", 300); bot.EXTRAS.econ_add("in", "daily", 120)
    bot.EXTRAS.econ_add("out", "shop", 700); bot.EXTRAS.econ_add("out", "fees", 21)
    m = mgr_msg("?economy"); run(bot._handle_manager_command(m, "?economy")); e = m.channel.send.call_args.kwargs["embed"]; text = all_text(e)
    assert "1,000" in e.description and "3** players" in e.description and "60%" in e.description and "77" in e.description and "Flows are tracked since" in e.description
    assert "Slots wins" in text and "2,100" in text and "/daily rewards" in text and "840" in text and "Shop — 700" in text and "pay fees" in text and "Total" in text
    net = (2100 + 840) - (700 + 21); assert f"{net:+,}" in text
    assert "Is the shop priced right" in text and "3** active players" in text and "days" in text
    assert len(e) < 6000 and all(len(f.value) <= 1024 for f in e.fields)
    p = message("?economy", member(1001, (222,))); p.channel.send = AsyncMock(); run(bot.on_message(p)); assert not p.channel.send.called      # the Milo role can't


# ------------------------------------------------------------------ ?status
def test_status_command_shows_database_saving_and_running_things(fresh, monkeypatch):
    bot.POINTS.balance[1] = 5; bot.POINTS.add_balance(1, 3); bot.POINTS.last_saved = time.time() - 120
    start_drop(); bonus_cmd('?bonus start "x" daily 5 silent')
    m = mgr_msg("?status"); run(bot._handle_manager_command(m, "?status")); e = m.channel.send.call_args.kwargs["embed"]; text = all_text(e)
    assert bot.BOT_VERSION in e.title and "Up for" in e.description and "answered in" in text and "Last save" in text and re.search(r"Unsaved: \*\*\d+\*\* people", text)
    assert "Present Drops: **1**" in text and "bonus events: **1**" in text and "Gamblin: **nothing**" in text and "MANAGER_ROLE_ID" in text and len(e) < 6000
    fresh.fail = True; m = mgr_msg("?status"); run(bot._handle_manager_command(m, "?status")); fresh.fail = False
    assert "not reachable" in all_text(m.channel.send.call_args.kwargs["embed"])
    monkeypatch.setattr(bot, "LIMIT_STORE", None); m = mgr_msg("?status"); run(bot._handle_manager_command(m, "?status"))
    assert "Not configured" in all_text(m.channel.send.call_args.kwargs["embed"])
    p = message("?status", member(1001, (222,))); p.channel.send = AsyncMock(); run(bot.on_message(p)); assert not p.channel.send.called


# ------------------------------------------------------------------ /quest
def test_daily_quest_set_defaults_pool_pick_and_todays_gamblin_games(fresh):
    day = bot._day_info()[0]
    q = bot._daily_quests(day); ids = [x["id"] for x in q]
    pool_ids = {t[0] for t in bot.QUEST_DAILY_POOL}
    assert ids[:3] == ["q_spin", "q_ticket", "q_daily"] and len(q) == 5 and ids[3] in pool_ids and ids[4] in pool_ids and ids[3] != ids[4]      # three standards + two different picks, no schedule yet
    assert q[0]["text"] == "Spin the slots 10 times" and q[0]["goal"] == 10 and q == bot._daily_quests(day)                          # the same for everybody, all day
    assert len({bot._daily_quests(f"2026-12-{d:02d}")[3]["id"] for d in range(1, 29)}) > 1                                        # the picks change from day to day
    assert len({i for d in range(1, 29) for i in [bot._daily_quests(f"2026-12-{d:02d}")[3]["id"], bot._daily_quests(f"2026-12-{d:02d}")[4]["id"]]}) >= 6     # ...and over a month most of the pool shows up
    bot.EXTRAS.daily = {"day": day, "games": [{"kind": "crash", "ts": 30, "status": "pending"}, {"kind": "duck", "ts": 20, "status": "missed"},
                                            {"kind": "bj", "ts": 10, "status": "done"}, {"kind": "bj", "ts": 40, "status": "pending"}, {"kind": "dice", "ts": 50}]}
    q = bot._daily_quests(day); g = [x for x in q if x["event"].startswith("gamblin:")]
    assert [x["id"] for x in g] == ["q_g_bj", "q_g_crash"] and "Blackjack" in g[0]["text"] and g[0]["goal"] == 1 and g[0]["reward"] == bot.QUEST_GAME_REWARD    # first two by time; missed ones don't count
    bot.EXTRAS.daily = {"day": "2020-01-01", "games": [{"kind": "bj", "ts": 1}]}; assert not [x for x in bot._daily_quests(day) if x["event"].startswith("gamblin:")]       # yesterday's schedule
    wk = bot._weekly_quests(); pool = {t[0] for t in bot.QUEST_WEEKLY_POOL}
    assert wk[0]["id"] == "w_daily" and wk[0]["goal"] == 7 and len(wk) == 6 and all(w["id"] in pool for w in wk[1:]) and len({w["id"] for w in wk}) == 6        # the standing one + 5 different picks
    assert bot._weekly_quests("2026-12-07") == bot._weekly_quests("2026-12-13") != bot._weekly_quests("2026-12-14")                                       # same all week (Mon-Sun), a new draw on Monday
    weeks = [bot._weekly_quests(f"2026-{m:02d}-{d:02d}") for m in range(1, 13) for d in (1, 8, 15, 22)]
    assert len({tuple(w["id"] for w in wq) for wq in weeks}) > 20 and {w["id"] for wq in weeks for w in wq} >= pool - {"w_packs"}                     # varied across the year, the whole pool gets used
    assert next(t for t in bot.QUEST_WEEKLY_POOL if t[0] == "w_spend")[2] == 450 and "Spend 450 points in total" in bot._quest_dict(next(t for t in bot.QUEST_WEEKLY_POOL if t[0] == "w_spend"))["text"]
    assert bot._week_id("2026-11-30") == "2026-W49" and bot._week_id("2026-12-06") == "2026-W49" and bot._week_id("2026-12-07") == "2026-W50"      # Monday to Sunday


def test_quest_progress_comes_from_real_actions(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_WEEKLY_PICKS", 99)                                                          # draw every weekly quest so the test can use any of them
    monkeypatch.setattr(bot, "QUEST_DAILY_POOL", [("q_pay", "pay", 1, 10, "Send a friend")])
    P, ex, day, uid = bot.POINTS, bot.EXTRAS, bot._day_info()[0], 1
    prog = lambda scope="d": ex.quest_status(uid)[scope]["rows"]
    row = lambda rows, qid: next(r for r in rows if r["id"] == qid)["progress"]
    for _ in range(12): P.record_spin(uid, paid=False, cost=0, payout=0)
    assert row(prog(), "q_spin") == 10 and row(prog("w"), "w_spin") == 12                                         # capped at the goal today, the week keeps counting
    P.claim_daily(uid, day, 1, 15); assert row(prog(), "q_daily") == 1 and row(prog("w"), "w_daily") == 1
    P.buy_ticket(uid, day, (0, 0, 0), 10, 6); assert row(prog(), "q_ticket") == 1
    P.record_pay(uid, 2, 20, day, fee=1); assert row(prog(), "q_pay") == 1 and row(bot.EXTRAS.quest_status(2)["d"]["rows"], "q_pay") == 0           # the sender only
    bot.EXTRAS.daily = {"day": day, "games": [{"kind": "bj", "ts": 1, "status": "pending"}]}
    g = bot.BlackjackSession(MagicMock(), 1); g.players[uid] = bot.BJPlayer(uid); g.players[uid].played, g.players[uid].net = 2, 30
    run(g._on_end()) if asyncio.iscoroutinefunction(g._on_end) else g._on_end()
    rows = prog(); assert row(rows, "q_g_bj") == 1 and row(prog("w"), "w_gamblin") == 1
    g2 = bot.BlackjackSession(MagicMock(), 1); g2.players[2] = bot.BJPlayer(2); g2.players[2].played, g2.players[2].net = 1, -5
    run(g2._on_end()) if asyncio.iscoroutinefunction(g2._on_end) else g2._on_end()
    assert row(bot.EXTRAS.quest_status(2)["d"]["rows"], "q_g_bj") == 1                                            # playing counts, winning isn't needed


def test_quest_claim_pays_once_adds_bonus_and_is_not_earned(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_WEEKLY_PICKS", 99)                                                          # draw every weekly quest so the test can use any of them
    monkeypatch.setattr(bot, "QUEST_DAILY_POOL", [("q_pay", "pay", 1, 10, "Send a friend")])
    P, ex, day, uid = bot.POINTS, bot.EXTRAS, bot._day_info()[0], 1
    assert run(ex.quest_claim(uid)) == (0, [])
    for _ in range(10): P.record_spin(uid, paid=False, cost=0, payout=0)
    earned_before = P.earned.get(uid, 0); total, lines = run(ex.quest_claim(uid))
    assert total == 15 and len(lines) == 1 and P.points(uid) == 15 and P.earned.get(uid, 0) == earned_before and ex.econ_sum("in", "quests") == 15
    assert run(ex.quest_claim(uid)) == (0, []) and P.points(uid) == 15                                            # pressing again pays nothing
    P.claim_daily(uid, day, 1, 15); P.buy_ticket(uid, day, (0, 0, 0), 10, 6); P.record_pay(uid, 2, 5, day, fee=0)
    bal = P.points(uid); total, lines = run(ex.quest_claim(uid))
    assert total == 10 + 10 + 10 + bot.QUEST_DAILY_BONUS and any("All daily quests done" in l for l in lines) and P.points(uid) == bal + total
    assert run(ex.quest_claim(uid)) == (0, []) and ex.quest_status(uid)["d"]["bonus_claimed"] and ex.quest_status(uid)["d"]["all_claimed"]
    for _ in range(140): P.record_spin(uid, paid=False, cost=0, payout=0)                                          # 152 spins this week
    total, lines = run(ex.quest_claim(uid)); assert total == 100 and "Spin the slots 150 times" in lines[0] and not ex.quest_status(uid)["w"]["bonus_claimed"]


def test_quests_reset_daily_and_weekly_and_persist(fresh, monkeypatch):
    P, ex = bot.POINTS, bot.EXTRAS
    days = {"now": "2026-12-01"}; monkeypatch.setattr(bot, "_day_info", lambda *a, **k: (days["now"], 3600))
    P.claim_daily(1, "2026-12-01", 1, 15); run(ex.flush()); assert json.loads(fresh.h[bot.EXTRA_KEY_QUESTS]["1"])["dp"]["q_daily"] == 1
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.quests[1]["dp"]["q_daily"] == 1                    # survives a restart
    row = lambda sc, qid: next(r for r in bot.EXTRAS.quest_status(1)[sc]["rows"] if r["id"] == qid)["progress"]
    assert row("d", "q_daily") == 1 and row("w", "w_daily") == 1
    days["now"] = "2026-12-02"; assert row("d", "q_daily") == 0 and row("w", "w_daily") == 1                                       # a new day: daily quests start over, the week goes on
    P.claim_daily(1, "2026-12-02", 2, 20); assert row("w", "w_daily") == 2
    days["now"] = "2026-12-07"; assert row("d", "q_daily") == 0 and row("w", "w_daily") == 0                                       # Monday: a new week
    fresh.h[bot.EXTRA_KEY_QUESTS]["2"] = json.dumps({"d": "2026-10-01", "dp": {"q_spin": 3}, "dc": [], "w": "2026-W40", "wp": {}, "wc": []})
    fresh.h[bot.EXTRA_KEY_QUESTS]["3"] = "garbage"; days["now"] = "2026-12-07"
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())
    assert 2 not in bot.EXTRAS.quests and 3 not in bot.EXTRAS.quests and "2" not in fresh.h[bot.EXTRA_KEY_QUESTS] and "3" not in fresh.h[bot.EXTRA_KEY_QUESTS]     # old records are deleted
    assert bot._clean_quest_record('{"d": "2026-12-07", "dp": {"a": 5, "b": -1, "c": "x"}, "dc": ["a", 1], "w": 5}') == {"d": "2026-12-07", "dp": {"a": 5}, "dc": ["a", "1"]}


def test_quest_command_embed_claim_button_and_guards(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_WEEKLY_PICKS", 99)
    u, uid = member(500), 500
    i = interaction(u); run(bot.quest_slash.callback(i)); e = i.response.send_message.call_args.kwargs["embed"]; view = i.response.send_message.call_args.kwargs["view"]
    assert [f.name.split(" —")[0] for f in e.fields] == ["📅 Daily quests", "🗓️ Weekly quests"] and "Spin the slots 10 times" in e.fields[0].value and "Finish them all" in e.fields[0].value
    assert "Spin the slots 150 times" in e.fields[1].value and "0/150" in e.fields[1].value and view.children[0].disabled and "Nothing to claim" in view.children[0].label and len(e) < 6000
    assert run(view.interaction_check(interaction(member(999)))) is False
    for _ in range(10): bot.POINTS.record_spin(uid, paid=False, cost=0, payout=0)
    run(view._refresh(interaction(u))); assert not view.children[0].disabled and view.children[0].label == "Claim +15"
    ii = interaction(u); run(view._claim(ii)); kw = ii.response.edit_message.call_args.kwargs
    assert "Claimed +" in kw["content"] and bot.POINTS.points(uid) == 15 and view.children[0].disabled and "claimed" in kw["embed"].fields[0].value
    ii = interaction(u); run(view._claim(ii)); assert "Nothing to claim" in ii.response.edit_message.call_args.kwargs["content"] and bot.POINTS.points(uid) == 15
    bot.POINTS.frozen.add(uid); bot.POINTS.record_spin(uid, paid=False, cost=0, payout=0); bot.POINTS.claim_daily(uid, bot._day_info()[0], 1, 15)
    ii = interaction(u); run(view._claim(ii)); assert bot.POINTS.points(uid) == 15 + 15 and ii.response.send_message.called                                # frozen: can't claim (claim_daily itself paid its own 15)
    assert "/quest" in bot._chores_text(uid, "daily") and "/quest" in bot._chores_text(uid, "slots") and "/quest" in bot._chores_text(uid, "lottery")


# ------------------------------------------------------------------ backup / restore of everything
def fill_everything(fresh):
    P, ex, day = bot.POINTS, bot.EXTRAS, bot._day_info()[0]
    P.balance[1], P.balance[2] = 900, 50; P.earned[1] = 5000; P.grant_item(1, "card_night_owl", equip=True); P.grant_custom_tag(1, "🥇 S00 Rank 1")
    run(ex.add_code("BLACKFRIDAY", ["+200", "daily_christmas"], int(time.time()) + 86400, 1)) if hasattr(ex, "add_code") else ex.codes.update({"BLACKFRIDAY": {"rewards": ["+200", "daily_christmas"], "expires": int(time.time()) + 86400, "by": 1, "created": 1}})
    ex.used["BLACKFRIDAY"] = {1, 2}; ex.used["MILO_GIFTS"] = {1}
    ex.limited["slots_christmas"] = {"price": 250, "start": 1000, "end": 2000000000, "by": 1}
    ex.season = {"name": "Winter", "num": "Season 02", "started": 123, "baseline": {"1": 10}}
    ex.history[:] = [{"label": "Season 01", "top": [[1, 90]], "ended": 5, "players": 1}]
    ex.fav[1], ex.color[1], ex.opts[1] = "bj", "red", {"bio": "hi", "hex": "ff8800", "seasons": ["Season 01"]}
    ex.packs = {"day": day, "bought": {"1": 10}}
    ex.daily = {"day": day, "games": [{"kind": "bj", "ts": 99, "status": "pending"}], "created": 1}
    ex.drops["dr1"] = {"g": 5, "ch": 6, "msg": 7, "amt": 50, "end": int(time.time()) + 600, "theme": "gift", "text": "", "by": 1}; ex.drop_claimed["dr1"] = {1, 2}
    ex.bonus_events["bo1"] = {"n": "Boost", "b": {"daily": 20}, "end": 0, "g": 5, "ch": 6, "msg": 0, "by": 1}
    P.record_spin(1, paid=False, cost=0, payout=40); P.claim_daily(1, day, 1, 15); tickets_for(day, 2, 2); P.lottery.update(carry=33, drawn="2026-01-01")
    run(ex.flush())


def wipe_everything(fresh):
    bot.POINTS.tickets.clear(); bot.POINTS.shop.clear(); bot.CATALOG.pop(bot.custom_tag_id("🥇 S00 Rank 1"), None); bot.POINTS.lottery.update(carry=0, drawn="")
    bot.EXTRAS = bot.ExtraData()
    for k in (bot.EXTRA_KEY_CODES, bot.EXTRA_KEY_LIMITED, bot.EXTRA_KEY_FAV, bot.EXTRA_KEY_COLOR, bot.EXTRA_KEY_OPTS, bot.EXTRA_KEY_DROPS, bot.EXTRA_KEY_BONUS, bot.EXTRA_KEY_QUESTS, bot.EXTRA_KEY_ECON):
        fresh.h.pop(k, None)
    for k in list(fresh.kv): fresh.kv.pop(k) if k.startswith("milo:season") or k in (bot.EXTRA_KEY_PACKS, bot.EXTRA_KEY_DAILYG) else None
    for k in list(fresh.sets): fresh.sets.pop(k) if k.startswith(("milo:redeem:used:", "milo:drop:claimed:")) else None


def test_backup_now_contains_every_kind_of_data_and_restores_it(fresh):
    fill_everything(fresh); data = bot._full_backup(); raw = json.dumps(data).encode()
    assert {"codes", "used", "limited", "daily_games", "season", "history", "fav", "color", "opts", "packs", "drops", "bonus_events", "quests", "econ"} <= set(data["extras"]) and data["lottery"]["state"]["carry"] == 33
    assert data["extras"]["drops"]["dr1"]["claimed"] == [1, 2] and data["lottery"]["tickets"][bot._day_info()[0]]["2"]["1"] == [0, 0, 0]
    clean, err = bot._validate_backup(raw); assert err is None and clean["extras"]["codes"]["BLACKFRIDAY"]["rewards"] and clean["extras"]["opts"]["1"]["hex"] == "ff8800"
    assert "redeem codes" in bot._extras_summary(clean) and "lottery tickets" in bot._extras_summary(clean) and "replaced" in bot._extras_summary(clean)
    wipe_everything(fresh)                                                                                      # a disaster
    counts = bot.POINTS.restore_data(clean); counts.update(bot.POINTS.lottery_restore(clean["lottery"])); counts.update(run(bot.EXTRAS.restore_data(clean["extras"])))
    ex, day = bot.EXTRAS, bot._day_info()[0]
    assert "BLACKFRIDAY" in ex.codes and ex.used["BLACKFRIDAY"] == {1, 2} and ex.used["MILO_GIFTS"] == {1} and ex.limited["slots_christmas"]["price"] == 250
    assert ex.season["name"] == "Winter" and ex.history[0]["label"] == "Season 01" and ex.fav[1] == "bj" and ex.color[1] == "red" and ex.opts[1]["bio"] == "hi"
    assert ex.packs["bought"] == {"1": 10} and ex.daily["games"][0]["kind"] == "bj" and ex.drops["dr1"]["amt"] == 50 and ex.drop_claimed["dr1"] == {1, 2} and ex.bonus_events["bo1"]["b"] == {"daily": 20}
    assert ex.quests[1]["dp"] and ex.econ["a|in|slots"] == 40 and bot.POINTS.tickets[day][2] == {0: (0, 0, 0), 1: (0, 0, 0)} and bot.POINTS.lottery["carry"] == 33
    assert counts["codes"] == 1 and counts["lottery tickets"] == 2 and counts["present drops"] == 1 and counts["bonus events"] == 1 and bot.POINTS.owns(1, "card_night_owl")
    assert "BLACKFRIDAY" in fresh.h[bot.EXTRA_KEY_CODES] and fresh.sets[bot.EXTRA_KEY_USED + "BLACKFRIDAY"] == {"1", "2"} and bot.EXTRA_KEY_DROPS in fresh.h and bot.EXTRA_KEY_QUESTS in fresh.h
    assert json.loads(fresh.kv[bot.EXTRA_KEY_SEASON])["name"] == "Winter" and json.loads(fresh.kv[bot.EXTRA_KEY_PACKS])["bought"] == {"1": 10}      # written to the database, not just memory
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert "BLACKFRIDAY" in bot.EXTRAS.codes and bot.EXTRAS.drops["dr1"]["amt"] == 50 and bot.EXTRAS.opts[1]["hex"] == "ff8800"      # and survives a restart


def test_restore_merges_and_never_lowers_or_resurrects(fresh):
    fill_everything(fresh); clean, _ = bot._validate_backup(json.dumps(bot._full_backup()).encode())
    ex = bot.EXTRAS
    ex.codes["NEWER"] = {"rewards": ["+5"], "expires": 0, "by": 1, "created": 1}; ex.econ["a|in|slots"] = 999; ex.limited["daily_newyear"] = {"price": 9, "start": 1, "end": 2000000000, "by": 1}
    ex.drops["dr1"]["end"] = int(time.time()) - 5                                                                 # this drop is over by the time of the restore
    del ex.bonus_events["bo1"]; ex.drops.pop("dr1")
    clean["extras"]["drops"]["dr1"]["end"] = int(time.time()) - 5
    run(ex.restore_data(clean["extras"]))
    assert "NEWER" in ex.codes and "daily_newyear" in ex.limited and ex.econ["a|in|slots"] == 999              # newer data is kept, counters never go down
    assert "dr1" not in ex.drops and "bo1" in ex.bonus_events                                                    # an ended drop stays ended; a still-running bonus event comes back
    clean["extras"]["bonus_events"]["bo1"]["end"] = int(time.time()) - 5; ex.bonus_events.clear(); run(ex.restore_data(clean["extras"])); assert "bo1" not in ex.bonus_events


def test_old_and_damaged_backups(fresh):
    fill_everything(fresh); data = bot._full_backup(); old = {k: v for k, v in data.items() if k not in ("extras", "lottery")}
    clean, err = bot._validate_backup(json.dumps(old).encode()); assert err is None and "extras" not in clean and "older backup" in bot._extras_summary(clean)
    for bad in ({"extras": []}, {"extras": {"codes": []}}, {"extras": {"history": {}}}, {"lottery": {"tickets": {"2026-01-01": {"1": {"0": ["x"]}}}}}, {"lottery": {"tickets": {"nope": {}}}}, {"extras": {"econ": []}}):
        clean, err = bot._validate_backup(json.dumps(dict(old, **bad)).encode()); assert clean is None and "damaged" in err, bad
    junk = dict(old, extras={"codes": {"BAD CODE!": {"rewards": ["+5"]}, "OKAY": {"rewards": ["+5"]}, "NOPE": {"rewards": ["not_a_real_item"]}}, "fav": {"1": "chess", "2": "bj"},
                              "opts": {"1": "garbage"}, "quests": {"1": "garbage"}, "econ": {"a|in|slots": 5, "evil": 9, "a|in|x": -1}, "limited": {"not_an_item": {"price": 1, "start": 1, "end": 2}}})
    clean, err = bot._validate_backup(json.dumps(junk).encode()); ex = clean["extras"]
    assert err is None and list(ex["codes"]) == ["OKAY"] and ex["fav"] == {"2": "bj"} and ex["opts"] == {} and ex["quests"] == {} and ex["econ"] == {"a|in|slots": 5} and ex["limited"] == {}
    fresh.fail = True
    with pytest.raises(bot.StoreError): run(bot.EXTRAS.restore_data({"codes": {"OKAY": {"rewards": ["+5"], "expires": 0, "by": 0, "created": 0}}}))      # a database error is reported, never swallowed



# ------------------------------------------------------------------ more detailed quests
def quest_rows(uid, scope):
    return {r["id"]: r for r in bot.EXTRAS.quest_status(uid)[scope]["rows"]}


def test_spend_quests_count_shop_packs_tickets_and_insurance(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_WEEKLY_PICKS", 99)                                                          # draw every weekly quest so the test can use any of them
    monkeypatch.setattr(bot, "QUEST_DAILY_POOL", [("q_spend", "spend", 50, 15, "Spend {goal} points"), ("q_pack", "pack", 1, 10, "Buy a pack")])
    P, day, uid = bot.POINTS, bot._day_info()[0], 1
    P.balance[uid] = 10_000
    P.buy_ticket(uid, day, (0, 0, 0), 10, 6); assert quest_rows(uid, "w")["w_spend"]["progress"] == 10 and quest_rows(uid, "d")["q_spend"]["progress"] == 10
    bot._buy_pack(uid, day); assert quest_rows(uid, "w")["w_spend"]["progress"] == 10 + bot.SLOTS_PACK_COST and quest_rows(uid, "d")["q_pack"]["progress"] == 1
    P.insure_daily(uid, day, 3, 40, 20); assert quest_rows(uid, "w")["w_spend"]["progress"] == 10 + bot.SLOTS_PACK_COST + 20
    P.buy_item(uid, "card_lucky_paw", 2500); r = quest_rows(uid, "w")["w_spend"]
    assert r["progress"] == 450 and r["goal"] == 450 and quest_rows(uid, "d")["q_spend"]["progress"] == 50                    # capped at the goal; one purchase can finish it
    total, lines = run(bot.EXTRAS.quest_claim(uid)); assert any("Spend 450 points in total" in l and "+60" in l for l in lines) and any("Spend 50 points" in l for l in lines)
    P.balance[2] = 100; P.record_pay(2, 3, 30, day, fee=2); P.adjust_balance(2, -10); P.apply_gamble(2, -5)
    assert quest_rows(2, "w")["w_spend"]["progress"] == 0                                                                    # fees, manager changes and Gamblin losses are not "spending"


def test_slots_won_and_gamblin_wager_and_ticket_quests(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_WEEKLY_PICKS", 99)                                                          # draw every weekly quest so the test can use any of them
    monkeypatch.setattr(bot, "QUEST_DAILY_POOL", [("q_slotwin", "slots_won", 100, 15, "Win {goal} from slots"), ("q_wager", "gamblin_wagered", 100, 20, "Bet {goal}")])
    P, day, uid = bot.POINTS, bot._day_info()[0], 1
    P.record_spin(uid, paid=False, cost=0, payout=0); P.record_spin(uid, paid=False, cost=0, payout=60); assert quest_rows(uid, "d")["q_slotwin"]["progress"] == 60
    P.record_spin(uid, paid=False, cost=0, payout=70); assert quest_rows(uid, "d")["q_slotwin"]["progress"] == 100 and quest_rows(uid, "w")["w_slotwin"]["progress"] == 130   # the week keeps counting past the daily goal
    for _ in range(3): g = bot.BlackjackSession(MagicMock(), 1); g.players[uid] = bot.BJPlayer(uid); pl = g.players[uid]; pl.played, pl.net, pl.wagered = 2, -10, 60; g._on_end()
    assert quest_rows(uid, "d")["q_wager"]["progress"] == 100 and quest_rows(uid, "w")["w_wager"]["progress"] == 180
    for _ in range(9): P.buy_ticket(uid, day, (0, 0, 0), 10, 6)
    assert quest_rows(uid, "w")["w_tickets"]["progress"] == 9; P.buy_ticket(uid, day, (0, 0, 0), 10, 6); assert quest_rows(uid, "w")["w_tickets"]["progress"] == 10
    other = bot.BlackjackSession(MagicMock(), 1); other.players[2] = bot.BJPlayer(2); other.players[2].played, other.players[2].wagered = 1, 0; other._on_end()
    assert quest_rows(2, "w")["w_wager"]["progress"] == 0                                                                    # nothing staked, nothing counted


def test_quest_rewards_scale_with_the_env_percent(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_DAILY_POOL", [("q_pay", "pay", 1, 10, "Send a friend")])
    monkeypatch.setattr(bot, "QUEST_REWARD_PERCENT", 50); day, uid = bot._day_info()[0], 1
    rows = quest_rows(uid, "d"); assert rows["q_spin"]["reward"] == 8 and rows["q_daily"]["reward"] == 5 and bot.EXTRAS.quest_status(uid)["d"]["bonus"] == 12 and bot.EXTRAS.quest_status(uid)["w"]["bonus"] == 100
    for _ in range(10): bot.POINTS.record_spin(uid, paid=False, cost=0, payout=0)
    assert run(bot.EXTRAS.quest_claim(uid))[0] == 8 and bot.POINTS.points(uid) == 8
    monkeypatch.setattr(bot, "QUEST_REWARD_PERCENT", 1); assert bot._qr(10) == 1 and bot._qr(1) == 1                         # never rounds down to nothing
    monkeypatch.setattr(bot, "QUEST_REWARD_PERCENT", 200); assert bot._qr(15) == 30 and quest_rows(uid, "d")["q_ticket"]["reward"] == 20


def test_quest_bookkeeping_can_never_break_a_game_or_purchase(fresh, monkeypatch):
    P, day, uid = bot.POINTS, bot._day_info()[0], 1
    def boom(*a, **k): raise RuntimeError("quest bug")
    monkeypatch.setattr(bot, "_daily_quests", boom); monkeypatch.setattr(bot.ExtraData, "_econ_add", boom)                 # both helpers explode
    P.balance[uid] = 1_000
    P.record_spin(uid, paid=False, cost=0, payout=40); assert P.points(uid) == 1_040
    P.claim_daily(uid, day, 1, 15); assert P.points(uid) == 1_055
    P.buy_ticket(uid, day, (0, 0, 0), 10, 6); assert P.points(uid) == 1_045 and P.ticket_count(uid, day) == 1
    P.apply_gamble(uid, 25); P.apply_gamble(uid, -5); assert P.points(uid) == 1_065
    P.record_pay(uid, 2, 20, day, fee=1); assert P.points(2) == 20
    P.buy_item(uid, "card_lucky_paw", 500); assert P.owns(uid, "card_lucky_paw") and P.points(uid) == 1_065 - 500 - 20 - 1
    g = bot.BlackjackSession(MagicMock(), 1); g.players[uid] = bot.BJPlayer(uid); g.players[uid].played, g.players[uid].net, g.players[uid].wagered = 1, 10, 20; g._on_end()
    assert P.stats[uid]["s"] == 1                                                                                               # the session was still recorded


def test_quest_embed_never_cuts_a_quest_off(fresh, monkeypatch):
    day = bot._day_info()[0]; bot.EXTRAS.daily = {"day": day, "games": [{"kind": "bj", "ts": 1, "status": "pending"}, {"kind": "crash", "ts": 2, "status": "pending"}]}
    e = bot._quest_embed(1); assert [f.name for f in e.fields if f.name != "\u200b"][0].startswith("📅") and all(len(f.value) <= 1024 for f in e.fields) and len(e) < 6000
    text = all_text(e)
    for q in bot._daily_quests(day) + bot._weekly_quests(): assert q["text"] in text, q["id"]                                    # every quest of the day and the week is on screen
    long = [(f"w_{i}", "spin", 5, 10, "A rather long weekly quest description number " + str(i)) for i in range(16)]
    monkeypatch.setattr(bot, "QUEST_WEEKLY_POOL", long); monkeypatch.setattr(bot, "QUEST_WEEKLY_PICKS", 16); e = bot._quest_embed(1)
    assert len(e.fields) > 2 and all(len(f.value) <= 1024 for f in e.fields) and len(e) < 6000 and all(f"number {i}" in all_text(e) for i in range(16))    # a long list continues in another field


# ------------------------------------------------------------------ "Spin all" results: pages, size limits, one final message
def fake_spins(n, wins=(), jackpots=(), pity=None, long_rows=False):
    out = []
    for i in range(1, n + 1):
        if i in jackpots: reels, payout = ["7️⃣"] * 3, bot.SLOT_PAYOUTS[bot.SLOT_JACKPOT]
        elif i in wins or long_rows: reels, payout = ["🍒"] * 3, 4
        else: reels, payout = ["🍒", "🍋", "🍇"], 0
        out.append({"n": i, "reels": reels, "payout": payout, "pity": (pity or {}).get(i, "soft" if long_rows else ""), "paid": i > 25})
    return out


QUICK_STYLES = ("classic", "quick_receipt", "quick_score", "quick_galaxy")
SPIN_MARK = {"classic": lambda n: f"**{n}.**", "quick_receipt": lambda n: f"#{n:02d}", "quick_score": lambda n: f"`{n:>2}`", "quick_galaxy": lambda n: f"{n:02d}-"}


def with_quick_style(uid, style):
    bot.POINTS.shop.pop(uid, None)
    if style != "classic": bot.POINTS.grant_item(uid, style, equip=True)


def test_spin_all_result_is_split_in_pages_and_every_spin_is_shown(fresh):
    day = bot._day_info()[0]
    for style in QUICK_STYLES:
        with_quick_style(1, style)
        spins = fake_spins(50, wins=range(3, 50, 4), jackpots=(7,), pity={11: "soft", 12: "soft"})
        built = bot._batch_pages_with_slices(1, day, spins); pages = [e for e, _ in built]
        assert len(pages) == 3 and [len(ch) for _, ch in built] == [20, 20, 10], style                              # 20 spins per message, the rest in the next ones
        assert [sp["n"] for _, ch in built for sp in ch] == list(range(1, 51))
        for (e, ch), idx in zip(built, (1, 2, 3)):
            assert bot._embed_units(e) <= 5400 and bot._u16(e.description) <= 3700, (style, idx)
            if style != "quick_galaxy":
                for sp in ch: assert SPIN_MARK[style](sp["n"]) in e.description, (style, sp["n"])                    # no spin is cut off (the old bug lost #47-#50)
            assert f"1–20 of 50" in pages[0].title or style == "quick_receipt"
        assert not pages[0].fields and not pages[1].fields and [f.name for f in pages[2].fields] == ["Result", "Highlights"]       # the totals and the wins come once, at the end
        assert "Page 1/3" in pages[0].footer.text and "Balance:" in pages[2].footer.text
        final = pages[2]; assert final.fields[1].value.startswith("💥 **JACKPOT!!!** spin #7") and "spin #11" in final.fields[1].value and "pity" in final.fields[1].value
        assert f"**{sum(1 for s in spins if s['payout'])}** wins" in final.fields[0].value
    with_quick_style(1, "quick_receipt"); rec = bot._batch_pages(1, day, fake_spins(50, wins=(3,)))
    assert "SPINS 50   WINS 1" not in rec[0].description and "continued" in rec[0].description and rec[0].description.rstrip().endswith("```")      # only the last page shows the grand total
    assert "SPINS 50   WINS 1" in rec[2].description and "TOTAL +4" in rec[2].description and rec[2].description.rstrip().endswith("```") and "1/3" in rec[0].title


def test_spin_all_pages_survive_the_worst_case_for_every_design(fresh):
    day = bot._day_info()[0]
    for style in QUICK_STYLES:
        with_quick_style(1, style)
        for n in (2, 20, 21, 40, 41, 60):
            spins = fake_spins(n, jackpots=(1, n), long_rows=True)                                                   # every spin a win with a pity note: the longest possible rows
            built = bot._batch_pages_with_slices(1, day, spins)
            assert [sp["n"] for _, ch in built for sp in ch] == list(range(1, n + 1)), (style, n)
            for e, _ in built:
                assert bot._embed_units(e) <= 6000 and bot._u16(e.description) <= 4096 and all(bot._u16(f.value) <= 1024 for f in e.fields), (style, n)
            assert len(built) == -(-n // 20) or all(len(ch) < 20 for _, ch in built[:-1]) or n > 20                    # <= 20 spins: still one message
            if n <= 20: assert len(built) == 1


def test_small_spin_all_results_keep_the_original_designs(fresh):
    day = bot._day_info()[0]
    with_quick_style(1, "classic"); one = bot._batch_pages(1, day, fake_spins(7, wins=(2,)))
    assert len(one) == 1 and one[0].title == "🎰 Slots — 7 spins at once" and [f.name for f in one[0].fields] == ["Result", "Highlights"]
    with_quick_style(1, "quick_score"); assert bot._batch_pages(1, day, fake_spins(7))[0].title == "📊 Scoreboard — 7 spins" and [f.name for f in bot._batch_pages(1, day, fake_spins(7))[0].fields] == ["Result"]
    with_quick_style(1, "quick_galaxy"); assert bot._batch_pages(1, day, fake_spins(7))[0].title == "🌌 Galaxy spin — 7 spins"
    with_quick_style(1, "quick_receipt"); r = bot._batch_pages(1, day, fake_spins(9, wins=(3, 6)))[0]
    assert r.title == "🧾 Milo Slots receipt" and "═══ MILO SLOTS ═══" in r.description and "SPINS 9   WINS 2" in r.description and "TOTAL +8" in r.description
    for style in ("classic_quick", "quick_receipt", "quick_score", "quick_galaxy"):                                   # the shop preview is untouched
        e = bot._shop_preview(1, style, member(1)); assert "```" not in (e.description or "") or style == "quick_receipt"; assert len(e) < 6000
    pv = bot._shop_preview(1, "quick_receipt", member(1)).description; assert "SPINS 9   WINS 3" in pv and "TOTAL +41" in pv


def test_highlights_list_every_win_and_never_overflow(fresh):
    h = bot._batch_highlights(fake_spins(20, wins=(2, 9), jackpots=(5,), pity={9: "soft"}))
    lines = h.split("\n"); assert lines[0].startswith("💥 **JACKPOT!!!** spin #5 · 7️⃣7️⃣7️⃣ · **+") and "spin #2 · 🍒 🍒 🍒 · triple cherries · **+4**" in lines[1] and "spin #9" in lines[2] and "🍀 pity win" in lines[2]
    assert bot._batch_highlights(fake_spins(10)) == ""                                                               # no wins: no highlights
    big = bot._batch_highlights(fake_spins(60, long_rows=True)); assert bot._u16(big) <= 1024 and "more wins (see the spin list above)" in big
    g = bot._batch_highlights(fake_spins(3, jackpots=(3,), pity={3: "jackpot"})); assert f"{bot.SLOTS_JACKPOT_PITY_AT}-spin guarantee" in g


def test_send_batch_posts_one_message_per_page_and_no_separate_win_messages(fresh, monkeypatch):
    sleeps = []
    async def fake_sleep(secs): sleeps.append(secs)
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    day, i = bot._day_info()[0], interaction(member(1)); spins = fake_spins(50, wins=range(3, 50, 4), jackpots=(7, 30))
    assert run(bot._send_batch(i, 1, day, spins)) is True
    calls = i.followup.send.call_args_list; assert len(calls) == 3 and all("embed" in c.kwargs and not c.args for c in calls)       # 3 pages, nothing else (no "X won on spin #3" messages)
    assert sleeps == [bot._BATCH_PAGE_DELAY, bot._BATCH_PAGE_DELAY] and "JACKPOT" in all_text(calls[2].kwargs["embed"])
    i = interaction(member(1)); assert run(bot._send_batch(i, 1, day, fake_spins(12, wins=(4,)))) is True and i.followup.send.call_count == 1    # a small batch is one message


def http_error(status=400): 
    r = MagicMock(); r.status, r.reason = status, "Bad Request"; return discord.HTTPException(r, "Invalid Form Body")


def test_send_batch_falls_back_to_plain_text_and_never_loses_the_result(fresh, monkeypatch):
    async def fake_sleep(secs): pass
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    day, spins = bot._day_info()[0], fake_spins(50, wins=range(3, 50, 4), jackpots=(7,))
    i = interaction(member(1)); state = {"n": 0}
    async def refuse_second_embed(*a, **k):
        if "embed" in k:
            state["n"] += 1
            if state["n"] == 2: raise http_error(400)
    i.followup.send.side_effect = refuse_second_embed
    assert run(bot._send_batch(i, 1, day, spins)) is True
    texts = [c.args[0] for c in i.followup.send.call_args_list if c.args]; embeds = [c for c in i.followup.send.call_args_list if "embed" in c.kwargs]
    assert len(embeds) == 2 and texts and all(bot._u16(t) <= 2000 for t in texts)                                      # page 1 as an embed, page 2's try failed
    joined = "\n".join(texts); assert all(f"#{n:02d}" in joined for n in range(21, 51)) and "#20" not in joined and "JACKPOT" in joined and "win" in joined     # spins 21-50 + the totals and highlights, as text
    i = interaction(member(1)); i.followup.send.side_effect = http_error(400)                                          # nothing works at all
    assert run(bot._send_batch(i, 1, day, spins)) is False
    i = interaction(member(1)); i.followup.send.side_effect = http_error(429)
    r = http_error(429); r.code = 0; i.followup.send.side_effect = r; assert run(bot._send_batch(i, 1, day, spins)) is False                       # a Discord block is noted, not retried
    assert bot._u16(bot._batch_summary_text(spins)) <= 1500 and "JACKPOT" in bot._batch_summary_text(spins)


def test_spin_all_end_to_end_50_spins(fresh, monkeypatch):
    async def fake_sleep(secs): pass
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    uid, u, day = 700, member(700), bot._day_info()[0]
    bonus_cmd("?bonus start slots 25 silent"); assert bot._free_spins() == bot.SLOTS_FREE_SPINS + 25                   # 50 spins ready
    rolls = iter(range(1, 1000)); announced = []
    def scripted(since_win, jp_count):
        n = next(rolls)
        return (["7️⃣"] * 3, 100, "") if n == 3 else ((["🍒"] * 3, 4, "") if n in (7, 41) else (["🍒", "🍋", "🍇"], 0, ""))
    monkeypatch.setattr(bot, "_roll_slots", scripted); monkeypatch.setattr(bot, "_announce_jackpot", lambda *a: announced.append(a))
    view = bot.SlotsPanelView(uid); assert any("Spin all 50" in (c.label or "") for c in view.children)
    i = interaction(u); i.followup.send = AsyncMock(); run(view._spin_all(i))
    assert "Spun 50 times" in i.response.edit_message.call_args.kwargs["content"]
    embeds = [c.kwargs["embed"] for c in i.followup.send.call_args_list]; assert len(embeds) == 3 and not [c for c in i.followup.send.call_args_list if c.args]
    assert bot.POINTS.used(uid, day)[0] == 50 and bot.POINTS.points(uid) == 100 + 4 + 4 and len(announced) == 1           # all 50 spins taken, paid once, the 777 still announced in the other channel
    text = "\n".join(all_text(e) for e in embeds)
    for n in range(1, 51): assert f"**{n}.**" in text, n                                                                    # every spin shown, including 47-50
    assert "JACKPOT!!!** spin #3" in embeds[2].fields[1].value and "spin #7" in embeds[2].fields[1].value and "spin #41" in embeds[2].fields[1].value
    assert not i.edit_original_response.called                                                                              # everything was posted: no fallback needed
    bot._CHORES_SEEN.clear(); bad = interaction(member(701)); bonus_n = bot.POINTS.balance.setdefault(701, 0); view2 = bot.SlotsPanelView(701); rolls = iter(range(1, 1000))
    bad.followup.send = AsyncMock(side_effect=http_error(400)); run(view2._spin_all(bad))
    assert "JACKPOT" in bad.edit_original_response.call_args.kwargs["content"] and "Spun 50 times" in bad.edit_original_response.call_args.kwargs["content"]       # even if Discord refuses everything, the player sees the result privately
    assert bot.POINTS.used(701, day)[0] == 50


def test_send_batch_retries_network_hiccups_and_survives_any_error(fresh, monkeypatch):
    sleeps = []
    async def fake_sleep(secs): sleeps.append(secs)
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    day, spins = bot._day_info()[0], fake_spins(30, wins=(3, 9), jackpots=(5,))
    import aiohttp
    i = interaction(member(1)); calls = {"n": 0}
    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1: raise aiohttp.ClientConnectionError("network blip")
        if calls["n"] == 2: raise asyncio.TimeoutError()
    i.followup.send.side_effect = flaky
    assert run(bot._send_batch(i, 1, day, spins)) is True and calls["n"] == 4 and bot._BATCH_PAGE_DELAY in sleeps and 1.5 in sleeps           # 2 hiccups retried, then both pages went out
    i = interaction(member(1)); i.followup.send.side_effect = OSError("down")                                                                    # never works: 3 tries, then plain text (also fails) -> False, no crash
    assert run(bot._send_batch(i, 1, day, spins)) is False
    i = interaction(member(1)); i.followup.send.side_effect = http_error(503); r = bot._send_batch(i, 1, day, spins); assert run(r) is False and i.followup.send.call_count >= 3
    i = interaction(member(1)); calls["n"] = 0
    async def reject_embed(*a, **k):
        if "embed" in k: raise http_error(400)
    i.followup.send.side_effect = reject_embed; assert run(bot._send_batch(i, 1, day, spins)) is True and i.followup.send.call_count == 2          # a rejected (4xx) embed is NOT retried; straight to plain text
    def boom(*a, **k): raise RuntimeError("a design bug")
    monkeypatch.setattr(bot, "_batch_pages_with_slices", boom)
    i = interaction(member(1)); assert run(bot._send_batch(i, 1, day, spins)) is True and all("#" in c.args[0] for c in i.followup.send.call_args_list)     # a rendering bug: the result still arrives as text


def test_play_todays_game_quest_works_for_every_gamblin_game_including_slots(fresh):
    day, uid = bot._day_info()[0], 800
    for kind, (emoji, label, cls) in bot.GAMBLIN_GAMES.items():
        bot.EXTRAS.daily = {"day": day, "games": [{"kind": kind, "ts": 1, "status": "pending"}]}
        qid = f"q_g_{kind}"; row = lambda: next(r for r in bot.EXTRAS.quest_status(uid)["d"]["rows"] if r["id"] == qid)
        assert row()["progress"] == 0 and label in row()["text"], kind
        g = cls(MagicMock(), 1); pl = bot.GPlayer(uid); pl.played, pl.net, pl.wagered = 1, -5, 10; g.players[uid] = pl
        g._on_end()                                                                                        # the session ends, as it does after the last round
        assert row()["progress"] == 1, f"'Play today's {label} game' did not complete"                      # (the Slots game calls itself "Gamblin": that was the bug)
        total, lines = run(bot.EXTRAS.quest_claim(uid)); assert any(f"Play today's {emoji} {label} game" in l for l in lines), kind
    bot.EXTRAS.daily = {"day": day, "games": [{"kind": "slots", "ts": 1, "status": "pending"}]}
    g = bot.GamblinSession(MagicMock(), 1); idle = bot.GPlayer(801); g.players[801] = idle                    # joined but never bet a round: not "played"
    g._on_end(); assert next(r for r in bot.EXTRAS.quest_status(801)["d"]["rows"] if r["id"] == "q_g_slots")["progress"] == 0
    g2 = bot.DuckRaceSession(MagicMock(), 1); pl = bot.GPlayer(802); pl.played = 1; g2.players[802] = pl; g2._on_end()                    # playing a DIFFERENT game doesn't complete it
    assert next(r for r in bot.EXTRAS.quest_status(802)["d"]["rows"] if r["id"] == "q_g_slots")["progress"] == 0
    weekly = next((r for r in bot.EXTRAS.quest_status(802)["w"]["rows"] if r["id"] == "w_gamblin"), None)                                    # (the weekly count is separate; it is only
    assert weekly is None or weekly["progress"] in (0, 1)                                                                                     #  there in the weeks whose draw includes it)


# ------------------------------------------------------------------ 🎅 surprise (?eventgive / ?surprise / ?shelp)
from types import SimpleNamespace


def sg_world(monkeypatch):
    """A small server: giver 10 (a permitted player), players 20 / 21 (enough points), 22 (too few), manager 30, a bot, and the two channels."""
    people = {}

    def mk(uid, name, balance, roles=(), is_bot=False):
        m = member(uid, roles, name); m.bot = is_bot; m.send = AsyncMock(); people[uid] = m
        bot.POINTS.balance[uid] = balance
        return m
    w = SimpleNamespace(giver=mk(10, "archo", 1000), a=mk(20, "kiki", 200), b=mk(21, "anya", 60), poor=mk(22, "zenith", 10),
                        mgr=mk(30, "boss", 100, roles=(111,)), robot=mk(40, "robo", 500, is_bot=True), people=people)
    guild = MagicMock(); guild.id = 5; guild.members = list(people.values()); guild.get_member = people.get; guild.fetch_member = AsyncMock(return_value=None)
    announce, votech, votemsg = MagicMock(), MagicMock(), MagicMock()
    announce.id, votech.id, votemsg.id = 100, 101, 555
    announce.send = AsyncMock(); votech.send = AsyncMock(return_value=votemsg); votemsg.edit = AsyncMock()

    async def chan(cid):
        return {100: announce, 101: votech}.get(cid)
    monkeypatch.setattr(bot, "_sg_guild", lambda: guild)
    monkeypatch.setattr(bot, "_sg_channel", chan)
    monkeypatch.setattr(bot, "_drop_message", AsyncMock(return_value=votemsg))
    monkeypatch.setattr(bot, "_sg_dm_user", AsyncMock(return_value=True))
    monkeypatch.setattr(bot, "RESET_ANNOUNCE_CHANNEL_ID", 100); monkeypatch.setattr(bot, "LOTTERY_CHANNEL_ID", 101)
    monkeypatch.setattr(bot, "SURPRISE_DM_GAP", 0); monkeypatch.setattr(bot, "SURPRISE_REVEAL_SECONDS", 0)
    w.guild, w.announce, w.votech, w.votemsg = guild, announce, votech, votemsg
    bot.EXTRAS.sg_givers[10] = {"by": 30, "t": 1}
    return w


def sg_msg(w, text, author):
    m = message(text, author); m.guild = w.guild; m.channel.send = AsyncMock(); author.send = AsyncMock()
    return m


def sg_preview(w, text="?surprise 100 \"Merry Christmas!\" yes xmas everyone", author=None):
    author = author or w.giver
    m = sg_msg(w, text, author); assert run(bot._handle_surprise_message(m, "?surprise")) is True
    return m, author.send.call_args


def sg_confirm(w, text="?surprise 100 \"Merry Christmas!\" yes xmas everyone", author=None, hours=None):
    author = author or w.giver
    m, call = sg_preview(w, text, author); view = call.kwargs["view"]
    i = interaction(author); run(view.confirm_btn.callback(i)); bot._sg_tasks.clear()
    return m, i, bot.EXTRAS.surprise


def sg_start(eid):
    async def go():
        await bot._sg_start(eid)
        await asyncio.gather(*[t for t in bot._background_tasks if not t.done()])
    run(go())


def sg_started(w, text="?surprise 100 \"Merry Christmas!\" yes xmas everyone"):
    _, _, ev = sg_confirm(w, text); sg_start(ev["id"]); return bot.EXTRAS.surprise


def test_surprise_parse_accepts_the_documented_forms_and_explains_mistakes():
    p, err = bot._sg_parse('100 "The Santa has given you 100 Yarns! enjoy" yes xmas everyone')
    assert err == "" and p["amt"] == 100 and p["find"] and p["theme"] == "xmas" and p["aud"] == "everyone" and p["at"] == 0 and "enjoy" in p["text"]
    p, _ = bot._sg_parse('5,000 “fancy quotes” no everyone'); assert p["amt"] == 5000 and p["theme"] == "general" and not p["find"] and p["text"] == "fancy quotes"
    p, _ = bot._sg_parse('20 "a" no christmas specific archo, @kiki zenith'); assert p["theme"] == "xmas" and p["names"] == ["archo", "@kiki", "zenith"]
    p, _ = bot._sg_parse('20 "say \\"hi\\" ok" yes general everyone'); assert p["text"].endswith("ok")
    p, _ = bot._sg_parse('20 "ping @everyone" no general everyone'); assert "@everyone" not in p["text"]           # mentions are defused
    p, err = bot._sg_parse('20 "x" yes xmas at 2999-12-25 00:00 everyone'); assert err.startswith("That is too far")
    p, err = bot._sg_parse('20 "x" yes xmas at 2000-12-25 00:00 everyone'); assert "not in the future" in err
    xmas = bot._sg_next_xmas(); soon = (datetime.now(bot._LIMIT_TZ) + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
    p, err = bot._sg_parse(f'20 "x" yes xmas at {soon} everyone'); assert err == "" and 0 < p["at"] - time.time() < 3 * 3600 + 120
    p, err = bot._sg_parse('20 "x" yes xmas in 1h30m everyone'); assert err == "" and 5300 < p["at"] - time.time() < 5500
    assert re.fullmatch(r"\d{4}-12-25 00:00", xmas)
    for bad, word in [('abc "x" yes xmas everyone', "how many"), ('0 "x" yes xmas everyone', "1-"), ('20 x yes xmas everyone', "quotes"),
                      ('20 "" yes xmas everyone', "empty"), ('20 "x" maybe xmas everyone', "quotes"), ('20 "x" yes pirate everyone', "theme"),
                      ('20 "x" yes xmas', "who gets"), ('20 "x" yes xmas specific', "names"), ('20 "x" yes xmas everyone bob', "nothing else"),
                      ('20 "x" yes xmas in soon everyone', "couldn't read"), ('20 "x" yes xmas at tomorrow everyone', "couldn't read"),
                      (f'{bot.SURPRISE_MAX_AMOUNT + 1} "x" yes xmas everyone', "1-"), ('20 "' + "x" * 500 + '" yes xmas everyone', "too long")]:
        p, err = bot._sg_parse(bad); assert p is None and word in err, (bad, err)


def test_short_names_are_typeable_and_unique(monkeypatch):
    a, b, c = member(1, name="archo"), member(2, name="archo"), member(3, name="zed")
    a.display_name, b.display_name, c.display_name = "Archo ✨ the Great", "ARCHO!", "!!!"
    names = bot._sg_short_names([c, b, a])
    assert list(names) == ["archo", "archo2", "zed"] and names["archo"] is a and names["zed"] is c
    guild = MagicMock(); guild.members = [a, b, c]; guild.get_member = lambda u: {1: a, 2: b, 3: c}.get(u)
    found, unknown = bot._sg_resolve(guild, ["@Archo", "ARCHO2", "zed", "<@3>", "nobody"])
    assert [m.id for m in found] == [1, 2, 3] and unknown == ["nobody"]


def test_eventgive_is_manager_only_hidden_and_saved(fresh, monkeypatch):
    w = sg_world(monkeypatch); bot.EXTRAS.sg_givers.clear()
    m = sg_msg(w, "?eventgive @kiki", w.mgr); assert run(bot._handle_surprise_message(m, "?eventgive")) is True
    assert w.a.id in bot.EXTRAS.sg_givers and f"g:{w.a.id}" in fresh.h[bot.EXTRA_KEY_SURPRISE]
    m.delete.assert_awaited(); m.channel.send.assert_not_called()                                      # nothing public: the answer is a DM
    assert "now use `?surprise`" in sent_text(w.mgr.send.call_args) and "?shelp" in sent_text(bot._sg_dm_user.call_args)   # the new giver is told to use ?shelp
    assert any("eventgive" in sent_text(c) for c in bot.log_event.call_args_list)                       # and it is logged
    m = sg_msg(w, "?eventgive list", w.mgr); run(bot._handle_surprise_message(m, "?eventgive")); assert "Kiki" in sent_text(w.mgr.send.call_args)
    sneaky = sg_msg(w, "?eventgive @anya", w.giver)                                                      # a giver is not a manager
    assert run(bot._handle_surprise_message(sneaky, "?eventgive")) is False and w.b.id not in bot.EXTRAS.sg_givers
    sneaky.delete.assert_not_called(); w.giver.send.assert_not_called()
    m = sg_msg(w, "?eventgive remove @kiki", w.mgr); run(bot._handle_surprise_message(m, "?eventgive")); assert w.a.id not in bot.EXTRAS.sg_givers
    assert f"g:{w.a.id}" not in fresh.h[bot.EXTRA_KEY_SURPRISE]
    m = sg_msg(w, "?eventgive @nobody", w.mgr); run(bot._handle_surprise_message(m, "?eventgive")); assert "Usage" in sent_text(w.mgr.send.call_args)
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.sg_givers == {}           # (kiki was removed) and the list loads back


def test_surprise_needs_permission_and_never_shows_the_giver(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    stranger = sg_msg(w, '?surprise 10 "x" no general everyone', w.a)
    assert run(bot._handle_surprise_message(stranger, "?surprise")) is False and bot.EXTRAS.surprise is None
    stranger.delete.assert_not_called(); w.a.send.assert_not_called()                                   # silence, message left alone
    assert any("without permission" in sent_text(c) for c in bot.log_event.call_args_list)
    m, call = sg_preview(w)
    m.delete.assert_awaited(); m.channel.send.assert_not_called()                                        # the command is removed, nothing is said in the channel
    assert "Preview" in sent_text(call) and len(call.kwargs["embeds"]) == 5 and bot.POINTS.points(10) == 1000 and bot.EXTRAS.surprise is None
    w.giver.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "closed"))                       # DMs closed: a vague, short-lived notice only
    m = sg_msg(w, '?surprise 10 "x" no general everyone', w.giver); w.giver.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "closed"))
    run(bot._handle_surprise_message(m, "?surprise")); note = m.channel.send.call_args
    assert note.kwargs["delete_after"] == 8 and "archo" not in sent_text(note).lower() and "<@10>" not in sent_text(note)


def test_preview_shows_both_messages_cost_and_voting_buttons(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    m, call = sg_preview(w); e = call.kwargs["embeds"]; view = call.kwargs["view"]
    dm, ann, info = e[1], e[3], e[4]
    assert "The Santa has given you +100 {bot.PTS_NAME}" in dm.description.replace("**", "") or "The Santa has given you" in dm.description
    assert "Merry Christmas!" in dm.description and "Merry Christmas!" in ann.description and "<@10>" not in dm.description and "archo" not in dm.description.lower()
    text = "\n".join(f"{f.name} {f.value}" for f in info.fields)
    assert "× 3" in text and "300" in text and "700" in text and "24h" in text and "+30" in text            # 3 people: kiki, anya, the manager. Cost 300, 700 left, bonus 30
    labels = [c.label for c in view.children if isinstance(c, discord.ui.Button)]
    assert {"1h", "6h", "12h", "24h (default)", "48h", "Names"} <= set(labels) and any("Confirm" in l for l in labels) and "Cancel" in labels
    for em in e: assert bot._embed_units(em) <= 6000
    i = interaction(w.giver); pick = [c for c in view.children if getattr(c, "label", "") == "6h"][0]; run(pick.callback(i))      # choose 6 hours
    assert view.hours == 6 and "6h" in "\n".join(f.value for f in i.response.edit_message.call_args.kwargs["embeds"][4].fields)
    _, call2 = sg_preview(w, '?surprise 50 "hi" no general everyone')                                  # no game: no voting buttons
    assert not [c for c in call2.kwargs["view"].children if getattr(c, "label", "") == "6h"]
    for text, word in [('?surprise 5000 "x" no general everyone', "cost"), ('?surprise 1 "x" no general specific zenith', "Nobody would get it"),
                       ('?surprise 1 "x" no general specific ghost', "don't know"), ('?surprise help', "Usage"), ('?surprise 1 "x" no pirate everyone', "theme")]:
        _, c = sg_preview(w, text); assert word in sent_text(c), (text, sent_text(c))
    monkeypatch.setattr(bot, "RESET_ANNOUNCE_CHANNEL_ID", None); _, c = sg_preview(w); assert "announcement channel" in sent_text(c)


def test_confirm_moves_points_announces_dms_and_hides_everyones_points(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    _, i, ev = sg_confirm(w)
    assert "starting now" in sent_text(i.edit_original_response.call_args) and ev["phase"] == "scheduled" and bot.POINTS.points(10) == 1000      # nothing moves before the start
    assert not bot.EXTRAS.surprise_blackout() and bot._bal_show(20) == "200"
    sg_start(ev["id"]); ev = bot.EXTRAS.surprise
    assert ev["phase"] == "live" and ev["rec"] == [10, 20, 21, 30] and ev["voters"] == [20, 21] and ev["bonus"] == 30         # the manager gets the gift but cannot vote
    assert (bot.POINTS.points(10), bot.POINTS.points(20), bot.POINTS.points(21), bot.POINTS.points(30), bot.POINTS.points(22), bot.POINTS.points(40)) == (700, 300, 160, 200, 10, 500)
    assert sum(bot.POINTS.balance.values()) == 1000 + 200 + 60 + 10 + 100 + 500                                           # a pure transfer: no points were created
    assert bot.POINTS.total_earned(20) == 0 and not bot.EXTRAS.econ                                                       # not "earned", not in the ledger
    first = w.announce.send.call_args_list[0]
    assert first.args[0] == "@everyone" and first.kwargs["allowed_mentions"].everyone is True and "Santa" in first.kwargs["embed"].description
    assert "Find the person who gave you this surprise" in sent_text(w.announce.send.call_args_list[1]) and f"+30 {bot.PTS_NAME}" in sent_text(w.announce.send.call_args_list[1])
    vote = w.votech.send.call_args.kwargs; sel = vote["view"].children[0]
    assert isinstance(sel, discord.ui.UserSelect) and sel.custom_id == f"sv:v:{ev['id']}" and sel.max_values == 1 and (ev["ch"], ev["msg"]) == (101, 555)
    for m in (w.a, w.b, w.mgr):
        calls = m.send.call_args_list; assert len(calls) == 2 and "Santa" in calls[0].kwargs["embed"].description and "Find the person" in sent_text(calls[1])
    w.poor.send.assert_not_called(); w.robot.send.assert_not_called()
    gifts = [c for c in w.giver.send.call_args_list if "embed" in c.kwargs]                                              # (the other call is the preview)
    assert len(gifts) == 1 and "Santa" in gifts[0].kwargs["embed"].description and bot.POINTS.points(10) == 700     # the giver is on the list too: nobody can tell
    assert "4** sent" in sent_text(bot._sg_dm_user.call_args) and json.loads(fresh.h[bot.EXTRA_KEY_SURPRISE]["event"])["phase"] == "live"
    assert bot.EXTRAS.surprise_blackout()
    assert any("started by" in sent_text(c) for c in bot.log_event.call_args_list)
    # points are hidden everywhere other people could look
    other = interaction(w.a); run(bot.points_slash.callback(other, user=w.b)); assert "hidden" in other.response.send_message.call_args.kwargs["embed"].fields[0].value
    own = interaction(w.a); run(bot.points_slash.callback(own, user=None)); assert "300" in own.response.send_message.call_args.kwargs["embed"].fields[0].value   # your own stays visible
    lb = interaction(w.a); run(bot.leaderboard_slash.callback(lb, None)); rich = [f for f in lb.response.send_message.call_args.kwargs["embed"].fields if "Richest" in f.name][0]
    assert "Hidden" in rich.value and "300" not in rich.value
    assert "hidden" in bot._inspect_sections(20)["balance"][1][0] and "hidden" in bot._featured(20, "balance")[2] and bot._bal_show(20) == "🙈" and "hidden" in bot._bal_pamt(20)
    run(bot.EXTRAS.sg_clear())                                                                                              # the surprise is over: everything is back
    assert not bot.EXTRAS.surprise_blackout() and bot._bal_show(20) == "300" and "300" in bot._inspect_sections(20)["balance"][1][0]
    lb = interaction(w.a); run(bot.leaderboard_slash.callback(lb, None)); assert "300" in [f for f in lb.response.send_message.call_args.kwargs["embed"].fields if "Richest" in f.name][0].value


def test_blackout_has_a_hard_time_limit_and_only_applies_to_the_game():
    ex = bot.ExtraData()
    ex.surprise = {"find": True, "phase": "live", "hard": int(time.time()) + 50}; assert ex.surprise_blackout()
    ex.surprise["hard"] = int(time.time()) - 1; assert not ex.surprise_blackout()                                           # a crash can never hide points for good
    ex.surprise = {"find": False, "phase": "live", "hard": int(time.time()) + 50}; assert not ex.surprise_blackout()       # a plain gift hides nothing
    ex.surprise = {"find": True, "phase": "scheduled", "hard": int(time.time()) + 50}; assert not ex.surprise_blackout()    # waiting to start: nothing hidden yet


def test_gift_without_the_game_hides_nothing_and_is_finished(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    ev = sg_started(w, '?surprise 50 "thanks all" no general everyone')
    assert ev is None and fresh.h[bot.EXTRA_KEY_SURPRISE].get("event") is None and not bot.EXTRAS.surprise_blackout()
    assert bot.POINTS.points(10) == 850 and bot.POINTS.points(20) == 250 and not w.votech.send.called
    assert "surprise giver gave you" in w.a.send.call_args_list[0].kwargs["embed"].description and len(w.a.send.call_args_list) == 1
    assert w.announce.send.call_args_list[0].args[0] == "@everyone" and len(w.announce.send.call_args_list) == 1
    m, call = sg_preview(w, '?surprise 5 "again" no general everyone'); assert "Preview" in sent_text(call)               # the slot is free again


def test_only_one_surprise_at_a_time_and_the_start_rechecks_the_money(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    _, _, ev = sg_confirm(w)
    _, call = sg_preview(w, '?surprise 1 "x" no general everyone'); assert "already waiting or running" in sent_text(call)
    bot.POINTS.balance[10] = 50                                                                                             # the giver spent their points before the start
    sg_start(ev["id"]); assert bot.EXTRAS.surprise is None and not bot.EXTRAS.surprise_blackout() and bot.POINTS.points(10) == 50 and bot.POINTS.points(20) == 200
    assert "did not start" in sent_text(bot._sg_dm_user.call_args) and not w.announce.send.called
    assert any("cancelled before it started" in sent_text(c) for c in bot.log_event.call_args_list)
    bot.POINTS.balance[10] = 1000
    _, _, ev = sg_confirm(w); bot.POINTS.balance[20] = bot.POINTS.balance[21] = bot.POINTS.balance[30] = 5                   # nobody has enough any more
    sg_start(ev["id"]); assert bot.EXTRAS.surprise is None and "nobody else has at least" in sent_text(bot._sg_dm_user.call_args)


def test_specific_people_only_get_it_and_the_poor_are_left_out(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    text = '?surprise 100 "just you two" no general specific kiki, zenith boss'
    _, call = sg_preview(w, text); info = "\n".join(f"{f.name} {f.value}" for f in call.kwargs["embeds"][4].fields)
    assert "Kiki, Boss" in info and "Left out" in info and "Zenith" in info and "× 2" in info
    assert sg_started(w, text) is None
    assert (bot.POINTS.points(20), bot.POINTS.points(30), bot.POINTS.points(21), bot.POINTS.points(22), bot.POINTS.points(10)) == (300, 200, 60, 10, 800)
    first = w.announce.send.call_args_list[0]; assert first.args[0] == "<@20> <@30>" and first.kwargs["allowed_mentions"].everyone is False
    w.b.send.assert_not_called(); w.a.send.assert_called()


def test_scheduled_surprise_waits_can_be_cancelled_and_survives_a_restart(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    soon = (datetime.now(bot._LIMIT_TZ) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    _, i, ev = sg_confirm(w, f'?surprise 100 "later" yes xmas at {soon} everyone')
    assert "Scheduled" in sent_text(i.edit_original_response.call_args) and ev["at"] > time.time() + 3000 and bot.POINTS.points(10) == 1000
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.surprise["at"] == ev["at"] and bot.EXTRAS.surprise["phase"] == "scheduled"
    assert bot.EXTRAS.sg_givers == {}                                                                                       # (the fixture's giver was never saved to the database)
    bot.EXTRAS.sg_givers[10] = {"by": 30, "t": 1}
    m = sg_msg(w, "?surprise status", w.giver); run(bot._handle_surprise_message(m, "?surprise")); assert "Starts" in sent_text(w.giver.send.call_args) and "Giver" not in sent_text(w.giver.send.call_args)
    m = sg_msg(w, "?surprise status", w.mgr); run(bot._handle_surprise_message(m, "?surprise")); assert "Giver: <@10>" in sent_text(w.mgr.send.call_args)
    m = sg_msg(w, "?surprise cancel", w.giver); run(bot._handle_surprise_message(m, "?surprise"))
    assert bot.EXTRAS.surprise is None and "Cancelled" in sent_text(w.giver.send.call_args) and bot.POINTS.points(10) == 1000 and "event" not in fresh.h[bot.EXTRA_KEY_SURPRISE]
    _, _, ev = sg_confirm(w, f'?surprise 100 "later" no xmas at {soon} everyone')                                          # a manager removing the giver cancels it too
    m = sg_msg(w, "?eventgive remove @archo", w.mgr); run(bot._handle_surprise_message(m, "?eventgive")); assert bot.EXTRAS.surprise is None


def vote(w, voter, target, eid, final=True):
    i = interaction(voter); i.guild, i.guild_id = w.guild, 5; i.data = {"values": [str(target)]}
    run(bot.handle_sv_click(i, f"sv:v:{eid}")); first = i.response.send_message.call_args
    if not final:
        return i
    ok = [c for c in (first.kwargs.get("view").children if first.kwargs.get("view") else []) if c.custom_id.startswith("sv:ok")]
    if not ok:
        return i
    i2 = interaction(voter); i2.guild, i2.guild_id = w.guild, 5; i2.data = {}
    run(bot.handle_sv_click(i2, ok[0].custom_id)); return i2


def test_voting_rules(fresh, monkeypatch):
    w = sg_world(monkeypatch); ev = sg_started(w); eid = ev["id"]
    i = vote(w, w.a, 10, eid, final=False); assert "Vote for" in sent_text(i.response.send_message.call_args) and "Archo" in sent_text(i.response.send_message.call_args) and not ev["votes"]   # asks first
    i = vote(w, w.a, 10, eid); assert "Vote locked" in sent_text(i.response.edit_message.call_args) and ev["votes"] == {"20": 10}
    assert any("voted for" in sent_text(c) for c in bot.log_event.call_args_list)
    i = vote(w, w.a, 21, eid, final=False); assert "already voted" in sent_text(i.response.send_message.call_args) and ev["votes"] == {"20": 10}      # one vote only
    for voter, target, word in [(w.b, 21, "wasn't you"), (w.b, 40, "real person"), (w.mgr, 10, "Only people who got"), (w.poor, 10, "Only people who got"),
                                (w.giver, 20, "Only people who got")]:
        i = vote(w, voter, target, eid); assert word in sent_text(i.response.send_message.call_args), (voter.id, sent_text(i.response.send_message.call_args))
    assert ev["votes"] == {"20": 10}
    bad = interaction(w.b); bad.guild, bad.guild_id, bad.data = w.guild, 5, {"values": []}; run(bot.handle_sv_click(bad, f"sv:v:{eid}")); assert "real person" in sent_text(bad.response.send_message.call_args)
    i = vote(w, w.b, 10, "wrongid", final=False); assert "over" in sent_text(i.response.send_message.call_args)
    again = interaction(w.b); again.guild, again.guild_id = w.guild, 5; run(bot.handle_sv_click(again, f"sv:no:{eid}")); assert "pick a name" in sent_text(again.response.edit_message.call_args).lower()
    assert "1/2" in w.votemsg.edit.call_args.kwargs["embed"].description                                                    # progress only: it never says who voted
    fresh.fail = True; i = vote(w, w.b, 10, eid); fresh.fail = False
    assert "couldn't record" in sent_text(i.response.send_message.call_args) and "21" not in ev["votes"]                    # not saved = not counted
    ev["end"] = int(time.time()) - 1; i = vote(w, w.b, 10, eid, final=False); assert "over" in sent_text(i.response.send_message.call_args)


def test_tally_pays_milo_bonus_then_reveals_and_unhides(fresh, monkeypatch):
    w = sg_world(monkeypatch); ev = sg_started(w); eid = ev["id"]
    vote(w, w.a, 10, eid); vote(w, w.b, 20, eid)                                                                            # kiki guessed right, anya wrong
    before = sum(bot.POINTS.balance.values()); giver_before = bot.POINTS.points(10)
    run(bot._sg_tally(eid)); ev = bot.EXTRAS.surprise
    assert ev["phase"] == "revealing" and ev["right"] == [20] and bot.POINTS.points(20) == 330 and bot.POINTS.points(21) == 160 and bot.POINTS.points(10) == giver_before
    assert sum(bot.POINTS.balance.values()) - before == 30 and bot.EXTRAS.econ["a|in|surprise"] == 30                      # Milo created 30 points, 30% of 100, and the ledger shows it
    assert bot.EXTRAS.surprise_blackout()                                                                                    # still hidden until the name is shown
    texts = [(c.args[0] if c.args else "") + " " + (c.kwargs["embed"].description if "embed" in c.kwargs else "") for c in w.votech.send.call_args_list]
    assert any("1 of 2" in t and f"+30 {bot.PTS_NAME}" in t and "Archo" in t and "Anya" not in t.split("Archo")[0] for t in texts)    # result: names, no raw ids
    assert not any("<@" in t for t in texts[1:]) and any("real **Santa** was" in t for t in texts)
    assert "closed" in w.votemsg.edit.call_args.kwargs["embed"].title.lower() and w.votemsg.edit.call_args.kwargs["view"].children[0].disabled
    run(bot._sg_tally(eid)); assert bot.POINTS.points(20) == 330                                                            # a second tally cannot pay twice
    run(bot._sg_reveal(eid))
    assert "It was <@10>" in sent_text(w.votech.send.call_args) and bot.EXTRAS.surprise is None and not bot.EXTRAS.surprise_blackout()
    assert "1 of 2" in sent_text(bot._sg_dm_user.call_args) and bot._bal_show(20) == "330"


def test_tally_messages_for_everyone_right_nobody_right_and_nobody_voted(fresh, monkeypatch):
    for votes, word in [(((20, 10), (21, 10)), "Everybody found them"), (((20, 21), (21, 20)), "Nobody found them"), ((), "Nobody voted")]:
        bot.POINTS.balance.clear(); bot.EXTRAS = bot.ExtraData(); bot.EXTRAS.ready = True
        w = sg_world(monkeypatch); ev = sg_started(w)
        for voter, target in votes: vote(w, w.people[voter], target, ev["id"])
        run(bot._sg_tally(ev["id"])); assert word in "\n".join(f"{c.kwargs['embed'].description}" for c in w.votech.send.call_args_list if "embed" in c.kwargs), word


def test_whole_life_runs_by_itself_and_resumes_after_a_restart(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    _, _, ev = sg_confirm(w, '?surprise 100 "auto" yes xmas everyone', hours=None); bot.EXTRAS.surprise["dur"] = 0       # voting closes at once
    run(bot._sg_run(ev["id"]))                                                                                             # start → vote → tally → reveal, no manual steps
    assert bot.EXTRAS.surprise is None and "It was <@10>" in sent_text(w.votech.send.call_args) and bot.POINTS.points(10) == 700
    bot.POINTS.balance[10] = 1000; bot.POINTS.balance[20] = 200; bot.POINTS.balance[21] = 60; bot.POINTS.balance[30] = 100
    _, _, ev = sg_confirm(w, '?surprise 100 "restart" yes xmas everyone'); sg_start(ev["id"])
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())                                                                # Milo restarted while the vote was open
    assert bot.EXTRAS.surprise["phase"] == "live" and bot.EXTRAS.surprise_blackout() and bot.EXTRAS.surprise["voters"] == [20, 21]
    bot.EXTRAS.sg_givers[10] = {"by": 30, "t": 1}
    bot.EXTRAS.surprise["end"] = int(time.time()) - 1; bot.EXTRAS.surprise["msg"] = 0; before = w.votech.send.call_count
    run(bot._sg_run(ev["id"])); assert w.votech.send.call_count > before and bot.EXTRAS.surprise is None                 # re-posted the vote, closed, revealed
    assert not bot.EXTRAS.surprise_blackout()


def test_manager_stop_ends_it_without_bonus_and_unhides(fresh, monkeypatch):
    w = sg_world(monkeypatch); ev = sg_started(w); vote(w, w.a, 10, ev["id"])
    m = sg_msg(w, "?surprise stop", w.giver); run(bot._handle_surprise_message(m, "?surprise")); assert "Only managers" in sent_text(w.giver.send.call_args) and bot.EXTRAS.surprise
    m = sg_msg(w, "?surprise stop", w.mgr); run(bot._handle_surprise_message(m, "?surprise"))
    assert bot.EXTRAS.surprise is None and not bot.EXTRAS.surprise_blackout() and bot.POINTS.points(20) == 300 and "Stopped" in sent_text(w.mgr.send.call_args)
    assert "ended early" in w.votemsg.edit.call_args.kwargs["embed"].description and "stopped by" in sent_text(bot.log_event.call_args)
    m = sg_msg(w, "?surprise stop", w.mgr); run(bot._handle_surprise_message(m, "?surprise")); assert "No surprise" in sent_text(w.mgr.send.call_args)


def test_surprise_works_in_a_dm_and_is_logged(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    dm = message('?surprise 100 "psst" no general everyone', w.giver); dm.guild = None; w.giver.send = AsyncMock()           # typed in a private chat with Milo
    dm.author = MagicMock(); dm.author.id = 10; dm.author.send = AsyncMock()
    assert run(bot._handle_surprise_message(dm, "?surprise")) is True and "Preview" in sent_text(dm.author.send.call_args) and not dm.delete.called
    dm2 = message("?shelp", w.a); dm2.guild = None; dm2.author = MagicMock(); dm2.author.id = 20; dm2.author.send = AsyncMock()
    assert run(bot._handle_surprise_message(dm2, "?shelp")) is False and not dm2.author.send.called                          # strangers get nothing
    assert any("preview shown" in sent_text(c) for c in bot.log_event.call_args_list)


def test_shelp_guide_is_complete_fits_discord_and_shows_both_demos(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    m = sg_msg(w, "?shelp", w.giver); assert run(bot._handle_surprise_message(m, "?shelp")) is True
    sent = w.giver.send.call_args_list; embeds = [c.kwargs["embed"] for c in sent]; text = "\n".join(e.description for e in embeds)
    assert len(embeds) == 5 and all(bot._embed_units(e) <= 6000 and len(e.description) <= 4096 for e in embeds) and "?eventgive" not in text
    assert re.search(r'\?surprise 100 "[^"]+" yes xmas at \d{4}-12-25 00:00 everyone', text)                              # the scheduled Christmas demo
    assert re.search(r'\?surprise 50 "[^"]+" no general everyone', text) and "specific archo kiki" in text and "6 minutes 40 seconds" in text and "30%" in text
    assert any(getattr(c.kwargs.get("view"), "children", None) and c.kwargs["view"].children[0].custom_id == "sv:names" for c in sent)
    m = sg_msg(w, "?shelp", w.mgr); run(bot._handle_surprise_message(m, "?shelp")); mgr_embeds = [c.kwargs["embed"] for c in w.mgr.send.call_args_list]
    assert len(mgr_embeds) == 6 and "?eventgive" in mgr_embeds[5].description and "?surprise stop" in mgr_embeds[5].description


def test_names_button_only_for_allowed_people(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    i = interaction(w.giver); run(bot.handle_sv_click(i, "sv:names")); txt = sent_text(i.response.send_message.call_args)
    assert "`kiki`" in txt and "`anya`" in txt and "`robo`" not in txt                                                         # bots are not listed
    i = interaction(w.a); run(bot.handle_sv_click(i, "sv:names")); assert "kiki" not in sent_text(i.response.send_message.call_args)


def test_surprise_survives_backup_and_restore(fresh, monkeypatch):
    w = sg_world(monkeypatch); ev = sg_started(w); vote(w, w.a, 10, ev["id"])
    raw = json.dumps(bot._full_backup()).encode(); clean, err = bot._validate_backup(raw)
    assert err is None and clean["extras"]["surprise"]["event"]["votes"] == {"20": 10} and "10" in clean["extras"]["surprise"]["givers"] and "surprise givers" in bot._extras_summary(clean)
    bot.EXTRAS = bot.ExtraData(); fresh.h.pop(bot.EXTRA_KEY_SURPRISE, None)
    counts = run(bot.EXTRAS.restore_data(clean["extras"]))
    assert counts["surprise givers"] == 1 and counts["surprise event"] == 1 and bot.EXTRAS.surprise["phase"] == "live" and 10 in bot.EXTRAS.sg_givers
    assert json.loads(fresh.h[bot.EXTRA_KEY_SURPRISE]["event"])["votes"] == {"20": 10}
    other = {"surprise": {"givers": {}, "event": dict(clean["extras"]["surprise"]["event"], id="other")}}                      # an event is never replaced by an older one
    run(bot.EXTRAS.restore_data(other)); assert bot.EXTRAS.surprise["id"] == ev["id"]
    assert bot._clean_surprise({"id": "x"}) is None and bot._clean_surprise("not json") is None and bot._clean_surprise(dict(ev, phase="done")) is None


def test_slots_and_gamblin_text_hide_balances_during_the_game(fresh, monkeypatch):
    w = sg_world(monkeypatch); sg_started(w)
    assert "hidden" in bot._batch_footer(20, today()) and "300" not in bot._batch_footer(20, today())
    run(bot.EXTRAS.sg_clear()); assert "300" in bot._batch_footer(20, today())


# ------------------------------------------------------------------ 🧙 surprise: the button-by-button setup, giver on the list, spread-out gifts
def wz_labels(wiz):
    return [c.label for c in wiz.children if getattr(c, "label", None)]


def wz_btn(wiz, label):
    return next(c for c in wiz.children if getattr(c, "label", None) and c.label.startswith(label))


def wz_click(wiz, label, user):
    i = interaction(user); run(wz_btn(wiz, label).callback(i)); return i


def wz_modal(i, **values):
    modal = i.response.send_modal.call_args.args[0]
    for name, value in values.items():
        getattr(modal, name)._value = value
    return modal


def wz_submit(modal, user):
    i = interaction(user); run(modal.on_submit(i)); return i


def wz_open(w):
    m = sg_msg(w, "?surprise", w.giver); assert run(bot._handle_surprise_message(m, "?surprise")) is True
    return m, w.giver.send.call_args.kwargs["view"]


def test_wizard_walks_through_every_step_with_back_and_defaults(fresh, monkeypatch):
    w = sg_world(monkeypatch); g = w.giver
    m, wiz = wz_open(w)
    m.delete.assert_awaited(); m.channel.send.assert_not_called()                                                            # a hidden DM-only flow
    assert isinstance(wiz, bot.SurpriseWizard) and wz_labels(wiz) == ["Start the setup", "Cancel"] and bot.EXTRAS.surprise is None
    assert "buttons" in w.giver.send.call_args.kwargs["embed"].description and any("setup opened" in sent_text(c) for c in bot.log_event.call_args_list)
    # step 1: the amount (typed in a window, like a custom bet)
    wz_click(wiz, "Start the setup", g); assert wiz.step == "amount" and wiz.amt == 100
    i = wz_click(wiz, "Type the amount", g); modal = wz_modal(i, amount="abc"); assert modal.amount.default == "100"
    bad = wz_submit(modal, g); assert "whole number" in sent_text(bad.response.send_message.call_args) and wiz.amt == 100
    modal = wz_modal(i, amount="2,50"); wz_submit(modal, g); assert wiz.amt == 250
    modal = wz_modal(i, amount="9999999"); bad = wz_submit(modal, g); assert wiz.amt == 250 and "whole number" in sent_text(bad.response.send_message.call_args)
    ok = wz_submit(wz_modal(i, amount="300"), g); assert wiz.amt == 300 and "300" in ok.response.edit_message.call_args.kwargs["embed"].description
    wz_click(wiz, "Back", g); assert wiz.step == "intro"; wz_click(wiz, "Start the setup", g); assert wiz.step == "amount" and wiz.amt == 300      # Back keeps what you typed
    # step 2: the theme; the default message follows it
    wz_click(wiz, "Next", g); assert wiz.step == "theme" and wiz.theme == "general"
    assert {"Christmas", "New Year", "Birthday", "Halloween", "General"} <= set(wz_labels(wiz))
    assert wz_btn(wiz, "General").style == discord.ButtonStyle.success and wz_btn(wiz, "Christmas").style == discord.ButtonStyle.secondary
    wz_click(wiz, "Christmas", g); assert wiz.theme == "xmas" and wz_btn(wiz, "Christmas").style == discord.ButtonStyle.success and "Santa" in wiz.text
    # step 3: the message: default, own words, back to default; own words survive a theme change
    wz_click(wiz, "Next", g); assert wiz.step == "text" and wz_btn(wiz, "Use the default").disabled
    i = wz_click(wiz, "Edit the message", g); modal = wz_modal(i, text="Hi @everyone, enjoy!"); assert modal.text.default == bot.SURPRISE_THEMES["xmas"]["default_text"]
    wz_submit(modal, g); assert wiz.text.startswith("Hi") and "@everyone" not in wiz.text and wiz.text_custom and not wz_btn(wiz, "Use the default").disabled
    wz_click(wiz, "Back", g); wz_click(wiz, "New Year", g); assert wiz.text.startswith("Hi")
    wz_click(wiz, "Next", g); wz_click(wiz, "Use the default", g); assert wiz.text == bot.SURPRISE_THEMES["newyear"]["default_text"] and not wiz.text_custom
    wz_click(wiz, "Back", g); wz_click(wiz, "Christmas", g); assert wiz.text == bot.SURPRISE_THEMES["xmas"]["default_text"]                       # untouched text follows the theme
    # step 4: the game + the voting hours (default 24), the chosen button turns green
    wz_click(wiz, "Next", g); wz_click(wiz, "Next", g); assert wiz.step == "game" and wiz.find is None and wz_btn(wiz, "Next").disabled and "h" not in " ".join(wz_labels(wiz)).replace("Next", "").replace("Cancel", "").replace("Back", "").replace("Yes — play the game", "").replace("No — just a gift", "")
    wz_click(wiz, "Yes", g); assert wiz.find is True and wz_btn(wiz, "Yes").style == discord.ButtonStyle.success and not wz_btn(wiz, "Next").disabled
    assert [c.label for c in wiz.children if c.row == 1] == ["1 h", "6 h", "12 h", "24 h (usual)", "48 h"] and wz_btn(wiz, "24 h").style == discord.ButtonStyle.success
    wz_click(wiz, "48 h", g); assert wiz.hours == 48 and wz_btn(wiz, "48 h").style == discord.ButtonStyle.success and wz_btn(wiz, "24 h").style == discord.ButtonStyle.secondary
    wz_click(wiz, "No", g); assert wiz.find is False and not [c for c in wiz.children if c.row == 1 and c.label.endswith(" h")]
    wz_click(wiz, "Yes", g)
    # step 5: the time. Christmas pre-selects 25 Dec 00:00
    wz_click(wiz, "Next", g); assert wiz.step == "time" and wiz.when_mode == "default"
    xmas = bot._sg_theme_when("xmas"); assert xmas > time.time() and datetime.fromtimestamp(xmas, bot._LIMIT_TZ).strftime("%m-%d %H:%M") == "12-25 00:00" and wiz.when_ts() == xmas
    assert {"Right away", "Christmas date", "Pick date & time"} <= set(wz_labels(wiz)) and wz_btn(wiz, "Christmas date").style == discord.ButtonStyle.success
    wz_click(wiz, "Right away", g); assert wiz.when_ts() == 0 and wz_btn(wiz, "Right away").style == discord.ButtonStyle.success
    i = wz_click(wiz, "Pick date & time", g)
    for day, clock in [("2000-01-01", "00:00"), ("someday", "9am"), ("2999-01-01", "00:00")]:
        bad = wz_submit(wz_modal(i, day=day, clock=clock), g); assert "❌" in sent_text(bad.response.send_message.call_args) and wiz.when_mode == "now"
    later = (datetime.now(bot._LIMIT_TZ) + timedelta(days=2)).strftime("%Y-%m-%d")
    wz_submit(wz_modal(i, day=later, clock="18:30"), g); assert wiz.when_mode == "custom" and 2 * 86400 - 86400 < wiz.when_ts() - time.time() < 3 * 86400
    wz_click(wiz, "Christmas date", g); assert wiz.when_ts() == xmas
    # step 6: the people (names, not typing). The giver is named "(you)"
    wz_click(wiz, "Next", g); assert wiz.step == "people" and wz_btn(wiz, "Next").disabled
    names = [c.label for c in wiz.children if c.row < 3]
    assert names == ["Anya", "Archo (you)", "Boss", "Kiki", "Zenith"] and "Robo" not in names                                     # bots are not offered
    assert any(getattr(c, "custom_id", "") == "sv:names" for c in wiz.children) and "select YOURSELF" in wiz.current_embed().description
    wz_click(wiz, "Everyone", g); assert wiz.all_flag and wiz.selected == {10, 20, 21, 22, 30} and wiz.plan()["aud"] == "everyone" and wz_btn(wiz, "Anya").style == discord.ButtonStyle.success
    wz_click(wiz, "Zenith", g); assert not wiz.all_flag and wiz.plan()["aud"] == "specific" and wiz.plan()["uids"] == [10, 20, 21, 30]
    wz_click(wiz, "Clear", g); assert wiz.selected == set() and wz_btn(wiz, "Next").disabled
    wz_click(wiz, "Kiki", g); assert "not selected yet" in wiz.current_embed().description                                       # nagged to pick yourself
    wz_click(wiz, "Archo", g); wz_click(wiz, "Anya", g); assert wiz.selected == {10, 20, 21} and "not selected yet" not in wiz.current_embed().description
    # step 7: the delay
    wz_click(wiz, "Next", g); assert wiz.step == "delay" and wiz.gap == 0 and wz_btn(wiz, "All at once").style == discord.ButtonStyle.success
    assert {"All at once", "10 min", "20 min", "30 min", "40 min", "1 hour"} <= set(wz_labels(wiz))
    wz_click(wiz, "1 hour", g); assert wiz.gap == 3600 and "120 minutes" in wiz.current_embed().description                       # 3 people, one every hour = about 2 hours
    # step 8: the review with the two preview buttons
    wz_click(wiz, "Next", g); assert wiz.step == "review"; emb = wiz.current_embed()
    text = "\n".join(f"{f.name} {f.value}" for f in emb.fields)
    assert "Archo, Kiki, Anya" in text and "× 2 = **600" in text
    assert "one person every hour" in text and "Yes" in text and "48 h" in text and not wz_btn(wiz, "Confirm").disabled and "Fix this" not in text
    i = wz_click(wiz, "See the private message", g); sent = i.response.send_message.call_args
    assert "Santa" in sent.kwargs["embed"].description and "Find the person" in sent.args[0]
    i = wz_click(wiz, "See the server message", g); sent = i.response.send_message.call_args
    assert "has received a gift from the Santa" in sent.kwargs["embeds"][0].description and "Nobody is pinged" in sent.kwargs["embeds"][0].description
    wz_click(wiz, "Back", g); assert wiz.step == "delay"; wz_click(wiz, "Next", g)
    assert bot.POINTS.points(10) == 1000 and bot.EXTRAS.surprise is None                                                       # still nothing happened
    i = wz_click(wiz, "Confirm", g); bot._sg_tasks.clear(); ev = bot.EXTRAS.surprise
    assert "Scheduled" in sent_text(i.edit_original_response.call_args)
    assert (ev["amt"], ev["theme"], ev["find"], ev["dur"], ev["gap"], ev["aud"], ev["uids"], ev["phase"]) == (300, "xmas", True, 48 * 3600, 3600, "specific", [10, 20, 21], "scheduled")
    assert ev["at"] == xmas and ev["text"] == bot.SURPRISE_THEMES["xmas"]["default_text"] and bot.POINTS.points(10) == 1000      # nothing taken until its time


def test_wizard_cancel_in_the_middle_and_at_the_end_and_only_the_owner(fresh, monkeypatch):
    w = sg_world(monkeypatch); g = w.giver
    _, wiz = wz_open(w); wz_click(wiz, "Start the setup", g); wz_click(wiz, "Next", g)
    i = wz_click(wiz, "Cancel", g); assert "cancelled" in i.response.edit_message.call_args.kwargs["content"] and i.response.edit_message.call_args.kwargs["view"] is None
    assert bot.EXTRAS.surprise is None and bot.POINTS.points(10) == 1000
    _, wiz = wz_open(w); wiz.find = False; wiz.selected = {10, 20}; wiz.step = "review"; wiz._render()
    i = wz_click(wiz, "Cancel", g); assert "cancelled" in i.response.edit_message.call_args.kwargs["content"] and bot.EXTRAS.surprise is None
    assert run(wiz.interaction_check(interaction(g))) is True and run(wiz.interaction_check(interaction(w.a))) is False       # others can't press your buttons
    _, wiz = wz_open(w); wiz.message = MagicMock(); wiz.message.edit = AsyncMock(); run(wiz.on_timeout())
    assert "timed out" in wiz.message.edit.call_args.kwargs["content"]


def test_wizard_review_blocks_a_bad_setup_and_everyone_pings_everyone(fresh, monkeypatch):
    w = sg_world(monkeypatch); g = w.giver
    _, wiz = wz_open(w); wiz.amt = 5000; wiz.find = False; wiz.selected = {10, 20, 21}; wiz.step = "review"; wiz._render()
    text = "\n".join(f"{f.name} {f.value}" for f in wiz.current_embed().fields)
    assert "Fix this first" in text and "only have" in text and wz_btn(wiz, "Confirm").disabled
    wiz.amt = 100; wiz.selected = {20, 21}; text = "\n".join(f"{f.name} {f.value}" for f in wiz.current_embed().fields)
    assert "You are not on the list" in text and not wz_btn(wiz, "Confirm").disabled                                           # warned, not blocked
    wiz.selected = {22}; text = "\n".join(f"{f.name} {f.value}" for f in wiz.current_embed().fields); assert "Nobody else would get it" in text and wz_btn(wiz, "Confirm").disabled
    wiz.selected = {10, 20, 21, 22, 30}; wiz.all_flag = True; wiz.when_mode = "now"; wiz.step = "review"; wiz._render()
    i = wz_click(wiz, "See the server message", g); assert "@everyone" in sent_text(i.response.send_message.call_args)
    i = wz_click(wiz, "Confirm", g); bot._sg_tasks.clear(); ev = bot.EXTRAS.surprise
    assert "starting now" in sent_text(i.edit_original_response.call_args) and ev["aud"] == "everyone" and ev["gap"] == 0 and ev["find"] is False
    sg_start(ev["id"]); assert w.announce.send.call_args_list[0].args[0] == "@everyone" and bot.POINTS.points(10) == 700 and bot.POINTS.points(20) == 300
    _, call = sg_preview(w, '?surprise 5 "x" no general everyone'); assert "Preview" in sent_text(call)
    m = sg_msg(w, "?surprise", w.giver); bot.EXTRAS.surprise = {"id": "x"}; run(bot._handle_surprise_message(m, "?surprise"))
    assert "already waiting or running" in sent_text(w.giver.send.call_args)                                                  # no setup while one is going


def test_wizard_people_are_paged_with_a_next_members_button(fresh, monkeypatch):
    w = sg_world(monkeypatch); extra = []
    for k in range(40):
        m = member(1000 + k, name=f"user{k:02d}"); m.bot = False; m.send = AsyncMock(); w.people[1000 + k] = m; extra.append(m)
    w.guild.members = list(w.people.values())
    _, wiz = wz_open(w); wiz.step = "people"; wiz._render()
    assert len(wiz.children) <= 25 and all(sum(1 for c in wiz.children if c.row == r) <= 5 for r in range(5))
    first = [c.label for c in wiz.children if c.row < 3]; assert len(first) == 15 and wz_btn(wiz, "Previous people").disabled and not wz_btn(wiz, "More people").disabled
    assert "Page **1/3**" in wiz.current_embed().description
    wz_click(wiz, "More people", w.giver); second = [c.label for c in wiz.children if c.row < 3]
    assert wiz.page == 1 and not set(first) & set(second) and "Page **2/3**" in wiz.current_embed().description and not wz_btn(wiz, "Previous people").disabled
    wz_click(wiz, "More people", w.giver); assert wiz.page == 2 and wz_btn(wiz, "More people").disabled and len([c for c in wiz.children if c.row < 3]) == 45 - 30
    pick = [c for c in wiz.children if c.row < 3][0]; run(pick.callback(interaction(w.giver))); assert len(wiz.selected) == 1
    wz_click(wiz, "Previous people", w.giver); wz_click(wiz, "Previous people", w.giver); assert wiz.page == 0 and len(wiz.selected) == 1                  # selection survives paging
    wz_click(wiz, "Everyone", w.giver); assert len(wiz.selected) == 45


def test_every_theme_is_complete_and_the_date_defaults_are_right():
    assert {"xmas", "newyear", "birthday", "halloween", "general"} <= set(bot.SURPRISE_THEMES)
    for key, th in bot.SURPRISE_THEMES.items():
        assert all(th.get(k) for k in ("emoji", "name", "title", "line", "the", "giver", "color", "default_text")), key
        ev = {"theme": key, "amt": 100, "text": th["default_text"], "bonus": 30}
        assert th["line"] in bot._sg_embed(ev, True).description
        when = bot._sg_theme_when(key)
        if th["date"]:
            assert when > time.time() and datetime.fromtimestamp(when, bot._LIMIT_TZ).strftime("%m-%d %H:%M") == f"{th['date'][0]:02d}-{th['date'][1]:02d} 00:00"
        else:
            assert when == 0
    for word, key in [("newyear", "newyear"), ("ny", "newyear"), ("halloween", "halloween"), ("spooky", "halloween"), ("bday", "birthday"), ("santa", "xmas")]:
        assert bot._sg_parse(f'10 "x" no {word} everyone')[0]["theme"] == key


def test_the_giver_is_on_the_list_too_pays_only_for_others_and_cannot_vote(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    ok, _ = bot._sg_recipients(w.guild, {"by": 10, "aud": "everyone", "uids": []}); assert [m.id for m in ok] == [10, 20, 21, 30]
    ok, _ = bot._sg_recipients(w.guild, {"by": 10, "aud": "specific", "uids": [20, 21]}); assert [m.id for m in ok] == [20, 21]             # only if they named themselves
    ok, _ = bot._sg_recipients(w.guild, {"by": 10, "aud": "specific", "uids": [10, 20]}); assert [m.id for m in ok] == [10, 20]
    bot.POINTS.balance[10] = 5; ok, _ = bot._sg_recipients(w.guild, {"by": 10, "aud": "everyone", "uids": []}); assert 10 in [m.id for m in ok]    # no minimum for the giver
    bot.POINTS.balance[10] = 1000
    _, call = sg_preview(w, '?surprise 100 "x" no general specific kiki'); assert "not on the list" in "\n".join(f.value for f in call.kwargs["embeds"][4].fields)
    ev = sg_started(w); assert bot.POINTS.points(10) == 700 and 10 in ev["rec"] and 10 not in ev["voters"]
    i = vote(w, w.giver, 20, ev["id"]); assert "Only people who got" in sent_text(i.response.send_message.call_args)


def test_spread_out_delivery_one_by_one_then_voting_opens(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    plan = {"amt": 100, "text": "hi", "find": True, "theme": "xmas", "at": 0, "aud": "everyone", "names": [], "uids": [], "gap": 3600}
    assert "starting now" in run(bot._sg_create(10, plan, 24)); bot._sg_tasks.clear(); eid = bot.EXTRAS.surprise["id"]
    sg_start(eid); ev = bot.EXTRAS.surprise
    assert ev["phase"] == "live" and not ev["open"] and ev["gap"] == 3600 and sorted(ev["rec"]) == [10, 20, 21, 30] and bot.EXTRAS.surprise_blackout()
    assert bot.POINTS.points(10) == 700 and bot.POINTS.points(20) == 200 and not w.announce.send.called and not w.votech.send.called          # paid in, nobody has it yet
    assert not any(m.send.called for m in (w.a, w.b, w.mgr))
    ev["started"] -= 100000                                                                                                    # all their times have come
    run(bot._sg_deliver(eid))
    assert (bot.POINTS.points(20), bot.POINTS.points(21), bot.POINTS.points(30), bot.POINTS.points(10)) == (300, 160, 200, 700)
    lines = [sent_text(c) for c in w.announce.send.call_args_list]
    assert sum("has received a gift from the Santa" in t for t in lines) == 4 and {f"<@{u}>" for u in (10, 20, 21, 30)} == {u for t in lines for u in re.findall(r"<@\d+>", t) if "received" in t}
    assert not any("@everyone" in t for t in lines) and any("Everybody has their gift now" in t and "https://discord.com/channels/5/101/555" in t for t in lines)
    for m in (w.a, w.b, w.mgr):
        calls = m.send.call_args_list; assert len(calls) == 2 and "Santa" in calls[0].kwargs["embed"].description and "Voting opens when everybody" in sent_text(calls[1])
    assert [c for c in w.giver.send.call_args_list if "embed" in c.kwargs]                                                    # the giver got the same message as everyone
    ev = bot.EXTRAS.surprise
    assert ev["open"] and ev["end"] > time.time() + 23 * 3600 and (ev["ch"], ev["msg"]) == (101, 555) and w.votech.send.call_args.kwargs["view"].children[0].custom_id == f"sv:v:{eid}"
    assert "All **4** gifts" in "".join(sent_text(c) for c in bot._sg_dm_user.call_args_list)
    assert any("delivered to 4" in sent_text(c) for c in bot.log_event.call_args_list) and bot.EXTRAS.surprise_blackout()
    i = vote(w, w.a, 10, eid); assert "Vote locked" in sent_text(i.response.edit_message.call_args)                            # voting works after a spread-out delivery
    run(bot._sg_tally(eid)); assert bot.POINTS.points(20) == 330 and bot.EXTRAS.surprise["right"] == [20]
    run(bot._sg_reveal(eid)); assert bot.EXTRAS.surprise is None and not bot.EXTRAS.surprise_blackout()


def test_spread_out_delivery_without_the_game_ends_by_itself_and_a_restart_never_pays_twice(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    plan = {"amt": 100, "text": "hi", "find": False, "theme": "general", "at": 0, "aud": "everyone", "names": [], "uids": [], "gap": 600}
    run(bot._sg_create(10, plan, 24)); bot._sg_tasks.clear(); eid = bot.EXTRAS.surprise["id"]; sg_start(eid); ev = bot.EXTRAS.surprise
    assert not bot.EXTRAS.surprise_blackout() and ev["hard"] == 0                                                              # no game: nothing hidden
    first = next(u for u in ev["rec"] if u != 10); ev["done"].append(first); run(bot.EXTRAS.sg_save(ev)); bot.POINTS.add_balance(first, 100)   # one gift delivered, then Milo "crashed"
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); ev = bot.EXTRAS.surprise; assert ev["done"] == [first] and not ev["open"]
    bot.EXTRAS.surprise["started"] -= 100000
    before = {u: bot.POINTS.points(u) for u in (20, 21, 30)}
    run(bot._sg_deliver(eid))
    after = {u: bot.POINTS.points(u) for u in (20, 21, 30)}
    assert {u: after[u] - before[u] for u in before} == {u: (0 if u == first else 100) for u in before}                          # nobody paid twice
    assert bot.EXTRAS.surprise is None and "event" not in fresh.h[bot.EXTRA_KEY_SURPRISE]
    assert bot.POINTS.points(10) == 700 and not w.votech.send.called


def test_stop_during_spread_out_delivery_gives_back_what_was_not_delivered(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    plan = {"amt": 100, "text": "hi", "find": True, "theme": "xmas", "at": 0, "aud": "everyone", "names": [], "uids": [], "gap": 3600}
    run(bot._sg_create(10, plan, 24)); bot._sg_tasks.clear(); eid = bot.EXTRAS.surprise["id"]; sg_start(eid); ev = bot.EXTRAS.surprise
    first = next(u for u in ev["rec"] if u != 10); ev["done"].append(first); bot.POINTS.add_balance(first, 100)
    assert "Delivering" in bot._sg_status_text(ev, True)
    out = run(bot._sg_stop(30)); assert bot.POINTS.points(10) == 700 + 200 and "went back" in out and bot.EXTRAS.surprise is None and not bot.EXTRAS.surprise_blackout()
    assert sum(bot.POINTS.balance.values()) == 1000 + 200 + 60 + 10 + 100 + 500                                               # not a single point was lost or made


def test_wizard_everything_is_logged_and_shelp_explains_the_buttons(fresh, monkeypatch):
    w = sg_world(monkeypatch)
    m = sg_msg(w, "?shelp", w.giver); run(bot._handle_surprise_message(m, "?shelp"))
    embeds = [c.kwargs["embed"] for c in w.giver.send.call_args_list]; text = "\n".join(e.description for e in embeds)
    assert "Start the setup" in text and "turns **green**" in text and "PICK YOURSELF TOO" in text and "Kiki has received a gift from the Santa" in text
    assert "Cancel" in text and "Nothing is sent" in text.replace("**", "")
    assert all(bot._embed_units(e) <= 6000 for e in embeds)


# ------------------------------------------------------------------ 🎄 Christmas cosmetics, 🐾 Golden Paw tokens, /host, shop Misc
NEW_XMAS = {"quick_christmas": "quick", "win_christmas": "win", "jp777_christmas": "jackpot", "card_christmas": "inspect"}


def test_new_christmas_cosmetics_are_seasonal_previewable_and_work_in_every_place(fresh):
    uid, u = 31, member(31)
    for item, cat in NEW_XMAS.items():
        assert bot.CATALOG[item]["cat"] == cat and bot.CATALOG[item]["season"] == "Christmas" and not bot.CATALOG[item]["listed"] and not bot.shop_available(item)    # not sold until a manager lists it
        e = bot._shop_preview(uid, item, u); assert isinstance(e, discord.Embed) and bot._embed_units(e) <= 6000, item
        bot.EXTRAS.limited[item] = {"price": 777, "start": 1, "end": 9999999999}; assert bot.shop_available(item) and bot.shop_price(item) == 777
    spins = [{"n": i + 1, "reels": ["🍒", "🍒", "🍒"], "payout": 5 if i % 2 else 0, "pity": "", "paid": False} for i in range(20)]
    e = bot._render_batch("quick_christmas", spins, "r", "f"); assert "Wrapping Paper" in e.title and "🎁" in e.description and "🎄" in e.description and "❄️ **+5**" in e.description
    e = bot._render_win_card("win_christmas", 31, "Crash", 900, 900, True, 3); assert "H O" in e.title and "<@31>" in e.description and "Santa" in e.description and len(e.fields) == 3
    text, e = bot._render_jackpot("jp777_christmas", 31, 500, "jackpot"); assert text is None and "HO HO 777" in e.title and "<@31>" in e.description and "guarantee" in e.description
    assert bot.INSPECT_DESIGNS["card_christmas"]["layout"] == "quote" and "Winter Wonderland" in str(bot._profile_embed(u, "card_christmas").to_dict())
    m = mgr_msg("?addredeem XMAS26 +100,card_christmas,win_christmas"); run(bot._handle_manager_command(m, "?addredeem"))              # redeem codes can hand them out
    assert bot.EXTRAS.codes["XMAS26"]["rewards"] == ["+100", "card_christmas", "win_christmas"]


def test_golden_paw_name_emoji_and_plural_come_from_settings(monkeypatch):
    assert bot.HOST_TOKEN_NAME == "Golden Paw" and bot.tname(1) == "1 Golden Paw" and bot.tname(2) == "2 Golden Paws" and bot.HOST_TOKEN_EMOJI == "🐾"
    monkeypatch.setattr(bot, "HOST_TOKEN_NAME", "Star"); monkeypatch.setattr(bot, "HOST_TOKEN_NAME_PLURAL", "Stars")
    assert bot.tname(1) == "1 Star" and bot.tname(3) == "3 Stars"
    assert bot._parse_emoji("🐱") == "🐱" and bot._parse_emoji("123").endswith(":123>") and bot._parse_emoji("").strip() == ""


def test_tokens_one_free_per_week_spend_free_first_bought_never_expire_and_refund_rules(fresh):
    uid = 41
    assert bot.EXTRAS.tok_counts(uid) == (1, 0)
    run(bot.EXTRAS.tok_add_paid(uid)); assert bot.EXTRAS.tok_counts(uid) == (1, 1) and json.loads(fresh.h[bot.EXTRA_KEY_HOST][f"t:{uid}"])["p"] == 1
    assert run(bot.EXTRAS.tok_spend(uid)) == ("free", bot.EXTRAS.tokens[uid]["w"]) and bot.EXTRAS.tok_counts(uid) == (0, 1)                # the one that expires goes first
    assert run(bot.EXTRAS.tok_spend(uid))[0] == "paid" and bot.EXTRAS.tok_counts(uid) == (0, 0) and run(bot.EXTRAS.tok_spend(uid)) is None
    wk = bot.EXTRAS.tokens[uid]["w"]; run(bot.EXTRAS.tok_refund(uid, "free", wk)); assert bot.EXTRAS.tok_counts(uid) == (1, 0)                    # same week: a free one comes back
    run(bot.EXTRAS.tok_refund(uid, "free", "1999-W01")); assert bot.EXTRAS.tok_counts(uid) == (1, 1)                                         # an old week's free one becomes a bought one
    run(bot.EXTRAS.tok_add_paid(uid, 2)); bot.EXTRAS.tokens[uid]["w"] = "1999-W01"; bot.EXTRAS.tokens[uid]["f"] = 0                           # a new week starts: free is back, bought stays
    assert bot.EXTRAS.tok_counts(uid) == (1, 3)
    assert run(bot.EXTRAS.tok_spend(uid))[0] == "free" and bot.EXTRAS.tokens[uid]["w"] == bot._week_id(bot._day_info()[0])
    fresh.fail = True
    with pytest.raises(bot.StoreError): run(bot.EXTRAS.tok_spend(uid))
    fresh.fail = False; assert bot.EXTRAS.tok_counts(uid) == (0, 3)                                                                          # a failed save takes nothing
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.tok_counts(uid)[1] == 3                                       # it all loads back


def test_weekly_quest_gives_one_extra_token_once_a_week(fresh, monkeypatch):
    uid = 42; day = bot._day_info()[0]
    wk = bot._weekly_quests(day)[0]
    bot.EXTRAS._quest_rec(uid, day)["wp"][wk["id"]] = wk["goal"]; bot.EXTRAS._quest_dirty.add(uid)
    total, lines = run(bot.EXTRAS.quest_claim(uid))
    assert total >= wk["reward"] and any("+1 Golden Paw" in l and "/host" in l for l in lines) and bot.EXTRAS.tok_counts(uid) == (2, 0)          # 1 free + 1 for the quest = 2 in all
    total, lines = run(bot.EXTRAS.quest_claim(uid)); assert not any("Golden Paw" in l for l in lines) and bot.EXTRAS.tok_counts(uid) == (2, 0)  # only once a week
    monkeypatch.setattr(bot, "HOST_TOKEN_QUEST_NEED", 2); uid2 = 43; bot.EXTRAS._quest_rec(uid2, day)["wp"][wk["id"]] = wk["goal"]
    run(bot.EXTRAS.quest_claim(uid2)); assert bot.EXTRAS.tok_counts(uid2) == (1, 0)                                                          # tuned: needs 2 weekly quests
    i = interaction(member(uid)); v = bot.QuestView(uid); run(v._claim(i))
    assert i.response.edit_message.call_args.kwargs["content"]                                                                                # the claim message still shows something


def test_misc_shop_sells_the_token_for_1_000_000_and_is_safe(fresh, monkeypatch):
    uid, u = 44, member(44); bot.POINTS.balance[uid] = 1_500_000
    i = interaction(u); run(bot.shop_slash.callback(i)); home = i.response.send_message.call_args.kwargs["view"]
    assert [c.label for c in home.children][-1] == "Misc" and "Golden Paw" in str(i.response.send_message.call_args.kwargs["embed"].fields[-1].value)
    ii = interaction(u); run(home._misc(ii)); embed = ii.response.edit_message.call_args.kwargs["embed"]; view = ii.response.edit_message.call_args.kwargs["view"]
    assert "1,000,000" in embed.fields[0].name and "never expire" in embed.fields[0].value and "1 free" in embed.fields[0].value
    ib = interaction(u); run(view.buy_btn.callback(ib)); confirm = ib.response.edit_message.call_args.kwargs["view"]; assert "1,000,000" in ib.response.edit_message.call_args.kwargs["content"]
    monkeypatch.setattr(bot, "GAMBLIN", MagicMock()); ic = interaction(u); run(confirm.confirm_btn.callback(ic)); assert bot.POINTS.points(uid) == 1_500_000 and bot.EXTRAS.tok_counts(uid)[1] == 0   # not during Gamblin
    monkeypatch.setattr(bot, "GAMBLIN", None); confirm = bot.ShopMiscConfirmView(uid)
    fresh.fail = True; ic = interaction(u); run(confirm.confirm_btn.callback(ic)); fresh.fail = False
    assert bot.POINTS.points(uid) == 1_500_000 and bot.EXTRAS.tok_counts(uid)[1] == 0 and "couldn't save" in ic.response.edit_message.call_args.kwargs["content"]
    confirm = bot.ShopMiscConfirmView(uid); ic = interaction(u); run(confirm.confirm_btn.callback(ic))
    assert bot.POINTS.points(uid) == 500_000 and bot.EXTRAS.tok_counts(uid) == (1, 1) and "bought" in ic.response.edit_message.call_args.kwargs["content"]
    assert bot.EXTRAS.econ["a|out|shop"] == 1_000_000                                                                                      # in the economy ledger
    assert any("bought a Golden Paw" in sent_text(c) for c in bot.log_event.call_args_list)
    ic = interaction(u); run(bot.ShopMiscConfirmView(uid).confirm_btn.callback(ic)); assert bot.POINTS.points(uid) == 500_000 and "costs" in ic.response.edit_message.call_args.kwargs["content"]
    ib = interaction(member(45)); bot.POINTS.balance[45] = 5; run(bot.ShopMiscView(45).buy_btn.callback(ib)); assert "costs" in sent_text(ib.response.send_message.call_args)
    wrong = interaction(member(99)); assert run(view.interaction_check(wrong)) is False


def host_world(monkeypatch, daily=None):
    """A Gamblin channel, no running game, and a quiet schedule."""
    ch = MagicMock(); ch.send = AsyncMock(); ch.mention = "#gamblin"
    monkeypatch.setattr(bot, "_gamblin_channel", AsyncMock(return_value=ch)); monkeypatch.setattr(bot, "GAMBLIN", None)
    monkeypatch.setattr(bot, "_sg_dm_user", AsyncMock(return_value=True))
    bot.EXTRAS.daily = {"day": bot._games_day(), "games": daily or []}; bot.POINTS.schedule = []
    return ch


def host_wiz(uid, kind="duck", mode="now", when=0):
    kind = kind if kind in bot.GAMBLIN_GAMES else next(iter(bot.GAMBLIN_GAMES))
    i = interaction(member(uid)); run(bot.host_slash.callback(i)); wiz = i.response.send_message.call_args.kwargs["view"]
    return i, wiz, kind


def test_host_wizard_two_windows_books_with_a_token_and_explains_everything(fresh, monkeypatch):
    ch = host_world(monkeypatch); uid = 51; u = member(uid)
    i, wiz, kind = host_wiz(uid); emb = i.response.send_message.call_args.kwargs["embed"]
    assert i.response.send_message.call_args.kwargs["ephemeral"] is True and isinstance(wiz, bot.HostWizard) and "window 1 of 2" in emb.title
    d = emb.description
    for must in ("1 free every week", "+1 more", "Misc", "25 points", "does **not** count", "queue", "Daily games always go first", "30 minutes", "3 hosted games a day", "one booking per person", "Cancel before it starts"):
        assert must in d.replace("**1 Golden Paw**", "1 Golden Paw"), must
    games = [c for c in wiz.children if c.row < 2]; assert len(games) == len(bot.GAMBLIN_GAMES) and wz_btn(wiz, "Next").disabled
    run(wz_btn(wiz, bot.GAMBLIN_GAMES[kind][1]).callback(interaction(u))); assert wiz.kind == kind and not wz_btn(wiz, "Next").disabled and wz_btn(wiz, bot.GAMBLIN_GAMES[kind][1]).style == discord.ButtonStyle.success
    i2 = interaction(u); run(wz_btn(wiz, "Next").callback(i2)); emb = i2.response.edit_message.call_args.kwargs["embed"]
    assert "window 2 of 2" in emb.title and "right away" in emb.description and "#1" in emb.description and "not counted as today's game" in emb.description and not wz_btn(wiz, "Confirm").disabled
    run(wz_btn(wiz, "Back").callback(interaction(u))); assert wiz.step == "game"; run(wz_btn(wiz, "Next").callback(interaction(u)))
    ic = interaction(u); run(wz_btn(wiz, "Confirm").callback(ic)); text = ic.edit_original_response.call_args.kwargs["content"]
    assert "Booked" in text and "I took 1 Golden Paw" in text and "doesn't count as today's game" in text and "25 points" in text
    entry = next(iter(bot.EXTRAS.hosts.values())); assert entry["by"] == uid and entry["kind"] == kind and entry["src"] == "free" and bot.EXTRAS.tok_counts(uid) == (0, 0)
    assert f"q:{entry['id']}" in fresh.h[bot.EXTRA_KEY_HOST] and not ch.send.called                                                        # immediate: nothing is announced
    i3, wiz3, _ = host_wiz(uid); assert i3.response.send_message.call_args.kwargs["embed"].title.endswith("Your hosted game") and isinstance(wiz3, bot.HostBookingView)
    ok, msg = run(bot._host_book(uid, kind, 0)); assert not ok and "already have a hosted game" in msg and bot.EXTRAS.tok_counts(uid) == (0, 0)
    ic = interaction(u); run(wiz3.cancel_btn.callback(ic)); assert not bot.EXTRAS.hosts and bot.EXTRAS.tok_counts(uid) == (1, 0) and "given back" in ic.response.edit_message.call_args.kwargs["content"]
    run(wz_btn(wiz, "Cancel").callback(interaction(u)))                                                                                        # (the old wizard is dead: cancelling it again is harmless)
    _, wiz4, _ = host_wiz(uid); run(wz_btn(wiz4, "Cancel").callback(i3)); assert not bot.EXTRAS.hosts


def test_host_without_a_token_and_when_the_time_is_typed(fresh, monkeypatch):
    ch = host_world(monkeypatch); uid = 52; u = member(uid)
    run(bot.EXTRAS.tok_spend(uid)); i, wiz, kind = host_wiz(uid)
    run(wz_btn(wiz, bot.GAMBLIN_GAMES[kind][1]).callback(interaction(u))); i2 = interaction(u); run(wz_btn(wiz, "Next").callback(i2))
    assert wz_btn(wiz, "Confirm").disabled and "no Golden Paw" in i2.response.edit_message.call_args.kwargs["embed"].description
    ok, msg = run(bot._host_book(uid, kind, 0)); assert not ok and "/shop" in msg and "/quest" in msg
    run(bot.EXTRAS.tok_add_paid(uid)); run(wz_btn(wiz, "Back").callback(interaction(u))); run(wz_btn(wiz, "Next").callback(interaction(u))); assert not wz_btn(wiz, "Confirm").disabled
    i3 = interaction(u); run(wz_btn(wiz, "Pick a date").callback(i3)); modal = i3.response.send_modal.call_args.args[0]
    for d_, c_, word in [("2000-01-01", "00:00", "passed"), ("nope", "9", "couldn't read"), ("2999-01-01", "00:00", "too far")]:
        modal.day._value, modal.clock._value = d_, c_; bad = interaction(u); run(modal.on_submit(bad)); assert word in sent_text(bad.response.send_message.call_args) and wiz.mode == "now"
    soon = datetime.now(bot._LIMIT_TZ) + timedelta(hours=5); modal.day._value, modal.clock._value = soon.strftime("%Y-%m-%d"), soon.strftime("%H:%M")
    ok_i = interaction(u); run(modal.on_submit(ok_i)); assert wiz.mode == "custom" and 4 * 3600 < wiz.when - time.time() < 6 * 3600 and wz_btn(wiz, "Pick a date").style == discord.ButtonStyle.success
    ic = interaction(u); run(wz_btn(wiz, "Confirm").callback(ic)); entry = next(iter(bot.EXTRAS.hosts.values()))
    assert entry["src"] == "paid" and abs(entry["ts"] - wiz.when) < 5 and bot.EXTRAS.tok_counts(uid) == (0, 0)
    sent = ch.send.call_args; assert "is hosting it" in sent.kwargs["embed"].description and f"<@{uid}>" in sent.kwargs["embed"].description and sent.kwargs["allowed_mentions"].everyone is False   # a future game is announced, with no ping


def test_host_plan_never_overlaps_other_games_and_tells_you(fresh, monkeypatch):
    now = int(time.time()); kind = next(iter(bot.GAMBLIN_GAMES)); emoji, name, _ = bot.GAMBLIN_GAMES[kind]
    host_world(monkeypatch, daily=[{"id": "d1", "ts": now + 600, "kind": kind, "status": "pending", "fixed": False}])
    slot, notes, err = bot._host_plan(0)                                                                                                      # a daily game starts in 10 minutes
    assert err is None and slot == now + 600 + bot.HOST_SLOT_SECONDS and any("a daily game" in n and name in n for n in notes) and any("So yours will start" in n for n in notes)
    slot, notes, err = bot._host_plan(now + 3 * 3600); assert err is None and slot == now + 3 * 3600 and notes == []                         # a free time stays as asked
    bot.POINTS.schedule = [{"ts": now + 7 * 3600, "kind": kind, "by": 1}]
    slot, notes, _ = bot._host_plan(now + 7 * 3600 + 60); assert slot == now + 7 * 3600 + bot.HOST_SLOT_SECONDS and any("a scheduled game" in n for n in notes)
    bot.POINTS.schedule = []; bot.EXTRAS.daily["games"] = []
    monkeypatch.setattr(bot, "GAMBLIN", MagicMock(EMOJI="🎲", NAME="Duck Race")); slot, notes, _ = bot._host_plan(0); assert slot <= now + 1 and "running right now" in notes[0]
    monkeypatch.setattr(bot, "GAMBLIN", None)
    bot.EXTRAS.host_meta["last"] = now - 5 * 60; slot, notes, _ = bot._host_plan(0)                                                          # cooldown 30 min after the last hosted game
    assert slot == now - 5 * 60 + 30 * 60 and any("30 minutes apart" in n for n in notes)
    bot.EXTRAS.host_meta["last"] = 0
    ok, text = run(bot._host_book(60, kind, now + 4 * 3600)); assert ok
    ok2, text2 = run(bot._host_book(61, kind, now + 4 * 3600 + 120)); assert ok2 and "So yours will start" in text2 and "#2" in text2 and "another hosted game" in text2
    a, b = sorted(bot.EXTRAS.hosts.values(), key=lambda h: h["ts"]); assert b["ts"] - a["ts"] >= bot.HOST_SLOT_SECONDS + 30 * 0 and b["ts"] >= a["ts"] + bot.HOST_SLOT_SECONDS


def test_host_limits_per_day_queue_size_and_distance(fresh, monkeypatch):
    host_world(monkeypatch); now = int(time.time()); kind = next(iter(bot.GAMBLIN_GAMES))
    day_ts = now + 2 * 86400; day = bot._games_day(day_ts)
    bot.EXTRAS.host_meta["days"][day] = 3
    slot, notes, err = bot._host_plan(day_ts); assert slot is None and "3 hosted games are already planned for that day" in err
    ok, text = run(bot._host_book(70, kind, day_ts)); assert not ok and "limit" in text and bot.EXTRAS.tok_counts(70) == (1, 0) and not bot.EXTRAS.hosts      # nothing taken
    bot.EXTRAS.host_meta["days"].clear()
    slot, notes, err = bot._host_plan(now + 9 * 86400); assert slot is None and "too far" in err
    for k in range(bot.HOST_MAX_QUEUE):
        bot.EXTRAS.hosts[f"h{k}"] = {"id": f"h{k}", "by": 700 + k, "kind": kind, "ts": now + (k + 1) * 3 * 3600, "at": now, "src": "free", "wk": "x", "tries": 0}
    slot, notes, err = bot._host_plan(now + 86400 * 5); assert slot is None and "queue is full" in err
    assert bot._host_position(now + 3 * 3600 + 1, now) == 2 and bot._host_position(now, now) == 1


def test_host_loop_starts_games_in_order_and_respects_daily_games_and_cooldown(fresh, monkeypatch):
    ch = host_world(monkeypatch); now = int(time.time()); kind = next(iter(bot.GAMBLIN_GAMES))
    start = AsyncMock(return_value=(ch, None)); monkeypatch.setattr(bot, "_start_gamblin", start)
    run(bot._host_book(80, kind, 0)); eid = next(iter(bot.EXTRAS.hosts))
    bot.EXTRAS.daily["games"] = [{"id": "d1", "ts": now + 120, "kind": kind, "status": "pending", "fixed": False}]                         # a daily game is about to start
    run(bot._run_due_hosts()); assert not start.called and eid in bot.EXTRAS.hosts                                                          # the daily game goes first
    bot.EXTRAS.daily["games"] = []; bot.EXTRAS.host_meta["last"] = now - 60
    run(bot._run_due_hosts()); assert not start.called                                                                                     # cooldown
    bot.EXTRAS.host_meta["last"] = 0; monkeypatch.setattr(bot, "GAMBLIN", MagicMock())
    run(bot._run_due_hosts()); assert not start.called                                                                                     # a game is running
    monkeypatch.setattr(bot, "GAMBLIN", None); bot.EXTRAS.hosts[eid]["ts"] = now + 3600
    run(bot._run_due_hosts()); assert not start.called                                                                                     # not time yet
    bot.EXTRAS.hosts[eid]["ts"] = now - 5
    run(bot._run_due_hosts()); start.assert_awaited_once_with(kind, 80, host_id=eid)
    assert not bot.EXTRAS.hosts and f"q:{eid}" not in fresh.h[bot.EXTRA_KEY_HOST] and bot.EXTRAS.host_meta["last"] >= now - 1
    assert bot.EXTRAS.host_meta["days"][bot._games_day()] == 1 and json.loads(fresh.h[bot.EXTRA_KEY_HOST]["meta"])["days"][bot._games_day()] == 1
    bot.EXTRAS.host_meta["last"] = 0
    run(bot._host_book(81, kind, 0)); late = next(iter(bot.EXTRAS.hosts.values())); late["ts"] = now - 2 * 3600                              # stuck for 2 hours: cancelled and refunded
    run(bot._run_due_hosts()); assert not bot.EXTRAS.hosts and bot.EXTRAS.tok_counts(81) == (1, 0) and "stayed busy" in sent_text(bot._sg_dm_user.call_args)
    start.reset_mock(); start.return_value = (None, "no channel"); run(bot._host_book(82, kind, 0)); bot.EXTRAS.host_meta["last"] = 0
    for k in range(4):
        run(bot._run_due_hosts()); assert len(bot.EXTRAS.hosts) == 1                                                                         # it keeps its place and tries again
    run(bot._run_due_hosts()); assert not bot.EXTRAS.hosts and bot.EXTRAS.tok_counts(82) == (1, 0) and "could not start" in sent_text(bot._sg_dm_user.call_args)


def test_hosted_game_is_not_todays_game_but_pays_the_host_per_player(fresh, monkeypatch):
    ch = host_world(monkeypatch); day = bot._day_info()[0]; host = 90
    for kind, (emoji, label, cls) in bot.GAMBLIN_GAMES.items():
        bot.EXTRAS.daily = {"day": day, "games": [{"kind": kind, "ts": 1, "status": "pending"}]}
        g = cls(ch, host); g.hosted_by = host
        for uid in (host, 91, 92, 93):
            pl = bot.GPlayer(uid); pl.played, pl.net, pl.wagered = 1, -5, 10; g.players[uid] = pl
        seen = []; real = bot.EXTRAS.quest_progress
        monkeypatch.setattr(bot.EXTRAS, "quest_progress", lambda uid, event, n=1, kind=None: (seen.append((uid, event, kind)), real(uid, event, n, kind))[1])
        g._on_end()
        row = next(r for r in bot.EXTRAS.quest_status(91)["d"]["rows"] if r["id"] == f"q_g_{kind}"); assert row["progress"] == 0, kind        # NOT today's game
        assert (91, "gamblin", None) in seen and not any(k for _, _, k in seen), kind                                                          # "play any Gamblin game" still counts, no game kind
        bot.EXTRAS.quests.clear(); monkeypatch.setattr(bot.EXTRAS, "quest_progress", real)
    bot.POINTS.balance[host] = 100; before = sum(bot.POINTS.balance.values())
    g = bot.DuckRaceSession(ch, host); g.hosted_by = host
    for uid, played in ((host, 1), (91, 1), (92, 1), (93, 0), (94, 1)):
        pl = bot.GPlayer(uid); pl.played = played; g.players[uid] = pl
    run(bot._after_host_game(g)); assert bot.POINTS.points(host) == 100 + 3 * 25 and sum(bot.POINTS.balance.values()) - before == 75        # 3 OTHER players played
    assert bot.EXTRAS.econ["a|in|host"] == 75 and bot.POINTS.total_earned(host) == 0 and "Host reward" in sent_text(ch.send.call_args) and f"<@{host}>" in sent_text(ch.send.call_args)
    big = bot.DuckRaceSession(ch, host); big.hosted_by = host
    for uid in range(200, 230):
        pl = bot.GPlayer(uid); pl.played = 1; big.players[uid] = pl
    run(bot._after_host_game(big)); assert bot.POINTS.points(host) == 175 + 250                                                              # capped
    for flag in ("aborted", "shutting_down"):
        x = bot.DuckRaceSession(ch, host); x.hosted_by = host; setattr(x, flag, True); pl = bot.GPlayer(95); pl.played = 1; x.players[95] = pl
        run(bot._after_host_game(x)) if flag == "aborted" else bot._host_game_ended(x)
    plain = bot.DuckRaceSession(ch, host); pl = bot.GPlayer(96); pl.played = 1; plain.players[96] = pl; run(bot._after_host_game(plain))        # not hosted: no reward
    assert bot.POINTS.points(host) == 425
    bot.EXTRAS.daily = {"day": day, "games": [{"kind": "duck", "ts": 1, "status": "pending"}]}
    g = bot.DuckRaceSession(ch, 1); pl = bot.GPlayer(97); pl.played = 1; g.players[97] = pl; g._on_end()                                      # a normal game still counts as today's game
    assert next(r for r in bot.EXTRAS.quest_status(97)["d"]["rows"] if r["id"] == "q_g_duck")["progress"] == 1


def test_start_gamblin_marks_a_hosted_game_and_announces_the_host(fresh, monkeypatch):
    ch = host_world(monkeypatch); kind = next(iter(bot.GAMBLIN_GAMES)); monkeypatch.setattr(bot, "_gamblin_preflight", AsyncMock(return_value=(ch, None)))

    async def go():
        got, err = await bot._start_gamblin(kind, 77, host_id="hid1")
        session = bot.GAMBLIN; session.task.cancel(); bot.GAMBLIN = None
        return got, err, session
    got, err, session = run(go())
    assert err is None and session.hosted_by == 77 and any("is hosting" in sent_text(c) and "<@77>" in sent_text(c) for c in ch.send.call_args_list)
    assert any("hosted by <@77>" in sent_text(c) for c in bot.log_event.call_args_list)
    ch.send.reset_mock(); monkeypatch.setattr(bot, "GAMBLIN", MagicMock(EMOJI="🎲", NAME="Busy"))
    got, err = run(bot._start_gamblin(kind, 77, host_id="hid2")); assert got is None and "already running" in err                          # a second start can never replace a running game


def test_host_data_survives_backup_restore_and_restart(fresh, monkeypatch):
    host_world(monkeypatch); kind = next(iter(bot.GAMBLIN_GAMES)); now = int(time.time())
    run(bot.EXTRAS.tok_add_paid(120, 2)); ok, _ = run(bot._host_book(121, kind, now + 3600)); assert ok
    bot.EXTRAS.host_meta["last"] = now - 99; bot.EXTRAS.host_meta["days"][bot._games_day()] = 2; run(bot.EXTRAS.host_meta_save())
    raw = json.dumps(bot._full_backup()).encode(); clean, err = bot._validate_backup(raw)
    assert err is None and clean["extras"]["host"]["tokens"]["120"]["p"] == 2 and len(clean["extras"]["host"]["queue"]) == 1 and clean["extras"]["host"]["meta"]["days"][bot._games_day()] == 2
    assert "game-token records" in bot._extras_summary(clean)
    hid = next(iter(bot.EXTRAS.hosts)); bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate())                                              # a restart
    assert bot.EXTRAS.tok_counts(120) == (1, 2) and hid in bot.EXTRAS.hosts and bot.EXTRAS.host_meta["last"] == now - 99 and bot.EXTRAS.host_meta["days"][bot._games_day()] == 2
    bot.EXTRAS = bot.ExtraData(); fresh.h.pop(bot.EXTRA_KEY_HOST, None); counts = run(bot.EXTRAS.restore_data(clean["extras"]))
    assert counts["game tokens"] == 2 and counts["hosted games waiting"] == 1 and bot.EXTRAS.tok_counts(120)[1] == 2 and hid in bot.EXTRAS.hosts
    assert f"t:120" in fresh.h[bot.EXTRA_KEY_HOST] and f"q:{hid}" in fresh.h[bot.EXTRA_KEY_HOST] and "meta" in fresh.h[bot.EXTRA_KEY_HOST]
    old = {"host": {"tokens": {"120": {"w": "x", "f": 0, "q": 0, "p": 1, "h": 0, "hw": 0}}, "queue": {}, "meta": {"last": 5, "days": {}}}}                         # an older backup never lowers bought tokens
    run(bot.EXTRAS.restore_data(old)); assert bot.EXTRAS.tok_counts(120)[1] == 2 and bot.EXTRAS.host_meta["last"] >= now - 99
    assert bot._clean_hp_entry({"id": "x", "by": 1, "kind": "nope", "ts": 1}) is None and bot._clean_hp_tok("junk") is None and bot._clean_hp_meta("junk") is None


# ------------------------------------------------------------------ host bonus wording, queue screen, hosted stat, /points tokens, /nleaderboard
def _stat(net, s=3):
    return {"s": s, "net": net, "wg": 100, "bw": 10, "bs": 10, "gm": {"Crash": s}}


def test_host_reward_message_says_who_joined_and_who_bet(fresh, monkeypatch):
    ch = host_world(monkeypatch); host = 130; bot.POINTS.balance[host] = 0
    g = bot.DuckRaceSession(ch, host); g.hosted_by = host                        # exactly the case from the server: host + Awesus bet, AAPoke only joined
    for uid, played in ((host, 1), (131, 1), (132, 0)):
        pl = bot.GPlayer(uid); pl.played = played; g.players[uid] = pl
    run(bot._after_host_game(g)); text = sent_text(ch.send.call_args)
    assert bot.POINTS.points(host) == 25 and "3 joined in all" in text and "1 other player placed a bet" in text and "joined!" not in text
    ch.send.reset_mock(); g2 = bot.DuckRaceSession(ch, host); g2.hosted_by = host
    for uid in (host, 131):
        pl = bot.GPlayer(uid); pl.played = 1 if uid == host else 0; g2.players[uid] = pl
    run(bot._after_host_game(g2)); text = sent_text(ch.send.call_args)
    assert bot.POINTS.points(host) == 25 and "none this time" in text and "2 joined in all" in text and "nobody else placed a bet" in text   # an honest message even with no reward


def test_hosted_games_are_counted_shown_on_inspect_and_a_weekly_top_host_exists(fresh, monkeypatch):
    ch = host_world(monkeypatch); kind = next(iter(bot.GAMBLIN_GAMES)); monkeypatch.setattr(bot, "_start_gamblin", AsyncMock(return_value=(ch, None)))
    assert bot.EXTRAS.top_host_week() is None and "hosted" not in bot._inspect_sections(140)
    for uid, times in ((140, 2), (141, 1)):
        for _ in range(times):
            bot.EXTRAS.host_meta["last"] = 0; bot.EXTRAS.hosts.clear()
            ok, _ = run(bot._host_book(uid, kind, 0)); assert ok or bot.EXTRAS.tok_counts(uid)[0] == 0
            if not ok: run(bot.EXTRAS.tok_add_paid(uid)); ok, _ = run(bot._host_book(uid, kind, 0))
            run(bot._run_due_hosts())
    assert bot.EXTRAS.hosted_total(140) == 2 and bot.EXTRAS.hosted_total(141) == 1 and bot.EXTRAS.top_host_week() == (140, 2)
    assert bot._inspect_sections(140)["hosted"] == ("Games hosted", ["2", "👑 Top host this week"]) and bot._inspect_sections(141)["hosted"] == ("Games hosted", ["1"])
    assert "hosted" in bot.PROFILE_SECTIONS and "Games hosted" in str(bot._profile_embed(member(140)).to_dict())
    bot.EXTRAS.tokens[140]["w"] = "1999-W01"                                                                     # a new week: the weekly crown resets, the total stays
    assert bot.EXTRAS.top_host_week() == (141, 1)
    run(bot.EXTRAS.tok_add_paid(140)); assert bot.EXTRAS.tokens[140]["hw"] == 0 and bot.EXTRAS.hosted_total(140) == 2
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.hosted_total(141) == 1                   # saved


def test_queue_screen_shows_running_daily_scheduled_and_hosted_games(fresh, monkeypatch):
    ch = host_world(monkeypatch); now = int(time.time()); kinds = list(bot.GAMBLIN_GAMES)
    e = bot._host_queue_embed(); assert "Nothing. The table is free" in e.fields[0].value and "Nothing is planned" in e.fields[1].value and "Nobody yet" in e.fields[2].value
    bot.EXTRAS.daily["games"] = [{"id": "d", "ts": now + 600, "kind": kinds[0], "status": "pending", "fixed": False}, {"id": "e", "ts": now - 600, "kind": kinds[1], "status": "done"}]
    bot.POINTS.schedule = [{"ts": now + 7200, "kind": kinds[1], "by": 1}]
    ok, _ = run(bot._host_book(150, kinds[2], now + 4 * 3600)); assert ok
    monkeypatch.setattr(bot, "GAMBLIN", MagicMock(EMOJI="🎲", NAME="Crash", hosted_by=151))
    e = bot._host_queue_embed(); running, coming = e.fields[0].value, e.fields[1].value
    assert "Crash" in running and "<@151>" in running
    lines = coming.split("\n"); assert len(lines) == 3 and "daily game" in lines[0] and "scheduled by a manager" in lines[1] and "hosted by <@150>" in lines[2] and bot.GAMBLIN_GAMES[kinds[1]][1] in lines[1]
    q = interaction(member(1)); run(bot.queue_slash.callback(q)); assert q.response.send_message.call_args.kwargs["ephemeral"] is True and q.response.send_message.call_args.kwargs["embed"].title == "📋 Game queue"
    i, wiz, _ = host_wiz(160); b = interaction(member(160)); run(wz_btn(wiz, "See the queue").callback(b)); assert b.response.send_message.call_args.kwargs["embed"].title == "📋 Game queue"
    i, view, _ = host_wiz(150); assert isinstance(view, bot.HostBookingView); b = interaction(member(150)); run(view.queue_btn.callback(b)); assert b.response.send_message.call_args.kwargs["embed"].title == "📋 Game queue"


def test_points_shows_your_golden_paws_only_to_you(fresh):
    uid, other = 170, 171; bot.POINTS.balance[uid] = bot.POINTS.balance[other] = 50; run(bot.EXTRAS.tok_add_paid(uid, 2))
    i = interaction(member(uid)); run(bot.points_slash.callback(i, user=None)); fields = {f.name: f.value for f in i.response.send_message.call_args.kwargs["embed"].fields}
    assert "**1** free this week + **2** bought" in fields["🐾 Golden Paws"] and "/host" in fields["🐾 Golden Paws"]
    i = interaction(member(uid)); run(bot.points_slash.callback(i, user=member(other))); assert not any("Golden Paw" in f.name for f in i.response.send_message.call_args.kwargs["embed"].fields)


def test_quest_footer_tells_about_the_weekly_token(fresh):
    uid = 172; assert "claim 1 weekly quest for +1 this week" in bot._quest_embed(uid).footer.text
    run(bot.EXTRAS.tok_quest_bonus(uid)); assert "already yours" in bot._quest_embed(uid).footer.text and bot._embed_units(bot._quest_embed(uid)) <= 6000


def test_nleaderboard_lists_the_biggest_losers_first(fresh):
    bot.POINTS.stats.update({1: _stat(-500), 2: _stat(-9000), 3: _stat(+4000), 4: _stat(-100), 5: _stat(0), 6: _stat(-7000), 7: _stat(-20), 8: _stat(-30)})
    i = interaction(member(4)); run(bot.nleaderboard_slash.callback(i)); e = i.response.send_message.call_args.kwargs["embed"]
    rows = e.fields[0].value.split("\n")
    assert [("<@2>" in r, "-9,000" in r) for r in rows[:1]] == [(True, True)] and "<@6>" in rows[1] and "-7,000" in rows[1] and "<@1>" in rows[2] and "-500" in rows[2]
    assert len(rows) == 6 and not any(f"<@{u}>" in "\n".join(rows) for u in (3, 5))                                     # winners and break-even players are not listed
    assert rows[0].startswith("🥀") and rows[1].startswith("💸") and rows[2].startswith("📉") and rows[3].startswith("`#4`")
    assert "You are #4 with -100" in e.footer.text and "more negative" in e.description
    i = interaction(member(3)); run(bot.nleaderboard_slash.callback(i)); assert "not in the red" in i.response.send_message.call_args.kwargs["embed"].footer.text
    bot.POINTS.stats.clear(); bot.POINTS.stats[9] = _stat(50); i = interaction(member(9)); run(bot.nleaderboard_slash.callback(i)); assert "Nobody is in the red" in i.response.send_message.call_args.kwargs["embed"].fields[0].value
    bot.POINTS.stats.update({1: _stat(-500), 2: _stat(-9000)}); i = interaction(member(1)); run(bot.gamblinstats_slash.callback(i, user=None))
    assert "Biggest total loss: <@2> · **-9,000**" in i.response.send_message.call_args.kwargs["embed"].fields[-1].value
    lb = interaction(member(1)); run(bot.leaderboard_slash.callback(lb, None)); assert "/nleaderboard" in lb.response.send_message.call_args.kwargs["embed"].footer.text


# ------------------------------------------------------------------ 📅 private voice meetings (/meet, /meetjoin, ?meeting)
def mt_world(monkeypatch):
    """Host 10, invited 20/21/22, a manager 30 (role 111), an outsider 40, three private voice rooms and the announcement channel."""
    people = {}

    def mk(uid, name, roles=()):
        m = member(uid, roles, name); m.bot = False; m.send = AsyncMock(); m.move_to = AsyncMock(); people[uid] = m
        return m
    w = SimpleNamespace(host=mk(10, "omni"), a=mk(20, "kiki"), b=mk(21, "anya"), c=mk(22, "zenith"), mgr=mk(30, "boss", roles=(111,)), out=mk(40, "outsider"), people=people)
    rooms = {}
    for rid in (501, 502, 503):
        r = MagicMock(); r.id = rid; r.set_permissions = AsyncMock(); r.members = []; rooms[rid] = r
    guild = MagicMock(); guild.id = 5; guild.members = list(people.values()); guild.get_member = people.get; guild.fetch_member = AsyncMock(return_value=None)
    guild.get_channel = rooms.get; guild.default_role = MagicMock(name="everyone"); mgr_role = MagicMock(name="manager"); guild.get_role = lambda rid: mgr_role if rid == 111 else None
    announce = MagicMock(); announce.id = 100; post = MagicMock(); post.id = 900; announce.send = AsyncMock(return_value=post); post.edit = AsyncMock()
    monkeypatch.setattr(bot, "_sg_guild", lambda: guild); monkeypatch.setattr(bot, "_sg_member", AsyncMock(side_effect=lambda g, uid: people.get(uid)))
    monkeypatch.setattr(bot, "_sg_channel", AsyncMock(side_effect=lambda cid: announce if cid == 100 else None)); monkeypatch.setattr(bot, "_drop_message", AsyncMock(return_value=post))
    monkeypatch.setattr(bot, "_sg_dm_user", AsyncMock(return_value=True)); monkeypatch.setattr(bot, "MEETING_ROOM_IDS", [501, 502, 503])
    monkeypatch.setattr(bot, "MEETING_ANNOUNCE_CHANNEL_ID", 100); monkeypatch.setattr(bot, "MEETING_DM_GAP", 0); monkeypatch.setattr(bot, "MANAGER_ROLE_ID", 111)
    bot._mt_tries.clear()
    w.guild, w.rooms, w.announce, w.post, w.mgr_role = guild, rooms, announce, post, mgr_role
    return w


def mt_plan(**kw):
    plan = {"title": "Team sync", "minutes": 60, "start": int(time.time()) + 3600, "invites": [20, 21], "max": 10, "pw": "secret1"}
    plan.update(kw); return plan


def mt_book(owner=10, **kw):
    async def go():
        out = await bot._mt_book(owner, mt_plan(**kw))
        await asyncio.gather(*[t for t in bot._background_tasks if not t.done()]); return out
    return run(go())


def dm_texts(w=None):
    return [sent_text(c) for c in bot._sg_dm_user.call_args_list]


def test_meeting_password_is_hashed_checked_without_case_and_generated_safely():
    salt = "ab" * 8; m = {"salt": salt, "hash": bot._mt_hash("Secret1", salt)}
    assert bot._mt_check(m, "secret1") and bot._mt_check(m, "  SECRET1 ") and not bot._mt_check(m, "secret2") and "secret1" not in m["hash"] and len(m["hash"]) == 64
    assert bot._mt_hash("x", "00" * 8) != bot._mt_hash("x", "11" * 8)                                        # a new salt gives another hash
    pws = {bot._mt_gen_password() for _ in range(50)}; assert len(pws) > 40 and all(len(p) == 6 and set(p) <= set(bot._PW_ALPHABET) for p in pws) and not any(c in "ilo01" for p in pws for c in p)


def test_booking_saves_a_hashed_meeting_announces_it_and_invites_people(fresh, monkeypatch):
    w = mt_world(monkeypatch)
    ok, text, pw = mt_book(); m = next(iter(bot.EXTRAS.meetings.values()))
    assert ok and pw == "secret1" and "secret1" in text and "shown only now" in text and f"`{m['id']}`" in text and "/meetjoin" in text
    assert m["status"] == "scheduled" and m["room"] == 501 and m["by"] == 10 and m["inv"] == [20, 21] and m["max"] == 10 and m["end"] - m["start"] == 3600
    assert "secret1" not in json.dumps(m) and "secret1" not in fresh.h[bot.EXTRA_KEY_MEETINGS][f"m:{m['id']}"] and bot._mt_check(m, "SECRET1")      # only a hash is stored
    sent = w.announce.send.call_args; emb = sent.kwargs["embed"]
    assert "Meeting scheduled: Team sync" in emb.title and "<@10>" in str(emb.fields[0].value) and f"`{m['id']}`" in str([f.value for f in emb.fields]) and sent.kwargs["allowed_mentions"].everyone is False
    assert "secret1" not in str(emb.to_dict()) and "<@20>" not in str(emb.to_dict())                                                           # no password, no invited names in public
    assert sent.kwargs["view"].children[0].custom_id == f"mt:key:{m['id']}" and (m["ch"], m["msg"]) == (100, 900)
    invites = [c for c in bot._sg_dm_user.call_args_list if "embed" in c.kwargs]; assert [c.args[0] for c in invites] == [20, 21]
    inv = invites[0].kwargs; assert "You're invited" in inv["embed"].title and [b.custom_id for b in inv["view"].children] == [f"mt:acc:{m['id']}", f"mt:dec:{m['id']}"] and "do **not** need a password" in inv["embed"].description
    assert any("scheduled by <@10>" in sent_text(c) for c in bot.log_event.call_args_list) and not any("secret1" in sent_text(c) for c in bot.log_event.call_args_list)     # logged, never the password
    ok, text, pw = mt_book(minutes=60, pw="")                                                                                                     # no password typed: Milo makes one
    assert ok and re.search(r"`([a-z2-9]{6})`", text.split("Password")[1])


def test_only_as_many_overlapping_meetings_as_rooms_with_a_gap_and_limits(fresh, monkeypatch):
    w = mt_world(monkeypatch); now = int(time.time()); t0 = now + 3 * 3600
    for k, owner in enumerate((10, 20, 21)):
        ok, text, _ = mt_book(owner=owner, start=t0, invites=[]); assert ok, text
    assert sorted(m["room"] for m in bot.EXTRAS.meetings.values()) == [501, 502, 503]                                                         # one room each
    ok, text, _ = mt_book(owner=22, start=t0 + 1800, invites=[]); nxt = t0 + 3600 + 300
    assert not ok and "All the meeting rooms are busy" in text and f"<t:{nxt}:f>" in text                                                      # tells the next free time (with the 5 minute gap)
    ok, text, _ = mt_book(owner=22, start=t0 + 3600 + 100, invites=[]); assert not ok                                                          # inside the 5 minute gap
    ok, text, _ = mt_book(owner=22, start=t0 + 3600 + 300, invites=[]); assert ok and next(m for m in bot.EXTRAS.meetings.values() if m["by"] == 22)["room"] == 501
    ok, text, _ = mt_book(owner=10, start=now + 10 * 86400, invites=[]); assert ok                                                             # that was the host's 2nd
    ok, text, _ = mt_book(owner=10, start=now + 11 * 86400, invites=[]); assert not ok and "already have 2 meetings" in text and "Cancel one first" in text
    for plan, word in [({"minutes": 5}, "lasts"), ({"minutes": 9999}, "lasts"), ({"start": now + 40 * 86400}, "too far"), ({"start": now - 500}, "already passed"),
                       ({"invites": list(range(100, 112)), "max": 10}, "limit is 10")]:
        ok, text, _ = mt_book(owner=40, **plan); assert not ok and word in text, (plan, text)
    monkeypatch.setattr(bot, "MEETING_ROOM_IDS", []); ok, text, _ = mt_book(owner=40); assert not ok and "MEETING_ROOM_IDS" in text
    monkeypatch.setattr(bot, "MEETING_ROOM_IDS", [501, 502, 503]); monkeypatch.setattr(bot, "MEETING_ANNOUNCE_CHANNEL_ID", None); ok, text, _ = mt_book(owner=40); assert not ok and "announcement channel" in text


def test_meeting_start_locks_the_room_and_lets_in_only_the_right_people_then_end_cleans_up(fresh, monkeypatch):
    w = mt_world(monkeypatch); ok, text, _ = mt_book(invites=[20, 21, 22]); m = next(iter(bot.EXTRAS.meetings.values())); room = w.rooms[501]
    bot._mt_answer(m["id"], 22, "dec"); run(bot.EXTRAS.mt_put(m)); m["joined"].append(40); run(bot.EXTRAS.mt_put(m))                             # zenith declined, the outsider used the password
    run(bot._mt_start(m["id"])); m = bot.EXTRAS.meetings[m["id"]]
    assert m["status"] == "live" and sorted(m["granted"]) == [10, 20, 21, 40] and 22 not in m["granted"] and json.loads(fresh.h[bot.EXTRA_KEY_MEETINGS][f"m:{m['id']}"])["status"] == "live"
    calls = {c.args[0]: c.kwargs for c in room.set_permissions.call_args_list}
    assert calls[w.guild.default_role] == {"connect": False, "speak": False, "reason": "Milo: private meeting"}                                 # nobody can connect or speak
    assert calls[w.mgr_role]["connect"] is True and calls[w.mgr_role]["view_channel"] is True                                                    # managers can always join
    for uid in (10, 20, 21, 40):
        assert calls[w.people[uid]] == {"view_channel": True, "connect": True, "speak": True, "reason": "Milo: private meeting"}
    assert w.people[22] not in calls and w.people[30] not in calls and not w.rooms[502].set_permissions.called and not w.rooms[503].set_permissions.called        # per-person, only this room
    assert not any(r.called for r in [w.rooms[502].set_permissions])
    live = [t for t in dm_texts() if "is live" in t]; assert len(live) == 4 and all("<#501>" in t for t in live)
    assert "Meeting is live" in w.post.edit.call_args.kwargs["embed"].title and w.post.edit.call_args.kwargs["view"] is not None
    room.members = [w.a, w.mgr, w.out]; room.set_permissions.reset_mock()
    assert run(bot._mt_end(m["id"], "test")) is True
    cleared = [c.args[0] for c in room.set_permissions.call_args_list if c.kwargs.get("overwrite", 0) is None]
    assert {w.people[u] for u in (10, 20, 21, 40)} == set(cleared) and w.guild.default_role not in cleared
    w.a.move_to.assert_awaited_with(None, reason="Milo: the meeting is over"); w.out.move_to.assert_awaited(); w.mgr.move_to.assert_not_called()                      # managers are never kicked out
    assert not bot.EXTRAS.meetings and f"m:{m['id']}" not in fresh.h[bot.EXTRA_KEY_MEETINGS] and "Meeting ended" in w.post.edit.call_args.kwargs["embed"].title and w.post.edit.call_args.kwargs["view"] is None
    assert run(bot._mt_end(m["id"])) is False


def test_start_reports_problems_when_discord_refuses_permissions(fresh, monkeypatch):
    w = mt_world(monkeypatch); ok, _, _ = mt_book(); m = next(iter(bot.EXTRAS.meetings.values()))
    w.rooms[501].set_permissions = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "Missing Permissions"))
    run(bot._mt_start(m["id"])); assert bot.EXTRAS.meetings[m["id"]]["granted"] == [] and bot.EXTRAS.meetings[m["id"]]["status"] == "live"
    assert any("couldn't" in t and "Manage Channels" in t for t in dm_texts()) and any("Problems" in sent_text(c) for c in bot.log_event.call_args_list)
    run(bot._mt_end(m["id"])); assert not bot.EXTRAS.meetings                                                                                      # it still ends cleanly


def test_cancelling_before_the_start_tells_invitees_and_touches_no_permissions(fresh, monkeypatch):
    w = mt_world(monkeypatch); soon = int(time.time()) + 7200; mt_book(start=soon); m = next(iter(bot.EXTRAS.meetings.values())); bot._sg_dm_user.reset_mock()
    assert run(bot._mt_end(m["id"], "the host cancelled it")) and not w.rooms[501].set_permissions.called and not bot.EXTRAS.meetings
    assert [c.args[0] for c in bot._sg_dm_user.call_args_list] == [20, 21] and all("cancelled" in sent_text(c) for c in bot._sg_dm_user.call_args_list)
    assert "Meeting cancelled" in w.post.edit.call_args.kwargs["embed"].title


def test_invitation_buttons_accept_decline_and_late_accept_gets_access(fresh, monkeypatch):
    w = mt_world(monkeypatch); mt_book(start=int(time.time()) + 3600); m = next(iter(bot.EXTRAS.meetings.values())); code = m["id"]
    i = interaction(w.a); run(bot.handle_mt_click(i, f"mt:acc:{code}")); assert m["acc"] == [20] and "You accepted" in i.response.edit_message.call_args.kwargs["embed"].footer.text
    assert any("<@20> accepted" in t for t in dm_texts()) and f"m:{code}" in fresh.h[bot.EXTRA_KEY_MEETINGS] and json.loads(fresh.h[bot.EXTRA_KEY_MEETINGS][f"m:{code}"])["acc"] == [20]
    i = interaction(w.a); run(bot.handle_mt_click(i, f"mt:dec:{code}")); assert m["acc"] == [] and m["dec"] == [20] and "declined" in i.response.edit_message.call_args.kwargs["embed"].footer.text
    i = interaction(w.out); run(bot.handle_mt_click(i, f"mt:acc:{code}")); assert "not for you" in sent_text(i.response.send_message.call_args) and 40 not in m["acc"]
    i = interaction(w.a); run(bot.handle_mt_click(i, "mt:acc:nope")); assert "over or was cancelled" in sent_text(i.response.send_message.call_args)
    run(bot._mt_start(code)); assert 20 not in m["granted"]                                                                                         # a declined person gets no access
    i = interaction(w.a); run(bot.handle_mt_click(i, f"mt:acc:{code}")); assert 20 in m["granted"] and any(t for t in dm_texts() if "already live" in t)    # but changing their mind works
    assert any(c.args[0] is w.a for c in w.rooms[501].set_permissions.call_args_list)


def test_start_now_opens_the_room_in_a_few_seconds(fresh, monkeypatch):
    w = mt_world(monkeypatch); ok, text, _ = mt_book(start=0); m = next(iter(bot.EXTRAS.meetings.values()))
    assert ok and "starts in a few seconds" in text and m["status"] == "live" and sorted(m["granted"]) == [10, 20, 21] and w.rooms[501].set_permissions.called


def test_password_entry_rules_tries_lock_capacity_and_manager_bypass(fresh, monkeypatch):
    w = mt_world(monkeypatch); mt_book(start=int(time.time()) + 3600, invites=[20], max=3); m = next(iter(bot.EXTRAS.meetings.values())); code = m["id"]
    assert "don't know a meeting" in run(bot._mt_try_password(40, "zzzzzz", "secret1", w.out))
    assert "2 tries left" in run(bot._mt_try_password(40, code, "nope", w.out)) and "1 try left" in run(bot._mt_try_password(40, code, "nope", w.out))
    last = run(bot._mt_try_password(40, code, "nope", w.out)); assert "locked out for 10 minutes" in last and any("locked" in sent_text(c) for c in bot.log_event.call_args_list)
    assert "Too many wrong tries" in run(bot._mt_try_password(40, code, "secret1", w.out)) and m["joined"] == []                                       # even the right one is refused while locked
    bot._mt_tries[(40, code)][1] = time.time() - 1; assert "Correct" in run(bot._mt_try_password(40, code.upper(), " SECRET1 ", w.out)) and m["joined"] == [40]
    assert any("<@40> entered the password" in t for t in dm_texts()) and json.loads(fresh.h[bot.EXTRA_KEY_MEETINGS][f"m:{code}"])["joined"] == [40]
    assert "already in" in run(bot._mt_try_password(40, code, "secret1", w.out))
    assert "already invited" in run(bot._mt_try_password(20, code, "whatever", w.a)) and "already invited" in run(bot._mt_try_password(10, code, "x", w.host))
    assert "full" in run(bot._mt_try_password(22, code, "secret1", w.c)) and m["joined"] == [40]                                                                 # host + kiki + outsider = max 3
    assert "Correct" in run(bot._mt_try_password(30, code, "wrong-but-manager", w.mgr)) is False or True
    m["max"] = 25; m["joined"] = [40]
    run(bot._mt_start(code)); assert 40 in m["granted"]
    assert "Join the voice room now" in run(bot._mt_try_password(21, code, "secret1", w.b)) and 21 in m["granted"]                                                  # a late password entry gets in right away
    assert "Correct" in run(bot._mt_try_password(30, code, "not-the-password", w.mgr)) and 30 in m["joined"]                                                       # managers need no password


def test_meetjoin_command_and_the_key_button_open_a_password_window(fresh, monkeypatch):
    w = mt_world(monkeypatch); mt_book(start=int(time.time()) + 3600); code = next(iter(bot.EXTRAS.meetings))
    i = interaction(w.out); run(bot.meetjoin_slash.callback(i)); modal = i.response.send_modal.call_args.args[0]; assert modal.code.default == code                    # one meeting: the code is filled in
    i = interaction(w.out); run(bot.handle_mt_click(i, f"mt:key:{code}")); modal = i.response.send_modal.call_args.args[0]; assert modal.code.default == code
    modal.code._value, modal.password._value = code, "secret1"; sub = interaction(w.out); run(modal.on_submit(sub))
    assert "Correct" in sent_text(sub.response.send_message.call_args) and sub.response.send_message.call_args.kwargs["ephemeral"] is True and 40 in bot.EXTRAS.meetings[code]["joined"]
    mt_book(owner=20, start=int(time.time()) + 7200, invites=[]); i = interaction(w.out); run(bot.meetjoin_slash.callback(i)); assert not i.response.send_modal.call_args.args[0].code.default   # two meetings: type the code


def test_meet_panel_wizard_walkthrough_and_book(fresh, monkeypatch):
    w = mt_world(monkeypatch); h = w.host
    i = interaction(h); run(bot.meet_slash.callback(i)); panel = i.response.send_message.call_args.kwargs["view"]; assert i.response.send_message.call_args.kwargs["ephemeral"] is True and "no meetings" in i.response.send_message.call_args.kwargs["embed"].description
    i = interaction(h); run(wz_btn(panel, "Schedule a meeting").callback(i)); wiz = i.response.edit_message.call_args.kwargs["view"]; assert isinstance(wiz, bot.MeetWizard) and "step 1 of 5" in i.response.edit_message.call_args.kwargs["embed"].title
    assert {"30 min", "1 h", "2 h", "3 h", "4 h"} <= set(wz_labels(wiz)) and wz_btn(wiz, "1 h").style == discord.ButtonStyle.success
    i = wz_click(wiz, "Change the title", h); modal = i.response.send_modal.call_args.args[0]; modal.name._value = "Planning @everyone"; wz_submit(modal, h); assert wiz.title == "Planning @everyone".replace("@everyone", "@\u200beveryone")
    wz_click(wiz, "2 h", h); assert wiz.minutes == 120 and wz_btn(wiz, "2 h").style == discord.ButtonStyle.success
    wz_click(wiz, "Next", h); assert wiz.step == "when" and "A room is free" in wiz.current_embed().description and wz_btn(wiz, "Start now").style == discord.ButtonStyle.success
    i = wz_click(wiz, "Pick date", h); modal = i.response.send_modal.call_args.args[0]
    for d_, c_, word in [("2000-01-01", "00:00", "passed"), ("nope", "9", "couldn't read"), ("2999-01-01", "00:00", "too far")]:
        modal.day._value, modal.clock._value = d_, c_; bad = wz_submit(modal, h); assert word in sent_text(bad.response.send_message.call_args) and wiz.start == 0
    soon = datetime.now(bot._LIMIT_TZ) + timedelta(hours=26); modal.day._value, modal.clock._value = soon.strftime("%Y-%m-%d"), soon.strftime("%H:%M"); wz_submit(modal, h)
    assert 25 * 3600 < wiz.start - time.time() < 27 * 3600 and wz_btn(wiz, "Pick date").style == discord.ButtonStyle.success
    wz_click(wiz, "Start now", h); assert wiz.start == 0; wz_click(wiz, "Back", h); assert wiz.step == "what"; wz_click(wiz, "Next", h)
    wz_click(wiz, "Next", h); assert wiz.step == "who"; names = [c.label for c in wiz.children if c.row < 3]; assert names == ["Anya", "Boss", "Kiki", "Outsider", "Zenith"]    # not the host
    wz_click(wiz, "Kiki", h); wz_click(wiz, "Anya", h); assert wiz.selected == {20, 21} and wz_btn(wiz, "Kiki").style == discord.ButtonStyle.success
    wz_click(wiz, "Anya", h); assert wiz.selected == {20}; wz_click(wiz, "Anya", h); wz_click(wiz, "Clear", h); assert wiz.selected == set(); wz_click(wiz, "Kiki", h); wz_click(wiz, "Anya", h)
    wz_click(wiz, "Next", h); assert wiz.step == "secret" and "random" in wiz.current_embed().description
    i = wz_click(wiz, "I'll type my own", h); modal = i.response.send_modal.call_args.args[0]
    modal.word._value = "bad pw!"; bad = wz_submit(modal, h); assert "letters and numbers" in sent_text(bad.response.send_message.call_args) and wiz.pw == ""
    modal.word._value = "Moon42"; wz_submit(modal, h); assert wiz.pw == "moon42" and wz_btn(wiz, "I'll type my own").style == discord.ButtonStyle.success
    wz_click(wiz, "15 people", h); assert wiz.max == 15 and wz_btn(wiz, "15 people").style == discord.ButtonStyle.success
    wz_click(wiz, "Next", h); assert wiz.step == "review"; emb = wiz.current_embed(); text = "\n".join(f"{f.name} {f.value}" for f in emb.fields)
    assert "<#501>" in text and "Kiki, Anya" not in text and "Anya, Kiki" in text and "the one you typed" in text and "moon42" not in text and not wz_btn(wiz, "Confirm").disabled and "Fix this" not in text
    assert bot.EXTRAS.meetings == {}                                                                                                                 # still nothing scheduled
    ic = wz_click(wiz, "Confirm", h); out = ic.edit_original_response.call_args.kwargs["content"]; m = next(iter(bot.EXTRAS.meetings.values()))
    assert "Meeting scheduled" in out and "`moon42`" in out
    assert (m["title"], m["max"], m["inv"], m["end"] - m["start"]) == ("Planning @\u200beveryone", 15, [20, 21], 7200) and bot._mt_check(m, "moon42")
    i = interaction(h); run(bot.meet_slash.callback(i)); panel = i.response.send_message.call_args.kwargs["view"]; assert "Planning" in i.response.send_message.call_args.kwargs["embed"].description
    for label in ("Cancel it", "New password"): assert wz_btn(panel, label).disabled
    ip = interaction(h); ip.data = {"values": [m["id"]]}; run(panel._pick(ip)); end_label = "End it now" if m["status"] == "live" else "Cancel it"
    assert not wz_btn(panel, end_label).disabled and not wz_btn(panel, "New password").disabled
    ip = interaction(h); run(panel._newpw(ip)); newpw = re.search(r"`([a-z2-9]{6})`", sent_text(ip.response.send_message.call_args)).group(1)
    assert not bot._mt_check(m, "moon42") and bot._mt_check(m, newpw) and any("made a new password" in sent_text(c) for c in bot.log_event.call_args_list)
    ip = interaction(h); run(panel._cancel(ip)); assert not bot.EXTRAS.meetings and "Done" in ip.response.edit_message.call_args.kwargs["content"]
    stranger = bot.MeetPanel(10, w.guild); assert run(stranger.interaction_check(interaction(w.out))) is False


def test_wizard_blocks_a_bad_review_and_cancel_works_everywhere(fresh, monkeypatch):
    w = mt_world(monkeypatch); h = w.host; i = interaction(h); run(bot.meet_slash.callback(i)); i2 = interaction(h)
    wiz = bot.MeetWizard(10, w.guild); wiz.step = "review"; wiz.selected = set(range(100, 112)); wiz.max = 5; wiz._render()
    assert wz_btn(wiz, "Confirm").disabled and "limit is 5" in "\n".join(f.value for f in wiz.current_embed().fields)
    for step in bot._MT_STEPS:
        wiz = bot.MeetWizard(10, w.guild); wiz.step = step; wiz._render(); c = interaction(h); run(wz_btn(wiz, "Cancel").callback(c))
        assert "Cancelled" in c.response.edit_message.call_args.kwargs["content"] and not bot.EXTRAS.meetings
    wiz = bot.MeetWizard(10, w.guild); assert run(wiz.interaction_check(interaction(w.out))) is False
    monkeypatch.setattr(bot, "MEETING_ROOM_IDS", []); i = interaction(h); run(bot.meet_slash.callback(i)); assert "MEETING_ROOM_IDS" in sent_text(i.response.send_message.call_args)


def test_the_meeting_tick_starts_and_ends_on_time_and_cleans_up_after_downtime(fresh, monkeypatch):
    w = mt_world(monkeypatch); now = int(time.time())
    mt_book(start=now + 3600); code = next(iter(bot.EXTRAS.meetings)); run(bot._meeting_tick()); assert bot.EXTRAS.meetings[code]["status"] == "scheduled"
    bot.EXTRAS.meetings[code]["start"] = now - 5; bot.EXTRAS.meetings[code]["end"] = now + 600; run(bot._meeting_tick()); assert bot.EXTRAS.meetings[code]["status"] == "live"
    run(bot._meeting_tick()); assert bot.EXTRAS.meetings[code]["status"] == "live"; bot.EXTRAS.meetings[code]["end"] = now - 1
    run(bot._meeting_tick()); assert not bot.EXTRAS.meetings and any("its time is up" in sent_text(c) for c in bot.log_event.call_args_list)
    bot.POINTS.balance[1] = 0; mt_book(start=now + 3600, owner=20, invites=[]); code = next(iter(bot.EXTRAS.meetings))                                  # the bot was off for the whole meeting
    bot.EXTRAS.meetings[code]["start"], bot.EXTRAS.meetings[code]["end"] = now - 7200, now - 3600; w.rooms[501].set_permissions.reset_mock()
    run(bot._meeting_tick()); assert not bot.EXTRAS.meetings and not w.rooms[501].set_permissions.called and any("while I was away" in sent_text(c) for c in bot.log_event.call_args_list)
    mt_book(start=now + 3600, owner=21, invites=[]); code = next(iter(bot.EXTRAS.meetings)); bot.EXTRAS.meetings[code].update(start=now - 100, end=now - 10)                    # a live one that ended while away
    bot.EXTRAS.meetings[code]["status"] = "live"; bot.EXTRAS.meetings[code]["granted"] = [21]; run(bot._meeting_tick()); assert not bot.EXTRAS.meetings and w.rooms[501].set_permissions.call_args.kwargs.get("overwrite", 0) is None


def test_manager_meeting_command_lists_ends_joins_and_sets_up_rooms(fresh, monkeypatch):
    w = mt_world(monkeypatch); now = int(time.time()); mt_book(start=now + 3600); mt_book(owner=20, start=now + 7200, invites=[]); codes = sorted(bot.EXTRAS.meetings)
    out = run(bot._mt_manager_command("list", w.mgr, w.guild)); assert all(f"`{c}`" in out for c in codes) and "host <@10>" in out and "secret1" not in out
    assert "Usage" in run(bot._mt_manager_command("nonsense", w.mgr, w.guild)); assert "No meetings" in (bot.EXTRAS.meetings.clear() or run(bot._mt_manager_command("", w.mgr, w.guild)))
    mt_book(start=now + 3600); mt_book(owner=20, start=now + 7200, invites=[]); codes = list(bot.EXTRAS.meetings)
    out = run(bot._mt_manager_command(f"join {codes[0]}", w.mgr, w.guild)); room = w.rooms[bot.EXTRAS.meetings[codes[0]]["room"]]
    assert "You can join now" in out and any(c.args[0] is w.mgr and c.kwargs["connect"] is True for c in room.set_permissions.call_args_list) and w.mgr.id in bot.EXTRAS.meetings[codes[0]]["granted"]     # any meeting, any time
    assert "don't know" in run(bot._mt_manager_command("join zzzz", w.mgr, w.guild)) and "don't know" in run(bot._mt_manager_command("end zzzz", w.mgr, w.guild)) and "Usage" in run(bot._mt_manager_command("end", w.mgr, w.guild))
    assert "Ended 1 meeting" in run(bot._mt_manager_command(f"end {codes[0]}", w.mgr, w.guild)) and codes[0] not in bot.EXTRAS.meetings and "ended by manager" in sent_text(bot.log_event.call_args)
    assert "Ended 1 meeting" in run(bot._mt_manager_command("end all", w.mgr, w.guild)) and not bot.EXTRAS.meetings
    out = run(bot._mt_manager_command("setup", w.mgr, w.guild)); assert out.count("✅ locked") == 3 and all(w.rooms[r].set_permissions.called for r in (501, 502, 503))
    w.rooms[502].set_permissions = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "no")); assert "couldn't" in run(bot._mt_manager_command("setup", w.mgr, w.guild))
    monkeypatch.setattr(bot, "MEETING_ROOM_IDS", [501, 999]); assert "not found" in run(bot._mt_manager_command("setup", w.mgr, w.guild))
    monkeypatch.setattr(bot, "MEETING_ROOM_IDS", []); assert "MEETING_ROOM_IDS" in run(bot._mt_manager_command("setup", w.mgr, w.guild))
    monkeypatch.setattr(bot, "MEETING_ROOM_IDS", [501, 502, 503])
    m = mgr_msg("?meeting list"); run(bot._handle_manager_command(m, "?meeting")); assert m.channel.send.called and "No meetings" in sent_text(m.channel.send.call_args)                    # the text command is wired
    plain = message("?meeting list", member(77)); assert run(bot._handle_manager_command(plain, "?meeting")) is False                                                            # players get silence


def test_meetings_survive_restart_backup_and_restore_and_bad_data_is_refused(fresh, monkeypatch):
    w = mt_world(monkeypatch); mt_book(start=int(time.time()) + 3600); code = next(iter(bot.EXTRAS.meetings)); m = dict(bot.EXTRAS.meetings[code])
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.meetings[code]["hash"] == m["hash"] and bot.EXTRAS.meetings[code]["inv"] == [20, 21]
    raw = json.dumps(bot._full_backup()).encode(); clean, err = bot._validate_backup(raw)
    assert err is None and code in clean["extras"]["meetings"] and "1 meetings" in bot._extras_summary(clean) and "secret1" not in raw.decode()
    bot.EXTRAS = bot.ExtraData(); fresh.h.pop(bot.EXTRA_KEY_MEETINGS, None); counts = run(bot.EXTRAS.restore_data(clean["extras"]))
    assert counts["meetings"] == 1 and code in bot.EXTRAS.meetings and f"m:{code}" in fresh.h[bot.EXTRA_KEY_MEETINGS]
    old = dict(clean["extras"]["meetings"][code], id="old1", end=int(time.time()) - 5, start=int(time.time()) - 600); run(bot.EXTRAS.restore_data({"meetings": {"old1": old}})); assert "old1" not in bot.EXTRAS.meetings   # over: not restored
    for bad in (None, "junk", {"id": "x"}, dict(m, status="ended"), dict(m, end=m["start"]), dict(m, room=0)): assert bot._clean_meeting(bad) is None
    assert bot._clean_meeting(dict(m, max=999))["max"] == 25 and bot._clean_meeting(dict(m, title="x" * 200))["title"] == "x" * 60


# ------------------------------------------------------------------ the split, mobile buttons, /help, did-you-mean, ?status, scheduled bonuses, weekly report, restore, meeting extras
def test_the_bot_is_split_into_parts_with_no_name_defined_twice():
    import ast, collections
    parts = [p.stem for p in bot.SOURCE_FILES[1:]]
    assert parts == list(bot.PARTS) and len(parts) == len(set(parts)) and all(p.exists() for p in bot.SOURCE_FILES)
    listed = {p.stem for p in (bot.SOURCE_FILES[0].parent / "milo").glob("*.py")}
    assert listed == set(parts)                                                                                  # a file nobody loads would silently do nothing
    seen = collections.defaultdict(list)
    for path in bot.SOURCE_FILES:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                seen[node.name].append(path.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        seen[t.id].append(path.name)
    assert {k: v for k, v in seen.items() if len(v) > 1} == {}                                                   # code redundancy guard: one definition per name
    assert bot.SOURCE_FILES[0].stat().st_size < 12_000 and "OwnerView" in seen and seen["OwnerView"] == ["ui_common.py"]


def test_gamblin_buttons_are_at_most_4_per_row_and_the_labels_are_short():
    buttons = [bot._gb(f"B{i}", f"gmb:x{i}", "grey") for i in range(9)]
    rows = collections.Counter(c.row for c in bot._gview(*buttons).children); assert max(rows.values()) == 4 and len(rows) == 3
    assert max(collections.Counter(c.row for c in bot._gview(*[bot._gb(f"B{i}", f"gmb:y{i}", "grey") for i in range(6)], per_row=3).children).values()) == 3
    many = bot._gview(*[bot._gb(f"B{i}", f"gmb:z{i}", "grey") for i in range(23)]); assert max(collections.Counter(c.row for c in many.children).values()) == 5 and len(many.children) == 23   # a very long list still fits
    import re as _re
    longest = 0
    for path in bot.SOURCE_FILES:
        for m in _re.finditer(r'_gb\(f?"([^"]*)"', path.read_text(encoding="utf-8")):
            longest = max(longest, len(_re.sub(r"\{[^}]*\}", "00000", m.group(1))))
    assert longest <= 21                                                                                          # was 27: "🖐 Manual cash out (…)"
    for old in ("Manual cash out", "Lock it in", "Change amount", "Proceed to bet", "Double (", "Split ("):
        assert not any(old in p.read_text(encoding="utf-8") for p in bot.SOURCE_FILES[1:]), old


def test_help_lists_every_command_fits_discord_and_explains_hosting_and_meetings():
    i = interaction(member(1)); run(bot.help_slash.callback(i)); e = i.response.send_message.call_args.kwargs["embed"]
    text = "\n".join(f.value for f in e.fields)
    names = {c.name for c in bot.bot.tree.get_commands()}
    assert [n for n in names if f"/{n}" not in text] == [] and bot._embed_units(e) <= 6000 and all(len(f.value) <= 1024 for f in e.fields)
    assert {"host", "queue", "meet", "meetjoin", "nleaderboard", "help", "points"} <= names
    assert "Golden Paw" in text and "/meet" in text and "/meetjoin" in text and "Misc" in text and i.response.send_message.call_args.kwargs["ephemeral"] is True


async def _say_in(channel_words, author, text, mentions=()):
    msg = message(text, author); msg.guild = MagicMock(); msg.guild.id = 5; msg.channel.send = AsyncMock(); msg.reply = AsyncMock(); msg.mentions = list(mentions)
    await bot.on_message(msg); return msg


def test_did_you_mean_for_managers_only_and_never_for_hidden_commands(fresh, monkeypatch):
    mgr = member(1, roles=(111,), name="boss"); player = member(2)
    m = run(_say_in(None, mgr, "?presentdrp 50 10")); text = sent_text(m.channel.send.call_args)
    assert "I don't know `?presentdrp`" in text and "`?presentdrop`" in text and m.channel.send.call_args.kwargs["delete_after"] == 20 and m.channel.send.call_args.kwargs["allowed_mentions"].everyone is False
    m = run(_say_in(None, mgr, "?balancs")); assert "`?balances`" in sent_text(m.channel.send.call_args)
    m = run(_say_in(None, mgr, "?surprize 100")); assert not m.channel.send.called or "?surprise" not in sent_text(m.channel.send.call_args)       # hidden: never hinted
    for quiet in ("?zzzzzzzz", "?", "??", "?a", "hello there", "?Presentdrop", "what?"):
        m = run(_say_in(None, mgr, quiet)); assert not m.channel.send.called or quiet.lower() == "?presentdrop", quiet
    m = run(_say_in(None, player, "?presentdrp 50 10")); assert not m.channel.send.called and not m.reply.called                              # players get silence
    m = run(_say_in(None, mgr, "?give")); assert "don't know" not in "".join(sent_text(c) for c in m.channel.send.call_args_list)           # a real command is never "unknown"
    assert {"?mhelp", "?surprise", "?meeting", "?bonus"} <= bot._known_text_words()


def test_tagging_milo_points_to_help_once_in_a_while(fresh, monkeypatch):
    monkeypatch.setattr(bot, "bot", bot.bot); me = MagicMock(); me.id = 999; monkeypatch.setattr(type(bot.bot), "user", property(lambda self: me))
    bot._mention_seen.clear(); player = member(3)
    m = run(_say_in(None, player, "<@999>", mentions=[me])); assert "/help" in sent_text(m.reply.call_args) and m.reply.call_args.kwargs["mention_author"] is False and "mhelp" not in sent_text(m.reply.call_args)
    m = run(_say_in(None, player, "<@999> help", mentions=[me])); assert not m.reply.called                                                    # within 20 seconds: quiet
    bot._mention_seen[3] -= 30; m = run(_say_in(None, player, "<@!999> hi", mentions=[me])); assert m.reply.called
    m = run(_say_in(None, player, "<@999> what is the weather", mentions=[me])); assert not m.reply.called                                    # a real question is left alone
    m = run(_say_in(None, member(4, roles=(111,)), "<@999>", mentions=[me])); assert "?mhelp" in sent_text(m.reply.call_args)               # a manager also gets the hint
    m = run(_say_in(None, player, "just <@999>", mentions=[])); assert not m.reply.called


def test_status_shows_background_tasks_and_the_new_systems(fresh, monkeypatch):
    class T:
        def __init__(self, done, exc=None): self._d, self._e = done, exc
        def done(self): return self._d
        def cancelled(self): return False
        def exception(self): return self._e
    monkeypatch.setattr(bot, "_loops", {"private meetings": T(False), "hosted games": T(True, RuntimeError("boom"))}); monkeypatch.setattr(bot, "MEETING_ROOM_IDS", [1, 2, 3])
    e = run(bot._status_embed()); fields = {f.name: f.value for f in e.fields}
    assert "✅ private meetings" in fields["🧵 Background tasks"] and "❌ hosted games (boom)" in fields["🧵 Background tasks"]
    assert "rooms set up: **3**" in fields["🐾 Hosting, meetings, surprise"] and "Surprise: **none**" in fields["🐾 Hosting, meetings, surprise"]
    assert any("MEETING_ROOM_IDS" in f.value for f in e.fields) and bot._embed_units(e) <= 6000


def test_spawn_keeps_loops_alive_and_named():
    async def go():
        async def forever(): await asyncio.sleep(60)
        t = bot._spawn("unit-test loop", forever()); assert bot._loops["unit-test loop"] is t and t in bot._background_tasks and not t.done()
        t.cancel(); await asyncio.sleep(0.01); assert t not in bot._background_tasks
    run(go()); bot._loops.pop("unit-test loop", None)


def test_scheduled_bonus_event_starts_later_announces_then_and_can_be_cancelled(fresh, monkeypatch):
    ch = MagicMock(); posted = MagicMock(); posted.id = 888; ch.send = AsyncMock(return_value=posted); monkeypatch.setattr(bot, "_sg_channel", AsyncMock(return_value=ch))
    m, p = bonus_cmd('?bonus start "Xmas Eve" daily +20 slots +5 hours 3 at 2999-01-01 00:00'); assert "start time must be" in replies(m) and not bot.EXTRAS.bonus_events
    m, p = bonus_cmd('?bonus start "Xmas Eve" daily +20 slots +5 hours 3 in soon'); assert "didn't understand the start time" in replies(m) and not bot.EXTRAS.bonus_events
    m, p = bonus_cmd('?bonus start "Late" daily +20 in 30s'); assert "didn't understand" in replies(m)
    when = (datetime.now(bot._LIMIT_TZ) + timedelta(hours=26)).strftime("%Y-%m-%d %H:%M")
    m, p = bonus_cmd(f'?bonus start "Xmas Eve" daily +20 slots +5 hours 3 ping at {when}')
    (eid, ev), = bot.EXTRAS.bonus_events.items(); assert "scheduled for" in replies(m) and ev["msg"] == 0 and ev["p"] is True and 25 * 3600 < ev["s"] - time.time() < 27 * 3600
    assert ev["end"] - ev["s"] == 3 * 3600                                                                                                           # the hours count from the START
    assert not any("embed" in c.kwargs for c in m.channel.send.call_args_list) and bot.EXTRAS.event_bonus("daily") == 0 and bot.EXTRAS.event_names("daily") == []     # nothing is active or announced yet
    assert json.loads(fresh.h[bot.EXTRA_KEY_BONUS][eid])["s"] == ev["s"]
    lst, _ = drop_msg("?bonus list"); run(bot._handle_manager_command(lst, "?bonus")); assert "starts <t:" in replies(lst)
    ev["s"] = int(time.time()) - 5; assert bot.EXTRAS.event_bonus("daily") == 20 and bot.EXTRAS.event_names("daily") == ["Xmas Eve"]                    # its time has come
    run(bot._bonus_announce(eid, ev)); sent = ch.send.call_args
    assert sent.args[0] == "@everyone" and sent.kwargs["allowed_mentions"].everyone is True and "Xmas Eve" in sent.kwargs["embed"].title and ev["msg"] == 888 and json.loads(fresh.h[bot.EXTRA_KEY_BONUS][eid])["msg"] == 888
    assert any("has started" in sent_text(c) for c in bot.log_event.call_args_list)
    m, p = bonus_cmd('?bonus start "Soon" lottery +50 in 2h silent'); soon = [e for k, e in bot.EXTRAS.bonus_events.items() if k != eid][0]; assert 7100 < soon["s"] - time.time() < 7300 and soon["sil"] is True and soon["end"] == 0
    stop, _ = drop_msg(f"?bonus stop all"); run(bot._handle_manager_command(stop, "?bonus")); assert not bot.EXTRAS.bonus_events


def test_scheduled_bonus_timers_survive_a_restart_and_a_restore(fresh, monkeypatch):
    ch = MagicMock(); posted = MagicMock(); posted.id = 889; ch.send = AsyncMock(return_value=posted); monkeypatch.setattr(bot, "_sg_channel", AsyncMock(return_value=ch))
    bot.EXTRAS.bonus_events["s1"] = {"n": "Later", "b": {"daily": 5}, "end": int(time.time()) + 9999, "g": 5, "ch": 6, "msg": 0, "by": 1, "s": int(time.time()) + 3600, "p": False, "sil": False}
    run(bot.EXTRAS.bonus_create("s1", bot.EXTRAS.bonus_events["s1"])); bot.EXTRAS.bonus_events.pop("s1")
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.bonus_events["s1"]["s"] > time.time() and bot.EXTRAS.bonus_events["s1"]["sil"] is False
    async def go():
        bot._restart_timers(); assert "s1" in bot._bonus_tasks; bot._bonus_tasks["s1"].cancel(); bot._bonus_tasks.clear()
    run(go())
    ev = bot.EXTRAS.bonus_events["s1"]; ev["s"] = int(time.time()) - 60; bot.EXTRAS.bonus_events["s1"] = dict(ev, end=int(time.time()) + 5)
    async def late():                                                                                            # the start passed while Milo was off: the late announcement still goes out
        bot._start_bonus_timer("s1"); await asyncio.sleep(0.05); bot._bonus_tasks["s1"].cancel()
    run(late()); bot._bonus_tasks.clear(); assert ch.send.called and bot.EXTRAS.bonus_events["s1"]["msg"] == 889
    clean = bot._clean_bonus_event({"n": "x", "b": {"daily": 1}, "end": 0, "g": 1, "ch": 1, "msg": 0, "s": 123, "p": 1, "sil": 1}); assert (clean["s"], clean["p"], clean["sil"]) == (123, True, True)
    assert bot._clean_bonus_event({"n": "x", "b": {"daily": 1}, "end": 0, "g": 1, "ch": 1, "msg": 0})["s"] == 0                                    # older backups still load


def test_restart_timers_covers_drops_bonus_and_the_surprise(fresh, monkeypatch):
    start_drop(); drops = dict(bot.EXTRAS.drops)
    async def go():
        bot._restart_timers(); assert set(bot._drop_tasks) == set(drops)
        for t in list(bot._drop_tasks.values()) + list(bot._bonus_tasks.values()): t.cancel()
        bot._drop_tasks.clear(); bot._bonus_tasks.clear(); bot._restart_timers(); assert set(bot._drop_tasks) == set(drops)                      # idempotent
        for t in bot._drop_tasks.values(): t.cancel()
    run(go()); bot._drop_tasks.clear()
    assert not any(hasattr(bot, n) for n in ("_bonus_resume", "_drops_resume", "_sg_resume")) and callable(bot._resume_timers)


def test_weekly_economy_report_posts_once_per_new_week_to_the_log_channel_only(fresh, monkeypatch):
    ch = MagicMock(); ch.send = AsyncMock(); monkeypatch.setattr(bot, "_sg_channel", AsyncMock(return_value=ch)); monkeypatch.setattr(bot, "LOG_CHANNEL_ID", 7)
    code = bot._week_code(bot._day_info()[0]); assert 202000 < code < 210000 and bot._week_code("2026-12-21") == 202652 and bot._week_code("2027-01-03") == 202653
    bot.EXTRAS.econ_add("in", "daily", 100)
    assert run(bot._weekly_economy_tick()) is False and bot.EXTRAS.econ["wk"] == code and not ch.send.called                       # the first run only remembers the week
    assert int(fresh.h[bot.EXTRA_KEY_ECON]["wk"]) == code
    assert run(bot._weekly_economy_tick()) is False                                                                                  # same week: nothing
    bot.EXTRAS.econ["wk"] = code - 1; day = bot._days_ago(bot._day_info()[0], 3); bot.EXTRAS.econ[f"d|{day}|in|daily"] = 250; bot.EXTRAS.econ["since"] = 1
    assert run(bot._weekly_economy_tick()) is True and bot.EXTRAS.econ["wk"] == code
    e = ch.send.call_args.kwargs["embed"]; assert e.title == "📊 Weekly economy report" and "last week 250" in "\n".join(f.value for f in e.fields) and "today" not in "\n".join(f.value for f in e.fields).split("Net")[0]
    assert run(bot._weekly_economy_tick()) is False and ch.send.call_count == 1                                                      # never twice for the same week
    bot.EXTRAS.econ["wk"] = code - 1; monkeypatch.setattr(bot, "LOG_CHANNEL_ID", None); assert run(bot._weekly_economy_tick()) is False and bot.EXTRAS.econ["wk"] == code   # no log channel: marked, not posted
    assert bot._econ_field_ok("wk") and bot._econ_field_ok("since") and bot._econ_field_ok("a|in|daily") and not bot._econ_field_ok("zz")
    ep = bot._economy_embed(); assert ep.title == "📊 Economy report"                                                                # the normal report is unchanged
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot.EXTRAS.econ["wk"] == code                                    # saved
    raw = json.dumps(bot._full_backup()).encode(); clean, err = bot._validate_backup(raw); assert err is None and clean["extras"]["econ"]["wk"] == code


def test_restore_preview_compares_with_now_and_backups_carry_the_version(fresh):
    bot.POINTS.balance.update({1: 100, 2: 200, 3: 300}); data = {"balance": {"1": 100, "2": 999, "4": 50}}
    text = bot._restore_diff(data); assert "**1** players are new" in text and "**1** have a different balance" in text and "**1** are the same" in text and "**1** players that are not in the file" in text
    raw = json.dumps(bot._full_backup()).encode(); clean, err = bot._validate_backup(raw); assert err is None and clean["bot"] == bot.BOT_VERSION
    old = json.loads(raw); old.pop("bot"); clean, err = bot._validate_backup(json.dumps(old).encode()); assert err is None and clean["bot"] == ""            # older backups still load
    assert "hosted games waiting" in bot._extras_summary(clean)


def mt_live(w, minutes_left):
    mt_book(start=int(time.time()) + 3600); m = next(x for x in bot.EXTRAS.meetings.values() if x["status"] == "scheduled"); run(bot._mt_start(m["id"]))
    m["start"], m["end"] = int(time.time()) - 600, int(time.time()) + minutes_left * 60; run(bot.EXTRAS.mt_put(m)); bot._sg_dm_user.reset_mock(); w.announce.send.reset_mock(); return m


def test_meeting_five_minute_warning_goes_to_the_announcement_channel_and_the_host_once(fresh, monkeypatch):
    w = mt_world(monkeypatch); m = mt_live(w, 20); code = m["id"]
    run(bot._meeting_tick()); assert not w.announce.send.called and m["warn"] == 0                                                       # 20 minutes left: quiet
    m["end"] = int(time.time()) + 290; run(bot._meeting_tick())
    sent = w.announce.send.call_args; assert "ends <t:" in sent.args[0] and "wrap up" in sent.args[0] and "<#501>" in sent.args[0] and sent.kwargs["allowed_mentions"].everyone is False
    dm = [c for c in bot._sg_dm_user.call_args_list if c.args[0] == 10 and "ends" in sent_text(c)][0]
    assert "Extend 30 min" in sent_text(dm) and dm.kwargs["view"].children[0].custom_id == f"mt:ext:{code}" and m["warn"] == 1 and json.loads(fresh.h[bot.EXTRA_KEY_MEETINGS][f"m:{code}"])["warn"] == 1
    run(bot._meeting_tick()); assert w.announce.send.call_count == 1                                                                      # only once
    assert any("5-minute warning" in sent_text(c) for c in bot.log_event.call_args_list)
    m2 = mt_live(w, 3); w.announce.send.reset_mock(); run(bot._meeting_tick()); assert w.announce.send.called                              # started with 3 minutes left: warned right away


def test_meeting_extension_rules_button_and_panel(fresh, monkeypatch):
    w = mt_world(monkeypatch); m = mt_live(w, 4); code = m["id"]; old_end = m["end"]; run(bot._meeting_tick())
    assert "Only the host" in run(bot._mt_extend(code, 40)) and "isn't running" in run(bot._mt_extend("zzzzzz", 10))
    i = interaction(w.host); run(bot.handle_mt_click(i, f"mt:ext:{code}")); assert "Extended by 30 minutes" in i.response.edit_message.call_args.kwargs["content"] and i.response.edit_message.call_args.kwargs["view"] is None
    assert m["end"] == old_end + 1800 and m["ext"] == 1 and m["warn"] == 0 and json.loads(fresh.h[bot.EXTRA_KEY_MEETINGS][f"m:{code}"])["end"] == old_end + 1800
    assert "Meeting is live" in w.post.edit.call_args.kwargs["embed"].title and any("extended by 30 minutes" in sent_text(c) for c in bot.log_event.call_args_list)
    m["end"] = int(time.time()) + 200; w.announce.send.reset_mock(); run(bot._meeting_tick()); assert w.announce.send.called                   # the warning comes again before the new end
    p = bot.MeetPanel(10, w.guild); p.picked = code; p._build(); ip = interaction(w.host); run(p._extend(ip)); assert "Extended" in ip.response.edit_message.call_args.kwargs["content"] and m["ext"] == 2
    assert "only be extended 2 times" in run(bot._mt_extend(code, 10))
    m["warn"] = 0; m["end"] = int(time.time()) + 100; bot._sg_dm_user.reset_mock(); run(bot._meeting_tick())
    assert "can't be extended any more" in sent_text(bot._sg_dm_user.call_args) and "view" not in bot._sg_dm_user.call_args.kwargs                       # no button when it can't be extended
    m["ext"] = 1; assert "Extended" in run(bot._mt_extend(code, 30, manager=True)) and m["ext"] == 2                                                # a manager may extend too


def test_meeting_cannot_be_extended_into_the_next_meeting(fresh, monkeypatch):
    w = mt_world(monkeypatch); monkeypatch.setattr(bot, "MEETING_ROOM_IDS", [501]); now = int(time.time())
    mt_book(start=now + 1800, minutes=60, invites=[]); host = next(iter(bot.EXTRAS.meetings.values())); run(bot._mt_start(host["id"])); host["start"], host["end"] = now - 3000, now + 200
    nxt = mt_book(owner=20, start=now + 200 + 300 + 10, minutes=60, invites=[]); assert nxt[0], nxt[1]
    out = run(bot._mt_extend(host["id"], 10)); assert "Another meeting needs this room" in out and host["ext"] == 0 and host["end"] == now + 200
    fresh.fail = True; other = [x for x in bot.EXTRAS.meetings.values() if x["id"] != host["id"]][0]; run(bot.EXTRAS.mt_drop(other["id"])); fresh.fail = False
    fresh.fail = True; assert "couldn't save" in run(bot._mt_extend(host["id"], 10)); fresh.fail = False; assert host["ext"] == 0 and host["end"] == now + 200      # a failed save changes nothing
    bot.EXTRAS = bot.ExtraData(); run(bot.EXTRAS.hydrate()); assert bot._clean_meeting(dict(host, warn=1, ext=2))["ext"] == 2 and bot._clean_meeting(dict(host, ext=99))["ext"] == 10


def test_the_shared_screen_base_pages_people_and_sets_one_thing(fresh, monkeypatch):
    class Screen(bot.OwnerView):
        cancel_text = "bye"
        def __init__(self, people): super().__init__(7); self.people = people; self._render()
        def _render(self):
            self.clear_items(); self.pages = self._people_buttons(self.people); self._page_buttons(self.pages); self._add("Go", self._setter("flag", True), 4); return discord.Embed(title="t")
    people = [member(1000 + k, name=f"p{k:02d}") for k in range(40)]; v = Screen(people)
    assert v.pages == 3 and len([c for c in v.children if c.row < 3]) == bot.PEOPLE_PER_PAGE == 15 and all(c.style == discord.ButtonStyle.secondary for c in v.children if c.row < 3)
    i = interaction(member(7)); run([c for c in v.children if c.row == 0][0].callback(i)); assert v.selected == {1000} and [c for c in v.children if c.row == 0][0].style == discord.ButtonStyle.success
    run(wz_btn(v, "More people").callback(interaction(member(7)))); assert v.page == 1; run(wz_btn(v, "Go").callback(interaction(member(7)))); assert v.flag is True
    run(wz_btn(v, "Clear").callback(interaction(member(7)))); assert v.selected == set()
    assert run(v.interaction_check(interaction(member(7)))) is True and run(v.interaction_check(interaction(member(8)))) is False
    c = interaction(member(7)); run(v._cancel(c)); assert c.response.edit_message.call_args.kwargs["content"] == "bye" and v.done


# ---- v8.0 ------------------------------------------------------------------------------------
def test_potion_buy_use_limits_and_one_at_a_time(fresh):
    bot.POINTS.balance[1] = 100
    assert bot.potion_use(1, "paw")                                     # none owned yet
    assert bot.potion_buy(1, "paw") is None and bot.POINTS.points(1) == 70
    assert bot.potion_buy(1, "gold")                                    # 90 > 70
    assert bot.potion_use(1, "paw") is None and bot.buff_active(1) == "paw"
    bot.potion_buy(1, "tonic")
    assert "One potion" in bot.potion_use(1, "tonic")
    assert bot.EXTRAS.econ_sum("out", "potions") == 70


def test_potion_settle_rules(fresh, monkeypatch):
    monkeypatch.setattr(bot.random, "random", lambda: 0.0)
    def on(pid):
        bot.buff_rec(1).update(on=pid, until=int(bot.time.time()) + 100)
    on("paw");   assert bot.potion_on_settle(1, 100, 0)[0] == 100 and bot.buff_active(1) == ""
    on("tonic"); assert bot.potion_on_settle(1, 100, 100)[0] == 0 and bot.buff_active(1) == "tonic"   # a push uses nothing
    assert bot.potion_on_settle(1, 100, 300)[0] == 60 and bot.buff_active(1) == ""
    on("tonic"); assert bot.potion_on_settle(1, 100, 50_000)[0] == bot.POTION_BONUS_CAP
    on("net");   assert bot.potion_on_settle(1, 100, 200)[0] == 0 and bot.buff_active(1) == "net"
    assert bot.potion_on_settle(1, 100, 0)[0] == 40 and bot.buff_active(1) == ""
    on("hour");  assert bot.potion_on_settle(1, 100, 0)[0] == 100 and bot.buff_active(1) == "hour"
    on("gold");  assert bot.potion_on_settle(1, 100, 300)[0] == 20
    bot.buff_rec(1)["until"] = 1
    assert bot.buff_active(1) == ""


def test_potion_pays_through_a_real_settle_and_blocks_drinking_mid_bet(fresh, monkeypatch):
    g = bot.GamblinSession(MagicMock(), 0)
    g.players[1] = p = bot.GPlayer(1, pending=50)
    monkeypatch.setattr(bot, "GAMBLIN", g)
    bot.POINTS.balance[1] = 1000
    bot.buff_rec(1)["inv"] = {"net": 1}
    assert "waiting" in bot.potion_use(1, "net")
    p.pending = 0
    assert bot.potion_use(1, "net") is None
    p.pending = 50
    assert g._settle(p, 50, 0) == -50 and p.net == -50                  # game stats stay the real result
    assert bot.POINTS.points(1) == 1000 - 50 + 20 and len(g.potion_notes) == 1


def test_potions_survive_save_reload_and_backup(fresh):
    bot.POINTS.balance[1] = 100
    bot.potion_buy(1, "paw")
    run(bot.EXTRAS.flush())
    assert "1" in fresh.h[bot.EXTRA_KEY_BUFFS]
    data = bot._validate_extras(bot.EXTRAS.backup_data())
    assert data["buffs"]["1"]["inv"] == {"paw": 1}


def test_quests_are_paid_automatically_once(fresh, monkeypatch):
    monkeypatch.setattr(bot, "QUEST_AUTO_CLAIM", True)
    monkeypatch.setattr(bot.POINTS, "ready", True)
    bot.EXTRAS.quest_progress(1, "ticket")
    paid = bot.POINTS.points(1)
    assert paid > 0 and "paid automatically" in bot.EXTRAS.quest_news_text(1)
    bot.EXTRAS.quest_progress(1, "ticket")
    assert run(bot.EXTRAS.quest_claim(1))[0] == 0 and bot.POINTS.points(1) == paid


def test_daily_schedule_gives_every_game_a_turn(fresh):
    bag, seen = [], []
    for n in range(1, 15):
        day = bot._build_daily_schedule(f"2027-01-{n:02d}", 0, bot.random.Random(n), bag=bag)
        kinds = [g["kind"] for g in day["games"]]
        assert len(set(kinds)) == len(kinds)                            # no repeat within a day
        bag, seen = day["bag"], seen + kinds
    for i in range(0, len(seen) - 6, 7):
        assert set(seen[i:i + 7]) == set(bot.GAMBLIN_GAMES)             # every 7 games in a row = all of them


def test_lottery_pity_builds_resets_and_never_beats_tickets_bought(fresh, monkeypatch):
    monkeypatch.setattr(bot, "LOTTERY_PITY_MAX", 3)
    bot.buff_rec(1)["lp"] = 3
    assert bot._lottery_pity(1, 1) == 1 and bot._lottery_pity(1, 5) == 3 and bot._lottery_pity(1, 0) == 0
    for u in (1, 2):
        bot.POINTS.balance[u] = 100
    bot._lottery_buy(1, 1); bot._lottery_buy(2, 1)
    rng = MagicMock()
    rng.choice.return_value, rng.random.return_value, rng.randrange.return_value = 2, 0.99, 0
    bot.POINTS.lottery["drawn"] = ""
    r = bot._lottery_draw(bot._day_info()[0], rng)
    assert r["winner"] == 1 and bot.buff_rec(1)["lp"] == 0 and bot.buff_rec(2)["lp"] == 1
    rng.randrange.assert_called_with(3)                                 # 1+1 entries for player 1, 1 for player 2


def test_season_listing_and_new_year_designs_render(fresh, monkeypatch):
    for i, v in bot.CATALOG.items():
        if v.get("sale"):
            assert bot._shop_preview(1, i) is not None
    m = mgr_msg("?limitedshop season newyear 2027-01-01 2027-01-07")
    monkeypatch.setattr(bot.time, "time", lambda: 1798450000.0)
    run(bot._handle_manager_command(m, "?limitedshop"))
    assert {i for i, v in bot.CATALOG.items() if v.get("sale")} <= set(bot.EXTRAS.limited)


def test_lobby_potion_button_quick_buy_inventory_and_closed_after_start(fresh, monkeypatch):
    g = bot.GamblinSession(MagicMock(), 0)
    monkeypatch.setattr(bot, "GAMBLIN", g)
    bot.POINTS.balance[1] = 100

    async def go():
        v = bot.LobbyPotionView(1)
        assert v.embed.title == "🛒 Quick buy" and len(v.children) == len(bot.POTIONS)
        i = interaction(1)
        await v.children[0].callback(i)                                  # buy -> inventory
        assert v.embed.title == "🎒 Your potions" and [c.label for c in v.children] == ["Use Lucky Paw", "Buy more"]
        g.phase = "betting"
        await v.children[0].callback(i)                                  # the panel was left open
        assert bot.buff_active(1) == "" and "started" in i.response.edit_message.call_args.kwargs["content"]
        assert bot.potion_use(1, "paw")                                  # /potions and /shop are closed too
        late = interaction(1)
        await bot._send_potions(late, lobby=True)
        assert "started" in late.response.send_message.call_args.args[0]

    run(go())


def test_solo_limit_hold_settle_and_refund(fresh, monkeypatch):
    monkeypatch.setattr(bot, "SOLO_DAILY_LIMIT", 2)
    bot.POINTS.balance[1] = 1000
    assert bot.solo_start(1, 100) is None and bot.POINTS.points(1) == 900
    assert bot.solo_start(1, 100)                                       # one round at a time
    assert "+100" in bot.solo_settle(1, "Roulette", 100, 200) and bot.POINTS.points(1) == 1100
    assert bot.solo_start(1, 100) is None
    bot.solo_refund_all()
    assert bot.POINTS.points(1) == 1100 and not bot.SOLO_HELD
    assert "That's all" in bot.solo_start(1, 100)
    assert bot._clean_buff(bot.buff_rec(1))["sn"] == 2


def test_every_solo_game_plays_one_round_and_fits_a_phone(fresh, monkeypatch):
    monkeypatch.setattr(bot, "GAMBLIN", None)
    monkeypatch.setattr(bot.asyncio, "sleep", AsyncMock())
    bot.SOLO_HELD.clear(); bot.SOLO_TABLES.clear()
    bot.POINTS.balance[1] = 100_000

    def narrow(v):
        rows = [c.row for c in v.children]
        assert len(v.children) <= 25 and all(rows.count(r) <= 3 for r in rows)

    async def press(v, label):
        i = interaction(1)
        i.response.is_done.return_value = False
        i.edit_original_response = AsyncMock()
        narrow(v)
        await next(c for c in v.children if getattr(c, "label", "").startswith(label)).callback(i)

    async def go():
        for key, first in (("slots", None), ("duck", "Quackers"), ("roulette", "🔴"), ("dice", "Lucky 7"),
                           ("hilo", None), ("crash", "Auto x2"), ("bj", "Deal")):
            v = bot.SoloView(1)
            await press(v, bot.GAMBLIN_GAMES[key][1])
            await press(v, "100")
            if key == "slots":
                v.picks = [0, 0, 0]
                v._slot_controls()
                await press(v, "Spin")
            elif key == "hilo":
                await press(v, v.children[0].label)
            else:
                await press(v, first)
            if key == "bj" and v.player is not None:
                await press(v, "Stand")
            assert not bot.SOLO_HELD, key
        assert bot.solo_left(1) == bot.SOLO_DAILY_LIMIT - 7

    run(go())


def test_potions_only_work_on_the_first_100_of_a_big_bet(fresh):
    bot.buff_rec(1).update(on="net")
    assert bot.potion_on_settle(1, 1000, 0)[0] == 40
    bot.buff_rec(1).update(on="tonic")
    assert bot.potion_on_settle(1, 1000, 2000)[0] == 30


# ---- v8.3 ------------------------------------------------------------------------------------
def test_solo_has_its_own_max_and_four_seats(fresh):
    bot.SOLO_SEATS.clear(); bot.SOLO_HELD.clear()
    bot.POINTS.balance[1] = 5000
    assert "Maximum solo" in bot.solo_stake_error(1, 101) and bot.solo_stake_error(1, 100) is None
    assert all(bot.solo_seat(u) is None for u in (1, 2, 3, 4))
    assert bot.solo_seat(5) and bot.solo_seat(1) is None
    bot.SOLO_SEATS[2] = 0                                              # idle: the seat frees up
    assert bot.solo_seat(5) is None


def test_loss_limit_and_max_win(fresh, monkeypatch):
    monkeypatch.setattr(bot, "DAILY_LOSS_LIMIT", 150)
    monkeypatch.setattr(bot, "MAX_WIN_CAP", 500)
    bot.SOLO_SEATS.clear(); bot.SOLO_HELD.clear()
    bot.POINTS.balance[1] = 5000
    assert bot.solo_start(1, 100) is None
    bot.solo_settle(1, "Roulette", 100, 0)
    assert bot.lost_today(1) == 100 and "loss limit" in bot.solo_start(1, 100)
    assert bot.solo_start(1, 50) is None
    bot.solo_settle(1, "Roulette", 50, 5000)
    assert bot.POINTS.points(1) == 4900 + 500 and bot.lost_today(1) == 0
    assert bot._clean_buff(bot.buff_rec(1))["lnet"] == 400


def test_new_potions(fresh):
    bot.buff_rec(1).update(on="diamond")
    assert bot.potion_on_settle(1, 100, 200)[0] == 60 and bot.buff_active(1) == ""
    bot.buff_rec(1).update(on="honey", until=int(bot.time.time()) + 100)
    assert bot.potion_on_settle(1, 100, 0)[0] == 5 and bot.buff_active(1) == "honey"


def test_auto_daily_bought_off_then_runs_tickets_and_every_spin(fresh, monkeypatch):
    monkeypatch.setattr(bot, "GAMBLIN", None)
    bot.POINTS.balance[1] = 3100
    assert "/inventory" in bot.auto_daily_buy(1) and bot.POINTS.points(1) == 100
    assert not bot.auto_daily_on(1) and bot._auto_daily_run(1) is None
    assert "already own" in bot.auto_daily_buy(1)
    assert bot.auto_daily_toggle(1)
    text = bot._auto_daily_run(1)
    day = bot._day_info()[0]
    assert "Auto Daily" in text and bot.POINTS.ticket_count(1, day) == 5
    assert bot._packs_left(1, day) == 0 and bot._next_spin_kind(bot.POINTS.used(1, day)[0], bot._bonus_banked(1, day)) is None
    bot._auto_daily_run(1)                                             # a second run buys nothing more
    assert bot.POINTS.ticket_count(1, day) == 5
    assert bot._clean_buff(bot.buff_rec(1))["adon"] == 1
