
import asyncio
import random
import re
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from TikTokLive import TikTokLiveClient
from TikTokLive.events import ConnectEvent, CommentEvent

app = FastAPI(title="LunaticROX Giveaway Picker")

BASE_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

client = None
participants = {}
winners = []
keyword = "JOIN"
connected_username = None
connection_task = None
status = "Not connected"


class ConnectRequest(BaseModel):
    live_url: str
    keyword: str = "JOIN"


class DrawRequest(BaseModel):
    amount: int = 1


def extract_username(url):
    parsed = urlparse(url.strip())

    if parsed.hostname not in ("www.tiktok.com", "tiktok.com", "m.tiktok.com"):
        raise ValueError("Invalid TikTok URL.")

    match = re.match(r"^/@([A-Za-z0-9._]+)/live/?$", parsed.path)

    if not match:
        raise ValueError("Use a TikTok LIVE URL, such as https://www.tiktok.com/@username/live")

    return match.group(1)


@app.get("/")
async def home():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/status")
async def get_status():
    return {
        "status": status,
        "username": connected_username,
        "keyword": keyword,
        "participant_count": len(participants),
        "participants": list(participants.values()),
        "winner_count": len(winners),
        "winners": winners,
    }


@app.post("/api/connect")
async def connect_live(request: ConnectRequest):
    global client, keyword, connected_username, connection_task, status

    if client and client.connected:
        raise HTTPException(status_code=400, detail="Already connected. Stop the current connection first.")

    try:
        username = extract_username(request.live_url)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    keyword = request.keyword.strip()

    if not keyword:
        raise HTTPException(status_code=400, detail="Entry keyword cannot be empty.")

    participants.clear()
    winners.clear()
    connected_username = username
    status = "Connecting..."

    client = TikTokLiveClient(unique_id=username)

    @client.on(ConnectEvent)
    async def on_connect(event: ConnectEvent):
        global status
        status = "Connected"

    @client.on(CommentEvent)
    async def on_comment(event: CommentEvent):
        message = event.comment or ""

        if message.strip() == keyword:
            unique_name = event.user.unique_id.casefold()

            if unique_name not in participants:
                participants[unique_name] = {
                    "username": event.user.unique_id,
                    "nickname": event.user.nickname,
                }

    async def run_client():
        global status
        try:
            await client.start()
        except Exception as error:
            status = f"Connection error: {error}"

    connection_task = asyncio.create_task(run_client())

    return {"message": f"Connecting to @{username}", "keyword": keyword}

@app.post("/api/disconnect")
async def disconnect_live():
    global client, connection_task, connected_username, status

    if client:
        await client.disconnect()

    client = None
    connection_task = None
    connected_username = None
    status = "Not connected"

    return {"message": "Disconnected from TikTok LIVE."}
    
@app.post("/api/reset")
async def reset_giveaway():
    participants.clear()
    winners.clear()

    return {"message": "Giveaway has been reset successfully."}
    
@app.post("/api/draw")
async def draw_winners(request: DrawRequest):
    available = [
        participant
        for username, participant in participants.items()
        if username not in {
            winner["username"].casefold() for winner in winners
        }
    ]

    if request.amount < 1:
        raise HTTPException(status_code=400, detail="Number of winners must be at least 1.")

    if not available:
        raise HTTPException(status_code=400, detail="No eligible participants remaining.")

    if request.amount > len(available):
        raise HTTPException(
            status_code=400,
            detail=f"Only {len(available)} eligible participants remain."
        )

    selected = random.SystemRandom().sample(available, request.amount)
    winners.extend(selected)

    return {
        "message": "Winner drawing completed!",
        "new_winners": selected,
        "winner_count": len(winners),
    }


@app.on_event("shutdown")
async def shutdown():
    if client:
        await client.disconnect()
