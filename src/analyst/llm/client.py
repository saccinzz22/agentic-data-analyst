"""One JSON completion with bounded transport retries. No SQL feedback channel."""

import json
import os
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import BaseModel, Field, ValidationError


class Generation(BaseModel):
    sql: str = Field(min_length=1, max_length=8000)
    purpose: str
    expected_columns: list[str]
    assumptions: list[str]
    additional_queries_required: bool


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    missing_usage: int = 0
    latency_ms: float = 0.0
    estimated_usd: float = 0.0


class ModelError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ModelError("Provider redirect rejected")


class Client:
    output_limit = 512

    def __init__(self, *, free_provider: str | None = None):
        self.provider = os.getenv("LLM_PROVIDER", "ollama")
        self.model = os.getenv("LLM_MODEL", "llama3:latest")
        self.base = os.getenv("LLM_URL", "http://127.0.0.1:11435").rstrip("/")
        self.timeout = int(os.getenv("LLM_TIMEOUT_SECONDS", "180"))
        self.max_calls = int(os.getenv("MAX_LLM_CALLS", "2"))
        self.call_limit = int(os.getenv("BENCHMARK_MAX_CALLS", "36"))
        self.cap = float(os.getenv("BENCHMARK_MAX_USD", "0"))
        self.calls = 0
        self.reserved = 0.0
        self.free_provider = free_provider
        self.local = self.provider == "ollama" and not free_provider
        self.next_request = 0.0
        self.input_rate = self.output_rate = 0.0
        if not 1 <= self.max_calls <= 3 or not 1 <= self.timeout <= 300 or not 0 <= self.cap <= 100:
            raise ValueError("Invalid budget or timeout")
        if free_provider:
            # The billing tier belongs to the account and cannot be inferred from a key.
            if self.cap != 0:
                raise ValueError("Free presets require BENCHMARK_MAX_USD=0")
            self.provider = free_provider
            self.output_limit = 2048
            if free_provider == "groq":
                self.base = "https://api.groq.com/openai/v1"
                self.model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
                if self.model not in ("openai/gpt-oss-120b", "openai/gpt-oss-20b"):
                    raise ValueError("Unsupported Groq GPT-OSS model")
            elif free_provider == "gemini":
                self.base = "https://generativelanguage.googleapis.com/v1beta/openai"
                self.model = "gemini-3.8-flash"
            else:
                raise ValueError("Unknown free provider")
        elif self.local:
            if self.base not in (
                "http://127.0.0.1:11435",
                "http://127.0.0.1:11434",
                "http://localhost:11434",
            ):
                raise ValueError("Ollama must be local")
        elif self.provider == "openai":
            if urlsplit(self.base).scheme != "https":
                raise ValueError("Configure an HTTPS OpenAI-compatible /v1 base URL")
            self.input_rate = float(os.getenv("INPUT_USD_PER_MILLION") or "0")
            self.output_rate = float(os.getenv("OUTPUT_USD_PER_MILLION") or "0")
            if not (0 < self.input_rate < 1000 and 0 < self.output_rate < 1000):
                raise ValueError("Set current positive token prices for this model.")
        else:
            raise ValueError("Unknown LLM_PROVIDER")

    def cost(self, inputs, outputs):
        return (inputs * self.input_rate + outputs * self.output_rate) / 1_000_000

    def reserve_per_call(self, system, question):
        # Conservative byte-based allowance for plain text plus chat framing.
        return self.cost(len((system + question).encode()) + 512, self.output_limit)

    def _request(self, system, question):
        body = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.local:
            endpoint = "/api/chat"
            body.update(
                format="json",
                options={
                    "temperature": 0,
                    "num_gpu": 0,
                    "num_ctx": 4096,
                    "num_predict": self.output_limit,
                    "seed": 42,
                },
            )
        else:
            variable = self.provider.upper() + "_API_KEY"
            key = os.getenv(variable)
            if not key:
                raise ModelError(f"Configure {variable} in .env")
            headers["Authorization"] = "Bearer " + key
            endpoint = "/chat/completions"
            body.update(
                temperature=0,
                response_format={"type": "json_object"},
                max_completion_tokens=self.output_limit,
            )
            if self.free_provider:
                schema = Generation.model_json_schema()
                schema["additionalProperties"] = False
                # Keep string length checks in Pydantic for schema dialect portability.
                schema["properties"]["sql"] = {"type": "string"}
                body.update(
                    response_format={
                        "type": "json_schema",
                        "json_schema": {"name": "sql_generation", "strict": True, "schema": schema},
                    },
                    reasoning_effort="medium",
                )
                if self.provider == "groq":
                    body["include_reasoning"] = False
                else:
                    body.pop("temperature")
                    body["max_tokens"] = body.pop("max_completion_tokens")
                # Start with conservative spacing for the token-per-minute quota.
                delay = self.next_request - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self.next_request = time.monotonic() + 31
        request = Request(self.base + endpoint, data=json.dumps(body).encode(), headers=headers)
        with build_opener(NoRedirect).open(request, timeout=self.timeout) as response:
            return json.loads(response.read(1_000_000))

    def generate(
        self, system: str, question: str, usage: Usage, *, remaining: int | None = None
    ) -> Generation:
        attempts = self.max_calls if remaining is None else min(self.max_calls, remaining)
        started = time.perf_counter()
        try:
            for attempt in range(attempts):
                reserve = self.reserve_per_call(system, question)
                if self.calls >= self.call_limit or self.reserved + reserve > self.cap:
                    raise ModelError("Call or cost limit reached")
                self.calls += 1
                usage.calls += 1
                self.reserved += reserve
                usage.missing_usage += 1
                try:
                    data = self._request(system, question)
                except (HTTPError, URLError, TimeoutError, ConnectionError) as exc:
                    code = getattr(exc, "code", None)
                    if code not in (None, 408, 429, 500, 502, 503, 504) or attempt + 1 >= attempts:
                        raise ModelError(
                            f"Provider request failed ({code or 'connection'})"
                        ) from None
                    delay = 2**attempt
                    if code == 429:
                        retry = (getattr(exc, "headers", None) or {}).get("Retry-After", "")
                        if retry.isdigit():
                            if int(retry) > 120:
                                raise ModelError("Rate limit exceeds retry window") from None
                            delay = max(delay, int(retry))
                    time.sleep(delay)
                    continue
                if self.local:
                    inputs, outputs = data.get("prompt_eval_count"), data.get("eval_count")
                    content = data["message"]["content"]
                else:
                    counts = data.get("usage") or {}
                    inputs, outputs = counts.get("prompt_tokens"), counts.get("completion_tokens")
                    content = data["choices"][0]["message"]["content"]
                if isinstance(inputs, int) and isinstance(outputs, int):
                    usage.input_tokens += inputs
                    usage.output_tokens += outputs
                    usage.missing_usage -= 1
                    usage.estimated_usd += self.cost(inputs, outputs)
                return Generation.model_validate_json(content)
            raise ModelError("No attempts left")
        except (ValidationError, KeyError, IndexError, TypeError, json.JSONDecodeError):
            raise ModelError("Invalid structured response") from None
        finally:
            usage.latency_ms = round((time.perf_counter() - started) * 1000, 2)
