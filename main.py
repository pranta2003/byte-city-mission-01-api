import json
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from engine import process_event
from validation import ValidationError, validate_event

load_dotenv()

app = FastAPI(title="Night Watch Fraud Rule Engine")


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    try:
        raw_bytes = await request.body()
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if not isinstance(data, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    try:
        validate_event(data)
        status, body = await process_event(data)
        return JSONResponse(status_code=status, content=body)
    except ValidationError as ve:
        return JSONResponse(status_code=ve.status, content={"error": ve.code})
