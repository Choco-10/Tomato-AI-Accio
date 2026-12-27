# Tomato AI Platform

An OpenAI-compatible LLM gateway and internal AI platform for the Accio AI Open Hackathon. The goal is a working, judge-testable implementation of routing, resilience, budgets, semantic caching, guardrails, prompt management, evaluations, async traces, and a refund-resolution agent.

> **Project status:** Groq and OpenRouter Free are configured for chat, with Gemini retained only for cache embeddings. A live Groq completion, SSE stream, forced Groq-to-OpenRouter fallback, and asynchronous trace persistence have now been verified locally. The hosted deployment and 50-stream load test remain unverified. The local admin API is currently disabled because `ADMIN_TOKEN` is still `change-me`; set a real value before using the admin UI or deploying. See [prompt.md](./prompt.md) for the handoff status.

## Guides

- [Deployment guide](./DEPLOYMENT.md): local Docker Compose setup, hosted Vercel/Neon/Upstash setup, environment variables, smoke tests, and troubleshooting.
- [Code guide](./CODE_GUIDE.md): module and function reference, API routes, data model, and end-to-end workflows.

## Selected stack

- **Application:** Python + FastAPI
- **Database:** PostgreSQL with pgvector
- **Rate limits and response cache:** Redis
- **Local async jobs:** Redis Streams
- **Hosted async jobs:** Upstash QStash callbacks (serverless workers cannot continuously poll Redis Streams)
- **Chat providers:** Groq (`openai/gpt-oss-120b`) + OpenRouter free-model router (`openrouter/free`)
- **Cache embeddings:** Gemini Embedding 2 (`gemini-embedding-2`); not used for chat completions
- **Hosted demo target:** Vercel Hobby for the FastAPI app, Neon Free for PostgreSQL, and Upstash Free for Redis/QStash
- **Local development:** Docker Compose

The hosted path is intended for a hackathon demo, not a production SLA. Free-tier quotas, model availability, acceptable-use terms, and platform limits can change. The application must not silently switch to paid models or services. Keep provider keys in environment variables and use synthetic data only.

## Architecture

```text
OpenAI SDK / Tomato refund agent
              |
              v
      FastAPI gateway --------------> Groq / OpenRouter
              |                         (routing, fallback,
              |                          retries, guardrails)
              +---- Redis (limits/cache; Gemini embeddings)
              |
              +---- async job queue ----> trace/eval worker ----> PostgreSQL
              |        local: Streams
              |        hosted: QStash
              |
     control-plane API + admin UI
       (teams, keys, budgets, policies,
        prompt versions, eval datasets)
```

The request path should enqueue telemetry and return without waiting for trace persistence. A team-scoped key authenticates each gateway request. The `auto` model is resolved from that team's active routing policy.

Circuit-breaker state and learned latency are process-local, so they reset on serverless cold starts and are not shared across Vercel instances. Redis remains the shared store for rate-limit counters and cache metrics.

## Hackathon hosting options

| Option | Advantages | Trade-offs |
| --- | --- | --- |
| **Vercel + Neon + Upstash (recommended)** | Lowest-friction $0 demo path; Vercel serves FastAPI functions, Neon Free currently advertises 1 GB Postgres and pgvector, Upstash Free currently advertises 250 MB Redis / 500K commands monthly and 1,000 QStash messages daily. | Serverless cold starts and quotas; workers need queue-triggered callbacks rather than a continuously running process. Each vendor has separate limits and terms. |
| **AWS** | More control over networking, workers, and service boundaries. | More setup and billing risk; a durable always-on multi-service deployment should not be assumed to fit within $5/month. Free credits/free-tier eligibility vary and may expire. |
| **Docker Compose** | Reproducible local gateway, database, Redis, and workers without hosting charges. | Not a public demo URL; requires a machine to remain running. |

For this hackathon, start with Docker Compose and make the app deployable to Vercel plus free external services. Check the current plan limits before deployment; do not provision paid resources without explicit approval. Vercel Hobby is intended for personal, non-commercial use, so confirm the plan terms fit the hackathon use.

Free provider access is rate-limited and can change. Keep the Groq account on its free plan (do not upgrade or enable pay-as-you-go) and use `OPENROUTER_MODEL=openrouter/free`; provider limits are organization- and model-specific. Gemini is used only for cache embeddings; its free tier may use submitted content to improve Google products, so keep all data synthetic. When all configured free routes fail, the gateway returns an error rather than intentionally switching models.

## Implemented capability surface

- `POST /v1/chat/completions`: OpenAI-compatible requests, streaming SSE, tool calls, and per-team bearer keys.
- Provider routing by team policy (`cheapest`, `fastest`, `best_quality`) with retries, backoff, circuit breaking, and fallback. Completion timeout is configurable with `PROVIDER_TIMEOUT_SECONDS` (default 30 seconds), with one retry per provider before failover.
- Per-team request/token/INR budgets and per-key RPM enforcement.
- Team-isolated semantic response cache with an embedding similarity threshold, TTL, and hit-rate metric.
- PII redaction before provider calls and in traces; blocked-topic policies; JSON Schema validation and one repair retry.
- Versioned prompts, datasets, model/prompt evaluation runs, and promotion without deployment.
- Async request traces and a dashboard for latency percentiles, errors, spend, routing, and cache behavior.
- Refund-resolution agent using mock orders and gateway-only model access.
- Optional evaluation hooks, enabled only with an explicit environment flag:
  - `POST /api/eval/team` with optional `rpm`, `budget_inr`, and `blocked_topics` returns an `api_key`.
  - `GET /api/eval/providers` returns provider names accepted by `X-Tomato-Chaos: fail-provider=<name>`.

## Verified locally

- Docker Compose starts the gateway, control plane, PostgreSQL, Redis, and worker; gateway `/readyz` returned `ready`, and all five services were running after the latest container recreation.
- With the local Groq key loaded, a real `model: "auto"` completion succeeded through Groq, SSE completed with `[DONE]`, and `X-Tomato-Chaos: fail-provider=groq` succeeded through OpenRouter. The queued traces recorded both `groq` and `openrouter` (fallback=true).
- The live model uses completion tokens for reasoning: an intentionally small `max_tokens=32` ended with `finish_reason=length` and no final content; the same smoke test succeeded with `max_tokens=256`.
- Evaluation hooks are currently disabled (`EVAL_HOOKS_ENABLED=false`), so their routes return 404 until explicitly enabled. Admin routes are also unavailable while `ADMIN_TOKEN=change-me`; neither setting was changed during verification.
- Before the Groq migration, an eval run completed four comparisons using Gemini and OpenRouter. OpenRouter judged the single dataset example correct for both prompt versions; Gemini returned one provider error per version. This is not a quality benchmark. The current eval defaults are Groq and OpenRouter.
- `python -m pytest -q` — 18 passed; Ruff check, format check, and `compileall` passed.
- The Vercel/Neon/Upstash hosted deployment and 50-stream load test have not been performed.

### Gemini inference diagnosis

Earlier calls timed out through both Gemini's native API and its OpenAI-compatible API. The gateway's OpenAI-compatible URL and Bearer authentication match Google's documented format, so there is no obvious endpoint/auth mismatch in the code. Google's troubleshooting docs warn that `models.list` success only proves the key exists; it does not prove the project is eligible to run inference, and imported projects may need verification for free-tier access. Gemini 3.x thinking can also increase latency. The exact cause remains unconfirmed; Gemini is now used only for cache embeddings.

## Local development

Requirements: Python 3.12+, Docker Compose, a Groq free-plan API key, an OpenRouter API key using its free route, and a Gemini API key for semantic-cache embeddings.

1. Copy `.env.example` to `.env`; set `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY` (embeddings only), and a non-default `ADMIN_TOKEN`. Keep Groq on its free plan; `GROQ_MODEL` defaults to `openai/gpt-oss-120b` and `OPENROUTER_MODEL` to `openrouter/free`. Set `EVAL_HOOKS_ENABLED=true` only when running the hackathon test hooks.
2. Start the database, Redis, gateway, and Redis Streams worker:

   ```powershell
   Copy-Item .env.example .env
   # Edit .env and add your provider keys/admin token.
   docker compose up --build -d
   ```

3. Create a demo team and save the one-time API key printed by the command:

   ```powershell
   docker compose exec gateway python -m app.seed_demo
   ```

4. Open `http://localhost:8001/admin` for the dashboard and team/key/prompt controls. The gateway API docs are at `http://localhost:8000/docs`; control-plane API docs are at `http://localhost:8001/docs`.

Run the focused test suite and lint:

```powershell
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check app api tests
python -m ruff format --check app api tests
```

Example OpenAI-compatible call:

```powershell
$headers = @{ Authorization = "Bearer <team-api-key>" }
$body = @{
  model = "auto"
  messages = @(@{ role = "user"; content = "Hello from Tomato" })
} | ConvertTo-Json -Depth 10
Invoke-RestMethod -Uri "http://localhost:8000/v1/chat/completions" `
  -Method Post -Headers $headers -ContentType "application/json" -Body $body
```

For SSE, add `stream = $true` to the PowerShell body. To exercise fallback, add `X-Tomato-Chaos: fail-provider=groq` to the gateway request headers; the request should route to OpenRouter. The refund agent endpoint is `POST http://localhost:8000/api/agent/refund` with `{"customer_message":"Please refund order TOM-1001"}` and the same team bearer key. It uses mock orders seeded at startup.

The eval hooks are deliberately opt-in:

- `POST /api/eval/team` accepts optional `rpm`, `budget_inr`, and `blocked_topics`; its exact response is `{"api_key":"..."}`.
- `GET /api/eval/providers` lists the accepted chaos-provider names.

## Vercel free-tier deployment (best fit for this hackathon)

Vercel serves the FastAPI app as functions; use external free services for durable state:

1. Create a Neon Free PostgreSQL project (currently 1 GB/project), and enable `vector` in the database.
2. Create an Upstash Redis Free database for RPM and cache metrics. Configure Upstash QStash for hosted async trace/eval jobs; set `QUEUE_BACKEND=qstash`.
3. Deploy this repository to Vercel with `APP_ENV=vercel`, `DATABASE_URL` using the SQLAlchemy `postgresql+asyncpg://` driver, and `REDIS_URL` from Upstash.
4. Set provider keys, `ADMIN_TOKEN`, `WORKER_TOKEN`, `WORKER_URL` to the deployed site's origin (no trailing slash), `QSTASH_TOKEN`, and `EVAL_HOOKS_ENABLED=true` if the evaluator requires the hooks. QStash forwards `X-Tomato-Worker-Token` to `/internal/jobs`.
5. Set `GROQ_API_KEY`, `GROQ_MODEL`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL=openrouter/free`, and `GEMINI_API_KEY` (embeddings only), along with the admin/worker/QStash settings above. Keep Groq on its free plan and do not enable paid OpenRouter models.

This serverless setup is a best-effort judging/demo target, not production hosting. Free service quotas can change or pause; Vercel functions have execution limits and cold starts; QStash is used instead of a long-running hosted worker. The Vercel deployment has not been smoke-tested from this workspace. Vercel Hobby is for personal, non-commercial use—check the current terms for the hackathon.

AWS is not the recommended route for this budget. It offers more control, but a durable always-on gateway plus database, Redis, and workers is not a dependable $5/month deployment; free credits are temporary and account/region-dependent. Docker Compose remains the no-hosting-cost local alternative.

Never commit `.env` files or real provider credentials. This implementation is for synthetic hackathon data only; free-provider terms may allow human review or use of prompts to improve the provider's services.

## Free-tier references

- [Vercel Hobby plan](https://vercel.com/docs/plans/hobby)
- [Vercel Python / FastAPI deployment guidance](https://vercel.com/i/best-python-hosting)
- [Groq GPT-OSS 120B model and speed](https://console.groq.com/docs/model/openai/gpt-oss-120b)
- [Groq OpenAI API compatibility](https://console.groq.com/docs/openai)
- [Groq rate limits](https://console.groq.com/docs/rate-limits)
- [Gemini Embedding 2 model](https://ai.google.dev/gemini-api/docs/models/gemini-embedding-2)
- [Gemini API troubleshooting](https://aistudio.google.com/docs/troubleshooting)
- [Gemini API key and project setup](https://aistudio.google.com/docs/api-key)
- [Gemini OpenAI-compatible API](https://aistudio.google.com/docs/openai)
- [Neon pricing and plan limits](https://neon.com/pricing)
- [Neon pgvector documentation](https://neon.com/docs/extensions/pgvector)
- [Upstash Redis pricing](https://upstash.com/pricing/redis)
- [Upstash QStash pricing](https://upstash.com/pricing/qstash)

Plan limits and product terms are time-sensitive; re-check them before deploying.
