# Night Watch — Real-Time Fraud Rule Engine

Byte City AI Hackathon (RUET CSE Fest 2K27) — Mission 01.

## Tech Stack
- **Python 3.13** + **FastAPI** (single-worker `uvicorn`)
- **Rule Compiler**: Google Gemini (`gemini-2.5-flash` via `google-genai`) / Groq (`llama-3.3-70b-versatile`) with in-memory AST caching
- **AI Coding Assistants Used**: Antigravity

## Setup & Run
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Configure `.env`:
   ```env
   GEMINI_API_KEY=your_key_here
   # or GROQ_API_KEY=your_key_here
   ```
3. Run the server (single worker):
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
   ```
4. Verify health:
   ```bash
   curl http://localhost:8000/health
   ```
