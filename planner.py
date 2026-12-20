"""Money math: balances, interest, payday plans, reminders, summaries."""
import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta

import db
import roast

DEBT = db.DEBT


# ---------- helpers ----------
def money(x):
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def clamp(y, m, d):
    return date(y, m, min(d, calendar.monthrange(y, m)[1]))


def add_months(y, m, n):
    i = y * 12 + (m - 1) + n
    return i // 12, i % 12 + 1


def is_due_on(day, d):
    return bool(day) and clamp(d.year, d.month, day) == d


def next_due(day, today):
    d = clamp(today.year, today.month, day)
    if d < today:
        y, m = add_months(today.year, today.month, 1)
        d = clamp(y, m, day)
    return d


def prev_due(due, day):
    y, m = add_months(due.year, due.month, -1)
    return clamp(y, m, day)


def start_iso(d):
    return datetime.combine(d, time.min, tzinfo=db.TZ).isoformat()


def delta_in(acct, amt):
    """Money arriving in an account. For debts that means the balance owed goes down."""
    return -amt if acct["type"] in DEBT else amt


def delta_out(acct, amt):
    """Money leaving / being charged. For debts the balance owed goes up."""
    return amt if acct["type"] in DEBT else -amt


def regular(a):
    return max(0.0, a["balance"] - (a["promo_balance"] or 0))


def loan_active(a, d):
    return not a.get("start_date") or d >= date.fromisoformat(a["start_date"])


def monthly_interest(a):
    if a["type"] == "credit":
        return regular(a) * a["rate"] / 100 / 12
    if a["type"] == "loan":
        return a["balance"] * a["rate"] / 100 / 12 if a["accrues"] else 0
    if a["rate"]:
        return a["balance"] * ((1 + a["rate"] / 100) ** (1 / 12) - 1)
    return 0


def paycheck():
    return float(db.get("paycheck_net", "1175"))


def monthly_core(today):
    """Monthly living costs + student loan once it's within 6 months of starting."""
    total = sum(b["amount"] for b in db.bills()) + sum(db.budgets().values())
    for a in db.accounts():
        if a["type"] == "loan" and a["balance"] > 0 and loan_active(a, today + timedelta(days=180)):
            total += a["min_payment"] or 0
    return total


def emergency_target(today):
    t = float(db.get("ef_months", "6")) * monthly_core(today)
    return round(t / 50) * 50


def monthly_capacity(today):
    """Average take-home per month minus living costs: what can go at goals."""
    return paycheck() * 26 / 12 - monthly_core(today)


def card_debt():
    return sum(a["balance"] for a in db.accounts() if a["type"] == "credit")


def debt_free_estimate(today):
    cards = [a for a in db.accounts() if a["type"] == "credit" and a["balance"] > 0]
    if not cards:
        return "now"
    bal = sum(a["balance"] for a in cards)
    reg = sum(regular(a) for a in cards)
    apr = (sum(regular(a) * a["rate"] for a in cards) / reg) if reg else 0
    cap = monthly_capacity(today)
    em = db.account("emergency")
    shortfall = max(0, float(db.get("starter_fund", "1000")) - (em["balance"] if em else 0))
    y, m = today.year, today.month
    for i in range(1, 121):
        pay = cap - (shortfall if i == 1 else 0)
        if pay <= 0:
            continue
        bal += min(reg, bal) * apr / 100 / 12
        bal -= pay
        if bal <= 0:
            y2, m2 = add_months(y, m, i)
            return f"{calendar.month_abbr[m2]} {y2}"
    return "10+ years at this rate"


# ---------- balance view ----------
def balance_text(today):
    accts = db.accounts()
    debt = [a for a in accts if a["type"] in DEBT]
    saved = [a for a in accts if a["type"] not in DEBT]
    out = ["DEBT          balance   rate   int/mo"]
    td = ti = 0.0
    for a in debt:
        i = monthly_interest(a)
        td += a["balance"]
        ti += i
        out.append(f"{a['name'][:11]:<11}{money(a['balance']):>11}{a['rate']:>6.2f}%{('-' + money(i)):>9}")
        if a["promo_balance"]:
            end = a["promo_end"] or "SET END DATE"
            out.append(f"  └ {money(a['promo_balance'])} at 0% until {end}")
        if a["type"] == "loan" and not loan_active(a, today):
            out.append(f"  └ payments start {a['start_date']}" + ("" if a["accrues"] else ", not accruing"))
    out.append("")
    out.append("SAVED         balance    APY   int/mo")
    ts = te = 0.0
    for a in saved:
        i = monthly_interest(a)
        ts += a["balance"]
        te += i
        out.append(f"{a['name'][:11]:<11}{money(a['balance']):>11}{a['rate']:>6.2f}%{('+' + money(i)):>9}")
    out.append("")
    out.append(f"Total debt  {money(td):>12}  -{money(ti)}/mo")
    out.append(f"Total saved {money(ts):>12}  +{money(te)}/mo")
    out.append(f"Net worth   {money(ts - td):>12}")
    out.append(f"Cards {money(card_debt())} → debt-free est. {debt_free_estimate(today)}")
    return "\n".join(out)


# ---------- budgets & roast context ----------
def month_spending(today):
    first = today.replace(day=1)
    by_cat = db.spending(start_iso(first))
    by_budget = defaultdict(float)
    for cat, amt in by_cat.items():
        by_budget[roast.BUDGET_OF.get(cat, "irregular")] += amt
    return by_cat, by_budget


def roast_context(amount, category, today):
    cards = [a for a in db.accounts() if a["type"] == "credit" and a["balance"] > 0]
    top = max(cards, key=lambda a: a["rate"]) if cards else None
    _, by_budget = month_spending(today)
    bname = roast.BUDGET_OF.get(category, "irregular")
    limit = db.budgets().get(bname, 0)
    spent = by_budget.get(bname, 0)
    cap = max(monthly_capacity(today), 1)
    days = amount / (cap / 30.4)
    last_day = calendar.monthrange(today.year, today.month)[1]
    return {
        "money": money(amount),
        "debt": money(card_debt()),
        "topcard": top["name"].title() if top else "Your future self",
        "toprate": f"{top['rate']:.2f}" if top else "0",
        "hours": f"{amount / (paycheck() / 80):.1f}",
        "days": f"{days:.1f} day" + ("" if round(days, 1) == 1 else "s"),
        "budget_name": bname,
        "over": money(spent - limit),
        "over_budget": limit > 0 and spent > limit,
        "left_days": last_day - today.day,
        "spent": spent,
        "limit": limit,
    }


# ---------- payday plan ----------
def payday_plan(today):
    pay = paycheck()
    accts = {a["name"]: a for a in db.accounts()}
    window = [today + timedelta(days=k) for k in range(14)]
    needs, card_charged, mins = [], [], {}
    for b in db.bills():
        payer = accts.get(b["account"])
        for d in window:
            if is_due_on(b["due_day"], d):
                if payer and payer["type"] in DEBT:
                    card_charged.append(f"{b['name']} {money(b['amount'])} ({d:%b %d}, on {payer['name']})")
                else:
                    needs.append((f"{nice(b['name'])} ({d:%b %d})", b["amount"]))
    for a in accts.values():
        if a["type"] in DEBT and a["due_day"] and a["balance"] > 0 and a["min_payment"]:
            for d in window:
                if is_due_on(a["due_day"], d) and loan_active(a, d):
                    since = prev_due(d, a["due_day"]) + timedelta(days=1)
                    amt = min(a["min_payment"], a["balance"]) - db.payments_to(a["name"], start_iso(since))
                    if amt > 0.005:
                        needs.append((f"{nice(a['name'])} minimum (due {d:%b %d})", round(amt, 2)))
                        mins[a["name"]] = amt
    variable = sum(db.budgets().values()) * 12 / 26
    left = pay - sum(x for _, x in needs) - variable

    lines = [f"💵 PAYDAY PLAN: {money(pay)} check", ""]
    if needs:
        lines.append("Bills & minimums this check:")
        lines += [f"  • {n}: {money(x)}" for n, x in needs]
    if card_charged:
        lines.append("Charged to cards (no cash needed now): " + "; ".join(card_charged))
    lines.append(f"Spending money (gas/food/fun/irregular): {money(variable)}")
    lines.append("")
    alloc, rest = allocate(left, accts, mins, today)
    if left <= 0:
        lines.append(f"⚠️ This check is {money(-left)} short after bills. No extra this time.")
    else:
        lines.append(f"Put the remaining {money(left)} here:")
        lines += [f"  → {label}: {money(x)}" for label, x in alloc]
        if rest > 0.5:
            lines.append(f"  → leftover {money(rest)}: your call")
    return "\n".join(lines)


def allocate(left, accts, mins, today):
    out, given = [], defaultdict(float)

    def give(label, acct, amt):
        nonlocal left
        amt = round(min(left, max(0.0, amt)), 2)
        if amt >= 0.01:
            out.append((label, amt))
            given[acct] += amt
            left = round(left - amt, 2)

    if left <= 0:
        return out, left
    em = accts.get("emergency")
    starter = float(db.get("starter_fund", "1000"))
    if em and em["balance"] < starter:
        give("emergency (starter fund)", "emergency", starter - em["balance"])

    cards = [a for a in accts.values() if a["type"] == "credit" and a["balance"] > 0]
    # 1) keep deferred-interest promos on pace to hit $0 one check before the deadline
    for c in cards:
        p = c["promo_balance"] or 0
        if p > 0 and c["promo_end"]:
            days = (date.fromisoformat(c["promo_end"]) - today).days
            checks = max(1, days // 14 - 1)
            give(f"{nice(c['name'])} promo (on pace for {c['promo_end']})", c["name"] + ":promo", p / checks)
    # 2) highest APR first; ties go to the smaller balance
    for c in sorted(cards, key=lambda a: (-a["rate"], regular(a))):
        give(f"{nice(c['name'])} extra payment", c["name"], regular(c) - mins.get(c["name"], 0))
    # 3) then wipe out promo balances early
    for c in cards:
        p = (c["promo_balance"] or 0) - given[c["name"] + ":promo"]
        give(f"{nice(c['name'])} promo (early payoff)", c["name"] + ":promo", p)
    # 4) full emergency fund
    if em:
        target = emergency_target(today)
        give(f"emergency (goal {money(target)})", "emergency", target - em["balance"] - given["emergency"])
    # 5) wealth building, split however you've set it
    if left > 0:
        pct = float(db.get("split_roth", "50")) / 100
        total = left
        give("Roth IRA" + ("" if "roth" in accts else " (add with: add roth investment)"), "roth", total * pct)
        give("land fund" + ("" if "land" in accts else " (add with: add land savings 3.35)"), "land", left)
    return out, left


# ---------- daily automation ----------
def is_payday(today):
    anchor = db.get("payday_anchor")
    if not anchor:
        return False
    return (today - date.fromisoformat(anchor)).days % 14 == 0


def post_paycheck(today):
    if not db.once(f"payday:{today}"):
        return None
    chk = db.account("checking")
    if chk:
        db.record("income", paycheck(), "checking", "Home Depot", "income", "auto payday",
                  [("checking", paycheck())])
    return payday_plan(today) + (
        f"\n\n(Auto-logged {money(paycheck())} to checking. If the real check was different: "
        f"⚙️ More → Fix a balance. To change the usual amount: ⚙️ More → Setup.)"
    )


def post_interest(today):
    lines = []
    for a in db.accounts():
        if a["balance"] <= 0 or not a["rate"]:
            continue
        if a["type"] == "credit":
            when = is_due_on(a["due_day"], today)
        elif a["type"] == "loan":
            when = today.day == 1 and a["accrues"]
        else:
            when = today.day == 1
        if not when or not db.once(f"interest:{a['name']}:{today:%Y-%m}"):
            continue
        i = round(monthly_interest(a), 2)
        if i < 0.01:
            continue
        d = delta_in(a, i) if a["type"] not in DEBT else delta_out(a, i)
        db.record("interest", i, a["name"], None, "interest", "auto", [(a["name"], d)])
        verb = "earned" if a["type"] not in DEBT else "charged"
        lines.append(f"Interest {verb} on {a['name']}: {money(i)}")
    return lines


def autopost_bills(today):
    lines = []
    for b in db.bills():
        if not b["auto"] or not is_due_on(b["due_day"], today):
            continue
        if not db.once(f"auto:{b['name']}:{today:%Y-%m}"):
            continue
        payer = db.account(b["account"])
        if not payer:
            continue
        db.record("purchase", b["amount"], b["account"], b["name"], "bills", "auto bill",
                  [(b["account"], delta_out(payer, b["amount"]))])
        lines.append(f"Auto-logged {b['name']} {money(b['amount'])} → {b['account']}")
    return lines


def reminders(today):
    lines = []
    accts = db.accounts()
    for a in accts:
        if a["type"] not in DEBT or not a["due_day"] or not a["min_payment"] or a["balance"] <= 0:
            continue
        due = next_due(a["due_day"], today)
        if not loan_active(a, due):
            continue
        days = (due - today).days
        if days not in (3, 0):
            continue
        need = min(a["min_payment"], a["balance"])
        since = prev_due(due, a["due_day"]) + timedelta(days=1)
        paid = db.payments_to(a["name"], start_iso(since))
        if paid >= need - 0.005:
            continue
        if not db.once(f"rem:{a['name']}:{due}:{days}"):
            continue
        when = "TODAY" if days == 0 else f"in 3 days ({due:%a %b %d})"
        lines.append(f"⏰ {a['name']} minimum {money(need - paid)} due {when}. Tap 💳 Log a payment once it's paid.")
    # cash bills coming out in 3 days
    soon = today + timedelta(days=3)
    chk = db.account("checking")
    upcoming = 0.0
    for b in db.bills():
        payer = db.account(b["account"])
        if not payer or payer["type"] in DEBT:
            continue
        if is_due_on(b["due_day"], soon):
            upcoming += b["amount"]
            if b["auto"]:
                if db.once(f"heads:{b['name']}:{soon}"):
                    lines.append(f"📅 {b['name']} {money(b['amount'])} comes out of {b['account']} on {soon:%a %b %d}.")
            elif not db.was_sent(f"billpaid:{b['name']}:{soon:%Y-%m}") and db.once(f"heads:{b['name']}:{soon}"):
                lines.append(f"📅 {b['name']} {money(b['amount'])} due {soon:%a %b %d}. Tap 💳 Log a payment when done.")
        if not b["auto"] and is_due_on(b["due_day"], today) and not db.was_sent(f"billpaid:{b['name']}:{today:%Y-%m}"):
            if db.once(f"billtoday:{b['name']}:{today}"):
                lines.append(f"⏰ {b['name']} {money(b['amount'])} is due TODAY. Tap 💳 Log a payment when done.")
    if chk and upcoming and chk["balance"] < upcoming:
        lines.append(f"⚠️ Checking has {money(chk['balance'])}, but {money(upcoming)} is coming out in 3 days.")
    # deferred-interest promo deadlines
    for a in accts:
        if a["promo_balance"] and a["promo_end"]:
            left = (date.fromisoformat(a["promo_end"]) - today).days
            if left in (60, 30, 14, 7, 3, 1) and db.once(f"promo:{a['name']}:{left}"):
                lines.append(f"🚨 {a['name']} promo ends in {left} days. {money(a['promo_balance'])} must hit $0 "
                             f"or ALL the deferred interest gets charged at {a['rate']}%.")
    return lines


# ---------- weekly summary ----------
def weekly_summary(today):
    week_ago = today - timedelta(days=7)
    week = db.spending(start_iso(week_ago))
    by_cat, by_budget = month_spending(today)
    budgets = db.budgets()
    accts = db.accounts()
    debt = sum(a["balance"] for a in accts if a["type"] in DEBT)
    saved = sum(a["balance"] for a in accts if a["type"] not in DEBT)
    prev = db.last_snapshot(today.isoformat())
    db.snapshot(today.isoformat(), debt, saved)

    out = ["📊 WEEKLY SUMMARY", ""]
    wk_total = sum(v for k, v in week.items() if k != "bills")
    out.append(f"Spent this week (not counting bills): {money(wk_total)}")
    for k, v in sorted(week.items(), key=lambda kv: -kv[1]):
        if k != "bills":
            out.append(f"  • {k}: {money(v)}")
    out.append("")
    out.append("Month so far vs budget:")
    for name, limit in budgets.items():
        spent = by_budget.get(name, 0)
        flag = " ❌ OVER" if spent > limit else ""
        out.append(f"  • {name}: {money(spent)} / {money(limit)}{flag}")
    out.append("")
    cd = card_debt()
    out.append(f"Card debt: {money(cd)}" + (f" ({money(prev['debt'] - debt)} less total debt than last week)" if prev else ""))
    out.append(f"Saved: {money(saved)}")
    out.append(f"Debt-free estimate: {debt_free_estimate(today)}")
    nags = []
    if not db.get("payday_anchor"):
        nags.append("Set your payday: ⚙️ More → Setup")
    for a in accts:
        if a["promo_balance"] and not a["promo_end"]:
            nags.append(f"Set the {nice(a['name'])} promo end date: ⚙️ More → Setup")
    unconf = [x for x in (db.get("unconfirmed", "") or "").split(",") if x]
    if unconf:
        nags.append("Due days still guessed (📅 Bills → Change a due date): " + ", ".join(unconf))
    if nags:
        out.append("")
        out.append("To-do:")
        out += [f"  • {n}" for n in nags]
    return "\n".join(out)


def bills_text(today):
    out = ["BILLS"]
    for b in db.bills():
        d = next_due(b["due_day"], today)
        mode = "auto" if b["auto"] else "manual"
        out.append(f"  • {b['name']}: {money(b['amount'])} on the {b['due_day']} ({mode}, from {b['account']}), next {d:%b %d}")
    out.append("")
    out.append("MINIMUMS")
    for a in db.accounts():
        if a["type"] in DEBT and a["due_day"] and a["min_payment"]:
            d = next_due(a["due_day"], today)
            if not loan_active(a, d):
                out.append(f"  • {a['name']}: {money(a['min_payment'])}, starts {a['start_date']}")
                continue
            since = prev_due(d, a["due_day"]) + timedelta(days=1)
            paid = db.payments_to(a["name"], start_iso(since))
            status = "✅ paid" if paid >= min(a["min_payment"], a["balance"]) - 0.005 else f"{money(paid)} paid so far"
            out.append(f"  • {a['name']}: {money(a['min_payment'])} due {d:%b %d}, {status}")
    return "\n".join(out)


NAMES = {"quicksilver": "Quicksilver", "discover": "Discover", "apple": "Apple Card",
         "bestbuy": "Best Buy", "loans": "Student loans", "checking": "Checking",
         "emergency": "Emergency fund", "personal": "Personal savings",
         "roth": "Roth IRA", "land": "Land fund"}


def nice(name):
    return NAMES.get(name, (name or "").replace("_", " ").title())
