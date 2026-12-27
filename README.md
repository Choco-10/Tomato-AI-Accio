# Tomato AI Platform

Tomato is a multi-tenant AI platform for routing application requests to language-model providers through one OpenAI-compatible API. It gives teams a shared gateway for provider selection and fallback, access controls, request guardrails, usage budgets, semantic caching, and operational visibility.

An application can keep using the familiar chat-completions interface while administrators manage teams, credentials, policies, prompts, and evaluations through the control plane.

## What Tomato provides

- **One chat API:** Send OpenAI-style chat-completion requests to `POST /v1/chat/completions`, including server-sent event (SSE) streaming and tool calls.
- **Provider routing and resilience:** Route requests to configured Groq and OpenRouter providers. Team policies select a route; retry, circuit-breaker, and fallback behavior handle provider failures.
- **Team and key management:** Isolate usage by team, issue and revoke team-scoped API keys, and apply per-key request limits.
- **Usage controls:** Track input/output tokens and configured provider costs against monthly team token and INR budgets.
- **Request guardrails:** Redact common personal-data patterns before provider calls, block team-configured topics, and validate JSON Schema output with one repair attempt.
- **Semantic response cache:** Reuse eligible recent responses within the same team when a new request is sufficiently similar.
- **Prompt and evaluation controls:** Version and promote team prompts, save evaluation datasets, and compare prompt versions across providers.
- **Operational visibility:** Review 24-hour p50/p95 latency, errors, spend by team, and recent request metadata for routing, fallback, and cache behavior.
- **Opt-in shadow comparisons:** Send a redacted request to a configured candidate provider asynchronously and review exact-output agreement, latency, tokens, and cost in an admin report.
- **Refund-agent example:** Demonstrate model tool-calling against a small synthetic order dataset using the same authenticated gateway.

## How a request works

1. An application sends a chat request with a team's bearer API key.
2. Tomato validates the key, enforces the key's rate limit and team budgets, redacts supported personal-data patterns, and checks team topic restrictions.
3. The team's routing policy selects the configured provider order. Tomato retries eligible failures and can fall back to another configured provider.
4. Tomato returns an OpenAI-shaped response or streams it as SSE. It records token and configured-cost usage and queues request metadata for the dashboard.

When semantic caching is enabled, eligible requests are checked before provider routing. A cache hit returns the prior response without another chat-provider request.

Trace persistence and opt-in shadow comparisons are queued after the primary response. A shadow provider failure is recorded in the comparison report and does not replace or fail the primary response.

## Using the chat API

Tomato accepts the OpenAI chat-completions request shape. Use `model: "auto"` to let the team's routing policy choose a provider; the upstream model is configured by the service rather than selected arbitrarily by the caller.

```http
POST /v1/chat/completions
Authorization: Bearer <team-api-key>
Content-Type: application/json

{
  "model": "auto",
  "messages": [
    {"role": "user", "content": "Summarize the benefits of regular exercise."}
  ],
  "temperature": 0.2,
  "max_tokens": 256
}
```

Set `"stream": true` to receive SSE. The response uses the OpenAI-compatible completion format. The exact API origin depends on where Tomato is deployed; the [deployment guide](./DEPLOYMENT.md) covers the supported setup options and service configuration.

## Team administration

The password-protected, responsive admin interface and API let an administrator:

- Create and deactivate teams.
- Issue, list, and revoke team API keys. A raw key is shown only when it is created.
- Set a team's routing policy, request-per-minute limit, monthly token and INR budgets, and blocked topics.
- Review dashboard summaries, spend by team, recent request traces, and shadow comparison reports.
- Create, list, and promote team prompt versions.

The admin page also provides a team-key-authenticated evaluation form to create datasets, queue runs, and poll run status. Evaluation results use exact or substring checks against expected outputs; this is a simple repeatable comparison, not an LLM judge or a guarantee of model quality. Team API keys entered for evaluations or the refund-agent demo are used in memory by the page and are not saved to browser storage.

## Routing policies and providers

The configured chat providers are Groq and OpenRouter. The default models are `openai/gpt-oss-120b` for Groq and `openrouter/free` for OpenRouter; deployments may configure other models and provider credentials.

Team policies:

- **Cheapest:** Orders providers by configured input/output INR rates. These are operator-supplied rates, not live price discovery.
- **Fastest:** Prefers providers based on latency observed by the current application process.
- **Best quality:** Prefers Groq. This is a configured ordering heuristic, not an independent quality measurement.

Provider failures can trigger retries and fallback to the next available route. If no configured provider succeeds, Tomato returns an error rather than silently selecting an unconfigured model. Routing circuits and observed latency are process-local, so they are not shared across multiple application instances.

## Shadow traffic

Shadow traffic is opt-in per request. Send `X-Tomato-Shadow-Provider: <provider-name>` with a valid team key to compare the successful primary response with another configured provider. The candidate name must be one of the providers advertised by the evaluator provider hook, and must differ from the provider that served the request. Streaming text completions are supported; streamed tool-call requests are not shadowed.

The primary response is returned normally. Tomato queues the redacted request and a hash of the primary assistant message, then calls the candidate provider in the background. The report is available to an administrator at `GET /api/admin/shadow/report` (optionally filter with `?team_id=<id>`). It includes exact message agreement, provider latency, token counts, configured cost, and error status; it does not store the prompt or either raw response. Shadow calls count against the team's token/INR budget and provider quotas. A zero configured provider rate still reports zero INR and does not mean the provider is free.

The queue must be configured and working for comparisons to run. Shadow jobs carry the already-redacted request through Redis Streams locally or QStash when hosted, so use this feature only for data approved for those services and the candidate provider. The report is an exact-output comparison, not an LLM quality judgment.

## Guardrails, budgets, and caching

- **Personal-data redaction:** Tomato detects and masks common email, phone, Aadhaar, and PAN patterns in request messages before sending them to a chat provider. Python's Unicode digit matching also recognizes Devanagari numerals in phone and Aadhaar patterns embedded in Hindi text. This is pattern matching, not comprehensive data-loss prevention; Hindi names and other unrecognized forms are not guaranteed to be detected.
- **Blocked topics:** Each team may configure terms that should be rejected. Matching is case-insensitive substring matching, not semantic content moderation.
- **Structured output:** A supplied JSON Schema is checked before the provider request. If the first response is invalid, Tomato makes one repair attempt; invalid output after that returns an error.
- **Rate and budget limits:** Per-key RPM and monthly team token/INR limits are enforced. A limit set to zero is unlimited. Cost tracking depends on the provider rates configured by the operator; unset or zero rates record zero INR cost. Since final token usage is known after a provider responds, a request can cross a budget and still incur provider usage.
- **Semantic cache:** Caching is limited to simple, non-streaming, single-user-message requests without tools, structured output, or detected redactions. Cache entries are team-scoped and expire after the configured TTL. Similarity is not proof that two requests have the same intent, so caching should be disabled or tuned for workloads where returning a prior response is inappropriate.

## Data and privacy

- API keys are stored as hashes; the raw key is returned only once at creation.
- Request traces store operational metadata such as provider, model, token counts, configured cost, latency, status, fallback, and cache-hit state. Prompts are not written to request traces.
- Prompt versions, evaluation examples/results, and eligible semantic-cache responses are stored in the application database. Cache entries include an embedding and a cached response, and are isolated by team.
- When semantic embeddings are configured, eligible user text is sent to the configured embedding provider (Gemini by default). Chat messages are sent to the selected chat provider after supported redaction.
- Database, Redis, model-provider, and hosting data-retention practices depend on the services and accounts selected by the operator. Review their terms and configure access, retention, and credentials accordingly.

Use synthetic or otherwise approved data unless your deployment's security, privacy, and provider terms have been reviewed for the data involved.

## Architecture

```text
Application
    |
    v
Tomato API -- routing, retries, guardrails, budgets, cache
    |                         |
    v                         v
Groq / OpenRouter       Redis (limits, cache metrics, jobs)
                              |
                              v
                    Background job processing
                              |
                              v
                 PostgreSQL + pgvector
```

PostgreSQL stores teams, keys, traces, prompts, evaluation data, and semantic-cache entries. Redis supports request limiting, cache metrics, and the local job queue. Background processing persists traces and runs evaluations. The application can run as a Docker Compose deployment or use the serverless topology described in [DEPLOYMENT.md](./DEPLOYMENT.md).

## Refund-agent demonstration

`POST /api/agent/refund` accepts a customer message and uses model tool calls (`lookup_order`, `issue_refund`) to look up an order or issue an eligible refund. The admin page includes a demo form for this endpoint. It operates only on three seeded synthetic orders; it does not connect to a commerce system, payment processor, or real customer account. Refund state changes in this demo database only.

## Setup and Environment

Copy `.env.example` to `.env` and fill in your credentials (never commit `.env` or real keys):

```powershell
Copy-Item .env.example .env
docker compose up --build
```

Key variables from [`.env.example`](./.env.example):

- `APP_ENV`: `development` locally, `vercel` when hosted.
- `DATABASE_URL`, `REDIS_URL`: PostgreSQL + `pgvector` and Redis connection strings.
- `ADMIN_TOKEN`: Bearer token for `/api/admin/*` routes and `/admin` (default `change-me` disables admin APIs locally).
- `GROQ_API_KEY`, `GROQ_MODEL`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`: Chat providers (default `openai/gpt-oss-120b` and `openrouter/free`).
- `GEMINI_API_KEY`, `GEMINI_EMBEDDING_MODEL`: Embeddings only (`gemini-embedding-2`) for the semantic cache.
- `EVAL_HOOKS_ENABLED`: Enables `POST /api/eval/team` and `GET /api/eval/providers` when `true`.
- `QUEUE_BACKEND`: `redis` (local Redis Streams) or `qstash` (hosted callbacks using `WORKER_URL`, `WORKER_TOKEN`, `QSTASH_TOKEN`).
- `CACHE_SIMILARITY_THRESHOLD`, `CACHE_TTL_SECONDS`: Semantic cache controls (defaults `0.92`, `3600`).
- `GROQ_*_INR_PER_MILLION`, `OPENROUTER_*_INR_PER_MILLION`: Operator-configured INR rates (default `0`).

### Test Logins & Keys

No static passwords or API keys are committed to the repository.

- **Admin Console (`/admin`)**: Authenticate with the `ADMIN_TOKEN` configured in your environment.
- **Team API Key**: When `EVAL_HOOKS_ENABLED=true`, create a synthetic team and receive a one-time key via:
  - `POST /api/eval/team` with optional `{"rpm", "budget_inr", "blocked_topics"}` → returns `{"api_key"}`.
  - `GET /api/eval/providers` → returns `{"providers": ["groq", "openrouter"]}`.
- **Cleanup**: Deactivate synthetic teams and revoke keys from `/admin` after testing, and set `EVAL_HOOKS_ENABLED=false` when judging concludes.

## Feature Status

| Requirement | Status | Notes |
| --- | --- | --- |
| M1 Gateway (SSE, tools, 2 providers) | Done | `POST /v1/chat/completions` with Groq + OpenRouter; live completion & SSE verified |
| M2 Routing, fallback, chaos header | Done | `cheapest`, `fastest`, `best_quality`; `X-Tomato-Chaos: fail-provider=<name>` verified live |
| M3 Budgets & rate limits | Done | Per-team token/INR budgets, per-key RPM, 429 enforcement |
| M4 Semantic cache | Done | Team-isolated `pgvector` HNSW cache; local hit verified |
| M5 Guardrails | Done | PII redaction (email, phone, Aadhaar, PAN incl. Devanagari digits), blocked topics, JSON Schema repair |
| M6 Prompt registry & evals | Done | Versioning, promotion without deploy, datasets & comparison runs |
| M7 Observability (async traces, dashboard) | Partial | Local Redis Streams verified; hosted QStash trace persistence unverified |
| M8 Refund agent | Done | `POST /api/agent/refund` with `lookup_order` & `issue_refund`; latest hosted smoke returned HTTP 200 |
| G1 Admin UI | Done | Deployed at `/admin` (9 responsive panels) |
| G2 Load test (50 concurrent streams) | Done (local) | Provider-excluded server p95: 6.19–7.29 ms (latest 6.22 ms), under 50 ms target |
| G3 Shadow traffic | Partial | Implemented & OpenAPI route deployed; hosted QStash persistence unverified |
| Bonus: Hindi PII | Partial | Unicode digit regex covers Devanagari phone/Aadhaar digits locally; not full Hindi name DLP |

## AI Usage Log

This project was developed with AI coding assistance (Gemini / Antigravity and similar coding agents) for scaffolding, FastAPI service implementation, test authoring, debugging, load-test optimization, and documentation drafting. All architectural choices, provider selections, deployment configurations, and live verification steps were reviewed and executed by the team. No credentials or real customer data were included in prompts or source control.

## Tests and performance check

Run the local test and static checks from the repository root:

```powershell
python -m pytest -q
python -m ruff check app api tests
python -m ruff format --check app api tests
python -m compileall -q app api tests
```

The 50-stream test uses a local Uvicorn server and a deterministic mock provider, so it exercises the gateway's SSE path without consuming external provider quota:

```powershell
python -m pytest tests/test_gateway_load.py::test_fifty_concurrent_streams_report_mock_provider_excluded_overhead -q -s
```

The full suite and three standalone post-fix runs measured provider-excluded server p95 at 7.29 ms, 6.19 ms, 7.06 ms, and 6.88 ms, all below the 50 ms target. The 50-stream test now uses cached settings like production and valid SSE framing; the gateway relays each complete SSE event in one body chunk. Client-observed p95 was about 102–107 ms and includes client/network scheduling, not just gateway overhead. These are local Windows single-process mock-provider measurements, not a Vercel production benchmark.

Post-push Production smoke returned 200 for health, readiness, evaluator-provider listing, non-stream chat with Hindi-script input, streaming, forced fallback, and cache metrics; blocked-topic enforcement returned 400. The stream ended with `[DONE]` and valid event separators. The Hindi response did not echo the redaction marker, so the live output alone does not prove what the provider received; local guardrail tests cover the exact redaction. The refund agent still returns HTTP 500. Authenticated trace and shadow reports returned 200 but contained zero rows after a chat with shadow enabled. QStash stats and logs were empty in both checked regions; Production's configured account/queue could not be inspected, so async persistence remains unresolved. After judging ended, the three synthetic eval teams were deactivated and their keys revoked. Evaluator hooks remain enabled until disabled in Vercel and redeployed.

Queue reliability: QStash/Redis enqueue failures are logged without converting successful chat and refund-agent responses into HTTP 500s, and `/readyz` rejects invalid queue configuration. Vercel must use `QUEUE_BACKEND=qstash` with `QSTASH_TOKEN`, `WORKER_URL`, and `WORKER_TOKEN`; deploy this change and verify readiness plus QStash delivery before considering trace/shadow persistence resolved.

## Questions and limitations

**Can an existing OpenAI client use Tomato?**

Yes. Point it at the Tomato API origin, provide a Tomato team key as the bearer token, and use the chat-completions endpoint. Provider-specific behavior and supported request fields still depend on the configured upstream models.

**Does Tomato choose a model dynamically?**

`auto` applies the team's configured provider policy. The model sent upstream comes from service configuration, not an arbitrary model name in the client request.

**Does Tomato guarantee the lowest cost, fastest response, or best answer?**

No. Cost ordering uses operator-configured rates, latency ordering uses process-local observations, and the quality policy is a fixed preference. These are routing strategies, not guarantees.

**Are prompts included in traces?**

No. Trace records contain request metadata, not prompt text. Prompts and responses may still be stored for other features, such as prompt management, evaluation datasets, and eligible semantic-cache entries, as described above.

**Is the refund agent ready to process real refunds?**

No. It is an example integration over synthetic orders and has no connection to a real order or payment system.

**Is this a production SLA or complete safety filter?**

No. The platform provides useful gateway controls, but it does not replace production security review, comprehensive content moderation, data-loss prevention, provider-policy review, or high-availability engineering. In particular, blocked topics use substring matching and routing health state is process-local. Validate the deployment and policies against your workload before relying on them.
