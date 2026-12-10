# Night Watch — Real-Time Fraud Rule Engine

Byte City AI Hackathon (RUET CSE Fest 2K27) — Mission 01.

## Architecture Overview
- **Single-Worker FastAPI Service** (`main.py`, `validation.py`): Exposes `GET /health` and `POST /decide` with strict schema validation (`400 MALFORMED_JSON`, `UNKNOWN_TYPE`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) and idempotency/sequence checks (`409 PAYLOAD_MISMATCH`, `STALE_SEQ`).
- **LLM-to-AST Rule Compiler** (`compiler.py`): Compiles natural-English rules into a strict JSON AST with in-memory caching, single-flight deduplication (`_INFLIGHT`), AST fact-name normalization, and a multi-provider fallback chain (Groq + Google Gemini) within the 8-second request budget.
- **Deterministic Evaluator & Feature Engine** (`features.py`): Computes all 8 built-in facts and all `f.*` Keyword Table §2 features over session history using Dhaka (`UTC+06:00`) calendar/hour boundaries and strict JSON typing.
- **Per-Session OOO Buffer & Ledger** (`engine.py`): Isolated `SessionState` per `session_id` with `asyncio.Condition` out-of-order sequencing (`gap_timeout_ms`), 7-step money pipeline, `HOLD` capacity tracking, `ANALYST_VERDICT` settlement, `FREEZE` actions, and 48-hour memory safety (evicting oldest completed sessions beyond 300).

## Tech Stack
- **Language & Framework**: Python 3.13, FastAPI, Uvicorn (single-worker)
- **HTTP & Config**: `httpx`, `python-dotenv`
- **LLM Providers**: Groq API (`openai/gpt-oss-120b`, `openai/gpt-oss-20b`), Google Gemini API (`google-genai`)
- **Hosting**: Render (HTTPS, single-worker `uvicorn`)

## AI Coding Assistants & Models Used
- **Antigravity** (coding assistant)
- **Google Gemini** (`gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-3.5-flash-lite` via Google AI Studio / `google-genai`)
- **Groq** (`openai/gpt-oss-120b`, `openai/gpt-oss-20b`)
- **Claude** (assisted with architecture/review)

## Setup & Run Instructions
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Configure `.env`:
   ```env
   GEMINI_API_KEY=your_gemini_api_key
   GROQ_API_KEY=your_groq_api_key
   ```
3. Run the server (strictly 1 worker for in-memory session state):
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
   ```
4. Verify health:
   ```bash
   curl http://localhost:8000/health
   ```
