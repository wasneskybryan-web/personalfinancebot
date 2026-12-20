"""Telegram finance bot: everything runs on buttons. Typed shortcuts still work but aren't needed."""
import asyncio
import calendar
import html
import logging
import os
import re
from datetime import date, datetime, time as dtime, timedelta

from telegram import (BotCommand, InlineKeyboardButton as B, InlineKeyboardMarkup as IKM,
                      ReplyKeyboardRemove, Update)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import commands
import db
import ocr
import planner
import roast
from planner import money, nice

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("finbot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("BOT_TOKEN", "")
RUN_MODE = os.environ.get("RUN_MODE", "polling")
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
OWNER = int(os.environ.get("ALLOWED_USER_ID", "0") or 0)

CASH = ("checking", "savings")
DEBT = ("credit", "loan")
CAT_LABELS = {
    "eating_out": "🍔 Eating out", "delivery": "🛵 Delivery", "coffee": "☕ Coffee",
    "snacks": "🍫 Snacks / gas station", "food": "🛒 Groceries", "gas": "⛽ Gas",
    "hobby": "🚁 Hobby", "shopping": "🛍 Shopping", "fun": "🎮 Fun", "bills": "🧾 Bill",
    "irregular": "🔧 Car / needs", "other": "❓ Other",
}
CANCEL = [B("❌ Cancel", callback_data="cancel")]

MENU_ITEMS = [
    ("🧾 Log a Purchase", "purchase"), ("💳 Log a Payment", "payment"),
    ("💰 Check Balances", "balance"), ("📋 Paycheck Plan", "plan"),
    ("🔁 Move Money", "move"), ("📅 Bills", "bills"),
    ("📊 Budget", "budget"), ("⚙️ More", "more"),
]


def action_menu(include_done=False):
    rows = [[B(label, callback_data=f"menu|{key}")] for label, key in MENU_ITEMS]
    if include_done:
        rows.append([B("Nothing else, thanks!", callback_data="done")])
    return IKM(rows)


def today():
    return db.now().date()


commands.today = today


def num(s):
    try:
        v = float(str(s).replace("$", "").replace(",", "").strip())
        return v if v >= 0 else None
    except ValueError:
        return None


def parse_date(s, ref):
    s = s.strip().lower().replace(",", "")
    try:
        return date.fromisoformat(s)
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?", s)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), m.group(3)
        try:
            if y:
                y = int(y) + (2000 if len(y) == 2 else 0)
                return date(y, mo, d)
            cand = date(ref.year, mo, d)
            return date(ref.year + 1, mo, d) if cand < ref - timedelta(days=60) else cand
        except ValueError:
            return None
    for fmt in ("%b %d", "%B %d", "%b %d %Y", "%B %d %Y"):
        try:
            dt = datetime.strptime(s, fmt)
            if "%Y" in fmt:
                return dt.date()
            cand = date(ref.year, dt.month, dt.day)
            return date(ref.year + 1, dt.month, dt.day) if cand < ref - timedelta(days=60) else cand
        except ValueError:
            continue
    return None


def parse_day(s):
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)?", s.strip().lower())
    return int(m.group(1)) if m and 1 <= int(m.group(1)) <= 31 else None


def owner_only(fn):
    async def wrap(update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id if update.effective_user else None
        if not OWNER:
            if update.effective_message:
                await update.effective_message.reply_text(
                    f"Setup: in Railway set ALLOWED_USER_ID={uid}, then redeploy.")
            return
        if uid != OWNER:
            return
        return await fn(update, context)
    return wrap


# ---------- UI helpers ----------
async def show(update, text, rows=None, edit=True, html_mode=False):
    """Edit the message a button was on, or send a new one."""
    kb = IKM(rows) if rows else None
    pm = ParseMode.HTML if html_mode else None
    q = update.callback_query
    if q and edit:
        try:
            await q.edit_message_text(text, reply_markup=kb, parse_mode=pm)
            return
        except BadRequest:
            pass
    await update.effective_chat.send_message(text, reply_markup=kb, parse_mode=pm)


async def say(update, text, html_mode=False):
    """Send a result, then ask what's next (same pattern as the club bot)."""
    # ReplyKeyboardRemove wipes the old pinned keyboard from the first version if it's still showing
    await update.effective_chat.send_message(text, parse_mode=ParseMode.HTML if html_mode else None,
                                             reply_markup=ReplyKeyboardRemove())
    await update.effective_chat.send_message("Would you like to do anything else?",
                                             reply_markup=action_menu(include_done=True))


def acct_rows(prefix, types=None, exclude=None):
    rows = []
    for a in db.accounts():
        if (types and a["type"] not in types) or a["name"] == exclude:
            continue
        rows.append([B(f"{nice(a['name'])} · {money(a['balance'])}", callback_data=f"{prefix}|{a['name']}")])
    return rows + [CANCEL]


def start_flow(ctx, kind, **data):
    ctx.user_data["flow"] = {"kind": kind, **data}
    ctx.user_data["await"] = None
    return ctx.user_data["flow"]


def clear(ctx):
    ctx.user_data.pop("flow", None)
    ctx.user_data.pop("await", None)


def expect(ctx, field):
    ctx.user_data["await"] = field


# ---------- purchase / receipt flow ----------
def p_text(p):
    amt = money(p["amount"]) if p.get("amount") else "unknown"
    conf = f" (confidence: {p['confidence']})" if p.get("confidence") else ""
    return (f"Here's what I found{conf}:\n\n"
            f"Merchant: {p.get('merchant') or 'unknown'}\n"
            f"Date: {date.fromisoformat(p.get('date') or today().isoformat()):%m/%d/%y}\n"
            f"Amount: {amt}\n\n"
            "Please confirm the details above are correct.")


async def p_confirm(update, ctx, edit=True):
    p = ctx.user_data["flow"]
    if not p.get("amount"):
        rows = [[B("Enter the amount", callback_data="pset|amount")],
                [B("Edit", callback_data="pfix")], CANCEL]
    else:
        rows = [[B("Yes", callback_data="pok"), B("Edit", callback_data="pfix")], CANCEL]
    await show(update, p_text(p), rows, edit=edit)


async def p_account(update, ctx):
    p = ctx.user_data["flow"]
    await show(update, f"{p['merchant']} · {money(p['amount'])}\n\nWhat did you pay with?",
               acct_rows("pacct", types=("checking", "savings", "credit")))


async def p_category(update, ctx):
    p = ctx.user_data["flow"]
    guess = p.get("category") or "other"
    rows = []
    if guess != "other":
        rows.append([B(f"✅ Yes, {CAT_LABELS[guess]}", callback_data=f"pcat|{guess}")])
    others = [c for c in roast.CATEGORIES if c != guess or guess == "other"]
    for i in range(0, len(others), 2):
        rows.append([B(CAT_LABELS[c], callback_data=f"pcat|{c}") for c in others[i:i + 2]])
    rows.append(CANCEL)
    q = f"Looks like {CAT_LABELS[guess]}. Right?" if guess != "other" else "What kind of purchase was it?"
    await show(update, f"{p['merchant']} · {money(p['amount'])} · {nice(p['account'])}\n\n{q}", rows)


async def p_save(update, ctx, cat):
    p = ctx.user_data["flow"]
    clear(ctx)
    result = commands.do_purchase(p["amount"], p["account"], p["merchant"], cat)
    await show(update, f"🧾 Saved: {p['merchant']} · {money(p['amount'])} · {CAT_LABELS[cat]}")
    await say(update, result)


# ---------- setup wizard ----------
SETUP = [
    ("payday", "date", "📅 When is a payday? A recent one or the next one works (like 1/9)."),
    ("paycheck", "money", "💵 How much is one paycheck after taxes?\n(Skip to keep the $1,175 estimate until you have a real stub.)"),
    ("bal:checking", "money", "🏦 What's in checking right now?"),
    ("bal:emergency", "money", "🛟 What's in the Emergency savings account?"),
    ("bal:personal", "money", "💰 What's in Personal Savings?"),
    ("promo:bestbuy", "date", "🚨 When does the Best Buy 0% promo end? It's on your statement."),
    ("due:insurance", "day", "🚗 What day of the month does car insurance charge? (1–31)"),
    ("due:gym", "day", "🏋️ What day does the gym charge?"),
    ("due:subscriptions", "day", "📺 What day do your subscriptions mostly charge?"),
    ("loanstart", "date", "🎓 When is your first student loan payment due?"),
    ("accrue", "yesno", "🎓 Is interest building on the student loans right now?"),
]


async def setup_ask(update, ctx, edit=True):
    f = ctx.user_data["flow"]
    if f["i"] >= len(SETUP):
        clear(ctx)
        await show(update, "✅ Setup done. Here's where you stand:", edit=edit)
        await say(update, f"<pre>{html.escape(planner.balance_text(today()))}</pre>", html_mode=True)
        return
    key, kind, prompt = SETUP[f["i"]]
    if kind == "yesno":
        rows = [[B("Yes", callback_data="sans|yes"), B("No", callback_data="sans|no"),
                 B("Not sure", callback_data="skip")]]
        expect(ctx, None)
    else:
        rows = [[B("⏭ Skip", callback_data="skip")]]
        expect(ctx, "setup")
    rows.append([B("🛑 Stop setup", callback_data="cancel")])
    await show(update, f"Setup {f['i'] + 1}/{len(SETUP)}\n\n{prompt}", rows, edit=edit)


def setup_apply(key, value):
    if key == "payday":
        db.put("payday_anchor", value.isoformat())
    elif key == "paycheck":
        db.put("paycheck_net", value)
    elif key.startswith("bal:"):
        commands.c_set([key[4:], str(value)], "")
    elif key.startswith("promo:"):
        db.update_account(key[6:], promo_end=value.isoformat())
    elif key.startswith("due:"):
        commands.c_due([key[4:], str(value)], "")
    elif key == "loanstart":
        db.update_account("loans", start_date=value.isoformat(), due_day=value.day)
        db.confirm_due("loans")
    elif key == "accrue":
        db.update_account("loans", accrues=1 if value == "yes" else 0)


# ---------- text input while a question is open ----------
async def handle_await(update, ctx, raw):
    field = ctx.user_data.get("await")
    f = ctx.user_data.get("flow") or {}
    t = today()

    def bad(msg):
        return update.message.reply_text(msg)

    if field in ("p_amount", "pay_amount", "mv_amount", "fix_amount", "inc_amount",
                 "bill_amount", "bud_amount"):
        v = num(raw)
        if v is None:
            return await bad("Just the number, like 12.50")
        if field == "p_amount":
            f["amount"] = v
            if not f.get("merchant"):
                expect(ctx, "p_merchant")
                return await update.message.reply_text("Where was it? (store, or what it was for)",
                                                       reply_markup=IKM([CANCEL]))
            expect(ctx, None)
            return await p_confirm(update, ctx, edit=False)
        if field == "pay_amount":
            f["amount"] = v
            expect(ctx, None)
            return await pay_from_step(update, ctx, edit=False)
        if field == "mv_amount":
            f["amount"] = v
            expect(ctx, None)
            return await show(update, f"Move {money(v)} from {nice(f['frm'])} to {nice(f['to'])}?",
                              [[B("✅ Yes, log it", callback_data="mvok")], CANCEL], edit=False)
        if field == "fix_amount":
            clear(ctx)
            return await say(update, commands.c_set([f["acct"], str(v)], ""))
        if field == "inc_amount":
            f["amount"] = v
            expect(ctx, None)
            rows = [[B("🏷 Marketplace sale", callback_data="incw|Marketplace sale"),
                     B("🖨 3D printing", callback_data="incw|3D printing")],
                    [B("🎥 Drone footage", callback_data="incw|Drone footage"),
                     B("💵 Paycheck", callback_data="incw|Paycheck")],
                    [B("🎁 Gift / other", callback_data="incw|Other")], CANCEL]
            return await show(update, f"{money(v)} coming in. What was it?", rows, edit=False)
        if field == "bill_amount":
            f["amount"] = v
            expect(ctx, "bill_day")
            return await update.message.reply_text("What day of the month does it charge? (1–31)",
                                                   reply_markup=IKM([CANCEL]))
        if field == "bud_amount":
            clear(ctx)
            db.set_budget(f["cat"], v)
            return await say(update, f"✅ {f['cat']} budget is now {money(v)}/month.")

    if field == "p_merchant":
        f["merchant"] = raw.strip()[:40]
        disp, cat = roast.identify(f["merchant"])
        f["merchant"] = disp or f["merchant"].title()
        f["category"] = cat
        expect(ctx, None)
        return await p_confirm(update, ctx, edit=False)

    if field == "p_date":
        d = parse_date(raw, t)
        if not d:
            return await bad("Didn't get that date. Try 12/18")
        f["date"] = d.isoformat()
        expect(ctx, None)
        return await p_confirm(update, ctx, edit=False)

    if field == "bill_name":
        f["name"] = re.sub(r"\s+", "_", raw.strip().lower())[:20]
        expect(ctx, "bill_amount")
        return await update.message.reply_text("How much is it each month?", reply_markup=IKM([CANCEL]))

    if field in ("bill_day", "due_day"):
        d = parse_day(raw)
        if not d:
            return await bad("A day of the month, 1 to 31")
        if field == "due_day":
            clear(ctx)
            return await say(update, "✅ " + commands.c_due([f["name"], str(d)], ""))
        f["day"] = d
        expect(ctx, None)
        return await show(update, f"What does {nice(f['name'])} get paid from?",
                          acct_rows("bfrom", types=("checking", "savings", "credit")), edit=False)

    if field == "setup":
        key, kind, _ = SETUP[f["i"]]
        if kind == "money":
            v = num(raw)
        elif kind == "date":
            v = parse_date(raw, t)
        else:
            v = parse_day(raw)
        if v is None:
            return await bad({"money": "Just the number, like 512.33",
                              "date": "Try a date like 1/9 or 2027-01-09",
                              "day": "A day of the month, 1 to 31"}[kind])
        setup_apply(key, v)
        f["i"] += 1
        return await setup_ask(update, ctx, edit=False)

    clear(ctx)
    await say(update, "Lost track of that one. Start again from the menu 👇")


# ---------- payments ----------
async def pay_from_step(update, ctx, edit=True):
    f = ctx.user_data["flow"]
    await show(update, f"{money(f['amount'])} to {nice(f['to'])}. Paid from which account?",
               acct_rows("payfrom", types=CASH), edit=edit)


# ---------- menu actions ----------
async def m_balance(update, ctx):
    await say(update, f"<pre>{html.escape(planner.balance_text(today()))}</pre>", html_mode=True)


async def m_purchase(update, ctx):
    start_flow(ctx, "purchase", amount=None, merchant=None, date=None, category=None, account="checking")
    expect(ctx, "p_amount")
    await show(update, "Please upload a photo of your receipt,\nor type the amount (like 12.50).", [CANCEL], edit=False)


async def m_payment(update, ctx):
    start_flow(ctx, "pay")
    rows = []
    for a in db.accounts():
        if a["type"] in DEBT and a["balance"] > 0:
            rows.append([B(f"{nice(a['name'])} · {money(a['balance'])}", callback_data=f"payto|{a['name']}")])
    for b in db.bills():
        if not b["auto"]:
            rows.append([B(f"📄 {nice(b['name'])} bill · {money(b['amount'])}", callback_data=f"paybill|{b['name']}")])
    rows.append(CANCEL)
    await show(update, "💳 What did you pay?", rows, edit=False)


async def m_move(update, ctx):
    start_flow(ctx, "move")
    await show(update, "🔁 Move money from where?", acct_rows("mvfrom", types=CASH), edit=False)


async def m_plan(update, ctx):
    await say(update, planner.payday_plan(today()))


async def m_bills(update, ctx):
    rows = [[B("➕ Add a bill", callback_data="badd"), B("🗑 Remove a bill", callback_data="brm")],
            [B("📆 Change a due date", callback_data="bdue")]]
    await show(update, planner.bills_text(today()), rows, edit=False)


async def m_budget(update, ctx):
    rows = [[B("✏️ Change a budget", callback_data="bud")]]
    await show(update, commands.c_budget([], ""), rows, edit=False)


async def m_more(update, ctx):
    rows = [[B("💵 Log income / side money", callback_data="inc")],
            [B("✏️ Fix a balance", callback_data="fix")],
            [B("↩️ Undo last entry", callback_data="undo")],
            [B("🕑 Recent entries", callback_data="hist"), B("📈 Weekly summary", callback_data="summ")],
            [B("⚙️ Setup / update my info", callback_data="setup")]]
    await show(update, "⚙️ More options", rows, edit=False)


MENU_KEYS = {
    "purchase": m_purchase, "payment": m_payment, "balance": m_balance, "plan": m_plan,
    "move": m_move, "bills": m_bills, "budget": m_budget, "more": m_more,
}
# old pinned-keyboard labels still work if that keyboard is on screen
MENU_ACTIONS = {
    "💰 Balance": m_balance, "🧾 Log purchase": m_purchase, "💳 Log a payment": m_payment,
    "🔁 Move money": m_move, "📋 Paycheck plan": m_plan, "📅 Bills": m_bills,
    "📊 Budget": m_budget, "⚙️ More": m_more,
}


# ---------- button router ----------
@owner_only
async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action, _, arg = q.data.partition("|")
    f = ctx.user_data.get("flow") or {}

    if action == "cancel":
        clear(ctx)
        await show(update, "Cancelled.")
        return await update.effective_chat.send_message("Would you like to do anything else?",
                                                        reply_markup=action_menu(include_done=True))
    if action == "done":
        clear(ctx)
        return await show(update, "Okay! Let me know if you need anything else. 🙂")
    if action == "menu":
        clear(ctx)
        try:
            await q.edit_message_reply_markup(None)
        except BadRequest:
            pass
        return await MENU_KEYS[arg](update, ctx)

    # one-shot actions that need no flow
    if action == "inc":
        start_flow(ctx, "income")
        expect(ctx, "inc_amount")
        return await show(update, "💵 How much came in? (just the number)", [CANCEL])
    if action == "fix":
        start_flow(ctx, "fix")
        return await show(update, "✏️ Which account's balance is off?", acct_rows("fixacct"))
    if action == "undo":
        last = db.history(1)
        if not last:
            return await show(update, "Nothing to undo.")
        t = last[0]
        what = f"{t['kind']} {money(t['amount'])} {nice(t['account'])} {t['merchant'] or ''}".strip()
        return await show(update, f"Undo this?\n\n{what}",
                          [[B("↩️ Yes, undo it", callback_data="undook")], CANCEL])
    if action == "undook":
        return await show(update, "↩️ " + commands.c_undo([], ""))
    if action == "hist":
        r = commands.c_history([], "")
        return await show(update, r[1] if isinstance(r, tuple) else r, html_mode=isinstance(r, tuple))
    if action == "summ":
        return await show(update, planner.weekly_summary(today()))
    if action == "setup":
        start_flow(ctx, "setup", i=0)
        return await setup_ask(update, ctx)
    if action == "badd":
        start_flow(ctx, "bill")
        expect(ctx, "bill_name")
        return await show(update, "➕ What's the bill called? (like Netflix)", [CANCEL])
    if action == "brm":
        rows = [[B(f"🗑 {nice(b['name'])} · {money(b['amount'])}", callback_data=f"brmok|{b['name']}")]
                for b in db.bills()] + [CANCEL]
        return await show(update, "Remove which bill?", rows)
    if action == "brmok":
        db.remove_bill(arg)
        return await show(update, f"🗑 Removed {nice(arg)}.")
    if action == "bdue":
        rows = [[B(f"📄 {nice(b['name'])} (the {b['due_day']})", callback_data=f"duepick|{b['name']}")]
                for b in db.bills()]
        rows += [[B(f"💳 {nice(a['name'])} (the {a['due_day']})", callback_data=f"duepick|{a['name']}")]
                 for a in db.accounts() if a["type"] in DEBT and a["due_day"]]
        return await show(update, "Change the due date for which one?", rows + [CANCEL])
    if action == "duepick":
        start_flow(ctx, "due", name=arg)
        expect(ctx, "due_day")
        return await show(update, f"What day of the month is {nice(arg)} due? (1–31; 31 = month-end)", [CANCEL])
    if action == "bud":
        rows = [[B(f"{c} · {money(v)}", callback_data=f"budpick|{c}")] for c, v in db.budgets().items()]
        return await show(update, "Change which budget?", rows + [CANCEL])
    if action == "budpick":
        start_flow(ctx, "budget", cat=arg)
        expect(ctx, "bud_amount")
        return await show(update, f"New monthly budget for {arg}?", [CANCEL])

    # everything below continues an open flow
    if not f:
        return await show(update, "That one expired. Start again from the menu 👇")

    # purchase / receipt
    if action == "pok":
        return await p_account(update, ctx)
    if action == "pfix":
        rows = [[B("Merchant", callback_data="pset|merchant")],
                [B("Date", callback_data="pset|date")],
                [B("Amount", callback_data="pset|amount")],
                [B("⬅️ Back", callback_data="pback")]]
        return await show(update, "Please select which field is incorrect.", rows)
    if action == "pback":
        return await p_confirm(update, ctx)
    if action == "pset":
        expect(ctx, "p_" + arg)
        prompt = {"merchant": "Please enter the corrected merchant name.",
                  "amount": "Please enter the corrected amount, e.g. 24.99.",
                  "date": "Please enter the corrected date (MM/DD/YY)."}[arg]
        return await show(update, prompt, [CANCEL])
    if action == "pacct":
        f["account"] = arg
        return await p_category(update, ctx)
    if action == "pcat":
        return await p_save(update, ctx, arg)

    # payments
    if action == "payto":
        a = db.account(arg)
        f["to"] = arg
        rows = []
        if a["min_payment"]:
            m = min(a["min_payment"], a["balance"])
            rows.append([B(f"Minimum · {money(m)}", callback_data=f"payamt|{m}")])
        rows.append([B(f"Paid it off · {money(a['balance'])}", callback_data=f"payamt|{a['balance']}")])
        rows.append([B("✏️ Different amount", callback_data="payamt|other")])
        rows.append(CANCEL)
        return await show(update, f"How much did you pay on {nice(arg)}?", rows)
    if action == "payamt":
        if arg == "other":
            expect(ctx, "pay_amount")
            return await show(update, f"Type how much you paid on {nice(f['to'])}.", [CANCEL])
        f["amount"] = float(arg)
        return await pay_from_step(update, ctx)
    if action == "payfrom":
        f["frm"] = arg
        return await show(update, f"Log {money(f['amount'])} paid to {nice(f['to'])} from {nice(arg)}?",
                          [[B("✅ Yes, log it", callback_data="payok")], CANCEL])
    if action == "payok":
        clear(ctx)
        await show(update, "💳 Payment logged.")
        return await say(update, commands.move(f["amount"], f["frm"], f["to"], "payment"))
    if action == "paybill":
        clear(ctx)
        await show(update, "📄 Done.")
        return await say(update, commands.c_paid([arg], ""))

    # move money
    if action == "mvfrom":
        f["frm"] = arg
        return await show(update, f"From {nice(arg)} to where?", acct_rows("mvto", exclude=arg))
    if action == "mvto":
        f["to"] = arg
        expect(ctx, "mv_amount")
        return await show(update, f"How much from {nice(f['frm'])} to {nice(arg)}?", [CANCEL])
    if action == "mvok":
        clear(ctx)
        kind = "payment" if db.account(f["to"])["type"] in DEBT else "transfer"
        await show(update, "🔁 Logged.")
        return await say(update, commands.move(f["amount"], f["frm"], f["to"], kind))

    # fix balance
    if action == "fixacct":
        f["acct"] = arg
        expect(ctx, "fix_amount")
        a = db.account(arg)
        owed = " (amount owed)" if a["type"] in DEBT else ""
        return await show(update, f"I have {nice(arg)} at {money(a['balance'])}.\nWhat's the real balance{owed}?", [CANCEL])

    # income
    if action == "incw":
        f["what"] = arg
        return await show(update, f"{money(f['amount'])} from {arg}. Which account did it go into?",
                          acct_rows("incacct", types=CASH))
    if action == "incacct":
        clear(ctx)
        a = db.account(arg)
        db.record("income", f["amount"], arg, f["what"], "income", f["what"],
                  [(arg, planner.delta_in(a, f["amount"]))])
        msg = f"✅ {money(f['amount'])} from {f['what']} → {nice(arg)}."
        if f["what"] != "Paycheck":
            msg += ("\n\nSide money rule: this goes straight at your current goal. "
                    "Tap 📋 Paycheck plan to see where, then 🔁 Move money.")
        await show(update, "💵 Logged.")
        return await say(update, msg)

    # new bill
    if action == "bfrom":
        f["frm"] = arg
        return await show(update, f"Does {nice(f['name'])} charge itself automatically?",
                          [[B("🔄 Yes, it charges itself", callback_data="bauto|1")],
                           [B("✋ No, I pay it myself", callback_data="bauto|0")], CANCEL])
    if action == "bauto":
        clear(ctx)
        db.upsert_bill(f["name"], f["amount"], f["day"], f["frm"], int(arg))
        return await show(update, f"✅ Added {nice(f['name'])}: {money(f['amount'])} on the {f['day']}, "
                                  f"from {nice(f['frm'])}.")

    # setup wizard
    if action == "skip" and f.get("kind") == "setup":
        f["i"] += 1
        return await setup_ask(update, ctx)
    if action == "sans" and f.get("kind") == "setup":
        setup_apply(SETUP[f["i"]][0], arg)
        f["i"] += 1
        return await setup_ask(update, ctx)

    await show(update, "That one expired. Start again from the menu 👇")


# ---------- photos ----------
@owner_only
async def on_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    f = await (msg.photo[-1].get_file() if msg.photo else msg.document.get_file())
    data = bytes(await f.download_as_bytearray())
    wait = await msg.reply_text("🔍 Reading the receipt…", reply_markup=ReplyKeyboardRemove())
    try:
        r = await asyncio.to_thread(ocr.read_receipt, data)
    except Exception as e:  # noqa: BLE001
        log.exception("OCR failed")
        r = {"amount": None, "merchant": None, "date": None, "text": ""}
        await wait.edit_text(f"Couldn't read that photo ({e}). Let's do it by hand.")
    disp, cat = roast.identify(r["text"])
    if r.get("is_receipt") is False:
        await wait.edit_text("That doesn't look like a receipt. Please send a different photo."
                             + (f" ({r['notes']})" if r.get("notes") else ""))
        return
    start_flow(ctx, "purchase", amount=r["amount"], merchant=disp or r["merchant"] or "Unknown store",
               date=r["date"], category=cat, account="checking", confidence=r.get("confidence"))
    try:
        await wait.delete()
    except BadRequest:
        pass
    await p_confirm(update, ctx, edit=False)


# ---------- text ----------
@owner_only
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    if raw in MENU_ACTIONS:
        clear(ctx)
        return await MENU_ACTIONS[raw](update, ctx)
    if raw.lower() in ("cancel", "stop", "nevermind"):
        clear(ctx)
        return await say(update, "Cancelled.")
    if ctx.user_data.get("await"):
        return await handle_await(update, ctx, raw)
    words = raw.lower().split()
    fn = commands.COMMANDS.get(words[0]) if words else None
    if fn:  # typed shortcuts still work for anyone who wants them
        try:
            r = fn(words[1:], raw)
            return await say(update, r[1] if isinstance(r, tuple) else r, html_mode=isinstance(r, tuple))
        except Exception as e:  # noqa: BLE001
            log.exception("command failed")
            return await say(update, f"Something broke: {e}")
    await update.effective_chat.send_message("Choose an option below, or just send a receipt photo.",
                                             reply_markup=action_menu())


@owner_only
async def on_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    clear(ctx)
    # clears the old pinned keyboard from the first version, if it's still showing
    await update.effective_chat.send_message("Hi Bryan! 💸", reply_markup=ReplyKeyboardRemove())
    if db.get("payday_anchor") is None:
        await show(update, "Looks like setup isn't done yet. It takes about 2 minutes, "
                           "and you can skip anything you don't know.",
                   [[B("⚙️ Start setup", callback_data="setup")]], edit=False)
    await update.effective_chat.send_message(
        "Choose an option below, or just send a receipt photo.", reply_markup=action_menu())


@owner_only
async def on_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    clear(ctx)
    await say(update, "Cancelled.")


@owner_only
async def on_balance_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    clear(ctx)
    await m_balance(update, ctx)


@owner_only
async def on_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_chat.send_message(
        "Everything runs on buttons. Tap /start for the menu, or just send a receipt photo.\n\n"
        "/start: main menu\n/balance: check balances\n/cancel: stop whatever you're doing\n"
        "/help: this message", reply_markup=action_menu())


# ---------- scheduled jobs ----------
async def morning(context: ContextTypes.DEFAULT_TYPE):
    if not OWNER:
        return
    t = today()
    if planner.is_payday(t):
        plan = planner.post_paycheck(t)
        if plan:
            await context.bot.send_message(OWNER, plan)
    lines = planner.post_interest(t) + planner.autopost_bills(t) + planner.reminders(t)
    if lines:
        await context.bot.send_message(OWNER, "\n".join(lines))


async def weekly(context: ContextTypes.DEFAULT_TYPE):
    if OWNER and db.once(f"weekly:{today()}"):
        await context.bot.send_message(OWNER, planner.weekly_summary(today()))


async def on_error(update, context):
    log.exception("Unhandled error", exc_info=context.error)


async def post_init(app):
    await app.bot.set_my_commands([
        BotCommand("start", "Main menu"), BotCommand("balance", "Check balances"),
        BotCommand("cancel", "Stop what you're doing"), BotCommand("help", "How this works"),
    ])


def main():
    if not TOKEN:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN")
    db.conn()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler(["start", "menu"], on_start))
    app.add_handler(CommandHandler("cancel", on_cancel))
    app.add_handler(CommandHandler("balance", on_balance_cmd))
    app.add_handler(CommandHandler("help", on_help))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, on_photo))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    jq = app.job_queue
    jq.run_daily(morning, time=dtime(8, 30, tzinfo=db.TZ))
    jq.run_daily(weekly, time=dtime(19, 0, tzinfo=db.TZ), days=(0,))  # 0 = Sunday
    jq.run_once(morning, 15)
    if RUN_MODE == "webhook":
        if not WEBHOOK_URL:
            raise SystemExit("RUN_MODE=webhook needs WEBHOOK_URL")
        log.info("Starting in webhook mode on port %s", PORT)
        app.run_webhook(listen="0.0.0.0", port=PORT, url_path=TOKEN,
                        webhook_url=f"{WEBHOOK_URL}/{TOKEN}", allowed_updates=Update.ALL_TYPES)
    else:
        log.info("Starting in polling mode")
        app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
