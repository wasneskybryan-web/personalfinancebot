"""Telegram finance bot: receipts, balances, reminders, payday plans, and spending roasts."""
import asyncio
import html
import logging
import os
import re
from datetime import date, time as dtime

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import db
import ocr
import planner
import roast
from planner import money, delta_in, delta_out

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("finbot")

TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER = int(os.environ.get("ALLOWED_USER_ID", "0") or 0)

HELP = """Plain-word commands (not case sensitive):

balance: every account, interest, totals
plan: where the next paycheck should go
bills: bills and card minimums with paid status
budget: this month's spending vs budget
summary: the weekly summary, right now
history: last 10 entries · undo: remove the last one

📸 Send a receipt photo (caption 'on discover' to pick the card)

spent 12.50 sheetz [on discover] [#snacks]
paid 200 quicksilver [from checking]
paid storage (marks a manual bill paid)
deposit 100 emergency [from checking]
transfer 50 personal checking
income 1175 (paychecks auto-log on payday)
set checking 512.33 (fix a balance)

Setup and changes:
payday 2027-01-09 (any real payday)
paycheck 1182.40 (default net check)
promo bestbuy 2027-10-28 [770.93]
due gym 15 · min apple 47 · rate discover 25.74
accrue loans on|off · start loans 2027-02-15
bill netflix 15.49 day 12 [from discover] [manual]
bill netflix remove · budget food 75
add roth investment · add land savings 3.35
remove <account> · split 60 (60% Roth / 40% land)
accounts: show account settings"""


def num(s):
    try:
        return float(s.replace("$", "").replace(",", ""))
    except (ValueError, AttributeError):
        return None


def today():
    return db.now().date()


def owner_only(fn):
    async def wrap(update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id if update.effective_user else None
        if not OWNER:
            if update.effective_message:
                await update.effective_message.reply_text(
                    f"Setup: in Railway set ALLOWED_USER_ID={uid}, then redeploy. "
                    "Until then I ignore everyone.")
            return
        if uid != OWNER:
            return
        return await fn(update, context)
    return wrap


# ---------- actions ----------
def do_purchase(amount, acct_name, merchant, category):
    a = db.account(acct_name)
    db.record("purchase", amount, acct_name, merchant, category, None,
              [(acct_name, delta_out(a, amount))])
    a = db.account(acct_name)
    msg = f"Logged {money(amount)} at {merchant} ({category}) on {acct_name}. {acct_name}: {money(a['balance'])}"
    ctx = planner.roast_context(amount, category, today())
    if ctx["limit"]:
        msg += f"\n{ctx['budget_name']} budget: {money(ctx['spent'])} / {money(ctx['limit'])}"
    r = roast.roast(amount, merchant, category, a["type"] == "credit", ctx)
    return msg + (f"\n\n{r}" if r else "")


def move(amount, frm, to, kind):
    fa, ta = db.account(frm), db.account(to)
    db.record(kind, amount, to, None, kind, f"from {frm}",
              [(to, delta_in(ta, amount)), (frm, delta_out(fa, amount))])
    ta, fa = db.account(to), db.account(frm)
    msg = f"{money(amount)}: {frm} → {to}.\n{to}: {money(ta['balance'])} · {frm}: {money(fa['balance'])}"
    if ta["type"] in db.DEBT and ta["balance"] <= 0:
        msg += f"\n\n🎉 {to.upper()} IS PAID OFF. One down."
    if fa["type"] == "checking" and fa["balance"] < 0:
        msg += "\n⚠️ Checking is negative now. Fix with 'set checking <real balance>' if that's wrong."
    return msg


def parse_from(args, default="checking"):
    """Pull 'from <account>' out of an argument list."""
    frm = default
    if "from" in args:
        i = args.index("from")
        if i + 1 < len(args) and db.resolve(args[i + 1]):
            frm = db.resolve(args[i + 1])
        args = args[:i] + args[i + 2:]
    return args, frm


# ---------- text commands ----------
def c_balance(args, raw):
    return ("html", f"<pre>{html.escape(planner.balance_text(today()))}</pre>")


def c_spent(args, raw):
    if not args or num(args[0]) is None:
        return "Format: spent 12.50 sheetz [on discover] [#snacks]"
    amt = num(args[0])
    words = raw.split()[2:]
    acct, cat, merch = "checking", None, []
    i = 0
    while i < len(words):
        w = words[i]
        if w.startswith("#") and w[1:].lower() in roast.CATEGORIES:
            cat = w[1:].lower()
        elif w.lower() in ("on", "with") and i + 1 < len(words) and db.resolve(words[i + 1]):
            acct = db.resolve(words[i + 1])
            i += 1
        else:
            merch.append(w)
        i += 1
    text = " ".join(merch) or "Unknown"
    disp, auto_cat = roast.identify(text)
    return do_purchase(amt, acct, disp or text.title(), cat or auto_cat)


def c_paid(args, raw):
    if not args:
        return "Format: paid 200 quicksilver [from checking]  or  paid storage"
    if num(args[0]) is None:
        b = db.bill(args[0])
        if not b:
            return f"No bill or amount '{args[0]}'. Try: paid 200 quicksilver"
        t = today()
        if db.once(f"billpaid:{b['name']}:{t:%Y-%m}"):
            if not b["auto"]:
                payer = db.account(b["account"])
                db.record("purchase", b["amount"], b["account"], b["name"], "bills", "manual bill",
                          [(b["account"], delta_out(payer, b["amount"]))])
            return f"✅ {b['name']} marked paid for {t:%B}."
        return f"{b['name']} was already marked paid for {t:%B}."
    args, frm = parse_from(args)
    if len(args) < 2 or not db.resolve(args[1]):
        return "Which account? e.g. paid 200 quicksilver"
    to = db.resolve(args[1])
    return move(num(args[0]), frm, to, "payment")


def c_deposit(args, raw):
    args, frm = parse_from(args)
    if len(args) < 2 or num(args[0]) is None or not db.resolve(args[1]):
        return "Format: deposit 100 emergency [from checking]"
    return move(num(args[0]), frm, db.resolve(args[1]), "transfer")


def c_transfer(args, raw):
    if len(args) < 3 or num(args[0]) is None:
        return "Format: transfer 50 personal checking"
    frm, to = db.resolve(args[1]), db.resolve(args[2])
    if not frm or not to:
        return "I don't know one of those accounts. Say 'accounts' to see names."
    return move(num(args[0]), frm, to, "transfer")


def c_income(args, raw):
    if not args or num(args[0]) is None:
        return "Format: income 1175 [checking]"
    acct = db.resolve(args[1]) if len(args) > 1 else "checking"
    a = db.account(acct)
    db.record("income", num(args[0]), acct, None, "income", None, [(acct, delta_in(a, num(args[0])))])
    return f"Logged {money(num(args[0]))} income to {acct}. {acct}: {money(db.account(acct)['balance'])}"


def c_set(args, raw):
    if len(args) < 2 or not db.resolve(args[0]) or num(args[1]) is None:
        return "Format: set checking 512.33"
    name, new = db.resolve(args[0]), num(args[1])
    old = db.account(name)["balance"]
    db.record("adjust", abs(new - old), name, None, "adjust", f"{old} -> {new}", [(name, new - old)])
    return f"{name} set to {money(new)} (was {money(old)})."


def _field(args, field, cast, fmt):
    if len(args) < 2 or not db.resolve(args[0]):
        return None
    name = db.resolve(args[0])
    db.update_account(name, **{field: cast(args[1])})
    return fmt.format(name=name, v=args[1])


def c_rate(args, raw):
    return _field(args, "rate", float, "{name} rate set to {v}%.") or "Format: rate discover 25.74"


def c_min(args, raw):
    return _field(args, "min_payment", float, "{name} minimum set to ${v}.") or "Format: min apple 47"


def c_due(args, raw):
    if len(args) < 2 or not args[1].isdigit() or not 1 <= int(args[1]) <= 31:
        return "Format: due gym 15  (31 = last day of the month)"
    day = int(args[1])
    b = db.bill(args[0])
    if b:
        db.upsert_bill(b["name"], b["amount"], day, b["account"], b["auto"])
        db.confirm_due(b["name"])
        return f"{b['name']} now due on the {day}."
    name = db.resolve(args[0])
    if name:
        db.update_account(name, due_day=day)
        db.confirm_due(name)
        return f"{name} now due on the {day}."
    return f"No bill or account called '{args[0]}'."


def c_promo(args, raw):
    if len(args) < 2 or not db.resolve(args[0]):
        return "Format: promo bestbuy 2027-10-28 [770.93]"
    try:
        end = date.fromisoformat(args[1]).isoformat()
    except ValueError:
        return "Date must look like 2027-10-28."
    name = db.resolve(args[0])
    fields = {"promo_end": end}
    if len(args) > 2 and num(args[2]) is not None:
        fields["promo_balance"] = num(args[2])
    db.update_account(name, **fields)
    return f"{name} promo ends {end}. I'll keep the payday plans on pace and warn you at 60/30/14/7/3/1 days."


def c_accrue(args, raw):
    if len(args) < 2 or not db.resolve(args[0]) or args[1] not in ("on", "off"):
        return "Format: accrue loans on|off"
    db.update_account(db.resolve(args[0]), accrues=1 if args[1] == "on" else 0)
    return f"{db.resolve(args[0])} interest accrual {args[1]}."


def c_start(args, raw):
    if len(args) < 2 or not db.resolve(args[0]):
        return "Format: start loans 2027-02-15"
    try:
        d = date.fromisoformat(args[1])
    except ValueError:
        return "Date must look like 2027-02-15."
    name = db.resolve(args[0])
    db.update_account(name, start_date=d.isoformat(), due_day=d.day)
    db.confirm_due(name)
    return f"{name} payments start {d}, due the {d.day} of each month."


def c_add(args, raw):
    types = ("checking", "savings", "investment", "credit", "loan")
    if len(args) < 2 or args[1] not in types:
        return "Format: add <name> <checking|savings|investment|credit|loan> [rate]"
    if db.account(args[0]):
        return f"{args[0]} already exists."
    db.add_account(args[0], args[1], num(args[2]) if len(args) > 2 and num(args[2]) is not None else 0)
    return f"Added {args[0]} ({args[1]}). Set its balance: set {args[0]} 0"


def c_remove(args, raw):
    name = db.resolve(args[0]) if args else None
    if not name:
        return "Format: remove <account>"
    db.remove_account(name)
    return f"Removed {name}."


def c_bill(args, raw):
    if not args:
        return "Format: bill netflix 15.49 day 12 [from discover] [manual]"
    name = args[0]
    if len(args) > 1 and args[1] == "remove":
        db.remove_bill(name)
        return f"Removed bill {name}."
    old = db.bill(name)
    amount = num(args[1]) if len(args) > 1 and num(args[1]) is not None else (old["amount"] if old else None)
    if amount is None:
        return "Need an amount: bill netflix 15.49 day 12"
    day = old["due_day"] if old else 1
    if "day" in args:
        i = args.index("day")
        if i + 1 < len(args) and args[i + 1].isdigit():
            day = int(args[i + 1])
            db.confirm_due(name)
    _, payer = parse_from(args, old["account"] if old else "checking")
    auto = 0 if "manual" in args else 1 if "auto" in args else (old["auto"] if old else 1)
    db.upsert_bill(name, amount, day, payer, auto)
    return f"Bill {name}: {money(amount)} on the {day}, from {payer}, {'auto' if auto else 'manual'}."


def c_bills(args, raw):
    return planner.bills_text(today())


def c_budget(args, raw):
    if len(args) >= 2 and num(args[1]) is not None:
        db.set_budget(args[0], num(args[1]))
        return f"{args[0]} budget set to {money(num(args[1]))}/month."
    _, by_budget = planner.month_spending(today())
    lines = [f"Budget for {today():%B}:"]
    for name, limit in db.budgets().items():
        spent = by_budget.get(name, 0)
        lines.append(f"  • {name}: {money(spent)} / {money(limit)}" + (" ❌" if spent > limit else ""))
    return "\n".join(lines)


def c_payday(args, raw):
    try:
        d = date.fromisoformat(args[0])
    except (ValueError, IndexError):
        return "Format: payday 2027-01-09 (any real payday, past or future)"
    db.put("payday_anchor", d.isoformat())
    return f"Payday set: every other week from {d}. I'll send a plan each payday morning."


def c_paycheck(args, raw):
    if not args or num(args[0]) is None:
        return f"Current default net paycheck: {money(planner.paycheck())}. Change with: paycheck 1182.40"
    db.put("paycheck_net", num(args[0]))
    return f"Default paycheck set to {money(num(args[0]))}."


def c_split(args, raw):
    if not args or num(args[0]) is None or not 0 <= num(args[0]) <= 100:
        return "Format: split 60 (60% to Roth, 40% to land fund, once debt and the emergency fund are done)"
    db.put("split_roth", num(args[0]))
    return f"Split set: {num(args[0]):.0f}% Roth / {100 - num(args[0]):.0f}% land."


def c_plan(args, raw):
    return planner.payday_plan(today())


def c_summary(args, raw):
    return planner.weekly_summary(today())


def c_history(args, raw):
    rows = db.history(10)
    if not rows:
        return "Nothing logged yet."
    out = []
    for r in rows:
        what = r["merchant"] or r["note"] or ""
        out.append(f"{r['ts'][5:10]} {r['kind']:<8} {money(r['amount']):>10} {r['account'] or ''} {what}".rstrip())
    return ("html", "<pre>" + html.escape("\n".join(out)) + "</pre>")


def c_undo(args, raw):
    t = db.undo_last()
    if not t:
        return "Nothing to undo."
    return f"Undid: {t['kind']} {money(t['amount'])} {t['account'] or ''} {t['merchant'] or ''}".strip()


def c_accounts(args, raw):
    out = []
    for a in db.accounts():
        extra = []
        if a["min_payment"]:
            extra.append(f"min ${a['min_payment']:g}")
        if a["due_day"]:
            extra.append(f"due {a['due_day']}")
        if a["promo_balance"]:
            extra.append(f"promo {money(a['promo_balance'])} until {a['promo_end'] or '?'}")
        if a["start_date"]:
            extra.append(f"starts {a['start_date']}")
        out.append(f"{a['name']} ({a['type']}, {a['rate']}%) " + ", ".join(extra))
    return "\n".join(out)


def c_help(args, raw):
    return HELP


COMMANDS = {
    "balance": c_balance, "balances": c_balance, "bal": c_balance,
    "spent": c_spent, "bought": c_spent, "paid": c_paid, "pay": c_paid,
    "deposit": c_deposit, "transfer": c_transfer, "income": c_income, "set": c_set,
    "rate": c_rate, "min": c_min, "due": c_due, "promo": c_promo, "accrue": c_accrue,
    "start": c_start, "add": c_add, "remove": c_remove, "bill": c_bill, "bills": c_bills,
    "budget": c_budget, "payday": c_payday, "paycheck": c_paycheck, "split": c_split,
    "plan": c_plan, "summary": c_summary, "history": c_history, "undo": c_undo,
    "accounts": c_accounts, "help": c_help,
}


async def send(target, result, **kw):
    if isinstance(result, tuple):
        await target.reply_text(result[1], parse_mode=ParseMode.HTML, **kw)
    else:
        await target.reply_text(result, **kw)


# ---------- receipt flow ----------
def pending_text(p):
    amt = money(p["amount"]) if p["amount"] else "??? (reply with the total, e.g. 23.47)"
    return (f"🧾 Here's what I read. Check it before saving:\n"
            f"Merchant: {p['merchant']}\nTotal: {amt}\nCategory: {p['category']}\n"
            f"Account: {p['account']}" + (f"\nDate: {p['date']}" if p.get("date") else "") +
            "\n\nTap to change. Reply '23.47' to fix the total or 'merchant Sheetz' to rename.")


def pending_markup(p):
    names = [a["name"] for a in db.accounts() if a["type"] in ("checking", "credit", "savings")]
    mark = lambda n, cur: ("• " + n) if n == cur else n
    rows = [[B(mark(n, p["account"]), callback_data=f"a|{n}") for n in names[i:i + 3]]
            for i in range(0, len(names), 3)]
    cats = roast.CATEGORIES
    rows += [[B(mark(c, p["category"]), callback_data=f"c|{c}") for c in cats[i:i + 4]]
             for i in range(0, len(cats), 4)]
    rows.append([B("✅ Save", callback_data="save"), B("❌ Cancel", callback_data="cancel")])
    return InlineKeyboardMarkup(rows)


@owner_only
async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    f = await (msg.photo[-1].get_file() if msg.photo else msg.document.get_file())
    data = bytes(await f.download_as_bytearray())
    await msg.reply_text("Reading receipt…")
    try:
        r = await asyncio.to_thread(ocr.read_receipt, data)
    except Exception as e:  # noqa: BLE001
        log.exception("OCR failed")
        await msg.reply_text(f"Couldn't read that ({e}). Log it by hand: spent 12.50 sheetz")
        return
    disp, cat = roast.identify(r["text"])
    acct = "checking"
    if msg.caption:
        for w in msg.caption.split():
            if db.resolve(w):
                acct = db.resolve(w)
    p = {"amount": r["amount"], "merchant": disp or r["merchant"] or "Unknown",
         "category": cat, "account": acct, "date": r["date"]}
    context.user_data["pending"] = p
    await msg.reply_text(pending_text(p), reply_markup=pending_markup(p))


@owner_only
async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    p = context.user_data.get("pending")
    if not p:
        await q.edit_message_text("That receipt expired. Send it again.")
        return
    d = q.data
    if d.startswith("a|"):
        p["account"] = d[2:]
    elif d.startswith("c|"):
        p["category"] = d[2:]
    elif d == "cancel":
        context.user_data.pop("pending", None)
        await q.edit_message_text("Receipt discarded.")
        return
    elif d == "save":
        if not p["amount"]:
            await q.message.reply_text("I still need the total. Reply with it, e.g. 23.47")
            return
        context.user_data.pop("pending", None)
        await q.edit_message_text(f"🧾 Saved: {p['merchant']} {money(p['amount'])}")
        await q.message.reply_text(do_purchase(p["amount"], p["account"], p["merchant"], p["category"]))
        return
    try:
        await q.edit_message_text(pending_text(p), reply_markup=pending_markup(p))
    except BadRequest:
        pass  # nothing changed


@owner_only
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip()
    low = raw.lower()
    p = context.user_data.get("pending")
    if p:
        m = re.fullmatch(r"(?:total\s+)?\$?(\d+(?:\.\d{1,2})?)", low)
        if m:
            p["amount"] = float(m.group(1))
            await update.message.reply_text(pending_text(p), reply_markup=pending_markup(p))
            return
        if low.startswith("merchant "):
            p["merchant"] = raw[9:].strip()
            _, cat = roast.identify(p["merchant"])
            if cat != "other":
                p["category"] = cat
            await update.message.reply_text(pending_text(p), reply_markup=pending_markup(p))
            return
    words = low.split()
    fn = COMMANDS.get(words[0]) if words else None
    if not fn:
        await update.message.reply_text("Didn't get that. Say 'help' for the list.")
        return
    try:
        await send(update.message, fn(words[1:], raw))
    except Exception as e:  # noqa: BLE001
        log.exception("command failed")
        await update.message.reply_text(f"Something broke: {e}")


@owner_only
async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Finance bot online. 💸\n\n" + HELP)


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


def main():
    if not TOKEN:
        raise SystemExit("Set BOT_TOKEN")
    db.conn()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], on_start))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, on_photo))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    jq = app.job_queue
    jq.run_daily(morning, time=dtime(8, 30, tzinfo=db.TZ))
    jq.run_daily(weekly, time=dtime(19, 0, tzinfo=db.TZ), days=(0,))  # 0 = Sunday
    jq.run_once(morning, 15)  # catch up after a redeploy; dedupe keys stop repeats
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
