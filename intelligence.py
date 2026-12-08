"""Image intelligence, cross-modal attribute extraction, and multi-signal similarity."""

import base64
import json
import math
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import ExifTags, Image

# Campus / Venue Zone Graph (symmetric distances in normalized hops 0..4)
CAMPUS_ZONES: List[str] = [
    "Main Library",
    "Student Union",
    "Engineering Hall",
    "Science Center",
    "Cafeteria & Dining",
    "Sports Complex",
    "Auditorium",
    "Dormitory Quad",
    "Parking & Transit Hub",
]

ZONE_ADJACENCY: Dict[str, List[str]] = {
    "Main Library": ["Student Union", "Engineering Hall", "Science Center"],
    "Student Union": ["Main Library", "Cafeteria & Dining", "Auditorium", "Dormitory Quad"],
    "Engineering Hall": ["Main Library", "Science Center", "Parking & Transit Hub"],
    "Science Center": ["Main Library", "Engineering Hall", "Cafeteria & Dining"],
    "Cafeteria & Dining": ["Student Union", "Science Center", "Dormitory Quad"],
    "Sports Complex": ["Dormitory Quad", "Parking & Transit Hub"],
    "Auditorium": ["Student Union", "Parking & Transit Hub"],
    "Dormitory Quad": ["Student Union", "Cafeteria & Dining", "Sports Complex"],
    "Parking & Transit Hub": ["Engineering Hall", "Sports Complex", "Auditorium"],
}

RECOVERY_DESKS: Dict[str, str] = {
    "Main Library": "Main Library Circulation Desk (Ground Floor)",
    "Student Union": "Student Union Info & Security Hub (Room 102)",
    "Engineering Hall": "Engineering Hall Dean's Reception (Lobby)",
    "Science Center": "Science Center Atrium Help Desk",
    "Cafeteria & Dining": "Student Union Info & Security Hub (Room 102)",
    "Sports Complex": "Sports Complex Front Check-In Counter",
    "Auditorium": "Auditorium Box Office & Security Desk",
    "Dormitory Quad": "Residence Life Central Office (Quad North)",
    "Parking & Transit Hub": "Campus Safety & Transit Booth (Gate A)",
}

STOPWORDS = {
    "the", "a", "an", "and", "or", "in", "on", "at", "near", "with", "of",
    "to", "for", "is", "was", "it", "my", "i", "lost", "found", "left",
    "inside", "has", "have", "very", "some", "this", "that", "around",
}

SYNONYM_GROUPS = [
    {"earbuds", "airpods", "headphones", "earphones", "pods"},
    {"laptop", "macbook", "notebook", "computer", "ultrabook"},
    {"wallet", "billfold", "cardholder", "purse", "pouch"},
    {"bottle", "flask", "hydroflask", "thermos", "tumbler"},
    {"id", "card", "badge", "pass", "studentid", "keycard"},
    {"backpack", "bag", "rucksack", "knapsack", "satchel"},
    {"phone", "iphone", "smartphone", "mobile", "android", "pixel", "galaxy"},
    {"keys", "keychain", "keyfob", "lanyard"},
    {"glasses", "spectacles", "sunglasses", "eyewear"},
    {"watch", "smartwatch", "applewatch", "timepiece"},
    {"book", "textbook", "notebook", "journal", "binder"},
]

COLOR_PALETTE_REF: List[Tuple[str, Tuple[int, int, int]]] = [
    ("black", (20, 20, 24)),
    ("charcoal", (55, 58, 64)),
    ("gray", (130, 134, 140)),
    ("silver", (195, 200, 208)),
    ("white", (242, 242, 245)),
    ("navy", (25, 45, 90)),
    ("blue", (45, 105, 210)),
    ("teal", (30, 150, 155)),
    ("green", (45, 145, 80)),
    ("yellow", (230, 195, 50)),
    ("orange", (230, 120, 40)),
    ("red", (200, 45, 55)),
    ("pink", (225, 115, 160)),
    ("purple", (125, 70, 175)),
    ("brown", (125, 80, 50)),
    ("tan", (195, 160, 115)),
]


def _closest_color_name(rgb: Tuple[int, int, int]) -> str:
    best_name = "gray"
    best_dist = float("inf")
    for name, ref in COLOR_PALETTE_REF:
        d = (rgb[0] - ref[0]) ** 2 + (rgb[1] - ref[1]) ** 2 + (rgb[2] - ref[2]) ** 2
        if d < best_dist:
            best_dist = d
            best_name = name
    return best_name


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Compute a 64-bit difference hash (hex string) for perceptual image matching."""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = np.asarray(gray, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = "".join("1" if b else "0" for b in diff.flatten())
    return f"{int(bits, 2):016x}"


def dhash_similarity(hex1: str, hex2: str) -> float:
    """Return similarity in [0, 1] between two 64-bit dHashes."""
    if not hex1 or not hex2 or len(hex1) != len(hex2):
        return 0.0
    xor_val = int(hex1, 16) ^ int(hex2, 16)
    hamming = bin(xor_val).count("1")
    return max(0.0, 1.0 - (hamming / 64.0))


def compute_color_histogram(img: Image.Image) -> List[float]:
    """Compute a compact 4x4x4 normalized RGB color histogram (64 bins)."""
    small = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.uint8)
    bins = (arr // 64)  # 0..3 per channel
    idx = bins[:, :, 0] * 16 + bins[:, :, 1] * 4 + bins[:, :, 2]
    hist = np.bincount(idx.flatten(), minlength=64).astype(np.float32)
    norm = float(np.linalg.norm(hist))
    if norm > 0:
        hist = hist / norm
    return [round(float(x), 4) for x in hist]


def extract_dominant_colors(img: Image.Image, top_k: int = 3) -> List[str]:
    """Extract top dominant color names from the center/foreground region."""
    w, h = img.size
    # Crop slightly inward to reduce background bias
    crop = img.convert("RGB").crop((int(w * 0.15), int(h * 0.15), int(w * 0.85), int(h * 0.85)))
    quant = crop.resize((48, 48), Image.Resampling.BILINEAR).quantize(colors=6)
    palette = quant.getpalette() or []
    counts = quant.getcolors() or []
    counts.sort(reverse=True, key=lambda x: x[0])
    names: List[str] = []
    for _, color_idx in counts:
        base = color_idx * 3
        if base + 2 < len(palette):
            rgb = (palette[base], palette[base + 1], palette[base + 2])
            cname = _closest_color_name(rgb)
            if cname not in names:
                names.append(cname)
        if len(names) >= top_k:
            break
    return names


def extract_exif_metadata(img: Image.Image) -> Dict[str, str]:
    """Extract basic EXIF metadata (timestamp, camera model) if present."""
    meta: Dict[str, str] = {}
    try:
        exif = img.getexif()
        if not exif:
            return meta
        for tag_id, value in exif.items():
            tag = ExifTags.TAGS.get(tag_id, str(tag_id))
            if tag in ("DateTimeOriginal", "DateTime", "Make", "Model"):
                meta[tag] = str(value)[:64]
    except Exception:
        pass
    return meta


def call_gemini_vision(image_path: str, hint_title: str = "") -> Optional[Dict[str, Any]]:
    """Optionally call Gemini 2.5 Flash Vision API if GEMINI_API_KEY is configured."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or not os.path.exists(image_path):
        return None
    try:
        with open(image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        ext = os.path.splitext(image_path)[1].lower()
        mime = "image/png" if ext == ".png" else "image/jpeg"
        prompt = (
            "Analyze this lost-and-found item photo. Return strict JSON with keys: "
            "category (one of Electronics, ID & Cards, Wallets & Bags, Books & Stationery, "
            "Keys & Accessories, Bottles & Gear, Other), brand (string), primary_color (string), "
            "caption (short 1-sentence description), distinguishing_features (list of strings)."
        )
        if hint_title:
            prompt += f" User title hint: {hint_title}"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": mime, "data": b64}},
                    ]
                }
            ],
            "generationConfig": {"response_mime_type": "application/json"},
        }
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.5-flash:generateContent?key={api_key}"
        )
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except (urllib.error.URLError, KeyError, IndexError, json.JSONDecodeError, TimeoutError):
        return None


def analyze_image(image_path: str, hint_title: str = "") -> Dict[str, Any]:
    """Run local Pillow/NumPy visual feature extraction + optional Gemini Vision."""
    if not image_path or not os.path.exists(image_path):
        return {}
    with Image.open(image_path) as img:
        dhash = compute_dhash(img)
        hist = compute_color_histogram(img)
        dominant_colors = extract_dominant_colors(img)
        exif = extract_exif_metadata(img)
        w, h = img.size

    features: Dict[str, Any] = {
        "dhash": dhash,
        "color_hist": hist,
        "dominant_colors": dominant_colors,
        "dimensions": f"{w}x{h}",
        "exif": exif,
        "engine": "local-vision-v1",
    }
    gemini_info = call_gemini_vision(image_path, hint_title=hint_title)
    if gemini_info:
        features["gemini_vision"] = gemini_info
        features["engine"] = "gemini-2.5-flash+local-vision"
    return features


def tokenize(text: str) -> List[str]:
    """Normalize text into meaningful tokens with synonym canonicalization."""
    raw = re.findall(r"[a-z0-9]+", (text or "").lower())
    tokens: List[str] = []
    for tok in raw:
        if tok in STOPWORDS or len(tok) < 2:
            continue
        canonical = tok
        for grp in SYNONYM_GROUPS:
            if tok in grp:
                canonical = sorted(grp)[0]
                break
        tokens.append(canonical)
    return tokens


def compute_visual_score(lost: Dict[str, Any], found: Dict[str, Any]) -> Tuple[float, str]:
    """Compare two items visually, supporting image-to-image and cross-modal color matching."""
    lf = lost.get("vision_features") or {}
    ff = found.get("vision_features") or {}
    if isinstance(lf, str):
        lf = json.loads(lf or "{}")
    if isinstance(ff, str):
        ff = json.loads(ff or "{}")

    if lf.get("dhash") and ff.get("dhash"):
        d_sim = dhash_similarity(lf["dhash"], ff["dhash"])
        h1 = np.array(lf.get("color_hist", []), dtype=np.float32)
        h2 = np.array(ff.get("color_hist", []), dtype=np.float32)
        c_sim = float(np.dot(h1, h2)) if len(h1) == 64 and len(h2) == 64 else 0.0
        score = 0.55 * d_sim + 0.45 * max(0.0, min(1.0, c_sim))
        return round(score, 3), f"Image-to-image match (dHash {d_sim:.0%}, palette {c_sim:.0%})"

    # Cross-modal fallback: compare reported color text against extracted image dominant colors
    lost_colors = set(tokenize(lost.get("color", "")))
    found_colors = set(tokenize(found.get("color", "")))
    lf_dom = set(lf.get("dominant_colors", []))
    ff_dom = set(ff.get("dominant_colors", []))

    if (lost_colors and ff_dom) or (found_colors and lf_dom):
        overlap = len(lost_colors & ff_dom) + len(found_colors & lf_dom)
        if overlap > 0:
            return 0.72, f"Cross-modal color alignment ({', '.join((lost_colors & ff_dom) | (found_colors & lf_dom))})"
        return 0.25, "Cross-modal color check (weak overlap)"

    if lost_colors and found_colors:
        inter = lost_colors & found_colors
        if inter:
            return 0.70, f"Reported color match ({', '.join(inter)})"
        return 0.15, "Reported colors differ"

    return 0.35, "No photo on one/both reports (neutral visual prior)"


def compute_text_score(lost: Dict[str, Any], found: Dict[str, Any]) -> Tuple[float, str]:
    """Compute weighted semantic, category, brand, and distinguishing-mark similarity."""
    cat_match = 1.0 if lost.get("category") == found.get("category") else 0.2

    l_brand = (lost.get("brand") or "").strip().lower()
    f_brand = (found.get("brand") or "").strip().lower()
    brand_score = 0.5
    if l_brand and f_brand:
        brand_score = 1.0 if (l_brand in f_brand or f_brand in l_brand) else 0.0

    l_tokens = set(
        tokenize(
            f"{lost.get('title', '')} {lost.get('description', '')} "
            f"{lost.get('brand', '')} {lost.get('distinguishing_marks', '')}"
        )
    )
    f_tokens = set(
        tokenize(
            f"{found.get('title', '')} {found.get('description', '')} "
            f"{found.get('brand', '')} {found.get('distinguishing_marks', '')}"
        )
    )
    if not l_tokens or not f_tokens:
        jaccard = 0.0
        shared: List[str] = []
    else:
        shared = sorted(l_tokens & f_tokens)
        jaccard = len(shared) / len(l_tokens | f_tokens)
        # Boost recall-oriented overlap for concise descriptions
        recall = len(shared) / min(len(l_tokens), len(f_tokens))
        jaccard = 0.5 * jaccard + 0.5 * recall

    score = 0.35 * cat_match + 0.20 * brand_score + 0.45 * jaccard
    note = f"Category {'match' if cat_match == 1.0 else 'mismatch'}"
    if shared:
        note += f"; shared terms: {', '.join(shared[:5])}"
    return round(min(1.0, score), 3), note


def zone_distance(z1: str, z2: str) -> int:
    """BFS shortest path between two campus zones."""
    if z1 == z2:
        return 0
    visited = {z1}
    queue: List[Tuple[str, int]] = [(z1, 0)]
    while queue:
        curr, dist = queue.pop(0)
        for nxt in ZONE_ADJACENCY.get(curr, []):
            if nxt == z2:
                return dist + 1
            if nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, dist + 1))
    return 4


def compute_spatial_score(lost: Dict[str, Any], found: Dict[str, Any]) -> Tuple[float, str]:
    """Score campus/venue spatial proximity."""
    z1 = lost.get("location_zone", "")
    z2 = found.get("location_zone", "")
    if not z1 or not z2:
        return 0.5, "Missing location zone"
    d = zone_distance(z1, z2)
    mapping = {0: 1.0, 1: 0.78, 2: 0.50, 3: 0.30}
    score = mapping.get(d, 0.15)
    if d == 0:
        return score, f"Same zone ({z1})"
    if d == 1:
        return score, f"Adjacent zones ({z1} ↔ {z2})"
    return score, f"{d} zones apart ({z1} ↔ {z2})"


def compute_temporal_score(lost: Dict[str, Any], found: Dict[str, Any]) -> Tuple[float, str]:
    """Score temporal plausibility (found should occur at/after lost, decaying over days)."""
    try:
        t_lost = datetime.fromisoformat(lost["event_time"].replace("Z", "+00:00"))
        t_found = datetime.fromisoformat(found["event_time"].replace("Z", "+00:00"))
    except Exception:
        return 0.5, "Unparseable timestamp"

    diff_hours = (t_found - t_lost).total_seconds() / 3600.0
    if diff_hours < -6.0:
        return 0.0, f"Rejected: found {abs(diff_hours):.1f}h before reported loss"
    if -6.0 <= diff_hours < 0:
        return 0.85, "Within 6h clock/reporting skew window"
    if diff_hours <= 24:
        return 0.98, f"Found {diff_hours:.1f}h after loss"
    days = diff_hours / 24.0
    score = max(0.20, math.exp(-0.12 * days))
    return round(score, 3), f"Found {days:.1f} days after loss"


def evaluate_pair(lost: Dict[str, Any], found: Dict[str, Any]) -> Dict[str, Any]:
    """Compute composite multi-signal match score (0.35 image + 0.30 text + 0.20 location + 0.15 time).

    If either report is missing a photo, redistribute the 0.35 image weight
    proportionally across text, location, and time.
    """
    v_score, v_note = compute_visual_score(lost, found)
    t_score, t_note = compute_text_score(lost, found)
    s_score, s_note = compute_spatial_score(lost, found)
    tm_score, tm_note = compute_temporal_score(lost, found)

    lf = lost.get("vision_features") or {}
    ff = found.get("vision_features") or {}
    if isinstance(lf, str):
        lf = json.loads(lf or "{}")
    if isinstance(ff, str):
        ff = json.loads(ff or "{}")

    has_both_photos = bool(lf.get("dhash") and ff.get("dhash"))
    if has_both_photos:
        w_v, w_t, w_s, w_tm = 0.35, 0.30, 0.20, 0.15
        weight_note = ""
    else:
        # Spread 0.35 image weight proportionally across text (0.30), location (0.20), time (0.15)
        base_sum = 0.30 + 0.20 + 0.15
        w_v = 0.0
        w_t = 0.30 / base_sum
        w_s = 0.20 / base_sum
        w_tm = 0.15 / base_sum
        weight_note = " (photo missing: image weight redistributed)"

    total = round(w_v * v_score + w_t * t_score + w_s * s_score + w_tm * tm_score, 3)

    # Hard temporal guard: items found >6h before loss cannot auto-match
    if tm_score == 0.0:
        total = min(total, 0.35)

    explanation = f"{t_note}. {v_note}{weight_note}. {s_note}. {tm_note}."
    return {
        "total_score": total,
        "visual_score": v_score,
        "text_score": t_score,
        "spatial_score": s_score,
        "temporal_score": tm_score,
        "explanation": explanation,
    }
