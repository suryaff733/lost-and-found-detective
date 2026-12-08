"""Automated unit and integration tests for The Lost & Found Detective."""

import io
import json
import os
import tempfile
import unittest

from agents import (
    RecoveryCoordinatorAgent,
    VerificationAgent,
    run_intake_and_matching_workflow,
)
from db import get_conn, init_db, utc_now_iso
from intelligence import analyze_image, compute_spatial_score, dhash_similarity, evaluate_pair
from seed import _make_item_image, seed_database
from server import DetectiveHandler


class TestLostAndFoundDetective(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        init_db(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_image_intelligence_similarity(self) -> None:
        img1 = _make_item_image("t1.png", (230, 230, 235), (25, 60, 130), (240, 200, 50), "bottle")
        img2 = _make_item_image("t2.png", (220, 224, 230), (28, 63, 132), (242, 198, 52), "bottle")
        img3 = _make_item_image("t3.png", (230, 230, 235), (120, 70, 40), (200, 150, 90), "wallet")

        f1 = analyze_image(img1)
        f2 = analyze_image(img2)
        f3 = analyze_image(img3)

        self.assertGreater(dhash_similarity(f1["dhash"], f2["dhash"]), 0.85)
        self.assertLess(dhash_similarity(f1["dhash"], f3["dhash"]), 0.85)
        self.assertTrue(len(f1["dominant_colors"]) >= 1)

    def test_spatial_proximity(self) -> None:
        same, _ = compute_spatial_score({"location_zone": "Main Library"}, {"location_zone": "Main Library"})
        adj, _ = compute_spatial_score({"location_zone": "Main Library"}, {"location_zone": "Student Union"})
        far, _ = compute_spatial_score({"location_zone": "Main Library"}, {"location_zone": "Sports Complex"})
        self.assertEqual(same, 1.0)
        self.assertGreater(adj, far)

    def test_full_multi_agent_workflow(self) -> None:
        now = utc_now_iso()
        img_lost = _make_item_image("wf_lost.png", (225, 228, 235), (30, 62, 135), (245, 200, 60), "bottle")
        img_found = _make_item_image("wf_found.png", (220, 224, 230), (30, 64, 136), (245, 200, 60), "bottle")

        with get_conn(self.db_path) as conn:
            lost_id = conn.execute(
                """
                INSERT INTO items
                (report_type, title, category, description, brand, color, distinguishing_marks,
                 private_clues, location_zone, location_detail, event_time, reporter_name,
                 reporter_contact, image_path, status, created_at)
                VALUES ('lost', 'Navy Hydro Flask', 'Bottles & Gear', 'Blue bottle with yellow sticker',
                        'Hydro Flask', 'navy', 'yellow mountain sticker', '', 'Main Library',
                        '2nd floor', ?, 'Alex', 'alex@campus.edu', ?, 'OPEN', ?)
                """,
                (now, img_lost, now),
            ).lastrowid

            found_id = conn.execute(
                """
                INSERT INTO items
                (report_type, title, category, description, brand, color, distinguishing_marks,
                 private_clues, location_zone, location_detail, event_time, reporter_name,
                 reporter_contact, image_path, status, created_at)
                VALUES ('found', 'Blue Hydro Flask Bottle', 'Bottles & Gear', 'Found blue metal bottle',
                        'Hydro Flask', 'blue', 'yellow mountain sticker', 'initials AR under cap',
                        'Main Library', '2nd floor desk 14', ?, 'Priya', 'priya@campus.edu', ?, 'OPEN', ?)
                """,
                (now, img_found, now),
            ).lastrowid

        wf_lost = run_intake_and_matching_workflow(lost_id, db_path=self.db_path)
        self.assertEqual(len(wf_lost["matches_created"]), 1)
        wf = run_intake_and_matching_workflow(found_id, db_path=self.db_path)
        self.assertEqual(len(wf["matches_created"]), 0)  # already matched & deduplicated
        match_id = wf_lost["matches_created"][0]["id"]

        # Start verification: ensure private_clues is not leaked in prompts
        challenge = VerificationAgent.start_verification(match_id, db_path=self.db_path)
        self.assertEqual(challenge["verdict"], "AWAITING_USER")
        self.assertNotIn("AR under cap", json.dumps(challenge["questions"]))

        # Submit correct answers
        answers = [
            {"id": "q_private", "answer": "My initials AR are etched under the cap"},
            {"id": "q_marks", "answer": "Hydro Flask with yellow mountain sticker"},
            {"id": "q_context", "answer": "Main Library 2nd floor desk 14"},
        ]
        result = VerificationAgent.submit_answers(match_id, answers, db_path=self.db_path)
        self.assertEqual(result["verdict"], "VERIFIED")
        self.assertIn("recovery", result)
        rec_id = result["recovery"]["id"]
        self.assertTrue(result["recovery"]["pickup_code"].startswith("LFD-"))

        # Complete recovery
        completed = RecoveryCoordinatorAgent.complete_recovery(rec_id, db_path=self.db_path)
        self.assertEqual(completed["status"], "COMPLETED")

    def test_missing_photo_redistribution_and_fraud_control(self) -> None:
        from datetime import datetime, timedelta, timezone
        t_lost = datetime.now(timezone.utc).replace(microsecond=0)
        t_found_ok = (t_lost + timedelta(hours=2)).isoformat()
        t_found_too_early = (t_lost - timedelta(hours=10)).isoformat()

        lost = {
            "title": "Black Backpack",
            "category": "Wallets & Bags",
            "description": "Black canvas backpack with red zipper",
            "brand": "Herschel",
            "color": "black",
            "distinguishing_marks": "red zipper",
            "location_zone": "Main Library",
            "event_time": t_lost.isoformat(),
            "vision_features": {},
        }
        found_ok = {
            "title": "Herschel Black Backpack",
            "category": "Wallets & Bags",
            "description": "Black backpack with red zipper",
            "brand": "Herschel",
            "color": "black",
            "distinguishing_marks": "red zipper",
            "location_zone": "Main Library",
            "event_time": t_found_ok,
            "vision_features": {},
        }
        res_ok = evaluate_pair(lost, found_ok)
        self.assertGreater(res_ok["total_score"], 0.75)
        self.assertIn("image weight redistributed", res_ok["explanation"])

        found_early = dict(found_ok, event_time=t_found_too_early)
        res_early = evaluate_pair(lost, found_early)
        self.assertEqual(res_early["temporal_score"], 0.0)
        self.assertLess(res_early["total_score"], 0.50)

        # Fraud control: 3 failed verification attempts escalate to ADMIN_REVIEW
        with get_conn(self.db_path) as conn:
            lid = conn.execute(
                """INSERT INTO items (report_type, title, category, description, location_zone,
                   event_time, reporter_name, reporter_contact, status, created_at)
                   VALUES ('lost', 'Wallet', 'Wallets & Bags', 'Brown wallet', 'Engineering Hall',
                   ?, 'Maya', 'maya@campus.edu', 'OPEN', ?)""",
                (t_lost.isoformat(), t_lost.isoformat()),
            ).lastrowid
            fid = conn.execute(
                """INSERT INTO items (report_type, title, category, description, private_clues,
                   location_zone, event_time, reporter_name, reporter_contact, status, created_at)
                   VALUES ('found', 'Brown Wallet', 'Wallets & Bags', 'Brown wallet', 'ID for Maya Lin',
                   'Engineering Hall', ?, 'Marcus', 'marcus@campus.edu', 'OPEN', ?)""",
                (t_found_ok, t_found_ok),
            ).lastrowid
        wf = run_intake_and_matching_workflow(lid, db_path=self.db_path)
        run_intake_and_matching_workflow(fid, db_path=self.db_path)
        with get_conn(self.db_path) as conn:
            m = conn.execute("SELECT id FROM matches LIMIT 1").fetchone()
            mid = m["id"]
        VerificationAgent.start_verification(mid, db_path=self.db_path)
        wrong = [{"id": "q_private", "answer": "wrong"}, {"id": "q_context", "answer": "nowhere"}]
        for _ in range(3):
            out = VerificationAgent.submit_answers(mid, wrong, db_path=self.db_path)
        self.assertEqual(out["attempts"], 3)
        self.assertEqual(out["verdict"], "NEEDS_REVIEW")
        with self.assertRaises(ValueError):
            VerificationAgent.submit_answers(mid, wrong, db_path=self.db_path)

    def test_seed_and_http_api(self) -> None:
        res = seed_database(self.db_path, reset=True)
        self.assertGreater(res["seeded"], 0)

        import server as srv_mod
        orig_db = srv_mod.DB_PATH
        srv_mod.DB_PATH = self.db_path

        def call_handler(method: str, path: str, body: dict = None) -> dict:
            raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
            headers = f"Host: localhost\r\nContent-Length: {len(raw_body)}\r\n\r\n".encode("utf-8")
            req_bytes = f"{method} {path} HTTP/1.1\r\n".encode("utf-8") + headers + raw_body

            class _FakeSocket:
                def __init__(self, data: bytes) -> None:
                    self._r = io.BytesIO(data)
                    self._w = io.BytesIO()

                def makefile(self, mode: str, *args, **kwargs):
                    return self._r if "r" in mode else self._w

                def sendall(self, data: bytes) -> None:
                    self._w.write(data)

                def close(self) -> None:
                    pass

            sock = _FakeSocket(req_bytes)
            DetectiveHandler(sock, ("127.0.0.1", 0), None)
            raw_resp = sock._w.getvalue().decode("utf-8")
            _, payload = raw_resp.split("\r\n\r\n", 1)
            return json.loads(payload)

        try:
            health = call_handler("GET", "/api/health")
            self.assertEqual(health["status"], "ok")

            matches = call_handler("GET", "/api/matches")["matches"]
            self.assertGreaterEqual(len(matches), 2)
            self.assertNotIn("private_clues", matches[0]["found_item"])
        finally:
            srv_mod.DB_PATH = orig_db


if __name__ == "__main__":
    unittest.main(verbosity=2)
