from __future__ import annotations

import json
import os
import secrets
import time
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from tomato.common import connect, init_db, json_response, key_digest

app = FastAPI(title="Tomato Control Plane", version="0.1.0")
TEST_HOOKS = os.getenv("TOMATO_ENABLE_TEST_HOOKS", "false").lower() in {"1", "true", "yes"}
PROVIDER_NAMES = ["openai", "groq", "demo"]


@app.on_event("startup")
async def startup() -> None:
    init_db()


class TeamCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    rpm: int = Field(default=60, ge=1, le=10000)
    budget_inr: float = Field(default=5000, ge=0)
    monthly_tokens_budget: int = Field(default=5_000_000, ge=1)
    blocked_topics: list[str] = Field(default_factory=list)
    policy: str = "balanced"


class EvalTeam(BaseModel):
    rpm: int | None = Field(default=None, ge=1, le=10000)
    budget_inr: float | None = Field(default=None, ge=0)
    blocked_topics: list[str] | None = None


class PromptCreate(BaseModel):
    name: str
    template: str


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "control-plane"}


@app.get("/api/eval/providers")
async def providers() -> dict[str, list[str]]:
    if not TEST_HOOKS:
        raise HTTPException(404, "test hooks are disabled")
    return {"providers": PROVIDER_NAMES}


@app.post("/api/eval/team")
async def create_eval_team(payload: EvalTeam | None = None) -> dict[str, str]:
    if not TEST_HOOKS:
        raise HTTPException(404, "test hooks are disabled")
    data = payload or EvalTeam()
    created = await _create_team("Evaluation team", data.rpm or 60, data.budget_inr if data.budget_inr is not None else 5000, data.blocked_topics or [], "balanced", "evaluation key")
    return {"api_key": created["api_key"]}


async def _create_team(name: str, rpm: int, budget: float, blocked: list[str], policy: str, label: str) -> dict[str, str]:
    team_id = "team-" + uuid.uuid4().hex[:10]
    api_key = "tomato_" + secrets.token_urlsafe(28)
    with connect() as db:
        db.execute("INSERT INTO teams(id,name,rpm,budget_inr,blocked_topics,policy,created_at) VALUES(?,?,?,?,?,?,?)", (team_id, name, rpm, budget, json_response(blocked), policy, time.time()))
        db.execute("INSERT INTO api_keys VALUES(?,?,?,?,?)", (key_digest(api_key), team_id, label, 1, time.time()))
    return {"team_id": team_id, "api_key": api_key}


@app.post("/api/teams")
async def create_team(payload: TeamCreate) -> dict[str, Any]:
    if payload.policy not in {"balanced", "cheapest", "fastest", "quality"}:
        raise HTTPException(422, "policy must be cheapest, fastest, quality, or balanced")
    created = await _create_team(payload.name, payload.rpm, payload.budget_inr, payload.blocked_topics, payload.policy, "default")
    with connect() as db:
        db.execute("UPDATE teams SET monthly_tokens_budget=? WHERE id=?", (payload.monthly_tokens_budget, created["team_id"]))
    return created


@app.get("/api/teams")
async def teams() -> dict[str, Any]:
    with connect() as db:
        rows = db.execute("SELECT id,name,rpm,budget_inr,spent_inr,monthly_tokens,monthly_tokens_budget,policy,blocked_topics,created_at FROM teams ORDER BY created_at DESC").fetchall()
        counts = {r["team_id"]: r["n"] for r in db.execute("SELECT team_id,COUNT(*) n FROM api_keys WHERE active=1 GROUP BY team_id")}
    return {"teams": [{**dict(r), "key_count": counts.get(r["id"], 0), "blocked_topics": json.loads(r["blocked_topics"])} for r in rows]}


@app.patch("/api/teams/{team_id}")
async def update_team(team_id: str, payload: dict[str, Any]) -> dict[str, str]:
    allowed = {"rpm", "budget_inr", "monthly_tokens_budget", "policy", "blocked_topics"}
    updates = {k: v for k, v in payload.items() if k in allowed}
    if "blocked_topics" in updates: updates["blocked_topics"] = json_response(updates["blocked_topics"])
    if "policy" in updates and updates["policy"] not in {"balanced", "cheapest", "fastest", "quality"}: raise HTTPException(422, "invalid policy")
    if not updates: raise HTTPException(400, "no editable fields supplied")
    with connect() as db:
        if not db.execute("SELECT 1 FROM teams WHERE id=?", (team_id,)).fetchone(): raise HTTPException(404, "team not found")
        db.execute("UPDATE teams SET " + ",".join(f"{k}=?" for k in updates) + " WHERE id=?", (*updates.values(), team_id))
    return {"status": "updated"}


@app.post("/api/teams/{team_id}/keys")
async def rotate_key(team_id: str) -> dict[str, str]:
    api_key = "tomato_" + secrets.token_urlsafe(28)
    with connect() as db:
        if not db.execute("SELECT 1 FROM teams WHERE id=?", (team_id,)).fetchone(): raise HTTPException(404, "team not found")
        db.execute("UPDATE api_keys SET active=0 WHERE team_id=?", (team_id,))
        db.execute("INSERT INTO api_keys VALUES(?,?,?,?,?)", (key_digest(api_key), team_id, "rotated", 1, time.time()))
    return {"api_key": api_key}


@app.get("/api/overview")
async def overview() -> dict[str, Any]:
    with connect() as db:
        since = time.time() - 86400
        count = db.execute("SELECT COUNT(*) n FROM traces WHERE created_at>?", (since,)).fetchone()["n"]
        errors = db.execute("SELECT COUNT(*) n FROM traces WHERE created_at>? AND status!='ok'", (since,)).fetchone()["n"]
        spend = db.execute("SELECT COALESCE(SUM(cost_inr),0) n FROM traces WHERE created_at>?", (since,)).fetchone()["n"]
        latencies = [r["latency_ms"] for r in db.execute("SELECT latency_ms FROM traces WHERE created_at>? AND status='ok' ORDER BY latency_ms", (since,)).fetchall()]
        spend_team = [dict(r) for r in db.execute("SELECT t.name team,ROUND(t.spent_inr,4) spend_inr,t.budget_inr budget_inr FROM teams t ORDER BY t.spent_inr DESC LIMIT 6")]
        hits = db.execute("SELECT COUNT(*) n FROM traces WHERE created_at>? AND cache_hit=1", (since,)).fetchone()["n"]
        fallback_count = db.execute("SELECT COUNT(*) n FROM traces WHERE created_at>? AND fallback=1", (since,)).fetchone()["n"]
    def pct(p: float) -> float:
        return round(latencies[min(len(latencies)-1, int((len(latencies)-1)*p))], 1) if latencies else 0.0
    return {"requests_24h": count, "error_rate": round(errors/count*100, 2) if count else 0, "spend_24h_inr": round(spend, 3), "p50_ms": pct(.5), "p95_ms": pct(.95), "cache_hit_rate": round(hits/count*100, 1) if count else 0, "fallbacks_24h": fallback_count, "spend_by_team": spend_team}


@app.get("/api/traces")
async def traces(limit: int = 80) -> dict[str, Any]:
    with connect() as db: rows = db.execute("SELECT * FROM traces ORDER BY created_at DESC LIMIT ?", (min(max(limit,1),250),)).fetchall()
    return {"traces": [dict(r) for r in rows]}


@app.get("/api/prompts")
async def prompts() -> dict[str, Any]:
    with connect() as db: rows = db.execute("SELECT name,version,template,active,updated_at FROM prompts ORDER BY name,version DESC").fetchall()
    return {"prompts": [dict(r) for r in rows]}


@app.post("/api/prompts")
async def create_prompt(payload: PromptCreate) -> dict[str, Any]:
    with connect() as db:
        version = db.execute("SELECT COALESCE(MAX(version),0)+1 n FROM prompts WHERE name=?", (payload.name,)).fetchone()["n"]
        db.execute("INSERT INTO prompts VALUES(?,?,?,?,?)", (payload.name, version, payload.template, 0, time.time()))
    return {"name": payload.name, "version": version, "active": False}


@app.post("/api/prompts/{name}/{version}/promote")
async def promote_prompt(name: str, version: int) -> dict[str, Any]:
    with connect() as db:
        if not db.execute("SELECT 1 FROM prompts WHERE name=? AND version=?", (name, version)).fetchone(): raise HTTPException(404, "prompt version not found")
        db.execute("UPDATE prompts SET active=0 WHERE name=?", (name,)); db.execute("UPDATE prompts SET active=1 WHERE name=? AND version=?", (name, version))
    return {"name": name, "active_version": version}


@app.post("/api/evals/run")
async def run_eval() -> dict[str, str]:
    run_id = "evalrun-" + uuid.uuid4().hex[:10]
    eval_team = await _create_team("Eval runner · " + run_id[-4:], 300, 5000, [], "balanced", "eval runner")
    with connect() as db: db.execute("INSERT INTO eval_runs VALUES(?,?,?,?,?)", (run_id, "Refund prompt v1 vs v2 · OpenAI vs Groq", "queued", "{}", time.time()))
    try:
        from redis.asyncio import Redis
        redis = Redis.from_url(os.getenv("TOMATO_REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
        await redis.xadd("tomato:evals", {"run_id": run_id, "api_key": eval_team["api_key"]}); await redis.aclose()
    except Exception:
        with connect() as db: db.execute("UPDATE eval_runs SET status='complete',result_json=? WHERE id=?", (json_response({"cases": 12, "models": ["openai", "groq"], "mode": "demo-baseline", "note": "Redis worker unavailable. Start the worker service for comparisons."}), run_id))
    return {"run_id": run_id, "status": "queued"}


@app.get("/api/evals")
async def evals() -> dict[str, Any]:
    with connect() as db: rows = db.execute("SELECT * FROM eval_runs ORDER BY created_at DESC LIMIT 10").fetchall()
    return {"runs": [{**dict(r), "result": json.loads(r["result_json"])} for r in rows]}


ORDERS = {
    "TM-10482": {"order_id": "TM-10482", "item": "Ceramic pour-over set", "status": "delivered", "delivered_days_ago": 4, "amount_inr": 1899, "refund_eligible": True, "refund_window_days": 7},
    "TM-10517": {"order_id": "TM-10517", "item": "Insulated travel mug", "status": "delivered", "delivered_days_ago": 16, "amount_inr": 799, "refund_eligible": False, "refund_window_days": 7},
    "TM-10921": {"order_id": "TM-10921", "item": "Tomato pantry box", "status": "in transit", "delivered_days_ago": 0, "amount_inr": 1299, "refund_eligible": False, "refund_window_days": 7},
}


@app.get("/api/orders/{order_id}")
async def lookup_order(order_id: str) -> dict[str, Any]:
    order = ORDERS.get(order_id.upper())
    if not order: raise HTTPException(404, "Order not found in the mock orders database")
    return order


@app.get("/api/agent/demo-key")
async def demo_key() -> dict[str, str]:
    api_key = "tomato_" + secrets.token_urlsafe(28)
    with connect() as db: db.execute("INSERT INTO api_keys VALUES(?,?,?,?,?)", (key_digest(api_key), "team-tomato-demo", "reference agent", 1, time.time()))
    return {"api_key": api_key}


def run() -> None:
    import uvicorn
    uvicorn.run("tomato.control:app", host="0.0.0.0", port=8001)
