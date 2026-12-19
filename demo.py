"""Public CSV service, independent from the original local PostgreSQL lab."""

import asyncio
import csv
import io
import json
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

import pandas as pd
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from service_limits import configure, count
from workspace.agent import analyse
from workspace.sample import SAMPLES, sample
from workspace.tools import Plan, profile, rows

TTL = 900
sessions = {}
pool = threading.Lock()
slots = threading.BoundedSemaphore(2)


def sweep():
    with pool:
        for token in list(sessions):
            if sessions[token]["expiry"] <= time.monotonic():
                sessions.pop(token)


@asynccontextmanager
async def lifespan(app):
    async def expire():
        while True:
            await asyncio.sleep(30)
            sweep()

    task = asyncio.create_task(expire())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    sessions.clear()


app = FastAPI(lifespan=lifespan, title="Pivot · Session-scoped CSV analysis")


@app.exception_handler(RequestValidationError)
async def invalid(request, error):
    return JSONResponse({"detail": "Check your dataset or question (3–300 characters)."}, 422)


def parse_csv(data):
    try:
        if b"\x00" in data:
            raise ValueError
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        header = [s.strip() for s in next(reader)]
        if (
            not 1 <= len(header) <= 30
            or len(set(k.casefold() for k in header)) != len(header)
            or any(not re.fullmatch(r"[\w][\w .%()/+-]{0,47}", s) for s in header)
        ):
            raise ValueError
        n = 0
        for row in reader:
            if not row:
                continue
            n += 1
            if (
                len(row) != len(header)
                or n > 5000
                or n * len(header) > 50000
                or any(len(c) > 256 for c in row)
            ):
                raise ValueError
        if not n:
            raise ValueError
        df = pd.read_csv(io.BytesIO(data), names=header, header=0, encoding="utf-8-sig")
        nums = df.select_dtypes(include="number")
        if (nums.astype(float).abs() > 1e12).any().any() or df.memory_usage(
            deep=True
        ).sum() > 3_000_000:
            raise ValueError
        return df
    except (StopIteration, ValueError, csv.Error, OverflowError) as exc:
        raise HTTPException(
            422,
            "Use a rectangular UTF-8 CSV with unique short headers, up to 5,000 rows, 30 columns and 50,000 cells.",
        ) from exc


def summary(s):
    df = s["df"]
    return {
        "name": s["name"],
        "size": len(df),
        "schema": profile(df),
        "preview": rows(df.head(8)),
        "questions": SAMPLES.get(
            s["name"],
            ["Identify columns with missing values", "Show summary statistics", "Count rows"],
        ),
        "expires_in": max(0, int(s["expiry"] - time.monotonic())),
    }


def create(df, name, tasks):
    sweep()
    token = secrets.token_urlsafe(32)
    s = {
        "df": df,
        "name": name,
        "expiry": time.monotonic() + TTL,
        "previous": None,
        "lock": threading.Lock(),
    }
    with pool:
        if len(sessions) >= 40:
            raise HTTPException(503, "Workspace at capacity. Retry later.")
        sessions[token] = s
    tasks.add_task(count, "upload" if name == "Your CSV" else "sample")
    return {**summary(s), "token": token}


def get(auth):
    sweep()
    with pool:
        session = sessions.get(auth[7:]) if auth.startswith("Bearer ") else None
    if session is None:
        raise HTTPException(401, "Session expired. Select a dataset again.")
    return session


class Choice(BaseModel):
    name: Literal["sales", "transactions", "customers"]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=3, max_length=300)
    cloud: bool = False


@app.get("/health")
def health():
    return {
        "ready": True,
        "planner_model": "gemini-3.1-flash-lite",
        "gemini": bool(os.getenv("GEMINI_API_KEY") and os.getenv("GEMINI_FREE_ONLY") == "1"),
    }


@app.get("/datasets")
@app.get("/sample-datasets")
def datasets():
    return SAMPLES


@app.get("/metrics")
def metrics():
    return json.loads(Path("web/app/metrics.json").read_text())


@app.post("/sample")
def choose(data: Choice, tasks: BackgroundTasks):
    return create(sample(data.name), data.name, tasks)


@app.post("/upload")
async def upload(request: Request, tasks: BackgroundTasks):
    if request.headers.get("content-type", "").split(";")[0] != "text/csv":
        raise HTTPException(415, "Only CSV files are accepted.")
    df = await asyncio.to_thread(parse_csv, await request.body())
    return create(df, "Your CSV", tasks)


@app.get("/dataset-summary")
def dataset_summary(authorization: str = Header("")):
    return summary(get(authorization))


@app.delete("/session")
def reset(authorization: str = Header("")):
    get(authorization)
    with pool:
        sessions.pop(authorization[7:], None)
    return {"cleared": True}


@app.post("/chat")
def chat(data: Question, tasks: BackgroundTasks, authorization: str = Header("")):
    s = get(authorization)
    if not slots.acquire(timeout=1):
        raise HTTPException(503, "Analyst busy. Retry shortly.")
    try:
        if not s["lock"].acquire(blocking=False):
            raise HTTPException(409, "Wait for the current analysis.")
        try:
            started = time.monotonic()
            result = analyse(s["df"], data.question, s["previous"], data.cloud)
            if time.monotonic() - started > 12:
                raise HTTPException(504, "Analysis took too long.")
            if result["status"] == "ok":
                s["previous"] = Plan(**result["plan"])
            tasks.add_task(count, "query" if result["status"] == "ok" else "clarify")
            return {**result, "elapsed_ms": round((time.monotonic() - started) * 1000, 2)}
        finally:
            s["lock"].release()
    finally:
        slots.release()


configure(app)
