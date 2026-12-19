"""SQLite storage for the finance bot. One user, one file on a Railway volume."""
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("TIMEZONE", "America/New_York"))
DB_PATH = os.environ.get("DB_PATH", "/data/finance.db")

DEBT = ("credit", "loan")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  name TEXT PRIMARY KEY,
  type TEXT NOT NULL,                 -- checking, savings, investment, credit, loan
  balance REAL NOT NULL DEFAULT 0,    -- credit/loan: amount owed (positive number)
  rate REAL NOT NULL DEFAULT 0,       -- APR for credit/loan, APY for savings (percent)
  min_payment REAL DEFAULT 0,
  due_day INTEGER,                    -- 31 = last day of month
  promo_balance REAL DEFAULT 0,       -- 0% deferred-interest portion of the balance
  promo_end TEXT,                     -- YYYY-MM-DD
  accrues INTEGER DEFAULT 1,          -- loans: is interest building right now?
  start_date TEXT,                    -- loans: first payment date
  sort INTEGER DEFAULT 100
);
CREATE TABLE IF NOT EXISTS bills(
  name TEXT PRIMARY KEY,
  amount REAL NOT NULL,
  due_day INTEGER NOT NULL,
  account TEXT NOT NULL DEFAULT 'checking',
  auto INTEGER DEFAULT 1              -- 1 = charges itself; bot auto-logs it on the due day
);
CREATE TABLE IF NOT EXISTS budgets(category TEXT PRIMARY KEY, monthly REAL NOT NULL);
CREATE TABLE IF NOT EXISTS txns(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, kind TEXT NOT NULL, amount REAL NOT NULL,
  account TEXT, merchant TEXT, category TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS entries(txn_id INTEGER, account TEXT, delta REAL, promo_delta REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sent(key TEXT PRIMARY KEY, ts TEXT);
CREATE TABLE IF NOT EXISTS snapshots(day TEXT PRIMARY KEY, debt REAL, saved REAL);
"""

# name, type, balance, rate, min, due_day, promo_balance, promo_end, accrues, start_date, sort
SEED_ACCOUNTS = [
    ("checking", "checking", 0, 0, 0, None, 0, None, 0, None, 1),
    ("emergency", "savings", 0, 3.35, 0, None, 0, None, 1, None, 2),
    ("personal", "savings", 0, 3.35, 0, None, 0, None, 1, None, 3),
    ("quicksilver", "credit", 2118.40, 24.74, 40, 27, 0, None, 1, None, 10),
    ("discover", "credit", 468.36, 25.74, 35, 8, 0, None, 1, None, 11),
    ("apple", "credit", 1440.59, 25.74, 47, 31, 0, None, 1, None, 12),
    ("bestbuy", "credit", 838.32, 31.24, 30, 28, 770.93, None, 1, None, 13),
    ("loans", "loan", 26000, 8.0, 350, 1, 0, None, 1, "2027-02-01", 20),
]
SEED_BILLS = [
    ("insurance", 75, 1, "checking", 1),
    ("storage", 53, 1, "checking", 1),
    ("gym", 35, 1, "checking", 1),
    ("subscriptions", 18, 1, "checking", 1),
]
SEED_BUDGETS = [("gas", 150), ("food", 75), ("fun", 100), ("irregular", 75)]
SEED_SETTINGS = {
    "paycheck_net": "1175",
    "split_roth": "50",
    "starter_fund": "1000",
    "ef_months": "6",
    # due days that are placeholders until you set them
    "unconfirmed": "insurance,gym,subscriptions,loans",
}

ALIASES = {
    "qs": "quicksilver", "capitalone": "quicksilver", "capone": "quicksilver",
    "disco": "discover", "discoverit": "discover",
    "applecard": "apple",
    "bb": "bestbuy", "best-buy": "bestbuy",
    "loan": "loans", "student": "loans", "studentloans": "loans",
    "ef": "emergency", "efund": "emergency",
    "savings": "personal", "personalsavings": "personal",
    "check": "checking", "chk": "checking",
}

_conn = None


def now():
    return datetime.now(TZ)


def conn():
    global _conn
    if _conn is None:
        folder = os.path.dirname(DB_PATH)
        if folder:
            os.makedirs(folder, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        _seed()
    return _conn


def _seed():
    c = _conn
    if c.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0:
        c.executemany("INSERT INTO accounts VALUES(?,?,?,?,?,?,?,?,?,?,?)", SEED_ACCOUNTS)
        c.executemany("INSERT INTO bills VALUES(?,?,?,?,?)", SEED_BILLS)
        c.executemany("INSERT INTO budgets VALUES(?,?)", SEED_BUDGETS)
    for k, v in SEED_SETTINGS.items():
        c.execute("INSERT OR IGNORE INTO settings VALUES(?,?)", (k, v))
    c.commit()


# ---------- settings ----------
def get(key, default=None):
    row = conn().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def put(key, value):
    conn().execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, str(value)))
    conn().commit()


def confirm_due(name):
    items = [x for x in (get("unconfirmed", "") or "").split(",") if x and x != name]
    put("unconfirmed", ",".join(items))


def once(key):
    """True the first time a key is seen. Used so reminders/auto-posts never repeat."""
    cur = conn().execute("INSERT OR IGNORE INTO sent VALUES(?,?)", (key, now().isoformat()))
    conn().commit()
    return cur.rowcount == 1


def was_sent(key):
    return conn().execute("SELECT 1 FROM sent WHERE key=?", (key,)).fetchone() is not None


# ---------- accounts ----------
def accounts():
    return [dict(r) for r in conn().execute("SELECT * FROM accounts ORDER BY sort, name")]


def account(name):
    r = conn().execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
    return dict(r) if r else None


def resolve(word):
    """Turn whatever you typed ('qs', 'Discover', 'ef') into an account name, or None."""
    if not word:
        return None
    w = word.lower().strip().replace(" ", "")
    w = ALIASES.get(w, w)
    return w if account(w) else None


def update_account(name, **fields):
    sets = ", ".join(f"{k}=?" for k in fields)
    conn().execute(f"UPDATE accounts SET {sets} WHERE name=?", (*fields.values(), name))
    conn().commit()


def add_account(name, typ, rate=0.0):
    conn().execute(
        "INSERT INTO accounts(name,type,balance,rate,sort) VALUES(?,?,0,?,50)", (name, typ, rate)
    )
    conn().commit()


def remove_account(name):
    conn().execute("DELETE FROM accounts WHERE name=?", (name,))
    conn().commit()


# ---------- bills & budgets ----------
def bills():
    return [dict(r) for r in conn().execute("SELECT * FROM bills ORDER BY due_day, name")]


def bill(name):
    r = conn().execute("SELECT * FROM bills WHERE name=?", (name.lower(),)).fetchone()
    return dict(r) if r else None


def upsert_bill(name, amount, due_day, account_name, auto):
    conn().execute("INSERT OR REPLACE INTO bills VALUES(?,?,?,?,?)",
                   (name.lower(), amount, due_day, account_name, auto))
    conn().commit()


def remove_bill(name):
    conn().execute("DELETE FROM bills WHERE name=?", (name.lower(),))
    conn().commit()


def budgets():
    return {r["category"]: r["monthly"] for r in conn().execute("SELECT * FROM budgets")}


def set_budget(cat, amount):
    conn().execute("INSERT OR REPLACE INTO budgets VALUES(?,?)", (cat, amount))
    conn().commit()


# ---------- transactions ----------
def _apply(acct, delta):
    c = conn()
    before = c.execute("SELECT promo_balance FROM accounts WHERE name=?", (acct,)).fetchone()
    c.execute("UPDATE accounts SET balance=ROUND(balance+?,2) WHERE name=?", (delta, acct))
    # Payments come off the regular (interest-charging) part first, then the promo part.
    c.execute("UPDATE accounts SET promo_balance=ROUND(MAX(0,MIN(promo_balance,balance)),2) WHERE name=?", (acct,))
    after = c.execute("SELECT promo_balance FROM accounts WHERE name=?", (acct,)).fetchone()
    return round((after[0] or 0) - (before[0] or 0), 2) if before else 0


def record(kind, amount, account_name=None, merchant=None, category=None, note=None, entries=()):
    c = conn()
    cur = c.execute(
        "INSERT INTO txns(ts,kind,amount,account,merchant,category,note) VALUES(?,?,?,?,?,?,?)",
        (now().isoformat(), kind, round(amount, 2), account_name, merchant, category, note),
    )
    tid = cur.lastrowid
    for acct, delta in entries:
        pd = _apply(acct, round(delta, 2))
        c.execute("INSERT INTO entries VALUES(?,?,?,?)", (tid, acct, round(delta, 2), pd))
    c.commit()
    return tid


def undo_last():
    c = conn()
    t = c.execute("SELECT * FROM txns ORDER BY id DESC LIMIT 1").fetchone()
    if not t:
        return None
    for e in c.execute("SELECT * FROM entries WHERE txn_id=?", (t["id"],)).fetchall():
        c.execute("UPDATE accounts SET balance=ROUND(balance-?,2), promo_balance=ROUND(promo_balance-?,2) WHERE name=?",
                  (e["delta"], e["promo_delta"] or 0, e["account"]))
    c.execute("DELETE FROM entries WHERE txn_id=?", (t["id"],))
    c.execute("DELETE FROM txns WHERE id=?", (t["id"],))
    c.commit()
    return dict(t)


def history(limit=10):
    return [dict(r) for r in conn().execute("SELECT * FROM txns ORDER BY id DESC LIMIT ?", (limit,))]


def spending(since_iso, until_iso=None):
    q = "SELECT category, SUM(amount) s FROM txns WHERE kind='purchase' AND ts>=?"
    args = [since_iso]
    if until_iso:
        q += " AND ts<?"
        args.append(until_iso)
    q += " GROUP BY category"
    return {r["category"] or "other": r["s"] for r in conn().execute(q, args)}


def payments_to(acct, since_iso):
    """Money paid toward a debt account since a time (payments and transfers only)."""
    r = conn().execute(
        """SELECT COALESCE(-SUM(e.delta),0) FROM entries e JOIN txns t ON t.id=e.txn_id
           WHERE e.account=? AND e.delta<0 AND t.kind IN ('payment','transfer') AND t.ts>=?""",
        (acct, since_iso),
    ).fetchone()
    return r[0] or 0


def snapshot(day, debt, saved):
    conn().execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?)", (day, debt, saved))
    conn().commit()


def last_snapshot(before_day):
    r = conn().execute("SELECT * FROM snapshots WHERE day<? ORDER BY day DESC LIMIT 1", (before_day,)).fetchone()
    return dict(r) if r else None
