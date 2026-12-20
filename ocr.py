"""Receipt reading, same setup as the club bot. Both methods are free:

1. Gemini (Google's free AI API), used if GEMINI_API_KEY is set. Far more accurate.
2. Tesseract OCR + regex guessing, used if there's no key or the Gemini call fails.

Either way, the bot shows what it read and you confirm or fix it before anything saves.
"""
import io
import logging
import os
import re
from datetime import datetime

log = logging.getLogger("finbot")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.7-flash")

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


def _with_gemini(image_bytes):
    if not GEMINI_API_KEY:
        return None
    try:
        import base64
        from typing import List, Optional
        from google import genai
        from pydantic import BaseModel, Field

        class ReceiptData(BaseModel):
            is_receipt: bool = Field(description="False if the image is not a receipt at all")
            vendor: Optional[str] = Field(description="Store or merchant name, or null if unreadable")
            date: Optional[str] = Field(description="Purchase date in MM/DD/YY format, or null if unreadable")
            total_amount: Optional[str] = Field(description="The final total paid, as a plain number like '24.99', or null")
            items: List[str] = Field(default_factory=list, description="Short description of each line item, max 8")
            confidence: str = Field(description="'high', 'medium', or 'low' confidence in the total_amount and date")
            notes: Optional[str] = Field(description="Anything unusual worth flagging, or null")

        client = genai.Client(api_key=GEMINI_API_KEY)
        prompt = ("You are reading a photo of a personal purchase receipt for a budgeting app. "
                  "Extract the vendor, purchase date, final total paid (after tax and tip), and up "
                  "to 8 line items. If the image is not a receipt, set is_receipt to false and "
                  "explain in notes.")
        interaction = client.interactions.create(
            model=GEMINI_MODEL,
            input=[
                {"type": "text", "text": prompt},
                {"type": "image", "data": base64.b64encode(image_bytes).decode("utf-8"),
                 "mime_type": "image/jpeg"},
            ],
            response_format={"type": "text", "mime_type": "application/json",
                             "schema": ReceiptData.model_json_schema()},
            generation_config={"thinking_level": "minimal"},
            timeout=20,
        )
        d = ReceiptData.model_validate_json(interaction.output_text)
        date = None
        if d.date:
            try:
                date = datetime.strptime(d.date, "%m/%d/%y").date().isoformat()
            except ValueError:
                date = find_date(d.date)
        amount = None
        if d.total_amount:
            try:
                amount = to_float(d.total_amount)
            except ValueError:
                amount = None
        return {
            "text": " ".join([d.vendor or ""] + d.items),
            "amount": amount,
            "merchant": d.vendor,
            "date": date,
            "confidence": d.confidence,
            "is_receipt": d.is_receipt,
            "notes": d.notes,
        }
    except Exception:  # noqa: BLE001
        log.exception("Gemini receipt read failed, falling back to OCR")
        return None


def read_receipt(image_bytes):
    return _with_gemini(image_bytes) or _with_tesseract(image_bytes)


def _with_tesseract(image_bytes):
    from PIL import Image, ImageOps, ImageFilter
    import pytesseract

    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img).convert("L")
    if img.width < 1200:
        scale = 1200 / img.width
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    img = ImageOps.autocontrast(img).filter(ImageFilter.SHARPEN)
    text = pytesseract.image_to_string(img, config="--oem 3 --psm 4")
    r = parse_receipt(text)
    r["confidence"] = "low" if not r["amount"] else "medium"
    return r
