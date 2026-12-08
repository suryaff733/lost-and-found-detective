"""HTTP API and static web server for The Lost & Found Detective."""

import base64
import json
import mimetypes
import os
import re
import signal
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from agents import (
    DetectiveMatcherAgent,
    RecoveryCoordinatorAgent,
    VerificationAgent,
    run_intake_and_matching_workflow,
)
from db import DB_PATH, UPLOAD_DIR, get_conn, init_db, row_to_dict, rows_to_list, utc_now_iso
from intelligence import CAMPUS_ZONES
from seed import seed_database

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES", str(10 * 1024 * 1024)))


class ReuseThreadingHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server configured for clean container restarts."""

    allow_reuse_address = True
    daemon_threads = True


class PayloadTooLargeError(ValueError):
    """Raised when a request body exceeds MAX_BODY_BYTES."""


def _public_item(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Redact private_clues from public item payloads and expose image URL."""
    if not item:
        return None
    out = dict(item)
    has_clues = bool((out.get("private_clues") or "").strip())
    out.pop("private_clues", None)
    out["has_private_clues"] = has_clues
    img = out.get("image_path") or ""
    out["image_url"] = f"/uploads/{os.path.basename(img)}" if img and os.path.exists(img) else ""
    return out


def _save_base64_image(data_url: str, filename: str = "upload.png") -> str:
    """Decode a data URL or raw base64 string and save it to UPLOAD_DIR."""
    if not data_url:
        return ""
    header = ""
    b64_data = data_url
    if "," in data_url and data_url.startswith("data:"):
        header, b64_data = data_url.split(",", 1)

    ext = ".png"
    if "jpeg" in header or "jpg" in header or filename.lower().endswith((".jpg", ".jpeg")):
        ext = ".jpg"
    elif "webp" in header or filename.lower().endswith(".webp"):
        ext = ".webp"

    raw = base64.b64decode(b64_data)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    out_name = f"item_{uuid.uuid4().hex[:10]}{ext}"
    out_path = os.path.join(UPLOAD_DIR, out_name)
    with open(out_path, "wb") as f:
        f.write(raw)
    return out_path


class DetectiveHandler(BaseHTTPRequestHandler):
    """REST API + static file handler."""

    server_version = "LostFoundDetective/1.0"

    def log_message(self, format: str, *args) -> None:
        # Keep console output concise
        pass

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise PayloadTooLargeError(f"Request body exceeds {MAX_BODY_BYTES} bytes")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file(self, file_path: str) -> None:
        if not os.path.isfile(file_path):
            self._send_json({"error": "File not found"}, status=404)
            return
        ctype, _ = mimetypes.guess_type(file_path)
        ctype = ctype or "application/octet-stream"
        with open(file_path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            with get_conn(DB_PATH) as conn:
                conn.execute("SELECT 1").fetchone()
            self._send_json(
                {
                    "status": "ok",
                    "gemini_enabled": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
                    "zones": CAMPUS_ZONES,
                }
            )
            return

        if path == "/api/dashboard":
            with get_conn(DB_PATH) as conn:
                lost_count = conn.execute(
                    "SELECT COUNT(*) FROM items WHERE report_type='lost' AND status != 'RECOVERED'"
                ).fetchone()[0]
                found_count = conn.execute(
                    "SELECT COUNT(*) FROM items WHERE report_type='found' AND status != 'RECOVERED'"
                ).fetchone()[0]
                match_count = conn.execute(
                    "SELECT COUNT(*) FROM matches WHERE status != 'REJECTED'"
                ).fetchone()[0]
                recovered_count = conn.execute(
                    "SELECT COUNT(*) FROM recoveries WHERE status='COMPLETED'"
                ).fetchone()[0]
                verified_count = conn.execute(
                    "SELECT COUNT(*) FROM matches WHERE status IN ('VERIFIED', 'RECOVERED')"
                ).fetchone()[0]
                unread_alerts = conn.execute(
                    "SELECT COUNT(*) FROM notifications WHERE is_read = 0"
                ).fetchone()[0]
                admin_review_count = conn.execute(
                    "SELECT COUNT(*) FROM matches WHERE status = 'ADMIN_REVIEW'"
                ).fetchone()[0]
                hotspot_rows = rows_to_list(
                    conn.execute(
                        """
                        SELECT location_zone,
                               SUM(CASE WHEN report_type='lost' THEN 1 ELSE 0 END) AS lost_count,
                               SUM(CASE WHEN report_type='found' THEN 1 ELSE 0 END) AS found_count,
                               COUNT(*) AS total_count
                        FROM items
                        GROUP BY location_zone
                        ORDER BY total_count DESC
                        """
                    ).fetchall()
                )
                logs = rows_to_list(
                    conn.execute("SELECT * FROM agent_logs ORDER BY id DESC LIMIT 25").fetchall()
                )
            self._send_json(
                {
                    "stats": {
                        "active_lost": lost_count,
                        "active_found": found_count,
                        "matches_found": match_count,
                        "verified_or_recovered": verified_count,
                        "recovered_completed": recovered_count,
                        "unread_alerts": unread_alerts,
                        "admin_review_count": admin_review_count,
                    },
                    "hotspots": hotspot_rows,
                    "agent_logs": logs,
                    "zones": CAMPUS_ZONES,
                    "gemini_enabled": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
                }
            )
            return

        if path == "/api/items":
            report_type = qs.get("type", [""])[0]
            status_filter = qs.get("status", [""])[0]
            search = qs.get("q", [""])[0].strip().lower()
            query = "SELECT * FROM items WHERE 1=1"
            params = []
            if report_type in ("lost", "found"):
                query += " AND report_type = ?"
                params.append(report_type)
            if status_filter:
                query += " AND status = ?"
                params.append(status_filter)
            query += " ORDER BY id DESC"
            with get_conn(DB_PATH) as conn:
                items = rows_to_list(conn.execute(query, params).fetchall())
            if search:
                items = [
                    it
                    for it in items
                    if search in f"{it['title']} {it['description']} {it['brand']} {it['location_zone']} {it['category']}".lower()
                ]
            self._send_json({"items": [_public_item(it) for it in items]})
            return

        if path == "/api/matches":
            with get_conn(DB_PATH) as conn:
                matches = rows_to_list(
                    conn.execute("SELECT * FROM matches ORDER BY total_score DESC, id DESC").fetchall()
                )
                enriched = []
                for m in matches:
                    lost = _public_item(
                        row_to_dict(conn.execute("SELECT * FROM items WHERE id = ?", (m["lost_item_id"],)).fetchone())
                    )
                    found = _public_item(
                        row_to_dict(conn.execute("SELECT * FROM items WHERE id = ?", (m["found_item_id"],)).fetchone())
                    )
                    ver = row_to_dict(
                        conn.execute(
                            "SELECT id, verdict, score, reasoning FROM verifications WHERE match_id = ? ORDER BY id DESC LIMIT 1",
                            (m["id"],),
                        ).fetchone()
                    )
                    rec = row_to_dict(
                        conn.execute("SELECT * FROM recoveries WHERE match_id = ?", (m["id"],)).fetchone()
                    )
                    m["lost_item"] = lost
                    m["found_item"] = found
                    m["verification"] = ver
                    m["recovery"] = rec
                    enriched.append(m)
            self._send_json({"matches": enriched})
            return

        if path == "/api/notifications":
            with get_conn(DB_PATH) as conn:
                notes = rows_to_list(
                    conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT 50").fetchall()
                )
            self._send_json({"notifications": notes})
            return

        if path == "/api/agents/logs":
            with get_conn(DB_PATH) as conn:
                logs = rows_to_list(
                    conn.execute("SELECT * FROM agent_logs ORDER BY id DESC LIMIT 40").fetchall()
                )
            self._send_json({"logs": logs})
            return

        # Uploaded images
        if path.startswith("/uploads/"):
            fname = os.path.basename(path[len("/uploads/"):])
            self._serve_file(os.path.join(UPLOAD_DIR, fname))
            return

        # Static web assets
        rel = "index.html" if path == "/" else path.lstrip("/")
        safe_path = os.path.normpath(os.path.join(WEB_DIR, rel))
        if os.path.commonpath([WEB_DIR, safe_path]) != WEB_DIR:
            self._send_json({"error": "Forbidden"}, status=403)
            return
        if os.path.isfile(safe_path):
            self._serve_file(safe_path)
        else:
            self._serve_file(os.path.join(WEB_DIR, "index.html"))

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except PayloadTooLargeError as exc:
            self._send_json({"error": str(exc)}, status=413)
            return
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body"}, status=400)
            return

        if path == "/api/items":
            required = ["report_type", "title", "category", "description", "location_zone", "reporter_name", "reporter_contact"]
            missing = [k for k in required if not (body.get(k) or "").strip()]
            if missing:
                self._send_json({"error": f"Missing required fields: {', '.join(missing)}"}, status=400)
                return
            if body["report_type"] not in ("lost", "found"):
                self._send_json({"error": "report_type must be 'lost' or 'found'"}, status=400)
                return

            image_path = ""
            if body.get("image_base64"):
                image_path = _save_base64_image(body["image_base64"], body.get("image_filename", "upload.png"))

            event_time = (body.get("event_time") or "").strip() or utc_now_iso()
            with get_conn(DB_PATH) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO items
                    (report_type, title, category, description, brand, color, distinguishing_marks,
                     private_clues, location_zone, location_detail, event_time, reporter_name,
                     reporter_contact, image_path, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                    """,
                    (
                        body["report_type"],
                        body["title"].strip(),
                        body["category"].strip(),
                        body["description"].strip(),
                        (body.get("brand") or "").strip(),
                        (body.get("color") or "").strip(),
                        (body.get("distinguishing_marks") or "").strip(),
                        (body.get("private_clues") or "").strip(),
                        body["location_zone"].strip(),
                        (body.get("location_detail") or "").strip(),
                        event_time,
                        body["reporter_name"].strip(),
                        body["reporter_contact"].strip(),
                        image_path,
                        utc_now_iso(),
                    ),
                )
                item_id = cur.lastrowid

            wf_result = run_intake_and_matching_workflow(item_id, db_path=DB_PATH)
            wf_result["item"] = _public_item(wf_result["item"])
            self._send_json(wf_result, status=201)
            return

        m_start = re.fullmatch(r"/api/matches/(\d+)/verify/start", path)
        if m_start:
            match_id = int(m_start.group(1))
            try:
                ver = VerificationAgent.start_verification(match_id, db_path=DB_PATH)
                self._send_json(ver)
            except ValueError as e:
                self._send_json({"error": str(e)}, status=404)
            return

        m_submit = re.fullmatch(r"/api/matches/(\d+)/verify/submit", path)
        if m_submit:
            match_id = int(m_submit.group(1))
            answers = body.get("answers", [])
            try:
                res = VerificationAgent.submit_answers(match_id, answers, db_path=DB_PATH)
                self._send_json(res)
            except ValueError as e:
                self._send_json({"error": str(e)}, status=400)
            return

        m_admin = re.fullmatch(r"/api/matches/(\d+)/admin/(approve|dismiss)", path)
        if m_admin:
            match_id = int(m_admin.group(1))
            approve = m_admin.group(2) == "approve"
            try:
                match = DetectiveMatcherAgent.admin_decide(match_id, approve=approve, db_path=DB_PATH)
                self._send_json({"match": match})
            except ValueError as e:
                self._send_json({"error": str(e)}, status=404)
            return

        m_rec = re.fullmatch(r"/api/recoveries/(\d+)/complete", path)
        if m_rec:
            recovery_id = int(m_rec.group(1))
            try:
                rec = RecoveryCoordinatorAgent.complete_recovery(recovery_id, db_path=DB_PATH)
                self._send_json({"recovery": rec})
            except ValueError as e:
                self._send_json({"error": str(e)}, status=404)
            return

        if path == "/api/notifications/read":
            with get_conn(DB_PATH) as conn:
                conn.execute("UPDATE notifications SET is_read = 1")
            self._send_json({"ok": True})
            return

        if path == "/api/demo/reset":
            res = seed_database(DB_PATH, reset=True)
            self._send_json({"ok": True, **res})
            return

        self._send_json({"error": "Endpoint not found"}, status=404)


def run_server(host: str = "0.0.0.0", port: int = 8765) -> None:
    """Initialize DB, seed demo data if empty, and start the HTTP server."""
    init_db(DB_PATH)
    if os.environ.get("SEED_DEMO_DATA", "false").lower() in ("1", "true", "yes"):
        seed_database(DB_PATH, reset=False)
    server = ReuseThreadingHTTPServer((host, port), DetectiveHandler)

    def _shutdown_handler(signum, _frame) -> None:
        print(f"\nReceived signal {signum}, shutting down server...", flush=True)
        server.server_close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown_handler)
    print(f"The Lost & Found Detective running at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...", flush=True)
        server.server_close()


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8765"))
    run_server(host=host, port=port)
