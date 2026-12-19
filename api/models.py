"""Typed HTTP surface. Internal graph state and prompt content stay private."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from analyst.analysis.charts import ChartSpec

Session = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
Value = str | int | float | None


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Analyse(Input):
    question: str = Field(min_length=2, max_length=1500)
    session_id: Session | None = None
    chart_preference: (
        Literal["auto", "none", "line", "bar", "histogram", "table", "donut", "scatter"] | None
    ) = "auto"
    mode: Literal["verified", "audit", "gemini"] = "verified"

    @field_validator("question")
    @classmethod
    def natural_language(cls, q):
        if re.search(r"(?i)^\s*(?:select\b|with\s+\w+\s+as\s*\()|[\x00-\x08\x0b-\x1f]", q):
            raise ValueError("Use a business question.")
        return q


class Reset(Input):
    session_id: Session


class ResetResult(BaseModel):
    status: Literal["reset"] = "reset"


class Health(BaseModel):
    status: Literal["ready", "unavailable"]
    database: bool


class Schema(BaseModel):
    tables: dict[str, str]


class Providers(BaseModel):
    gemini: Literal["configured", "missing_key", "invalid_config"]


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_usd: float = 0
    missing_usage: int = 0


class Grid(BaseModel):
    columns: list[str]
    rows: list[list[Value]]


class Evidence(BaseModel):
    sql: str
    components: Grid
    formula: str
    sources: list[list[int]]
    claims: list[dict]
    duration_ms: float


class Result(BaseModel):
    request_id: str
    session_id: str
    status: str
    answer: str
    insights: list[str]
    evidence: list[Evidence]
    sql: list[str]
    source_tables: list[str]
    assumptions: list[str]
    limitations: list[str]
    chart: ChartSpec | None
    results: Grid | None
    trace: list[str]
    checks: list[str]
    latency_ms: float
    model: str
    usage: Usage
    retries: int
    queries: int
    sql_ms: float


class Overview(BaseModel):
    metrics: dict[str, float | int]
    monthly: Grid
    categories: Grid
    query_count: int
    sql_ms: float
    sql: list[str]


class Evaluation(BaseModel):
    current: dict
    historical: dict
    examples: list[dict]
