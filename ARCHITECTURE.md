# Tomato AI Platform — Architecture

This document describes the system architecture, data model, hot path, resilience mechanisms, and key trade-offs for the Tomato AI Platform.

For setup, environment variables, feature status, and test logins, see [README.md](./README.md).

## System Diagram

```mermaid
flowchart LR
    Client["Product Teams / Eval Harness"]
    AdminUI["Admin Console (/admin)"]
    Agent["Refund Agent (/api/agent/refund)"]

    subgraph DataPlane["Gateway (Data Plane)"]
        GW["POST /v1/chat/completions"]
        Guard["Guardrails (PII, Blocked Topics, JSON Schema)"]
        Auth["Auth, Per-Key RPM & Budgets"]
        Cache["Semantic Cache Lookup"]
        Router["Provider Router (Retries & Circuit Breaker)"]
    end

    subgraph Providers["Upstream LLM Providers"]
        Groq["Groq (openai/gpt-oss-120b)"]
        OpenRouter["OpenRouter (openrouter/free)"]
        Gemini["Gemini (gemini-embedding-2, embeddings only)"]
    end

    subgraph AsyncPlane["Async Telemetry & Eval Pipeline"]
        Queue["Queue (Redis Streams local / QStash hosted)"]
        Worker["Worker (worker.py / QStash callback)"]
    end

    subgraph Storage["Data Stores"]
        Redis[("Redis (Rate Limits & Cache Metrics)")]
        PG[("PostgreSQL + pgvector")]
    end

    Client -->|"Bearer key + model: auto"| GW
    Agent -->|"Internal ASGI /v1/chat/completions"| GW
    AdminUI -->|"ADMIN_TOKEN"| PG

    GW --> Auth
    Auth --> Redis
    Auth --> Guard
    Guard --> Cache
    Cache -->|"Embedding"| Gemini
    Cache -->|"Vector similarity"| PG
    Cache -->|"Miss"| Router
    Router --> Groq
    Router --> OpenRouter

    GW -.->|"Non-blocking enqueue"| Queue
    Queue --> Worker
    Worker --> PG
```

## Components

- **Gateway (`app/gateway.py`, `app/gateway_service.py`)**: OpenAI-compatible `POST /v1/chat/completions` supporting non-streaming, SSE streaming (`stream: true`), tool calls, and `X-Tomato-Chaos: fail-provider=<name>`.
- **Control Plane & Admin UI (`app/control_plane.py`, `app/control_plane_service.py`)**: Team/key management, routing policies, budgets, blocked topics, prompt registry, evaluation datasets/runs, traces, and shadow comparison reports.
- **Guardrails (`app/guardrails.py`)**: Unicode-aware regex PII redaction (email, phone, Aadhaar, PAN including Devanagari digits), case-insensitive blocked-topic matching, and JSON Schema output validation with one repair retry.
- **Routing & Resilience (`app/routing.py`, `app/providers.py`)**: Policy-based ordering (`cheapest`, `fastest`, `best_quality`), up to `MAX_PROVIDER_ATTEMPTS = 2` with retry backoff, per-provider process-local circuit breaker (threshold `3`, cooldown `20s`), and automatic fallback.
- **Semantic Cache (`app/semantic_cache.py`)**: Team-isolated `pgvector` HNSW cosine similarity cache with configurable threshold (`CACHE_SIMILARITY_THRESHOLD=0.92`) and TTL (`CACHE_TTL_SECONDS=3600`). Skips streaming, multi-turn, tools, structured output, and requests with detected PII redactions.
- **Async Pipeline (`app/job_queue.py`, `app/jobs.py`, `app/worker.py`)**: Decouples trace persistence, evaluation runs, and opt-in shadow traffic from the request hot path. Uses Redis Streams locally and Upstash QStash callbacks on Vercel.
- **Refund Agent (`app/agent.py`)**: Reference agent using `lookup_order` and `issue_refund` tools over the `mock_orders` table, calling the gateway via internal ASGI transport.

## Data Model

All relational and vector tables live in PostgreSQL (`app/db_models.py`) with `pgvector` enabled.

```mermaid
erDiagram
    TEAMS ||--o{ API_KEYS : owns
    TEAMS ||--o{ TRACES : records
    TEAMS ||--o{ SEMANTIC_CACHE : isolates
    TEAMS ||--o{ PROMPT_VERSIONS : versions
    TEAMS ||--o{ EVAL_DATASETS : defines
    TEAMS ||--o{ EVAL_RUNS : runs
    TEAMS ||--o{ SHADOW_COMPARISONS : compares

    TEAMS {
        string id PK
        string name UK
        int rpm
        numeric budget_inr
        numeric spent_inr
        int token_budget
        int tokens_used
        string budget_period
        json blocked_topics
        string routing_policy
        bool active
        datetime created_at
    }
    API_KEYS {
        string id PK
        string team_id FK
        string key_hash UK
        string prefix
        int rpm
        bool active
        datetime created_at
    }
    TRACES {
        string id PK
        string team_id FK
        string route
        string provider
        string model
        int input_tokens
        int output_tokens
        numeric cost_inr
        int latency_ms
        bool cache_hit
        bool fallback
        string status
        datetime created_at
    }
    SEMANTIC_CACHE {
        string id PK
        string team_id FK
        string cache_key
        vector_768 embedding
        json response_json
        datetime expires_at
        datetime created_at
    }
    PROMPT_VERSIONS {
        string id PK
        string team_id FK
        string name
        int version
        text body
        bool active
        datetime created_at
    }
    EVAL_DATASETS {
        string id PK
        string team_id FK
        string name
        json examples
        datetime created_at
    }
    EVAL_RUNS {
        string id PK
        string team_id FK
        string status
        json results
        datetime created_at
    }
    SHADOW_COMPARISONS {
        string id PK
        string team_id FK
        string primary_provider
        string candidate_provider
        string primary_model
        string candidate_model
        bool exact_match
        int primary_latency_ms
        int candidate_latency_ms
        int input_tokens
        int output_tokens
        numeric cost_inr
        string status
        datetime created_at
    }
    MOCK_ORDERS {
        string order_id PK
        string customer_name
        string item
        numeric amount_inr
        string status
        string refund_status
    }
```

### Key Schema Details

- **API keys**: Only the SHA-256 `key_hash` and a short `prefix` are stored; raw keys are returned once at creation.
- **Traces**: Store operational metadata only (provider, model, tokens, INR cost, latency, cache hit, fallback, status). No prompts or responses are stored in `traces`.
- **Semantic cache**: Unique constraint on `(team_id, cache_key)` and an HNSW index (`vector_cosine_ops`) on `embedding` (`Vector(768)`).
- **Prompts**: Unique constraint on `(team_id, name, version)`. Promoting a version flips `active` in the database with no deploy required.
- **Shadow comparisons**: Store exact-match boolean, latencies, tokens, cost, and status; raw prompts and responses are not persisted.

## Walkthrough Topics & Design Trade-offs

### Where the hot path ends
The hot path starts at `POST /v1/chat/completions` and ends once the OpenAI-shaped JSON response (or final SSE `[DONE]` chunk) is returned to the caller. Trace persistence, evaluation runs, and shadow comparisons are enqueued *after* the primary response completes; enqueue errors (`QueueError`) are logged and never fail a successful model response.

### How the circuit breaker opens and closes
In `app/routing.py`, each provider has a process-local `Circuit` protected by an `asyncio.Lock`:
- **Open**: After `3` consecutive non-recovered failures (`threshold = 3`), `opened_until` is set to `now + 20s` (`cooldown_seconds = 20`). Requests skip open circuits and fall back to the next provider.
- **Half-open / Close**: Once `time.monotonic() >= opened_until`, the circuit resets `opened_until = 0` and `failures = 0`, allowing the next request through. Any successful call resets failure count and updates the running average latency.
- **Trade-off**: Because circuit state and latency averages are in-memory, they are zero-overhead locally but **not shared across multiple serverless instances**. A production multi-instance deployment would move circuit state to Redis.

### How the semantic cache avoids serving wrong answers
- Strictly scoped by `team_id` so one team never reads another team's cached output.
- High cosine similarity threshold (`CACHE_SIMILARITY_THRESHOLD=0.92`) with TTL expiry (`CACHE_TTL_SECONDS=3600`).
- Eligible only for simple, non-streaming, single-user-message requests without tools, JSON-schema output, or detected PII redactions.
- **Trade-off**: High similarity still does not guarantee identical intent for nuanced queries; sensitive or stateful prompts should keep caching disabled or raise the threshold.

### Serverless vs. local async queues
- **Local (`QUEUE_BACKEND=redis`)**: Redis Streams with an always-running consumer (`app/worker.py`). Verified end-to-end with recovery after restart.
- **Hosted (`QUEUE_BACKEND=qstash`)**: Upstash QStash HTTP callbacks because Vercel Hobby functions cannot run a permanent background worker. Configurable `QSTASH_URL` (e.g. `https://qstash-us-east-1.upstash.io`) publishes to `{WORKER_URL}/internal/jobs` with `Upstash-Forward-X-Tomato-Worker-Token`. Verified end-to-end on Production with persisted `traces` and `shadow_comparisons` rows.
- **Trade-off**: Free-tier QStash requires matching `QSTASH_URL`, `QSTASH_TOKEN`, `WORKER_URL`, and `WORKER_TOKEN` across Vercel and Upstash. Queue misconfiguration is surfaced by `/readyz`, and enqueue failures are isolated so user requests still succeed.

### What breaks first at 10x traffic
1. **Free-tier upstream LLM quotas (Groq / OpenRouter / Gemini embeddings)**: Rate limits and daily token caps will trigger 429s long before FastAPI saturates.
2. **PostgreSQL connection pool & HNSW writes**: Serverless function fan-out without aggressive pooling (or Neon pooler limits) will hit connection limits and slow down semantic-cache lookups.
3. **Process-local circuit breakers**: Under horizontal scaling, each cold instance has to independently trip its own circuit breaker before failing over.
4. **Synchronous embedding calls on cache checks**: Calling Gemini embeddings before every eligible cache lookup adds external RTT on cache misses.
5. **Regex guardrails & substring topic checks**: Fast and predictable, but not semantic DLP/moderation (no Hindi name detection or NER).

## Key Engineering Trade-offs

| Decision | Choice Made | Why | Limitation / Alternative |
| --- | --- | --- | --- |
| Framework | Python + FastAPI | Rapid development, strong async I/O, OpenAI-compatible Pydantic schemas | Higher per-request overhead than Go/Rust, though local p95 is ~6–7 ms |
| Providers | Groq (`openai/gpt-oss-120b`) + OpenRouter (`openrouter/free`) | Free-tier friendly, fast fallback, no silent paid routing | Free routes have variable latency and strict quotas |
| Embeddings | Gemini (`gemini-embedding-2`) | Dedicated 768-d embedding route without consuming chat quota | Chat completions are intentionally not routed to Gemini |
| Vector store | PostgreSQL + `pgvector` (HNSW) | One database for relational + vector data; fits free tier | Dedicated vector DB (Qdrant/Pinecone) would scale better independently |
| Trace store | PostgreSQL `traces` table | Simple SQL aggregations for p50/p95/spend; zero extra infra | ClickHouse/OpenSearch would be better for high-volume analytics |
| Guardrails | Unicode regex + substring blocklist + JSON Schema repair | Deterministic, zero extra LLM call, works on Devanagari digits | Not full semantic DLP; Hindi names are not detected |
| Eval scoring | Exact / substring match | Fast, reproducible, zero extra LLM-judge cost | Not an LLM-as-a-judge quality metric |

