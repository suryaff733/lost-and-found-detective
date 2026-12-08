"""Deterministic seed data and synthetic sample item image generator."""

import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Tuple

from PIL import Image, ImageDraw

from agents import run_intake_and_matching_workflow
from db import DB_PATH, UPLOAD_DIR, get_conn, init_db


def _make_item_image(
    filename: str,
    bg_color: Tuple[int, int, int],
    item_color: Tuple[int, int, int],
    accent_color: Tuple[int, int, int],
    shape: str,
) -> str:
    """Generate a clean, distinct synthetic photo for a seeded item."""
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    path = os.path.join(UPLOAD_DIR, filename)
    img = Image.new("RGB", (400, 300), bg_color)
    draw = ImageDraw.Draw(img)

    # Subtle tabletop surface line
    draw.rectangle([0, 220, 400, 300], fill=(max(0, bg_color[0] - 18), max(0, bg_color[1] - 18), max(0, bg_color[2] - 18)))

    if shape == "bottle":
        draw.rounded_rectangle([155, 70, 245, 250], radius=18, fill=item_color)
        draw.rectangle([175, 45, 225, 75], fill=(35, 38, 45))
        draw.rectangle([165, 130, 235, 165], fill=accent_color)
    elif shape == "earbuds":
        draw.rounded_rectangle([140, 100, 260, 215], radius=32, fill=item_color, outline=(190, 195, 205), width=3)
        draw.line([145, 145, 255, 145], fill=(170, 175, 185), width=3)
        draw.ellipse([194, 160, 206, 172], fill=accent_color)
    elif shape == "wallet":
        draw.rounded_rectangle([110, 95, 290, 215], radius=14, fill=item_color)
        draw.line([122, 107, 278, 107], fill=accent_color, width=3)
        draw.rectangle([225, 140, 285, 170], fill=accent_color)
    elif shape == "laptop_sleeve":
        draw.rounded_rectangle([85, 80, 315, 225], radius=12, fill=item_color)
        draw.rectangle([100, 95, 300, 210], outline=accent_color, width=3)
    elif shape == "id_card":
        draw.rounded_rectangle([105, 95, 295, 210], radius=12, fill=item_color, outline=accent_color, width=4)
        draw.rectangle([125, 120, 175, 180], fill=accent_color)
        draw.rectangle([190, 128, 275, 142], fill=(60, 70, 85))
        draw.rectangle([190, 154, 255, 166], fill=(120, 130, 145))

    img.save(path, format="PNG")
    return path


def seed_database(db_path: str = DB_PATH, reset: bool = False) -> Dict[str, int]:
    """Populate the database with realistic campus lost & found items if empty (or if reset=True)."""
    init_db(db_path)
    with get_conn(db_path) as conn:
        if reset:
            conn.executescript(
                """
                DELETE FROM recoveries;
                DELETE FROM verifications;
                DELETE FROM matches;
                DELETE FROM notifications;
                DELETE FROM agent_logs;
                DELETE FROM items;
                """
            )
        count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        if count > 0:
            return {"seeded": 0, "existing": count}

    now = datetime.now(timezone.utc).replace(microsecond=0)

    img_bottle_lost = _make_item_image("seed_bottle_lost.png", (230, 232, 238), (28, 62, 130), (245, 200, 60), "bottle")
    img_bottle_found = _make_item_image("seed_bottle_found.png", (218, 222, 230), (30, 65, 135), (242, 198, 58), "bottle")
    img_earbuds_found = _make_item_image("seed_earbuds_found.png", (215, 218, 224), (246, 247, 250), (50, 200, 110), "earbuds")
    img_wallet_found = _make_item_image("seed_wallet_found.png", (226, 222, 214), (115, 70, 42), (195, 145, 90), "wallet")
    img_id_lost = _make_item_image("seed_id_lost.png", (235, 238, 244), (250, 250, 252), (40, 95, 195), "id_card")

    samples = [
        {
            "report_type": "lost",
            "title": "Navy Hydro Flask 32oz Water Bottle",
            "category": "Bottles & Gear",
            "description": "Insulated stainless steel water bottle with a yellow mountain sticker near the middle.",
            "brand": "Hydro Flask",
            "color": "navy blue",
            "distinguishing_marks": "Yellow mountain sticker and small dent on bottom rim",
            "private_clues": "",
            "location_zone": "Main Library",
            "location_detail": "2nd Floor Quiet Study Wing",
            "event_time": (now - timedelta(hours=14)).isoformat(),
            "reporter_name": "Alex Rivera",
            "reporter_contact": "alex.rivera@campus.edu",
            "image_path": img_bottle_lost,
        },
        {
            "report_type": "found",
            "title": "Blue Insulated Water Bottle",
            "category": "Bottles & Gear",
            "description": "Found a dark blue metal bottle left on a desk in the library quiet study area.",
            "brand": "Hydro Flask",
            "color": "blue",
            "distinguishing_marks": "Yellow mountain decal on side",
            "private_clues": "Small dent on bottom rim and initials AR etched under cap",
            "location_zone": "Main Library",
            "location_detail": "2nd Floor Desk 14B",
            "event_time": (now - timedelta(hours=11)).isoformat(),
            "reporter_name": "Priya Nair",
            "reporter_contact": "priya.nair@campus.edu",
            "image_path": img_bottle_found,
        },
        {
            "report_type": "lost",
            "title": "Apple AirPods Pro (2nd Gen)",
            "category": "Electronics",
            "description": "White wireless earbuds charging case lost somewhere between Student Union and dining.",
            "brand": "Apple",
            "color": "white",
            "distinguishing_marks": "Tiny green LED indicator and scuff on back hinge",
            "private_clues": "",
            "location_zone": "Student Union",
            "location_detail": "Near Coffee Kiosk",
            "event_time": (now - timedelta(hours=9)).isoformat(),
            "reporter_name": "Jordan Kim",
            "reporter_contact": "jordan.kim@campus.edu",
            "image_path": "",
        },
        {
            "report_type": "found",
            "title": "White Wireless Earbuds Case",
            "category": "Electronics",
            "description": "Found white Apple earbuds charging case on a booth seat in the cafeteria.",
            "brand": "Apple",
            "color": "white",
            "distinguishing_marks": "Scuff on back hinge, green status light",
            "private_clues": "Bluetooth pairing name shows Jordan's AirPods and inside lid serial ends in 8842",
            "location_zone": "Cafeteria & Dining",
            "location_detail": "Booth 6 near south exit",
            "event_time": (now - timedelta(hours=7)).isoformat(),
            "reporter_name": "Samira Patel",
            "reporter_contact": "samira.patel@campus.edu",
            "image_path": img_earbuds_found,
        },
        {
            "report_type": "found",
            "title": "Brown Leather Bifold Wallet",
            "category": "Wallets & Bags",
            "description": "Found a brown leather wallet near the Engineering Hall vending machines.",
            "brand": "Fossil",
            "color": "brown",
            "distinguishing_marks": "Tan stitching along top edge",
            "private_clues": "Contains campus ID for Maya Lin, a red metro pass, and a library receipt",
            "location_zone": "Engineering Hall",
            "location_detail": "1st Floor Vending Alcove",
            "event_time": (now - timedelta(hours=5)).isoformat(),
            "reporter_name": "Marcus Chen",
            "reporter_contact": "marcus.chen@campus.edu",
            "image_path": img_wallet_found,
        },
        {
            "report_type": "lost",
            "title": "University Student ID Card",
            "category": "ID & Cards",
            "description": "Lost my blue and white university student ID card near Science Center.",
            "brand": "CampusCard",
            "color": "blue white",
            "distinguishing_marks": "Blue lanyard clip mark on top",
            "private_clues": "",
            "location_zone": "Science Center",
            "location_detail": "Lecture Hall B",
            "event_time": (now - timedelta(hours=4)).isoformat(),
            "reporter_name": "Elena Gomez",
            "reporter_contact": "elena.gomez@campus.edu",
            "image_path": img_id_lost,
        },
    ]

    inserted_ids = []
    for s in samples:
        with get_conn(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO items
                (report_type, title, category, description, brand, color, distinguishing_marks,
                 private_clues, location_zone, location_detail, event_time, reporter_name,
                 reporter_contact, image_path, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    s["report_type"],
                    s["title"],
                    s["category"],
                    s["description"],
                    s["brand"],
                    s["color"],
                    s["distinguishing_marks"],
                    s["private_clues"],
                    s["location_zone"],
                    s["location_detail"],
                    s["event_time"],
                    s["reporter_name"],
                    s["reporter_contact"],
                    s["image_path"],
                    now.isoformat(),
                ),
            )
            inserted_ids.append(cur.lastrowid)

    for item_id in inserted_ids:
        run_intake_and_matching_workflow(item_id, db_path=db_path)

    return {"seeded": len(inserted_ids)}
