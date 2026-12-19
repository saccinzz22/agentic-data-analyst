"""One-worker demo limits. Store daily event counts only, never request data."""

import asyncio
import logging
import os
from collections import Counter
from pathlib import Path
from time import monotonic

import httpx
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import JSONResponse

log = logging.getLogger("demo")
APP = "analyst"


class Limits:
    def __init__(self, app):
        self.app = app
        self.minute = -1
        self.hits = Counter()
        self.active = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "DELETE"):
            return await self.app(scope, receive, send)

        async def error(status, detail):
            await JSONResponse({"detail": detail}, status)(scope, receive, send)

        minute = int(monotonic() // 60)
        if self.minute != minute:
            self.hits.clear()
            self.minute = minute
        ip = (scope.get("client") or ("local",))[0]
        if self.hits[ip] >= 30 or sum(self.hits.values()) >= 120:
            return await error(429, "Usage limit reached. Retry in a minute.")
        self.hits[ip] += 1
        if self.active >= 4:
            return await error(503, "Busy. Try again shortly.")
        self.active += 1
        started = False

        async def forward(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"].append((b"cache-control", b"no-store"))
                log.info("request status=%s", message["status"])
            await send(message)

        try:
            async with asyncio.timeout(45):
                limit = (
                    1_000_000 if scope["path"] == "/upload" else 524288 if APP == "credit" else 8192
                )
                body = bytearray()
                while True:
                    event = await receive()
                    if event["type"] == "http.disconnect":
                        return
                    if len(body) + len(event["body"]) > limit:
                        return await error(413, "Request too large")
                    body.extend(event["body"])
                    if not event.get("more_body"):
                        break

                async def replay():
                    nonlocal body
                    if body is None:
                        return await receive()
                    chunk, body = body, None
                    return {"type": "http.request", "body": bytes(chunk), "more_body": False}

                await self.app(scope, replay, forward)
        except TimeoutError:
            if not started:
                await error(504, "Request timed out. Try a smaller request.")
        finally:
            self.active -= 1


def count(event: str):
    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY")
    if not (url and key):
        return
    try:
        httpx.post(
            f"{url.rstrip('/')}/rest/v1/rpc/{APP}_increment",
            json={"kind": event},
            headers={"apikey": key, "Authorization": "Bearer " + key},
            timeout=3,
        ).raise_for_status()
    except httpx.HTTPError:
        log.warning("Aggregate counter unavailable")


def configure(app):
    app.add_middleware(Limits)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.getenv(
            "ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
        ).split(","),
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )
    if Path("web/out/index.html").exists():
        app.mount("/", StaticFiles(directory="web/out", html=True), name="dashboard")
