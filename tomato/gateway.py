from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from tomato.common import connect, cosine, embed, get_team_for_key, init_db, json_response, redact_messages

app = FastAPI(title="Tomato AI Gateway", version="0.1.0")
TEST_HOOKS = os.getenv("TOMATO_ENABLE_TEST_HOOKS", "false").lower() in {"1", "true", "yes"}
PROVIDERS = {
    "openai": {"base": "https://api.openai.com/v1", "model": "gpt-4o-mini", "key": "OPENAI_API_KEY", "inr_per_million": 12.0},
    "groq": {"base": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "key": "GROQ_API_KEY", "inr_per_million": 4.0},
    "demo": {"base": "", "model": "tomato-demo", "key": "", "inr_per_million": 0.0},
}
POLICIES = {"cheapest": ["groq", "openai", "demo"], "fastest": ["groq", "openai", "demo"],
            "quality": ["openai", "groq", "demo"], "balanced": ["groq", "openai", "demo"]}
CIRCUITS: dict[str, tuple[int, float]] = {}
FAILURE_LIMIT = 3
COOLDOWN = 20.0


@app.on_event("startup")
async def startup() -> None:
    init_db()


@app.middleware("http")
async def trace_failed_requests(request: Request, call_next: Any) -> Any:
    started = time.perf_counter()
    response = await call_next(request)
    if request.url.path == "/v1/chat/completions" and response.status_code >= 400:
        auth = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        team = get_team_for_key(auth) if auth else None
        payload = {"id": str(uuid.uuid4()), "team_id": team["id"] if team else None,
                   "model": None, "provider": None, "route": team["policy"] if team else "unresolved",
                   "input_tokens": 0, "output_tokens": 0, "cost_inr": 0,
                   "latency_ms": (time.perf_counter() - started) * 1000,
                   "cache_hit": 0, "fallback": 0, "status": f"error_{response.status_code}",
                   "created_at": time.time(), "pii_redacted": 0}
        asyncio.create_task(_trace(payload))
    return response


class ChatRequest(BaseModel):
    model: str = "auto"
    messages: list[dict[str, Any]]
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any = None
    temperature: float | None = None
    max_tokens: int | None = None
    response_format: dict[str, Any] | None = None
    stream_options: dict[str, Any] | None = None


def _estimate_tokens(messages: list[dict[str, Any]], output: str = "") -> tuple[int, int]:
    incoming = json.dumps(messages, ensure_ascii=False)
    return max(1, len(incoming) // 4), max(1, len(output) // 4)


def _cost(provider: str, input_tokens: int, output_tokens: int) -> float:
    rate = PROVIDERS[provider]["inr_per_million"]
    return round((input_tokens + output_tokens) * rate / 1_000_000, 6)


def _route(team: dict[str, Any], requested: str) -> list[str]:
    if requested in PROVIDERS and requested != "auto":
        return [requested] + [p for p in POLICIES[team["policy"]] if p != requested]
    return POLICIES.get(team["policy"], POLICIES["balanced"])


async def _rate_limit(team: dict[str, Any], authorization: str) -> None:
    try:
        from redis.asyncio import Redis
        redis = Redis.from_url(os.getenv("TOMATO_REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
        minute = int(time.time() // 60)
        key = f"rpm:{team['id']}:{authorization[-10:]}:{minute}"
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, 65)
        await redis.aclose()
    except Exception:
        minute = int(time.time() // 60)
        key = f"{team['id']}:{authorization[-10:]}:{minute}"
        count = _fallback_rpm.get(key, 0) + 1
        _fallback_rpm[key] = count
    if count > team["rpm"]:
        raise HTTPException(429, detail={"error": {"message": "Team request-per-minute limit exceeded", "type": "rate_limit_error", "code": "team_rpm_exceeded"}})


_fallback_rpm: dict[str, int] = {}


def _cache_text(messages: list[dict[str, Any]], options: dict[str, Any] | None = None) -> str:
    return json.dumps({"messages": messages, "options": options or {}}, sort_keys=True, ensure_ascii=False)


async def _cache_get(team_id: str, messages: list[dict[str, Any]], options: dict[str, Any] | None = None) -> dict[str, Any] | None:
    query = embed(_cache_text(messages, options))
    threshold = float(os.getenv("TOMATO_CACHE_THRESHOLD", "0.92"))
    now = time.time()
    with connect() as db:
        db.execute("DELETE FROM cache_entries WHERE expires_at < ?", (now,))
        rows = db.execute("SELECT vector_json,response_json FROM cache_entries WHERE team_id=? AND expires_at>=?", (team_id, now)).fetchall()
    for row in rows:
        if cosine(query, json.loads(row["vector_json"])) >= threshold:
            return json.loads(row["response_json"])
    return None


async def _cache_put(team_id: str, messages: list[dict[str, Any]], response: dict[str, Any], options: dict[str, Any] | None = None) -> None:
    vector = embed(_cache_text(messages, options))
    ttl = int(os.getenv("TOMATO_CACHE_TTL", "900"))
    with connect() as db:
        db.execute("INSERT INTO cache_entries VALUES(?,?,?,?,?,?)", (str(uuid.uuid4()), team_id, json_response(vector), json_response(response), time.time(), time.time() + ttl))


async def _trace(payload: dict[str, Any]) -> None:
    """Publish trace work to Redis in a detached task; request completion never waits on storage."""
    try:
        from redis.asyncio import Redis
        redis = Redis.from_url(os.getenv("TOMATO_REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
        await redis.xadd("tomato:traces", {"data": json_response(payload)}, maxlen=50000, approximate=True)
        await redis.aclose()
    except Exception:
        with connect() as db:
            db.execute("INSERT INTO traces VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(payload.get(k) for k in ("id", "team_id", "model", "provider", "route", "input_tokens", "output_tokens", "cost_inr", "latency_ms", "cache_hit", "fallback", "status", "created_at", "pii_redacted")))


async def _provider_call(provider: str, model: str, body: dict[str, Any]) -> dict[str, Any]:
    if provider == "demo":
        messages = body["messages"]
        user = next((str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"), "")
        if body.get("tools") and not any(m.get("role") == "tool" for m in messages):
            order_id = "TM-10482"
            for token in user.split():
                if token.upper().startswith("TM-"):
                    order_id = token.strip(".,!?;:")
            return {"id": "chatcmpl_" + uuid.uuid4().hex[:16], "object": "chat.completion", "created": int(time.time()), "model": model,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": [{"id": "call_" + uuid.uuid4().hex[:8], "type": "function", "function": {"name": "lookup_order", "arguments": json.dumps({"order_id": order_id})}}]}, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 180, "completion_tokens": 14, "total_tokens": 194}}
        answer = "I can help with that. I checked the details available and will make sure we follow Tomato's refund policy."
        if any(m.get("role") == "tool" for m in messages):
            detail = next(str(m.get("content")) for m in reversed(messages) if m.get("role") == "tool")
            try:
                order = json.loads(detail)
            except json.JSONDecodeError:
                order = {}
            if order.get("refund_eligible"):
                answer = f"Thanks for waiting. I checked order {order.get('order_id')}: your {order.get('item')} was delivered {order.get('delivered_days_ago')} days ago and is within the {order.get('refund_window_days')}-day refund window. It’s eligible, and I’ve queued the ₹{order.get('amount_inr')} refund for processing."
            else:
                reason = "the order is still in transit" if order.get("status") == "in transit" else f"delivery was {order.get('delivered_days_ago')} days ago, outside the {order.get('refund_window_days')}-day window"
                answer = f"I checked order {order.get('order_id')}. It isn’t eligible for a refund because {reason}. I can help with the next available option if you’d like."
        return {"id": "chatcmpl_" + uuid.uuid4().hex[:16], "object": "chat.completion", "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": max(24, len(json.dumps(messages)) // 4), "completion_tokens": len(answer) // 4, "total_tokens": max(24, len(json.dumps(messages)) // 4) + len(answer) // 4}}
    config = PROVIDERS[provider]
    api_key = os.getenv(config["key"], "")
    if not api_key:
        raise RuntimeError(f"{provider} is not configured")
    body["model"] = model if model not in ("auto", "") else config["model"]
    upstream_body = {key: value for key, value in body.items() if key != "stream_options"}
    upstream_body["stream"] = False
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client:
        response = await client.post(config["base"] + "/chat/completions", headers={"Authorization": f"Bearer {api_key}"}, json=upstream_body)
        if response.status_code == 429 or response.status_code >= 500:
            raise RuntimeError(f"{provider} returned {response.status_code}")
        response.raise_for_status()
        return response.json()


async def _call_with_retries(provider: str, model: str, body: dict[str, Any]) -> dict[str, Any]:
    for attempt in range(2):
        try:
            return await _provider_call(provider, model, dict(body))
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.12 * (2 ** attempt))
    raise RuntimeError(f"provider {provider} unavailable after retry")


async def _dispatch(body: dict[str, Any], auth: str, chaos: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    team = get_team_for_key(auth)
    if not team:
        raise HTTPException(401, detail={"error": {"message": "Invalid or inactive Tomato API key", "type": "authentication_error"}})
    await _rate_limit(team, auth)
    if team["spent_inr"] >= team["budget_inr"]:
        raise HTTPException(429, detail={"error": {"message": "Team INR budget exhausted", "type": "budget_error", "code": "team_budget_exceeded"}})
    if team["monthly_tokens"] >= team["monthly_tokens_budget"]:
        raise HTTPException(429, detail={"error": {"message": "Team monthly token budget exhausted", "type": "budget_error", "code": "team_token_budget_exceeded"}})
    messages, redactions = redact_messages(body["messages"])
    body["messages"] = messages
    text = json.dumps(messages).lower()
    blocked = json.loads(team["blocked_topics"])
    for topic in blocked:
        if str(topic).lower() in text:
            raise HTTPException(403, detail={"error": {"message": "Request blocked by the team's topic guardrail", "type": "content_policy_violation", "topic": topic}})
    cache_options = {key: body[key] for key in ("model", "temperature", "response_format", "max_tokens") if key in body}
    cached = await _cache_get(team["id"], messages, cache_options) if not body.get("tools") else None
    trace_id = str(uuid.uuid4())
    started = time.perf_counter()
    if cached:
        trace = {"id": trace_id, "team_id": team["id"], "model": cached.get("model", "auto"), "provider": "semantic-cache", "route": team["policy"], "input_tokens": cached.get("usage", {}).get("prompt_tokens", 0), "output_tokens": cached.get("usage", {}).get("completion_tokens", 0), "cost_inr": 0.0, "latency_ms": (time.perf_counter()-started)*1000, "cache_hit": 1, "fallback": 0, "status": "ok", "created_at": time.time(), "pii_redacted": redactions}
        asyncio.create_task(_trace(trace))
        return cached, trace
    candidates = _route(team, body.get("model", "auto"))
    forced = chaos.removeprefix("fail-provider=") if chaos and chaos.startswith("fail-provider=") else None
    attempted: list[str] = []
    response = None
    provider_used = ""
    for provider in candidates:
        open_count, until = CIRCUITS.get(provider, (0, 0.0))
        if until > time.time() and provider != "demo":
            continue
        attempted.append(provider)
        if provider == forced:
            continue
        try:
            response = await _call_with_retries(provider, body.get("model", "auto"), body)
            provider_used = provider
            CIRCUITS[provider] = (0, 0.0)
            break
        except Exception:
            failures = open_count + 1
            CIRCUITS[provider] = (failures, time.time() + COOLDOWN if failures >= FAILURE_LIMIT else 0)
    if response is None:
        raise HTTPException(503, detail={"error": {"message": "All providers are unavailable", "type": "provider_error", "attempted": attempted}})
    usage = response.get("usage", {})
    input_tokens = int(usage.get("prompt_tokens", 0))
    output_tokens = int(usage.get("completion_tokens", 0))
    cost = _cost(provider_used, input_tokens, output_tokens)
    elapsed = (time.perf_counter() - started) * 1000
    if body.get("response_format", {}).get("type") == "json_schema":
        schema = body["response_format"].get("json_schema", {}).get("schema")
        try:
            import jsonschema
            jsonschema.validate(json.loads(response["choices"][0]["message"]["content"]), schema)
        except Exception:
            # One automatic repair attempt on the same selected route.
            repair = {"role": "user", "content": "Return valid JSON only, strictly matching this JSON schema: " + json.dumps(schema)}
            repaired = await _call_with_retries(provider_used, body.get("model", "auto"), {**body, "messages": messages + [repair]})
            response = repaired
            try:
                import jsonschema
                jsonschema.validate(json.loads(response["choices"][0]["message"]["content"]), schema)
            except Exception as exc:
                raise HTTPException(502, detail={"error": {"message": "Provider response did not match the required JSON schema after one repair attempt", "type": "schema_validation_error"}}) from exc
            repair_usage = response.get("usage", {})
            input_tokens += int(repair_usage.get("prompt_tokens", 0))
            output_tokens += int(repair_usage.get("completion_tokens", 0))
            cost = _cost(provider_used, input_tokens, output_tokens)
    with connect() as db:
        latest = db.execute("SELECT spent_inr,budget_inr,monthly_tokens,monthly_tokens_budget FROM teams WHERE id=?", (team["id"],)).fetchone()
        if latest and latest["spent_inr"] + cost > team["budget_inr"]:
            raise HTTPException(429, detail={"error": {"message": "Team INR budget exhausted", "type": "budget_error", "code": "team_budget_exceeded"}})
        if latest and latest["monthly_tokens"] + input_tokens + output_tokens > latest["monthly_tokens_budget"]:
            raise HTTPException(429, detail={"error": {"message": "Team monthly token budget exhausted", "type": "budget_error", "code": "team_token_budget_exceeded"}})
        db.execute("UPDATE teams SET spent_inr=spent_inr+?, monthly_tokens=monthly_tokens+? WHERE id=?", (cost, input_tokens + output_tokens, team["id"]))
    model_out = response.get("model", body.get("model", "auto"))
    response["model"] = model_out
    trace = {"id": trace_id, "team_id": team["id"], "model": model_out, "provider": provider_used, "route": team["policy"], "input_tokens": input_tokens, "output_tokens": output_tokens, "cost_inr": cost, "latency_ms": elapsed, "cache_hit": 0, "fallback": int(bool(attempted and attempted[0] != provider_used)), "status": "ok", "created_at": time.time(), "pii_redacted": redactions}
    asyncio.create_task(_trace(trace))
    if not body.get("tools") and response.get("choices", [{}])[0].get("message", {}).get("content"):
        asyncio.create_task(_cache_put(team["id"], messages, response, cache_options))
    return response, trace


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "gateway"}


@app.post("/v1/chat/completions")
async def chat_completions(request: ChatRequest, authorization: str | None = Header(default=None), x_tomato_chaos: str | None = Header(default=None)) -> Any:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, detail={"error": {"message": "Authorization: Bearer <api_key> required", "type": "authentication_error"}})
    auth = authorization.removeprefix("Bearer ").strip()
    body = request.model_dump(exclude_none=True)
    result, trace = await _dispatch(body, auth, x_tomato_chaos if TEST_HOOKS else None)
    if not request.stream:
        result["tomato_trace_id"] = trace["id"]
        return result

    async def event_stream() -> AsyncIterator[str]:
        choice = result["choices"][0]
        message = choice.get("message", {})
        base = {"id": result["id"], "object": "chat.completion.chunk", "created": result["created"], "model": result["model"]}
        yield "data: " + json_response({**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}) + "\n\n"
        if message.get("tool_calls"):
            for i, tool in enumerate(message["tool_calls"]):
                delta = {"tool_calls": [{"index": i, "id": tool["id"], "type": "function", "function": tool["function"]}]}
                yield "data: " + json_response({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}) + "\n\n"
        else:
            content = message.get("content") or ""
            for start in range(0, len(content), 18):
                yield "data: " + json_response({**base, "choices": [{"index": 0, "delta": {"content": content[start:start + 18]}, "finish_reason": None}]}) + "\n\n"
                await asyncio.sleep(0.008)
        yield "data: " + json_response({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason", "stop")}]}) + "\n\n"
        if request.stream_options and request.stream_options.get("include_usage"):
            yield "data: " + json_response({**base, "choices": [], "usage": result.get("usage", {})}) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Tomato-Trace-Id": trace["id"], "X-Tomato-Provider": trace["provider"], "X-Tomato-Fallback": str(trace["fallback"]), "X-Tomato-Cost-Inr": str(trace["cost_inr"]), "X-Tomato-PII-Redactions": str(trace["pii_redacted"])})


def run() -> None:
    import uvicorn
    uvicorn.run("tomato.gateway:app", host="0.0.0.0", port=8000)
