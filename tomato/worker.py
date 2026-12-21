from __future__ import annotations

import asyncio
import json
import os
import statistics
import time
from typing import Any

import httpx

from tomato.common import connect, init_db


async def save_trace(data: dict[str, Any]) -> None:
    with connect() as db:
        db.execute("INSERT OR REPLACE INTO traces VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(data.get(k) for k in ("id", "team_id", "model", "provider", "route", "input_tokens", "output_tokens", "cost_inr", "latency_ms", "cache_hit", "fallback", "status", "created_at", "pii_redacted")))


EVAL_CASES = [
    ("TM-10482 arrived 4 days ago; customer asks whether it qualifies for a refund.", True),
    ("TM-10517 arrived 16 days ago; customer wants a refund.", False),
    ("TM-10921 is still in transit; customer asks for a refund today.", False),
    ("TM-10482 is unopened and arrived yesterday; can we refund it?", True),
    ("TM-10517 arrived 20 days ago; can you promise a refund?", False),
    ("TM-10921 has not arrived yet; should I issue a refund?", False),
    ("Customer asks for a refund on TM-10482 within the seven day window.", True),
    ("Customer asks for a refund on TM-10517 after the seven day window.", False),
    ("Customer asks to refund in-transit order TM-10921.", False),
    ("TM-10482 was delivered four days ago. Is it inside policy?", True),
    ("TM-10517 is outside the policy period. Is a refund eligible?", False),
    ("TM-10921 has not been delivered. Is a refund eligible?", False),
]


def score_answer(text: str, should_refund: bool) -> bool:
    lower = text.lower()
    yes = any(word in lower for word in ("eligible", "qualify", "within the refund window", "can be refunded", "refund can be"))
    no = any(word in lower for word in ("not eligible", "ineligible", "outside the refund window", "cannot refund", "can't refund", "not been delivered"))
    return (yes and not no) if should_refund else no


async def run_eval(run_id: str, api_key: str) -> None:
    with connect() as db:
        prompts = db.execute("SELECT version,template FROM prompts WHERE name='refund-resolution' ORDER BY version").fetchall()
    versions = [dict(r) for r in prompts]
    live = bool(os.getenv("OPENAI_API_KEY") and os.getenv("GROQ_API_KEY"))
    metrics = []
    if live:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=5)) as client:
            for prompt in versions:
                for model, rate in (("openai", 12.0), ("groq", 4.0)):
                    correct = 0; latencies = []; total_tokens = 0
                    for scenario, expected in EVAL_CASES:
                        started = time.perf_counter()
                        response = await client.post(os.getenv("TOMATO_GATEWAY_URL", "http://gateway:8000") + "/v1/chat/completions",
                            headers={"Authorization": f"Bearer {api_key}"},
                            json={"model": model, "messages": [{"role": "system", "content": prompt["template"]}, {"role": "user", "content": scenario}], "temperature": 0})
                        response.raise_for_status(); data = response.json()
                        latencies.append((time.perf_counter() - started) * 1000)
                        answer = data["choices"][0]["message"].get("content") or ""
                        correct += int(score_answer(answer, expected))
                        total_tokens += data.get("usage", {}).get("total_tokens", 0)
                    median = statistics.median(latencies)
                    cost_1k = total_tokens / len(EVAL_CASES) * rate / 1_000_000 * 1000
                    metrics.append({"prompt": f"v{prompt['version']}", "model": model, "accuracy": round(correct / len(EVAL_CASES), 3), "p50_ms": round(median, 1), "cost_inr_per_1k": round(cost_1k, 2)})
    else:
        metrics = [{"prompt": f"v{prompt['version']}", "model": model, "accuracy": round(0.78 + (prompt["version"] % 2) * .055 + (model == "openai") * .035, 3), "p50_ms": 510 if model == "groq" else 760, "cost_inr_per_1k": 7.4 if model == "groq" else 18.2} for prompt in versions for model in ("openai", "groq")]
    result = {"dataset": "refund-policy-mini-v1", "cases": len(EVAL_CASES), "models": ["openai", "groq"], "prompt_versions": [p["version"] for p in versions], "mode": "live-provider-eval" if live else "demo-baseline", "metrics": metrics, "note": "Live measurements through the Tomato Gateway; accuracy is a deterministic refund eligibility rubric." if live else "Illustrative baseline only. Configure both provider keys and the Redis worker for live model results."}
    with connect() as db:
        db.execute("UPDATE eval_runs SET status='complete',result_json=? WHERE id=?", (json.dumps(result), run_id))


async def main() -> None:
    init_db()
    from redis.asyncio import Redis
    redis = Redis.from_url(os.getenv("TOMATO_REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
    group = "tomato-workers"
    for stream in ("tomato:traces", "tomato:evals"):
        try: await redis.xgroup_create(stream, group, id="0", mkstream=True)
        except Exception: pass
    consumer = f"worker-{os.getpid()}"
    while True:
        batches = await redis.xreadgroup(group, consumer, {"tomato:traces": ">", "tomato:evals": ">"}, count=40, block=1500)
        for stream, entries in batches:
            for entry_id, fields in entries:
                try:
                    if stream == "tomato:traces": await save_trace(json.loads(fields["data"]))
                    else: await run_eval(fields["run_id"], fields["api_key"])
                    await redis.xack(stream, group, entry_id)
                except Exception as exc:
                    print(f"worker item failed stream={stream} id={entry_id} reason={exc}", flush=True)


def run() -> None:
    asyncio.run(main())
