# Finance Bot (Telegram + Railway)

A personal Telegram bot that tracks your accounts. It reads receipts, sends bill reminders and payday plans, and roasts dumb purchases.

It's preloaded with your cards, student loans, savings accounts, bills and budgets as of Dec 19, 2026.

## Deploy on Railway

1. **Create the bot.** In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. **Put this folder in a GitHub repo** (private is fine). Or use the Railway CLI: `railway up` from this folder.
3. **In Railway:** New Project → Deploy from GitHub repo. Railway finds the `Dockerfile` on its own, which installs Tesseract.
4. **Add a volume:** in your service, go to Settings → Volumes and mount it at **`/data`**. This is where the database lives. Without it, every redeploy wipes your data.
5. **Variables:**
   - `BOT_TOKEN`: the BotFather token
   - `ALLOWED_USER_ID`: leave this blank for now
   - `TIMEZONE`: `America/New_York` (that's also the default)
6. Deploy, then message your bot anything. It replies with your Telegram user ID. Put that in `ALLOWED_USER_ID` and redeploy. From then on, the bot ignores everyone but you.

Keep it at **1 replica**. Two copies polling Telegram will fight, and SQLite is a single file.

## First-time setup (send these to the bot)

```
payday 2027-01-09          ← any real payday date
set checking 512.33        ← real balances
set emergency 0
set personal 0
promo bestbuy 2027-10-28   ← the real end date from your statement
due insurance 14           ← real due days for the guessed ones
due gym 5
due subscriptions 20
start loans 2027-02-15     ← real first student loan payment date
accrue loans on            ← or off, if interest isn't building yet
paycheck 1182.40           ← once you see a real stub
```

Say `summary` any time to see what's still unset.

## What it does on its own

| When | What |
|---|---|
| Every morning, 8:30 | Auto-logs bills due today, posts monthly interest, and reminds you about minimums due in 3 days or today that aren't logged as paid. Warns if checking can't cover what's about to come out, and counts down the Best Buy promo deadline. |
| Every payday | Logs your paycheck to checking and sends a **payday plan**: bills due this check, spending money, then where every extra dollar goes (starter fund → cards by highest APR, with the promo kept on pace → full emergency fund → your Roth/land split). |
| Sunday, 7:00 PM | Weekly summary: spending, budget status, debt change, debt-free estimate. |

## Roasts

Every purchase gets a "stupidity score" based on category, amount, whether it put you over budget, and whether it went on a credit card. Low scores get just the facts, medium scores get snark, and high scores get savage. Groceries barely register. DoorDash on a credit card while you're over budget gets the full treatment. Edit the lines in `roast.py` to make them meaner.

## Commands

Say `help` to the bot for the full list. The main ones:

- `balance`: every account, its interest per month, and totals
- Send a photo of a receipt (add the caption `on discover` to charge it to that card). Check what it read, fix it if needed, then tap Save.
- `spent 12.50 sheetz [on discover] [#snacks]`
- `paid 200 quicksilver` · `deposit 100 emergency` · `transfer 50 personal checking`
- `plan` · `bills` · `budget` · `summary` · `history` · `undo`

## Notes

- **The bot only knows what you tell it.** Balances change only from what you log, plus the auto bills, paychecks and interest. If something drifts, fix it with `set <account> <real balance>`.
- **Free OCR misreads totals sometimes.** That's why every receipt waits for you to confirm before anything is saved.
- **Interest is an estimate.** Card interest posts on each card's due day, using the APR on the non-promo part of the balance. Savings interest posts on the 1st, from the APY.
- Account nicknames work: `qs`, `disco`, `bb`, `ef`, `savings` (= personal), `student`.
