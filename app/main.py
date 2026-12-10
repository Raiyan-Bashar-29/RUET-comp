"""Night Watch HTTP service: GET /health, POST /decide. Run as ONE process (state is in memory)."""
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .night import Night
from .validate import Invalid, validate_accounts, validate_shape

app = FastAPI()
NIGHTS = {}


@app.get("/health")
async def health():
    return {"status": "ok"}


def err(status, code):
    return JSONResponse(status_code=status, content={"error": code})


def _no_constants(name):
    raise ValueError(f"{name} is not valid JSON")  # Python accepts NaN/Infinity; JSON does not


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw, parse_constant=_no_constants)
    except (ValueError, UnicodeDecodeError):
        return err(400, "MALFORMED_JSON")
    try:
        validate_shape(ev)
        night = NIGHTS.get(ev["session_id"])
        if ev["type"] == "SESSION_START":
            if night is None:
                night = Night(ev)
                NIGHTS[ev["session_id"]] = night
        elif night is None:
            raise Invalid("UNKNOWN_SESSION")
        validate_accounts(ev, night.accounts)
    except Invalid as e:
        return err(400, e.code)
    status, body = await night.submit(ev)
    return JSONResponse(status_code=status, content=body)
