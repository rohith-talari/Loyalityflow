"""Menu photo sanitization and conversion into structured LoyaltyFlow template services."""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from .models import SERVICE_CATEGORIES

MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5 MiB upload cap
ALLOWED_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
MAX_DIMENSION = 1600

CATEGORY_KEYWORDS = (
    ("Color & Texture", ("color", "colour", "highlight", "balayage", "keratin", "smoothen", "smoothing", "rebond", "botox", "perm", "global", "root touch", "streak", "bleach")),
    ("Beard/Grooming", ("beard", "shave", "moustache", "mustache", "groom")),
    ("Facials & Cleanup", ("facial", "cleanup", "clean up", "clean-up", "hydra", "gold facial", "fruit facial", "o3+")),
    ("Detan/Peels", ("detan", "de-tan", "d-tan", "peel", "tan removal", "tan")),
    ("Waxing/Threading", ("wax", "thread", "eyebrow", "upper lip", "bikini", "underarm", "full arm", "full leg", "rica")),
    ("Bridal/Event Packages", ("bridal", "bride", "groom package", "event", "party makeup", "makeup", "package", "combo")),
    ("Haircuts & Styling", ("haircut", "hair cut", "cut", "trim", "styling", "blow dry", "blowdry", "kids cut", "bangs", "wash", "fade")),
    ("Add-ons", ("massage", "spa", "oil", "mask", "serum", "polish", "manicure", "pedicure", "nail", "add-on", "addon")),
)


class MenuPhotoError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def sanitize_menu_image(raw_bytes: bytes) -> bytes:
    """Verify real image format, strip metadata, auto-orient, resize, and re-encode as JPEG."""
    if not raw_bytes:
        raise MenuPhotoError("No photo file received.")
    if len(raw_bytes) > MAX_PHOTO_BYTES:
        raise MenuPhotoError("Photo is too large (max 5 MB).", 413)
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            if (img.format or "").upper() not in ALLOWED_FORMATS:
                raise MenuPhotoError("Upload a JPG, PNG, or WebP photo.")
            oriented = ImageOps.exif_transpose(img)
            rgb = oriented.convert("RGB")
            rgb.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
            out = BytesIO()
            rgb.save(out, format="JPEG", quality=82, optimize=True)
            return out.getvalue()
    except MenuPhotoError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise MenuPhotoError("That file is not a valid image.") from exc


def _infer_category(text: str, current_category: str | None = None) -> str:
    low = text.lower()
    for cat in SERVICE_CATEGORIES:
        if low.strip() == cat.lower():
            return cat
    for cat, words in CATEGORY_KEYWORDS:
        if any(w in low for w in words):
            return cat
    return current_category if current_category in SERVICE_CATEGORIES else "Add-ons"


def _infer_audience(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("women", "woman", "female", "ladies", "bridal", "bride")):
        return "women"
    if any(k in low for k in ("men", "man", "male", "gents", "beard", "shave", "mustache", "moustache")):
        return "men"
    return "unisex"


def _infer_reminder_days(name: str) -> int | None:
    low = name.lower()
    if any(k in low for k in ("beard", "shave", "mustache")):
        return 14
    if any(k in low for k in ("detan", "de-tan", "d-tan", "thread", "eyebrow", "peel")):
        return 21
    if any(k in low for k in ("haircut", "hair cut", "kids cut", "fade", "trim")):
        return 28
    if any(k in low for k in ("facial", "cleanup", "clean up", "wax")):
        return 30
    if any(k in low for k in ("colour", "color", "root touch", "highlight", "balayage")):
        return 45
    if any(k in low for k in ("keratin", "smooth", "smoothen", "rebond", "botox")):
        return 120
    return None


def _match_category(raw_cat: str | None, fallback_name: str) -> str:
    if raw_cat:
        low = raw_cat.strip().lower()
        for cat in SERVICE_CATEGORIES:
            if cat.lower() == low:
                return cat
        return _infer_category(raw_cat, _infer_category(fallback_name))
    return _infer_category(fallback_name)


def normalize_service_draft(item: dict) -> dict | None:
    """Validate and coerce an extracted service dict to match our template schema."""
    name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip(" :-–—•*|\t")
    if not name or len(name) > 120:
        return None
    price_minor = item.get("price_minor")
    if price_minor is None:
        raw_rs = item.get("price_rupees")
        if raw_rs is None:
            return None
        try:
            price_minor = int(round(float(str(raw_rs).replace(",", "").strip()) * 100))
        except (ValueError, TypeError):
            return None
    else:
        try:
            price_minor = int(price_minor)
        except (ValueError, TypeError):
            return None
    if price_minor < 0 or price_minor > 100_000_000:
        return None

    try:
        duration = int(item.get("duration_minutes") or 30)
    except (ValueError, TypeError):
        duration = 30
    duration = max(5, min(720, duration))

    aud = str(item.get("audience") or _infer_audience(name)).lower().strip()
    if aud not in ("unisex", "women", "men"):
        aud = "unisex"

    rem_raw = item.get("reminder_days")
    reminder_days = None
    if rem_raw not in (None, ""):
        try:
            parsed_rem = int(rem_raw)
            if 1 <= parsed_rem <= 365:
                reminder_days = parsed_rem
        except (ValueError, TypeError):
            reminder_days = None
    elif rem_raw is None and "reminder_days" not in item:
        reminder_days = _infer_reminder_days(name)

    return {
        "name": name,
        "category": _match_category(item.get("category"), name),
        "audience": aud,
        "duration_minutes": duration,
        "price_minor": price_minor,
        "reminder_days": reminder_days,
        "is_featured": bool(item.get("is_featured", False)),
    }


def parse_menu_text(raw_text: str) -> list[dict]:
    """Parse OCR or pasted menu text lines into structured template draft services."""
    if not raw_text:
        return []
    current_cat: str | None = None
    seen: set[str] = set()
    results: list[dict] = []

    price_re = re.compile(
        r"(?:(?:₹|rs\.?|inr|fs\.?|ps\.?)\s*)?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)\s*(?:/-)?[,.;:]?\s*$",
        re.IGNORECASE,
    )
    dur_min_re = re.compile(r"\b(\d{1,3})\s*(?:min(?:ute)?s?|m)\b", re.IGNORECASE)
    dur_hr_re = re.compile(r"\b(\d(?:\.\d)?)\s*(?:h(?:ou)?rs?|hr)\b", re.IGNORECASE)

    for raw_line in raw_text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip(" \t•*▪|")
        if len(line) < 2:
            continue

        # Detect standalone category headers (no trailing digits/price)
        if not re.search(r"\d", line) and len(line) <= 45:
            cat_match = _infer_category(line, current_cat)
            if any(w in line.lower() for _, kws in CATEGORY_KEYWORDS for w in kws) or line.lower() in {
                c.lower() for c in SERVICE_CATEGORIES
            }:
                current_cat = cat_match
            continue

        m = price_re.search(line)
        if not m:
            continue

        price_str = m.group(1).replace(",", "")
        try:
            price_rs = float(price_str)
        except ValueError:
            continue
        if price_rs < 0 or price_rs > 500_000:
            continue

        name_part = line[: m.start()].strip(" :-–—.•*|\t")
        duration = 30
        dm = dur_min_re.search(name_part)
        dh = dur_hr_re.search(name_part)
        if dm:
            duration = int(dm.group(1))
            name_part = dur_min_re.sub("", name_part)
        elif dh:
            duration = int(round(float(dh.group(1)) * 60))
            name_part = dur_hr_re.sub("", name_part)

        # Remove trailing currency symbols (including common OCR misreads of Rs.)
        name_part = re.sub(r"\b(?:rs\.?|inr|fs|ps)\s*$", "", name_part, flags=re.IGNORECASE)
        name_part = re.sub(r"₹\s*$", "", name_part)
        name_part = re.sub(r"[()\[\]]\s*$", "", name_part).strip(" :-–—.•*|\t()")
        if len(name_part) < 2 or not re.search(r"[A-Za-z]", name_part):
            continue

        dedup_key = name_part.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        draft = normalize_service_draft(
            {
                "name": name_part,
                "category": _infer_category(name_part, current_cat),
                "audience": _infer_audience(name_part),
                "duration_minutes": duration,
                "price_rupees": price_rs,
                "reminder_days": _infer_reminder_days(name_part),
                "is_featured": False,
            }
        )
        if draft:
            results.append(draft)

    return results


def extract_text_with_tesseract(jpeg_bytes: bytes) -> str | None:
    """Run local tesseract OCR binary if installed (shell=False, bounded timeout)."""
    exe = shutil.which("tesseract")
    if not exe:
        return None
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="lf_menu_", suffix=".jpg")
        with os.fdopen(fd, "wb") as f:
            f.write(jpeg_bytes)
        proc = subprocess.run(
            [exe, tmp_path, "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return (proc.stdout or "").strip() or None
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def extract_menu_with_gemini(jpeg_bytes: bytes, api_key: str, model: str = "gemini-2.5-flash") -> list[dict] | None:
    """Extract structured salon menu items from a JPEG photo using Gemini Vision REST API."""
    if not api_key:
        return None
    categories_list = ", ".join(f'"{c}"' for c in SERVICE_CATEGORIES)
    prompt = (
        "Extract every salon service and its price from this menu photo into strict JSON. "
        f"Use ONLY these categories: [{categories_list}]. "
        "Return JSON shaped exactly as: "
        '{"services":[{"name":"string","category":"string","audience":"unisex|women|men",'
        '"duration_minutes":30,"price_rupees":350,"reminder_days":28,"is_featured":false}]}. '
        "Use integer/decimal rupees for price_rupees (no symbols). Use null for reminder_days if not applicable."
    )
    payload = json.dumps(
        {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {
                            "inline_data": {
                                "mime_type": "image/jpeg",
                                "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
        }
    ).encode("utf-8")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        raw_items = parsed.get("services") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_items, list):
            return None
        out = []
        seen: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            draft = normalize_service_draft(item)
            if draft and draft["name"].lower() not in seen:
                seen.add(draft["name"].lower())
                out.append(draft)
        return out
    except (urllib.error.URLError, KeyError, IndexError, ValueError, OSError):
        return None


def extract_services_from_photo(jpeg_bytes: bytes, cfg) -> dict:
    """Try Gemini Vision first (when key configured), then local Tesseract OCR, else manual paste fallback."""
    api_key = str(cfg.get("GEMINI_API_KEY") or "").strip()
    model = str(cfg.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    if api_key:
        items = extract_menu_with_gemini(jpeg_bytes, api_key, model)
        if items is not None:
            return {
                "extractor": "gemini",
                "extracted_text": None,
                "services": items,
                "message": f"Extracted {len(items)} service(s) from your photo. Review and publish below.",
            }

    if cfg.get("MENU_OCR_ENABLED", True):
        text = extract_text_with_tesseract(jpeg_bytes)
        if text:
            items = parse_menu_text(text)
            return {
                "extractor": "tesseract",
                "extracted_text": text[:8000],
                "services": items,
                "message": (
                    f"Extracted {len(items)} service(s) from your photo. Review prices and publish below."
                    if items
                    else "Text was read from the photo, but no prices matched automatically. Edit the text below to convert."
                ),
            }

    return {
        "extractor": "none",
        "extracted_text": None,
        "services": [],
        "message": (
            "Photo saved. Automatic extraction isn't active on this server — set GEMINI_API_KEY or install Tesseract OCR, "
            "or paste menu text below to convert into your template."
        ),
    }
