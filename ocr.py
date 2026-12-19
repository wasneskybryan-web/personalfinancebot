"""Receipt reading with Tesseract. The bot always asks you to confirm what it read."""
import io
import re

AMT = re.compile(r"(?<![\d.])\$?\s?(\d{1,5}(?:,\d{3})*[.,]\d{2})(?![\d%])")
DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")
SKIP = re.compile(r"sub\s*-?\s*total|tax|saving|discount|change|tip|items?\b|cash\s*back|you saved|points")
TOTAL_PATTERNS = [
    r"grand\s*total", r"amount\s*due", r"balance\s*due", r"total\s*due", r"\btotal\b",
    r"\bamount\b", r"\b(visa|mastercard|mc|discover|amex|debit|credit|apple\s*pay)\b",
]


def to_float(s):
    s = s.replace("$", "").replace(" ", "")
    if re.fullmatch(r"\d+,\d{2}", s):  # 12,34 -> 12.34
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    return float(s)


def find_total(lines):
    for pat in TOTAL_PATTERNS:
        cands = []
        for i, line in enumerate(lines):
            low = line.lower()
            if re.search(pat, low) and not SKIP.search(low):
                amts = AMT.findall(line)
                if not amts and i + 1 < len(lines):  # total printed on the next line
                    amts = AMT.findall(lines[i + 1])
                if amts:
                    cands.append(to_float(amts[-1]))
        cands = [c for c in cands if 0 < c < 10000]
        if cands:
            return max(cands)
    every = [to_float(a) for line in lines for a in AMT.findall(line)]
    every = [a for a in every if 0 < a < 10000]
    return max(every) if every else None


def find_merchant(lines):
    for line in lines[:6]:
        letters = sum(ch.isalpha() for ch in line)
        if letters >= 3 and letters >= len(line) * 0.5:
            return line.strip()[:40].title()
    return None


def find_date(text):
    m = DATE.search(text)
    if not m:
        return None
    mo, d, y = m.groups()
    y = int(y) + 2000 if len(y) == 2 else int(y)
    try:
        return f"{y:04d}-{int(mo):02d}-{int(d):02d}"
    except ValueError:
        return None


def parse_receipt(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return {
        "text": text,
        "amount": find_total(lines),
        "merchant": find_merchant(lines),
        "date": find_date(text),
    }


def read_receipt(image_bytes):
    from PIL import Image, ImageOps, ImageFilter
    import pytesseract

    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img).convert("L")
    if img.width < 1200:
        scale = 1200 / img.width
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    img = ImageOps.autocontrast(img).filter(ImageFilter.SHARPEN)
    text = pytesseract.image_to_string(img, config="--oem 3 --psm 4")
    return parse_receipt(text)
