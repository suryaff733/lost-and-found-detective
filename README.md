# The Lost & Found Detective

An AI-powered Campus & Event Lost & Found platform that connects lost-item reports with found-item submissions using **Image Intelligence**, **Multi-Signal Matching**, and a **Coordinated Multi-Agent Workflow**.

## Architecture

- **Multi-Agent Collaboration (`agents.py`)**:
  - `VisionIntakeAgent`: Extracts 64-bit perceptual dHash, RGB color histogram, dominant colors, and EXIF metadata (with optional `GEMINI_API_KEY` support for Gemini 2.5 Flash multimodal vision).
  - `DetectiveMatcherAgent`: Autonomously cross-references Lost and Found pools using weighted visual, semantic/text, spatial zone-graph, and temporal plausibility scores.
  - `NotificationAgent`: Dispatches real-time in-app alerts to both owners and finders.
  - `VerificationAgent`: Generates non-leading ownership verification questions from private finder clues and evaluates claimant responses.
  - `RecoveryCoordinatorAgent`: Assigns the nearest campus Lost & Found desk, issues a unique `LFD-XXXX` pickup code, and tracks recovery completion.
- **Image & Matching Engine (`intelligence.py`)**: Powered by Pillow + NumPy.
- **Persistence (`db.py`)**: SQLite database (`data/lost_and_found.db`) with pre-seeded demo items (`seed.py`).
- **Web Server & UI (`server.py`, `web/`)**: Python `ThreadingHTTPServer` + zero-build modern HTML/CSS/ES6 frontend.

## Quick Start

```bash
cd /Users/surya/.gemini/antigravity/scratch/lost-and-found-detective
python3 server.py
```

Then open `http://127.0.0.1:8765` in your browser.

Optional: export `GEMINI_API_KEY="your-key"` before starting `server.py` to enable Gemini 2.5 Flash Vision enrichment alongside local visual hashing.

## Running Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Deployment

### Environment Variables

See `.env.example` for all supported configuration variables:

- `HOST` (default `0.0.0.0`) and `PORT` (default `8765`)
- `DATA_DIR` (default `./data`), or override `DB_PATH` and `UPLOAD_DIR` individually
- `SEED_DEMO_DATA` (default `true`; set `false` for a clean production database)
- `MAX_BODY_BYTES` (default `10485760`, 10 MB)
- `GEMINI_API_KEY` (optional, enables Gemini 2.5 Flash multimodal vision)

### Docker

```bash
docker build -t lost-and-found-detective .
docker run -d \
  -p 8765:8765 \
  -v lost_found_data:/app/data \
  -e SEED_DEMO_DATA=false \
  lost-and-found-detective
```

The container exposes port `8765` and includes a `HEALTHCHECK` against `/api/health`.

### PaaS (Render / Railway / Fly.io / Cloud Run)

- Start command (also defined in `Procfile`): `python server.py`
- Health check endpoint: `GET /api/health`
- Mount a persistent disk/volume and point `DATA_DIR` to the mount path so SQLite (`lost_and_found.db`) and uploaded images persist across deploys.
