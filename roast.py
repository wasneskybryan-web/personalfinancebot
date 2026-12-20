"""Merchant detection, categories, and money roasts scaled to how dumb the purchase was."""
import random

# keyword (lowercase substring) -> (display name, category). First match wins, so order matters.
MERCHANTS = [
    # delivery: paying extra for someone else to drive it to you
    ("doordash", "DoorDash", "delivery"), ("door dash", "DoorDash", "delivery"),
    ("uber eats", "Uber Eats", "delivery"), ("ubereats", "Uber Eats", "delivery"),
    ("grubhub", "Grubhub", "delivery"), ("postmates", "Postmates", "delivery"),
    ("instacart", "Instacart", "delivery"),
    # coffee
    ("starbucks", "Starbucks", "coffee"), ("dunkin", "Dunkin'", "coffee"),
    ("dutch bros", "Dutch Bros", "coffee"),
    # eating out
    ("mcdonald", "McDonald's", "eating_out"), ("burger king", "Burger King", "eating_out"),
    ("wendy", "Wendy's", "eating_out"), ("taco bell", "Taco Bell", "eating_out"),
    ("chick-fil", "Chick-fil-A", "eating_out"), ("chickfil", "Chick-fil-A", "eating_out"),
    ("popeyes", "Popeyes", "eating_out"), ("kfc", "KFC", "eating_out"),
    ("five guys", "Five Guys", "eating_out"), ("chipotle", "Chipotle", "eating_out"),
    ("subway", "Subway", "eating_out"), ("arby", "Arby's", "eating_out"),
    ("sonic", "Sonic", "eating_out"), ("jersey mike", "Jersey Mike's", "eating_out"),
    ("panera", "Panera", "eating_out"), ("domino", "Domino's", "eating_out"),
    ("pizza hut", "Pizza Hut", "eating_out"), ("papa john", "Papa John's", "eating_out"),
    ("cracker barrel", "Cracker Barrel", "eating_out"), ("applebee", "Applebee's", "eating_out"),
    ("olive garden", "Olive Garden", "eating_out"), ("ihop", "IHOP", "eating_out"),
    ("denny", "Denny's", "eating_out"), ("waffle house", "Waffle House", "eating_out"),
    ("wingstop", "Wingstop", "eating_out"), ("raising cane", "Raising Cane's", "eating_out"),
    ("shake shack", "Shake Shack", "eating_out"), ("panda express", "Panda Express", "eating_out"),
    ("jimmy john", "Jimmy John's", "eating_out"), ("chili's", "Chili's", "eating_out"),
    ("buffalo wild", "Buffalo Wild Wings", "eating_out"), ("restaurant", None, "eating_out"),
    # convenience stores (gas is caught separately below)
    ("7-eleven", "7-Eleven", "snacks"), ("7 eleven", "7-Eleven", "snacks"),
    ("royal farms", "Royal Farms", "snacks"), ("wawa", "Wawa", "snacks"),
    ("sheetz", "Sheetz", "snacks"), ("high's", "High's", "snacks"),
    # groceries
    ("safeway", "Safeway", "food"), ("giant", "Giant", "food"), ("aldi", "Aldi", "food"),
    ("lidl", "Lidl", "food"), ("weis", "Weis", "food"), ("food lion", "Food Lion", "food"),
    ("harris teeter", "Harris Teeter", "food"), ("wegmans", "Wegmans", "food"),
    ("trader joe", "Trader Joe's", "food"), ("whole foods", "Whole Foods", "food"),
    # hobby
    ("getfpv", "GetFPV", "hobby"), ("racedayquads", "RaceDayQuads", "hobby"),
    ("pyrodrone", "Pyrodrone", "hobby"), ("rotor riot", "Rotor Riot", "hobby"),
    ("banggood", "Banggood", "hobby"), ("aliexpress", "AliExpress", "hobby"),
    ("bambu", "Bambu Lab", "hobby"), ("prusa", "Prusa", "hobby"),
    ("micro center", "Micro Center", "hobby"), ("microcenter", "Micro Center", "hobby"),
    ("newegg", "Newegg", "hobby"), ("adafruit", "Adafruit", "hobby"),
    ("digikey", "DigiKey", "hobby"), ("mouser", "Mouser", "hobby"), ("dji", "DJI", "hobby"),
    # fun
    ("steam", "Steam", "fun"), ("playstation", "PlayStation", "fun"), ("xbox", "Xbox", "fun"),
    ("nintendo", "Nintendo", "fun"), ("amc", "AMC", "fun"), ("regal", "Regal", "fun"),
    # shopping
    ("amazon", "Amazon", "shopping"), ("walmart", "Walmart", "shopping"),
    ("target", "Target", "shopping"), ("best buy", "Best Buy", "shopping"),
    ("costco", "Costco", "shopping"), ("ebay", "eBay", "shopping"), ("temu", "Temu", "shopping"),
    # bills
    ("geico", "GEICO", "bills"), ("progressive", "Progressive", "bills"),
    ("state farm", "State Farm", "bills"), ("planet fitness", "Planet Fitness", "bills"),
    ("netflix", "Netflix", "bills"), ("spotify", "Spotify", "bills"), ("hulu", "Hulu", "bills"),
    ("icloud", "iCloud", "bills"), ("storage", None, "bills"),
    # irregular
    ("home depot", "Home Depot", "irregular"), ("autozone", "AutoZone", "irregular"),
    ("advance auto", "Advance Auto Parts", "irregular"), ("jiffy lube", "Jiffy Lube", "irregular"),
]
GAS_WORDS = ("fuel", "gallon", "unleaded", "diesel", "pump #", "pump:", "regular unl", "shell",
             "exxon", "sunoco", "citgo", "chevron", "marathon", "valero", " bp ")

CATEGORIES = ["eating_out", "delivery", "coffee", "snacks", "food", "gas", "hobby",
              "shopping", "fun", "bills", "irregular", "other"]

# Which monthly budget each category draws from
BUDGET_OF = {"eating_out": "food", "delivery": "food", "coffee": "food", "snacks": "food",
             "food": "food", "gas": "gas", "hobby": "fun", "fun": "fun", "shopping": "fun",
             "irregular": "irregular", "other": "irregular"}

# How dumb a category is by default. 0 = never roasted.
STUPIDITY = {"delivery": 3.0, "eating_out": 2.0, "coffee": 2.0, "snacks": 1.5, "shopping": 1.2,
             "hobby": 1.0, "fun": 0.8, "other": 0.5, "food": 0.3,
             "gas": 0, "bills": 0, "irregular": 0}


def identify(text):
    """Return (merchant display name or None, category) from a merchant string or receipt text."""
    low = " " + (text or "").lower() + " "
    is_gas = any(w in low for w in GAS_WORDS)
    for key, disp, cat in MERCHANTS:
        if key in low:
            if is_gas and cat in ("snacks", "other"):
                return disp, "gas"
            return disp, cat
    return None, ("gas" if is_gas else "other")


FACTS = [
    "That's {hours} hours of work and pushes debt-free day back about {days}.",
    "{hours} hours of work. Debt-free day just moved back about {days}.",
]
SNARKY = [
    "{money} at {merchant}. Bold move for a guy carrying {debt} in card debt.",
    "{hours} hours of hauling lumber, traded for {merchant}. Great deal.",
    "Cool. {money}. {topcard} thanks you for your continued support.",
    "Debt-free day just slid {days}. Was it at least good?",
    "{merchant}. Your budget is starting to look like a suggestion.",
]
SAVAGE = [
    "{money}. On {merchant}. You owe {debt} at {toprate}% and you're out here funding {merchant}'s quarterly earnings.",
    "That's {hours} hours of your life at Home Depot. Gone. For {merchant}. Incredible.",
    "You literally sat down and built a budget. It lasted until {merchant}.",
    "{topcard} charges you {toprate}% and you just bought {merchant}. Somewhere a banker is laughing.",
    "Debt-free day just got pushed back {days}. You did that. On purpose. For {merchant}.",
    "Every dollar is supposed to be fighting your debt. This one defected to {merchant}.",
]
DELIVERY = [
    "You paid a stranger to drive food to you while owing {debt}. Let that sink in.",
    "Delivery fees, service fees, tip, all to avoid a 10-minute drive. While owing {debt}. Genius.",
]
OVER_BUDGET = [
    "You're now {over} over your {budget_name} budget for the month. Fire yourself.",
    "{budget_name} budget: blown by {over}. With {left_days} days left in the month.",
]
ON_CARD = "And you put it on a credit card. The ones you said you were done with."


def score(amount, category, over_budget, on_card):
    w = STUPIDITY.get(category, 0.5)
    if w == 0:
        return 0
    s = w * (1 + amount / 15)
    if over_budget:
        s *= 1.6
    if on_card:
        s *= 1.4
    return s


def roast(amount, merchant, category, on_card, ctx):
    """ctx keys: money, merchant, debt, topcard, toprate, hours, days, over, budget_name, left_days, over_budget"""
    s = score(amount, category, ctx.get("over_budget"), on_card)
    if s == 0:
        return None
    f = dict(ctx, merchant=merchant)
    lines = []
    if s < 2.5:
        lines.append(random.choice(FACTS).format(**f))
    else:
        pool = SAVAGE if s >= 5 else SNARKY
        if category == "delivery" and s >= 5:
            pool = pool + DELIVERY * 2
        pick = random.choice(pool)
        lines.append(pick.format(**f))
        if s >= 5 and "{days}" not in pick and "{hours}" not in pick:
            lines.append(random.choice(FACTS).format(**f))
    if ctx.get("over_budget"):
        lines.append(random.choice(OVER_BUDGET).format(**f))
    if on_card:
        lines.append(ON_CARD)
    return "\n".join(lines)
