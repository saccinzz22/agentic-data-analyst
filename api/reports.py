"""Expose aggregate release metrics after checking saved artifact digests."""

import hashlib
import json
from pathlib import Path
from statistics import mean, median

import numpy as np

from api.models import Evaluation

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def load():
    files = {}
    for name, digest in json.loads((HERE / "report_manifest.json").read_text()).items():
        content = (ROOT / name).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("Saved report integrity check failed")
        files[Path(name).name] = json.loads(content)
    current = {}
    examples = []
    questions = {k: q for k, _, q in files["holdout.json"]}
    for version in ("original", "enhanced"):
        record = files["study.json"]["study"][version]
        rows = record["rows"]
        if [r["id"] for r in rows] != list(questions) or sum(r["correct"] for r in rows) != record[
            "summary"
        ]["correct"]:
            raise ValueError("Incomplete report")
        elapsed = [r["latency_ms"] for r in rows]
        current[version] = dict(
            summary=record["summary"],
            difficulty=record["difficulty"],
            latency_ms={
                "mean": round(mean(elapsed), 2),
                "median": round(median(elapsed), 2),
                "p95": round(float(np.percentile(elapsed, 95)), 2),
            },
        )
        for r in rows:
            if (
                version == "enhanced" and (not r["correct"] or r["id"] in ("H13", "H25", "H28"))
            ) or (version == "original" and r["answered"] and not r["correct"]):
                examples.append(
                    dict(
                        version=version,
                        question=questions[r["id"]],
                        correct=r["correct"],
                        status=r["status"],
                        message=r["message"],
                    )
                )
    return Evaluation(current=current, historical=files["summary.json"], examples=examples)
