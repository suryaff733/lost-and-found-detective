"""Coordinated Multi-Agent Collaboration engine for The Lost & Found Detective."""

import json
import os
import random
import string
import uuid
from typing import Any, Dict, List

from db import DB_PATH, get_conn, row_to_dict, rows_to_list, utc_now_iso
from intelligence import RECOVERY_DESKS, analyze_image, evaluate_pair, tokenize

ADMIN_REVIEW_THRESHOLD = 0.50
AUTO_NOTIFY_THRESHOLD = 0.75
MAX_VERIFICATION_ATTEMPTS = 3


def log_agent(
    conn,
    workflow_id: str,
    agent_name: str,
    action: str,
    details: str,
    confidence: float = 1.0,
) -> None:
    """Persist an agent action trace to the database."""
    conn.execute(
        """
        INSERT INTO agent_logs (workflow_id, agent_name, action, details, confidence, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (workflow_id, agent_name, action, details, round(confidence, 3), utc_now_iso()),
    )


class NotificationAgent:
    """Dispatches real-time in-app alerts to item owners and finders."""

    name = "NotificationAgent"

    @staticmethod
    def notify(
        conn,
        workflow_id: str,
        recipient_contact: str,
        recipient_role: str,
        title: str,
        message: str,
        category: str = "MATCH",
        related_match_id: int = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO notifications
            (recipient_contact, recipient_role, title, message, category, related_match_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                recipient_contact,
                recipient_role,
                title,
                message,
                category,
                related_match_id,
                utc_now_iso(),
            ),
        )
        log_agent(
            conn,
            workflow_id,
            NotificationAgent.name,
            "DISPATCH_ALERT",
            f"Notified {recipient_role} ({recipient_contact}): {title}",
            1.0,
        )


class VisionIntakeAgent:
    """Extracts visual features, dominant colors, and EXIF metadata from uploaded photos."""

    name = "VisionIntakeAgent"

    @staticmethod
    def process_item(conn, workflow_id: str, item_id: int) -> Dict[str, Any]:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        item = row_to_dict(row)
        if not item:
            return {}

        img_path = item.get("image_path") or ""
        if img_path and os.path.exists(img_path):
            features = analyze_image(img_path, hint_title=item["title"])
            dom_colors = features.get("dominant_colors", [])
            updated_color = item.get("color") or (", ".join(dom_colors[:2]) if dom_colors else "")
            conn.execute(
                "UPDATE items SET vision_features = ?, color = ? WHERE id = ?",
                (json.dumps(features), updated_color, item_id),
            )
            item["vision_features"] = features
            item["color"] = updated_color
            log_agent(
                conn,
                workflow_id,
                VisionIntakeAgent.name,
                "ANALYZE_IMAGE",
                f"Extracted dHash={features.get('dhash', '')[:8]}..., colors={dom_colors} "
                f"via {features.get('engine', 'local-vision-v1')} for '{item['title']}'",
                0.94,
            )
        else:
            log_agent(
                conn,
                workflow_id,
                VisionIntakeAgent.name,
                "TEXT_INTAKE",
                f"No image attached for '{item['title']}'; indexed structured attributes "
                f"(category={item['category']}, zone={item['location_zone']}).",
                0.88,
            )
        return item


class DetectiveMatcherAgent:
    """Autonomously cross-references Lost and Found pools using multi-signal scoring."""

    name = "DetectiveMatcherAgent"

    @staticmethod
    def find_matches_for_item(conn, workflow_id: str, item: Dict[str, Any]) -> List[Dict[str, Any]]:
        opposite_type = "found" if item["report_type"] == "lost" else "lost"
        candidates = rows_to_list(
            conn.execute(
                "SELECT * FROM items WHERE report_type = ? AND status IN ('OPEN', 'MATCH_FOUND', 'VERIFYING')",
                (opposite_type,),
            ).fetchall()
        )

        created_matches: List[Dict[str, Any]] = []
        for cand in candidates:
            lost_item = item if item["report_type"] == "lost" else cand
            found_item = cand if item["report_type"] == "lost" else item

            scores = evaluate_pair(lost_item, found_item)
            if scores["total_score"] >= ADMIN_REVIEW_THRESHOLD:
                existing = conn.execute(
                    "SELECT id FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
                    (lost_item["id"], found_item["id"]),
                ).fetchone()
                if existing:
                    continue

                is_high_conf = scores["total_score"] > AUTO_NOTIFY_THRESHOLD
                match_status = "PENDING" if is_high_conf else "ADMIN_REVIEW"

                cur = conn.execute(
                    """
                    INSERT INTO matches
                    (lost_item_id, found_item_id, total_score, visual_score, text_score,
                     spatial_score, temporal_score, explanation, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lost_item["id"],
                        found_item["id"],
                        scores["total_score"],
                        scores["visual_score"],
                        scores["text_score"],
                        scores["spatial_score"],
                        scores["temporal_score"],
                        scores["explanation"],
                        match_status,
                        utc_now_iso(),
                    ),
                )
                match_id = cur.lastrowid
                conn.execute(
                    "UPDATE items SET status = 'MATCH_FOUND' WHERE id IN (?, ?) AND status = 'OPEN'",
                    (lost_item["id"], found_item["id"]),
                )
                if is_high_conf:
                    log_agent(
                        conn,
                        workflow_id,
                        DetectiveMatcherAgent.name,
                        "MATCH_DISCOVERED",
                        f"Match #{match_id} (>75%): Lost '{lost_item['title']}' <-> Found '{found_item['title']}' "
                        f"(score={scores['total_score']:.0%}). {scores['explanation']}",
                        scores["total_score"],
                    )
                    NotificationAgent.notify(
                        conn,
                        workflow_id,
                        lost_item["reporter_contact"],
                        "Owner",
                        f"Potential Match Found ({scores['total_score']:.0%} confidence)",
                        f"Our Detective matched your lost '{lost_item['title']}' with a found "
                        f"'{found_item['title']}' near {found_item['location_zone']}. "
                        "Complete ownership verification to unlock pickup.",
                        category="MATCH",
                        related_match_id=match_id,
                    )
                    NotificationAgent.notify(
                        conn,
                        workflow_id,
                        found_item["reporter_contact"],
                        "Finder",
                        f"Owner Lead Identified ({scores['total_score']:.0%} confidence)",
                        f"A lost report for '{lost_item['title']}' matches the '{found_item['title']}' "
                        "you submitted. Ownership verification is pending.",
                        category="MATCH",
                        related_match_id=match_id,
                    )
                else:
                    log_agent(
                        conn,
                        workflow_id,
                        DetectiveMatcherAgent.name,
                        "ROUTE_ADMIN_REVIEW",
                        f"Match #{match_id} (50%-75%): Lost '{lost_item['title']}' <-> Found '{found_item['title']}' "
                        f"(score={scores['total_score']:.0%}) routed to Admin Review.",
                        scores["total_score"],
                    )
                created_matches.append({"id": match_id, "status": match_status, **scores})

        if not created_matches:
            log_agent(
                conn,
                workflow_id,
                DetectiveMatcherAgent.name,
                "SCAN_COMPLETE",
                f"Scanned {len(candidates)} {opposite_type} items for '{item['title']}'; "
                f"no pair crossed {ADMIN_REVIEW_THRESHOLD:.0%} threshold yet.",
                0.75,
            )
        return created_matches

    @staticmethod
    def admin_decide(match_id: int, approve: bool, db_path: str = DB_PATH) -> Dict[str, Any]:
        """Approve or dismiss a borderline match in the Admin Review queue."""
        workflow_id = f"wf-admin-{uuid.uuid4().hex[:8]}"
        with get_conn(db_path) as conn:
            match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
            if not match:
                raise ValueError(f"Match {match_id} not found")
            if approve:
                conn.execute("UPDATE matches SET status = 'PENDING' WHERE id = ?", (match_id,))
                lost_item = row_to_dict(
                    conn.execute("SELECT * FROM items WHERE id = ?", (match["lost_item_id"],)).fetchone()
                )
                found_item = row_to_dict(
                    conn.execute("SELECT * FROM items WHERE id = ?", (match["found_item_id"],)).fetchone()
                )
                log_agent(
                    conn,
                    workflow_id,
                    "AdminReview",
                    "APPROVE_MATCH",
                    f"Admin approved borderline Match #{match_id} ({match['total_score']:.0%}).",
                    1.0,
                )
                NotificationAgent.notify(
                    conn,
                    workflow_id,
                    lost_item["reporter_contact"],
                    "Owner",
                    f"Admin Approved Match ({match['total_score']:.0%})",
                    f"Staff approved a match between your '{lost_item['title']}' and '{found_item['title']}'. "
                    "Please complete ownership verification.",
                    category="MATCH",
                    related_match_id=match_id,
                )
            else:
                conn.execute("UPDATE matches SET status = 'REJECTED' WHERE id = ?", (match_id,))
                log_agent(
                    conn,
                    workflow_id,
                    "AdminReview",
                    "DISMISS_MATCH",
                    f"Admin dismissed borderline Match #{match_id}.",
                    1.0,
                )
            return row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())


class VerificationAgent:
    """Generates non-leading ownership challenges and evaluates claimant responses."""

    name = "VerificationAgent"

    @staticmethod
    def start_verification(match_id: int, db_path: str = DB_PATH) -> Dict[str, Any]:
        workflow_id = f"wf-verify-{uuid.uuid4().hex[:8]}"
        with get_conn(db_path) as conn:
            match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
            if not match:
                raise ValueError(f"Match {match_id} not found")

            existing = row_to_dict(
                conn.execute(
                    "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
                    (match_id,),
                ).fetchone()
            )
            if existing and existing["verdict"] in ("AWAITING_USER", "VERIFIED"):
                return VerificationAgent._public_view(existing)

            lost_item = row_to_dict(
                conn.execute("SELECT * FROM items WHERE id = ?", (match["lost_item_id"],)).fetchone()
            )
            found_item = row_to_dict(
                conn.execute("SELECT * FROM items WHERE id = ?", (match["found_item_id"],)).fetchone()
            )

            questions = VerificationAgent._build_questions(lost_item, found_item)
            now = utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO verifications
                (match_id, questions_json, answers_json, score, verdict, reasoning, created_at, updated_at)
                VALUES (?, ?, '[]', 0.0, 'AWAITING_USER', '', ?, ?)
                """,
                (match_id, json.dumps(questions), now, now),
            )
            conn.execute("UPDATE matches SET status = 'VERIFYING' WHERE id = ?", (match_id,))
            conn.execute(
                "UPDATE items SET status = 'VERIFYING' WHERE id IN (?, ?) AND status != 'RECOVERED'",
                (lost_item["id"], found_item["id"]),
            )
            log_agent(
                conn,
                workflow_id,
                VerificationAgent.name,
                "GENERATE_CHALLENGE",
                f"Generated {len(questions)} ownership verification questions for Match #{match_id}.",
                0.92,
            )
            ver = row_to_dict(
                conn.execute("SELECT * FROM verifications WHERE id = ?", (cur.lastrowid,)).fetchone()
            )
            return VerificationAgent._public_view(ver)

    @staticmethod
    def _build_questions(lost_item: Dict[str, Any], found_item: Dict[str, Any]) -> List[Dict[str, Any]]:
        questions: List[Dict[str, Any]] = []

        # Q1: Private clue from finder (strongest ownership signal)
        private_clue = (found_item.get("private_clues") or "").strip()
        if private_clue:
            questions.append(
                {
                    "id": "q_private",
                    "prompt": (
                        f"To verify ownership of the {found_item['category'].lower()} item, "
                        "describe any hidden contents, lock-screen/engraving, or unique identifier "
                        "not visible in public listings:"
                    ),
                    "expected_tokens": tokenize(private_clue),
                    "expected_raw": private_clue,
                    "weight": 0.50,
                }
            )

        # Q2: Distinguishing marks / brand detail
        marks = (found_item.get("distinguishing_marks") or "").strip()
        brand = (found_item.get("brand") or "").strip()
        if marks or brand:
            expected_text = f"{brand} {marks}".strip()
            questions.append(
                {
                    "id": "q_marks",
                    "prompt": "What specific brand, sticker, scratch, or physical mark identifies your item?",
                    "expected_tokens": tokenize(expected_text),
                    "expected_raw": expected_text,
                    "weight": 0.30 if private_clue else 0.55,
                }
            )

        # Q3: Location / context detail
        loc_detail = (found_item.get("location_detail") or found_item.get("location_zone") or "").strip()
        questions.append(
            {
                "id": "q_context",
                "prompt": (
                    f"Where specifically around {found_item['location_zone']} did you last have it "
                    "(e.g., floor, room, table, or rack)?"
                ),
                "expected_tokens": tokenize(f"{found_item['location_zone']} {loc_detail}"),
                "expected_raw": loc_detail or found_item["location_zone"],
                "weight": 0.20 if private_clue else 0.45,
            }
        )
        return questions

    @staticmethod
    def _public_view(ver: Dict[str, Any]) -> Dict[str, Any]:
        """Strip expected answers before sending verification challenge to the client."""
        safe_questions = [
            {"id": q["id"], "prompt": q["prompt"]}
            for q in (ver.get("questions_json") or [])
        ]
        return {
            "id": ver["id"],
            "match_id": ver["match_id"],
            "questions": safe_questions,
            "answers": ver.get("answers_json") or [],
            "score": ver["score"],
            "attempts": ver.get("attempts", 0),
            "max_attempts": MAX_VERIFICATION_ATTEMPTS,
            "verdict": ver["verdict"],
            "reasoning": ver["reasoning"],
        }

    @staticmethod
    def submit_answers(
        match_id: int, answers: List[Dict[str, str]], db_path: str = DB_PATH
    ) -> Dict[str, Any]:
        workflow_id = f"wf-eval-{uuid.uuid4().hex[:8]}"
        with get_conn(db_path) as conn:
            ver = row_to_dict(
                conn.execute(
                    "SELECT * FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
                    (match_id,),
                ).fetchone()
            )
            if not ver:
                raise ValueError(f"No active verification for match {match_id}")
            if ver["verdict"] == "VERIFIED":
                return VerificationAgent._public_view(ver)
            if ver.get("attempts", 0) >= MAX_VERIFICATION_ATTEMPTS:
                raise ValueError(
                    f"Maximum verification attempts ({MAX_VERIFICATION_ATTEMPTS}) reached; escalated to admin review."
                )

            questions = ver["questions_json"]
            ans_map = {a.get("id"): a.get("answer", "") for a in answers}

            total_weight = sum(q["weight"] for q in questions) or 1.0
            weighted_sum = 0.0
            details: List[str] = []

            for q in questions:
                user_ans = (ans_map.get(q["id"]) or "").strip()
                user_tokens = set(tokenize(user_ans))
                exp_tokens = set(q.get("expected_tokens") or [])
                if not user_tokens or not exp_tokens:
                    q_score = 0.0
                else:
                    overlap = user_tokens & exp_tokens
                    recall = len(overlap) / len(exp_tokens)
                    # Substring boost for exact codes/names
                    raw_exp = (q.get("expected_raw") or "").lower()
                    substr_hit = 1.0 if (raw_exp and raw_exp in user_ans.lower()) else 0.0
                    q_score = min(1.0, max(recall, substr_hit))
                weighted_sum += q_score * q["weight"]
                details.append(f"{q['id']}={q_score:.0%}")

            attempts = ver.get("attempts", 0) + 1
            final_score = round(weighted_sum / total_weight, 3)
            if final_score >= 0.55:
                verdict = "VERIFIED"
                reasoning = f"Ownership confirmed ({final_score:.0%} match across clues: {', '.join(details)})."
            elif attempts >= MAX_VERIFICATION_ATTEMPTS:
                verdict = "NEEDS_REVIEW"
                reasoning = (
                    f"Max verification attempts ({MAX_VERIFICATION_ATTEMPTS}) reached ({final_score:.0%}). "
                    "Escalated to campus admin for fraud-control review."
                )
            elif final_score >= 0.30:
                verdict = "NEEDS_REVIEW"
                reasoning = f"Partial match ({final_score:.0%}: {', '.join(details)}). Attempt {attempts}/{MAX_VERIFICATION_ATTEMPTS}."
            else:
                verdict = "REJECTED"
                reasoning = (
                    f"Insufficient clue alignment ({final_score:.0%}: {', '.join(details)}). "
                    f"Attempt {attempts}/{MAX_VERIFICATION_ATTEMPTS}."
                )

            conn.execute(
                """
                UPDATE verifications
                SET answers_json = ?, score = ?, attempts = ?, verdict = ?, reasoning = ?, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(answers), final_score, attempts, verdict, reasoning, utc_now_iso(), ver["id"]),
            )
            log_agent(
                conn,
                workflow_id,
                VerificationAgent.name,
                "FRAUD_ESCALATION" if (verdict != "VERIFIED" and attempts >= MAX_VERIFICATION_ATTEMPTS) else "EVALUATE_OWNERSHIP",
                f"Match #{match_id} verdict={verdict} ({final_score:.0%}, attempt {attempts}/{MAX_VERIFICATION_ATTEMPTS}). {reasoning}",
                final_score,
            )

            match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
            recovery = None
            if verdict == "VERIFIED":
                conn.execute("UPDATE matches SET status = 'VERIFIED' WHERE id = ?", (match_id,))
                conn.execute(
                    "UPDATE items SET status = 'VERIFIED' WHERE id IN (?, ?)",
                    (match["lost_item_id"], match["found_item_id"]),
                )
                recovery = RecoveryCoordinatorAgent.issue_recovery_pass(conn, workflow_id, match)
            elif verdict != "VERIFIED" and attempts >= MAX_VERIFICATION_ATTEMPTS:
                conn.execute("UPDATE matches SET status = 'ADMIN_REVIEW' WHERE id = ?", (match_id,))
            elif verdict == "REJECTED":
                conn.execute("UPDATE matches SET status = 'REJECTED' WHERE id = ?", (match_id,))

            updated_ver = row_to_dict(
                conn.execute("SELECT * FROM verifications WHERE id = ?", (ver["id"],)).fetchone()
            )
            res = VerificationAgent._public_view(updated_ver)
            if recovery:
                res["recovery"] = recovery
            return res


class RecoveryCoordinatorAgent:
    """Coordinates safe physical handoff at campus Lost & Found desks."""

    name = "RecoveryCoordinatorAgent"

    @staticmethod
    def issue_recovery_pass(conn, workflow_id: str, match: Dict[str, Any]) -> Dict[str, Any]:
        existing = row_to_dict(
            conn.execute("SELECT * FROM recoveries WHERE match_id = ?", (match["id"],)).fetchone()
        )
        if existing:
            return existing

        lost_item = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["lost_item_id"],)).fetchone()
        )
        found_item = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["found_item_id"],)).fetchone()
        )
        desk = RECOVERY_DESKS.get(
            found_item["location_zone"], "Student Union Info & Security Hub (Room 102)"
        )
        code = "LFD-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
        instructions = (
            f"Present Pickup Code {code} and a valid photo ID at {desk}. "
            f"Finder ({found_item['reporter_name']}) should drop off or confirm item custody."
        )
        cur = conn.execute(
            """
            INSERT INTO recoveries
            (match_id, pickup_code, desk_location, handoff_instructions, status, created_at)
            VALUES (?, ?, ?, ?, 'READY_FOR_PICKUP', ?)
            """,
            (match["id"], code, desk, instructions, utc_now_iso()),
        )
        log_agent(
            conn,
            workflow_id,
            RecoveryCoordinatorAgent.name,
            "ISSUE_RECOVERY_PASS",
            f"Issued Pickup Code {code} at '{desk}' for Match #{match['id']}.",
            1.0,
        )
        NotificationAgent.notify(
            conn,
            workflow_id,
            lost_item["reporter_contact"],
            "Owner",
            f"Ownership Verified! Pickup Code: {code}",
            f"Your ownership of '{found_item['title']}' is verified. {instructions}",
            category="RECOVERY",
            related_match_id=match["id"],
        )
        NotificationAgent.notify(
            conn,
            workflow_id,
            found_item["reporter_contact"],
            "Finder",
            f"Owner Verified — Handoff Code {code}",
            f"Owner '{lost_item['reporter_name']}' passed verification for '{found_item['title']}'. "
            f"Handoff location: {desk}.",
            category="RECOVERY",
            related_match_id=match["id"],
        )
        return row_to_dict(
            conn.execute("SELECT * FROM recoveries WHERE id = ?", (cur.lastrowid,)).fetchone()
        )

    @staticmethod
    def complete_recovery(recovery_id: int, db_path: str = DB_PATH) -> Dict[str, Any]:
        workflow_id = f"wf-recover-{uuid.uuid4().hex[:8]}"
        with get_conn(db_path) as conn:
            rec = row_to_dict(
                conn.execute("SELECT * FROM recoveries WHERE id = ?", (recovery_id,)).fetchone()
            )
            if not rec:
                raise ValueError(f"Recovery {recovery_id} not found")
            now = utc_now_iso()
            conn.execute(
                "UPDATE recoveries SET status = 'COMPLETED', completed_at = ? WHERE id = ?",
                (now, recovery_id),
            )
            match = row_to_dict(
                conn.execute("SELECT * FROM matches WHERE id = ?", (rec["match_id"],)).fetchone()
            )
            conn.execute("UPDATE matches SET status = 'RECOVERED' WHERE id = ?", (match["id"],))
            conn.execute(
                "UPDATE items SET status = 'RECOVERED' WHERE id IN (?, ?)",
                (match["lost_item_id"], match["found_item_id"]),
            )
            log_agent(
                conn,
                workflow_id,
                RecoveryCoordinatorAgent.name,
                "COMPLETE_HANDOFF",
                f"Recovery #{recovery_id} (Code {rec['pickup_code']}) marked COMPLETED. Item returned to owner.",
                1.0,
            )
            return row_to_dict(
                conn.execute("SELECT * FROM recoveries WHERE id = ?", (recovery_id,)).fetchone()
            )


def run_intake_and_matching_workflow(item_id: int, db_path: str = DB_PATH) -> Dict[str, Any]:
    """Orchestrate VisionIntakeAgent -> DetectiveMatcherAgent -> NotificationAgent."""
    workflow_id = f"wf-intake-{uuid.uuid4().hex[:8]}"
    with get_conn(db_path) as conn:
        item = VisionIntakeAgent.process_item(conn, workflow_id, item_id)
        matches = DetectiveMatcherAgent.find_matches_for_item(conn, workflow_id, item)
        logs = rows_to_list(
            conn.execute(
                "SELECT * FROM agent_logs WHERE workflow_id = ? ORDER BY id ASC",
                (workflow_id,),
            ).fetchall()
        )
    return {"workflow_id": workflow_id, "item": item, "matches_created": matches, "agent_logs": logs}
