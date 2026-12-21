<<<<<<< HEAD
# Tomato AI Platform

An internal AI platform prototype for Tomato: one OpenAI-compatible gateway, team-level controls, provider failover, async observability, a prompt/eval workflow, and a refund agent that uses tools through the gateway.

## Start locally

Requirements: Python 3.11+. Real provider credentials and Docker are optional for the local single-process demo; without provider credentials, the built-in `demo` adapter makes the gateway and refund-agent flow usable offline.

### Fast local preview (no Docker)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
$env:TOMATO_ENABLE_TEST_HOOKS = "true"
tomato-dev
```

Open **http://localhost:8080**. This serves the dashboard and mounts the gateway and control-plane routes in one local process. It uses SQLite and the demo provider by default. The API key fields can stay empty for this preview.

### Multi-service deployment

```powershell
Copy-Item .env.example .env
# Add OPENAI_API_KEY and GROQ_API_KEY to .env for live provider calls.
docker compose up --build
```

Open **http://localhost:8080**. The gateway listens on `:8000`; the control plane listens on `:8001`. The local deployment enables the required test hooks with `TOMATO_ENABLE_TEST_HOOKS=true`.

Redis is optional for `tomato-dev`; without it, traces are stored in SQLite in a detached task and eval requests return an explicitly marked demo baseline. The `tomato-worker` is used by the multi-service setup for queued traces and live evaluations.

## Services

```mermaid
flowchart LR
  Browser[Admin UI and refund agent] --> Control[Control plane]
  Browser --> Gateway[OpenAI-compatible gateway]
  Gateway --> Providers[OpenAI / Groq / demo]
  Gateway -. asynchronous trace .-> Queue[Redis Streams]
  Queue --> Worker[Trace and eval worker]
  Worker --> Store[(SQLite trace and control store)]
  Control --> Store
```

| Service | Responsibility |
| --- | --- |
| `gateway` | `/v1/chat/completions`, bearer-key authentication, routing, retries, circuit state, rate limits, PII/topic guardrails, semantic cache, budget accounting and SSE response format. |
| `control` | Teams and key management, policies and budgets, prompt registry, eval jobs, provider/test hooks, refund-agent mock order API and dashboard metrics. |
| `worker` | Redis Streams consumer for detached request traces and queued prompt/model eval comparisons. |
| `web` | Tomato control-room UI and streaming refund-agent reference app. |
| `redis` | Rate-limit counters, trace stream and eval queue. |

The prototype uses a shared SQLite database for easy local startup. For a production deployment, move control/trace data to Postgres or ClickHouse, put the admin API behind SSO and an authorization layer, and provision Redis with HA and retention policies. The admin endpoints are intentionally not an Internet-facing security boundary.

## Required test hooks

With `TOMATO_ENABLE_TEST_HOOKS=true`:

```http
POST /api/eval/team
Content-Type: application/json

{"rpm": 30, "budget_inr": 100, "blocked_topics": ["competitor pricing"]}
```

Returns `{"api_key":"tomato_..."}`. Omitting the body is supported. The key is stored as a SHA-256 digest; the plaintext is returned once.

```http
GET /api/eval/providers
```

Returns `{"providers":["openai","groq","demo"]}`. These exact names are accepted by `X-Tomato-Chaos: fail-provider=<name>`.

```http
POST /v1/chat/completions
Authorization: Bearer tomato_...
Content-Type: application/json
X-Tomato-Chaos: fail-provider=groq

{"model":"auto","messages":[{"role":"user","content":"Hi"}],"stream":true}
```

`model: "auto"` selects the team's policy. Routes are `cheapest`, `fastest`, `quality` and `balanced`; the default order is Groq, OpenAI, then demo. The chaos header makes the named provider fail for that request and verifies fallback. Streaming replies use OpenAI-style SSE `data:` records and `[DONE]`; the current adapter buffers the upstream completion, then emits SSE chunks to the client.

## Provider setup

The two real provider adapters use OpenAI-compatible chat APIs:

| Environment variable | Provider | Default model |
| --- | --- | --- |
| `OPENAI_API_KEY` | OpenAI | `gpt-4o-mini` |
| `GROQ_API_KEY` | Groq | `llama-3.3-70b-versatile` |

`demo` is always available as the last fallback and returns deterministic example responses/tool calls. Provider token usage is read from each provider's `usage` block. INR spend is estimated from the adapter's configured per-million-token rate constants in `tomato/gateway.py`; replace these with current contracted rates and FX handling before using the spend figure for billing.

## What the demo proves

- **Gateway:** OpenAI-compatible chat schema, bearer keys, SSE framing, tool-call deltas, model auto-routing, retry and fallback on provider errors, plus the exact chaos hook.
- **Governance:** per-key RPM, team token/INR budgets, blocked-topic matching, phone/email/Aadhaar/PAN redaction on message content before upstream calls, and team-isolated embedding-similarity cache with configurable `TOMATO_CACHE_THRESHOLD` and `TOMATO_CACHE_TTL`.
- **Visibility:** trace events are published in a detached task to Redis Streams so trace persistence is not on the response path. Traces keep route/provider, token counts, estimated spend, latency, cache/fallback flags and PII match count; request content is not stored.
- **Prompts:** versioned prompt templates can be created and promoted in the control plane without restarting the gateway. The agent loads the active refund prompt when a conversation starts.
- **Evals:** the UI starts a queued comparison of refund prompt versions across OpenAI and Groq. With both keys set, the worker issues 12-case comparisons through the gateway and records accuracy, p50 and estimated cost. With no credentials, it shows an explicitly marked illustrative baseline.
- **Reference agent:** `lookup_order` calls the mock orders endpoint; the agent's model requests and tool results travel through the OpenAI-compatible gateway.

The local semantic embedding is a deterministic hashed word/bigram/character-ngram vector. It is lightweight and team-isolated, but is not equivalent to a trained embedding model. Swap it for a managed or local embedding model before enabling broad cache reuse in production. JSON-schema validation is supported when `response_format.type` is `json_schema`, with one repair retry.

## Project layout

```text
tomato/
  common.py     database, API-key, PII and vector helpers
  gateway.py    OpenAI-compatible data plane
  control.py    team, prompt, eval, trace and reference-app APIs
  worker.py     async trace and eval consumer
web/
  index.html    multi-view control-room UI
  styles.css    responsive Tomato design system
  app.js        dashboard, prompt controls and streaming agent
```

## Demo flow

1. Open **Agent playground** and click `TM-10482`.
2. Observe the gateway request, tool call, order lookup and follow-up completion.
3. Open **Traces** to inspect provider route, latency, token accounting and PII scrub count.
4. Open **Prompt registry** to create/promote a version, then **Evals** to run a comparison.
5. Use **Teams & keys** to create a team, tune the RPM/budget/policy, or rotate its key.

The required public GitHub repository is not created or pushed by this local project scaffold. Publish it after the brief unlocks and add the remote URL here.
=======
# tomato-ai-platform
>>>>>>> 378dc2169922d01f0e8412e32b5ed67e7a50d2dc
