"""Local-only FastAPI application. Run from the repository root with one worker."""

import json
import logging
from threading import Lock
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from analyst.agent.planning import list_tables
from analyst.database.connection import Reader
from api import gemini, models, reports
from api.service import Service

log = logging.getLogger("uvicorn.error")
app = FastAPI(title="Olist Analyst", version="1.0", description="Local, read-only Olist analysis.")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
init_lock = Lock()


def service():
    with init_lock:
        if not hasattr(app.state, "service"):
            app.state.service = Service(Reader())
        return app.state.service


@app.middleware("http")
async def record(request: Request, call_next):
    start = perf_counter()
    event = {
        "request_id": uuid4().hex,
        "method": request.method,
        "model": "none",
        "queries": 0,
        "retries": 0,
        "sql_ms": 0,
        "validation": "skipped",
        "stages": [],
        "usage": models.Usage().model_dump(),
    }
    request.state.event = event
    try:
        response = await call_next(request)
    except Exception as exc:
        event["exception_type"] = type(exc).__name__
        response = JSONResponse(
            {"detail": "Service unavailable. Check the local database and configuration."},
            status_code=503,
        )
    event.update(
        route=getattr(request.scope.get("route"), "path", "unknown"),
        http_status=response.status_code,
        total_ms=round((perf_counter() - start) * 1000, 2),
    )
    event.setdefault("status", "ok" if response.status_code < 400 else "error")
    log.info(json.dumps(event, separators=(",", ":")))
    response.headers["X-Request-ID"] = event["request_id"]
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, error: RequestValidationError):
    return JSONResponse(
        {"detail": "Invalid request. Check the question, session and chart options."},
        status_code=422,
    )


@app.get("/health")
def health(response: Response, request: Request) -> models.Health:
    request.state.event["stages"] = ["list_tables", "inspect_schema"]
    try:
        ready = bool(service().db.available_tables()) and bool(service().db.schema())
    except Exception:
        ready = False
    if not ready:
        response.status_code = 503
    return models.Health(status="ready" if ready else "unavailable", database=ready)


@app.get("/schema")
def schema(request: Request) -> models.Schema:
    request.state.event["stages"] = ["list_tables"]
    return models.Schema(tables=list_tables(service().db))


@app.get("/providers")
def providers() -> models.Providers:
    """Check local configuration only. Never call an inference service here."""
    return models.Providers(gemini=gemini.configuration())


@app.post("/analyse")
def analyse(body: models.Analyse, request: Request) -> models.Result:
    event = request.state.event
    result = service().analyse(body, event["request_id"])
    event.update(
        status=result.status,
        stages=result.trace,
        model=result.model,
        usage=result.usage.model_dump(),
        retries=result.retries,
        queries=result.queries,
        sql_ms=result.sql_ms,
        validation="failed"
        if "validation_failed" in result.trace or "evidence_failed" in result.trace
        else "passed"
        if result.queries
        else "skipped",
    )
    return result


@app.post("/session/reset")
def reset(body: models.Reset, request: Request) -> models.ResetResult:
    request.state.event["stages"] = ["reset_context"]
    service().reset(body.session_id)
    return models.ResetResult()


@app.get("/evaluation")
def evaluation(request: Request) -> models.Evaluation:
    request.state.event["stages"] = ["check_digests", "load_reports"]
    try:
        return reports.load()
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(503, "Verified evaluation unavailable.") from exc


@app.get("/overview")
def overview(request: Request) -> models.Overview:
    result = service().overview()
    request.state.event.update(
        model="deterministic",
        queries=result.query_count,
        sql_ms=result.sql_ms,
        validation="passed",
        stages=["list_tables", "inspect_schema", "query_components", "validate_claims"],
    )
    return result
