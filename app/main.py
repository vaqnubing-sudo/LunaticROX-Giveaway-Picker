
import asyncio
import os
import random
import re
import secrets
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware
from TikTokLive import TikTokLiveClient
from TikTokLive.events import ConnectEvent, CommentEvent


BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent

load_dotenv(PROJECT_DIR / ".env")

SESSION_SECRET = os.getenv("SESSION_SECRET")

if not SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET is missing from the .env file.")

app = FastAPI(title="LunaticROX Giveaway Picker")

@app.middleware("http")
async def prevent_html_caching(request: Request, call_next):
    response = await call_next(request)

    if "text/html" in response.headers.get("content-type", ""):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"

    return response
    
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="lunaticrox_session",
    max_age=60 * 60 * 24 * 7,
    same_site="lax",
    https_only=os.getenv("COOKIE_SECURE", "false").lower() == "true",
)

app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static"
)

# Each browser session has its own independent giveaway data.
sessions = {}


def get_session_data(request: Request):
    session_id = request.session.get("session_id")

    if not session_id:
        session_id = secrets.token_urlsafe(32)
        request.session["session_id"] = session_id

    if session_id not in sessions:
        sessions[session_id] = {
            "client": None,
            "participants": {},
            "winners": [],
            "keyword": "JOIN",
            "keywords": ["join"],
            "connected_username": None,
            "connection_task": None,
            "status": "Not connected",
            "lock": asyncio.Lock(),

            "overlay_token": secrets.token_urlsafe(32),
            "overlay_queue": [],
        }

    return sessions[session_id]


class ConnectRequest(BaseModel):
    live_url: str
    keyword: str = "JOIN"


class DrawRequest(BaseModel):
    amount: int = 1


def extract_username(url):
    parsed = urlparse(url.strip())

    if parsed.hostname not in (
        "www.tiktok.com",
        "tiktok.com",
        "m.tiktok.com"
    ):
        raise ValueError("Invalid TikTok URL.")

    match = re.match(r"^/@([A-Za-z0-9._]+)/live/?$", parsed.path)

    if not match:
        raise ValueError(
            "Use a TikTok LIVE URL, such as "
            "https://www.tiktok.com/@username/live"
        )

    return match.group(1)


@app.get("/")
async def home():
    return FileResponse(BASE_DIR / "static" / "index.html")

@app.get("/overlay")
async def overlay_page():
    return FileResponse(BASE_DIR / "static" / "overlay.html")

@app.get("/api/status")
async def get_status(request: Request):
    data = get_session_data(request)

    return {
        "status": data["status"],
        "username": data["connected_username"],
        "keyword": data["keyword"],
        "participant_count": len(data["participants"]),
        "participants": list(data["participants"].values()),
        "winner_count": len(data["winners"]),
        "winners": data["winners"],
    }


@app.post("/api/connect")
async def connect_live(request: Request, body: ConnectRequest):
    data = get_session_data(request)

    try:
        username = extract_username(body.live_url)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    new_keywords = [
        keyword.strip()
        for keyword in body.keyword.split(",")
        if keyword.strip()
    ]

    if not new_keywords:
        raise HTTPException(
            status_code=400,
            detail="At least one entry keyword is required."
        )

    new_keyword = ", ".join(new_keywords)

    async with data["lock"]:
        old_client = data["client"]

        if data["status"] in ("Connecting...", "Connected"):
            raise HTTPException(
                status_code=400,
                detail="Already connected. Disconnect first."
            )

        if old_client:
            try:
                await old_client.disconnect()
            except Exception:
                pass

        data["participants"].clear()
        data["winners"].clear()
        data["keyword"] = new_keyword
        data["keywords"] = [keyword.casefold() for keyword in new_keywords]
        data["connected_username"] = username
        data["status"] = "Connecting..."

        client = TikTokLiveClient(unique_id=username)
        data["client"] = client

        @client.on(ConnectEvent)
        async def on_connect(event: ConnectEvent):
            if data["client"] is client:
                data["status"] = "Connected"

        @client.on(CommentEvent)
        async def on_comment(event: CommentEvent):
            if data["client"] is not client:
                return

            message = event.comment or ""

          
            if message.strip().casefold() in data["keywords"]:
                unique_name = event.user.unique_id.casefold()

                if unique_name not in data["participants"]:
                    data["participants"][unique_name] = {
                        "username": event.user.unique_id,
                        "nickname": event.user.nickname,
                    }

        async def run_client():
            try:
                await client.start()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if data["client"] is client:
                    data["status"] = f"Connection error: {error}"

        data["connection_task"] = asyncio.create_task(run_client())

    return {
        "message": f"Connecting to @{username}",
        "keyword": new_keyword
    }


@app.post("/api/disconnect")
async def disconnect_live(request: Request):
    data = get_session_data(request)

    async with data["lock"]:
        client = data["client"]

        if client:
            try:
                await client.disconnect()
            except Exception as error:
                raise HTTPException(
                    status_code=500,
                    detail=f"Disconnection failed: {error}"
                )

        data["client"] = None
        data["connection_task"] = None
        data["connected_username"] = None
        data["status"] = "Not connected"

    return {"message": "Disconnected from TikTok LIVE."}


@app.post("/api/reset")
async def reset_giveaway(request: Request):
    data = get_session_data(request)

    data["participants"].clear()
    data["winners"].clear()

    return {"message": "Giveaway has been reset successfully."}


@app.post("/api/draw")
async def draw_winners(request: Request, body: DrawRequest):
    data = get_session_data(request)

    available = [
        participant
        for username, participant in data["participants"].items()
        if username not in {
            winner["username"].casefold()
            for winner in data["winners"]
        }
    ]

    if body.amount < 1:
        raise HTTPException(
            status_code=400,
            detail="Number of winners must be at least 1."
        )

    if not available:
        raise HTTPException(
            status_code=400,
            detail="No eligible participants remaining."
        )

    if body.amount > len(available):
        raise HTTPException(
            status_code=400,
            detail=f"Only {len(available)} eligible participants remain."
        )

    rng = random.SystemRandom()

    selected = []
    draw_results = []

    remaining = available.copy()

    for _ in range(body.amount):
        original = rng.choice(remaining)
        remaining.remove(original)

        outcome = rng.choice(["A", "B", "C", "D"])

        if outcome == "C" and remaining:
            actual_winner = rng.choice(remaining)
            remaining.remove(actual_winner)

            draw_results.append({
                "outcome": "C",
                "passed": original,
                "winner": actual_winner,
            })

            selected.append(actual_winner)

        else:
            draw_results.append({
                "outcome": outcome,
                "passed": None,
                "winner": original,
            })

            selected.append(original)

    data["winners"].extend(selected)

        data["overlay_queue"].append({
        "participants": [
            {
                "username": participant["username"],
                "nickname": participant["nickname"]
            }
            for participant in available
        ],
        "winners": selected,
        "draw_results": draw_results
    })

    return {
        "message": "Winner drawing completed!",
        "new_winners": selected,
        "eligible_participants": available,
        "draw_results": draw_results,
        "winner_count": len(data["winners"]),
    }

@app.get("/api/overlay-info")
async def get_overlay_info(request: Request):
    data = get_session_data(request)

    return {
        "overlay_token": data["overlay_token"]
    }

@app.get("/api/overlay-events")
async def get_overlay_events(token: str):
    data = next(
        (
            session
            for session in sessions.values()
            if secrets.compare_digest(
                token,
                session["overlay_token"]
            )
        ),
        None
    )

    if data is None:
        raise HTTPException(
            status_code=403,
            detail="Invalid overlay token."
        )

    events = data["overlay_queue"]
    data["overlay_queue"] = []

    return {
        "events": events
    }

@app.post("/api/remove-winner")
async def remove_winner(request: Request, body: dict):
    data = get_session_data(request)

    username = body.get("username", "").casefold()

    original_count = len(data["winners"])

    data["winners"] = [
        winner
        for winner in data["winners"]
        if winner["username"].casefold() != username
    ]

    if len(data["winners"]) == original_count:
        raise HTTPException(
            status_code=404,
            detail="Winner not found."
        )

    return {
        "message": "Winner removed successfully.",
        "winner_count": len(data["winners"]),
    }

@app.post("/api/test-participant")
async def add_test_participant(request: Request, body: dict):
    data = get_session_data(request)

    username = body.get("username", "").strip()
    nickname = body.get("nickname", username).strip()

    if not username:
        raise HTTPException(
            status_code=400,
            detail="Username is required."
        )

    username_key = username.casefold()

    if username_key in data["participants"]:
        raise HTTPException(
            status_code=400,
            detail="Participant already exists."
        )

    data["participants"][username_key] = {
        "username": username,
        "nickname": nickname,
    }

    return {
        "message": "Test participant added!",
        "participant_count": len(data["participants"])
    }
    
@app.on_event("shutdown")
async def shutdown():
    for data in sessions.values():
        client = data["client"]

        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
