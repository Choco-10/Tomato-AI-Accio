# Tomato AI Platform — Handoff Prompt and Progress

This file is the source of truth for continuing the implementation in a later session or handing the project to another contributor. Update the progress table and decisions whenever scope or implementation status changes.

## Objective

Build the platform described in the repository README for the Accio AI Open Hackathon. Deliver a working OpenAI-compatible gateway plus control plane, asynchronous telemetry/evaluation path, and a refund-resolution reference agent. Prioritize a demonstrable end-to-end flow and keep the architecture honest about free-tier limits.

## Confirmed decisions

- Application stack: Python + FastAPI.
- Storage/cache: PostgreSQL + pgvector and Redis.
- Local async work: Redis Streams.
- Hosted async work: queue-triggered callbacks (QStash) because Vercel functions cannot depend on an always-running Redis Streams consumer.
- Chat providers: Groq (`openai/gpt-oss-120b`) and OpenRouter (`openrouter/free`).
- Gemini is retained only for cache embeddings (`gemini-embedding-2`); do not route chat completions to Gemini.
- Groq is a latency-oriented free-plan candidate, not a guaranteed model-quality improvement; limits vary by model and organization. Keep the Groq account on its free plan.
- Re-check free-plan/model availability and account-specific limits before a judging session.
- Target audience: hackathon judges; synthetic data; best-effort demo, no uptime/SLA promise.
- Cost requirement: keep infrastructure and model use on free tiers; maximum stated deployment budget is USD $5/month. Do not silently create paid resources or use paid model routes.
- Preferred hosted experiment: Vercel Hobby + Neon Free + Upstash Free. Docker Compose must remain a practical local fallback.
- No credentials or real customer data in source control, logs, traces, or examples.

## Working constraints

1. Preserve the OpenAI chat-completions contract, including streaming and tool calls.
2. The chaos header `X-Tomato-Chaos: fail-provider=<name>` must trigger provider failure for that request; fallback must use another configured provider when possible.
3. `model: "auto"` resolves through the requesting team's policy.
4. Test hooks are opt-in through an environment flag and retain their exact paths and response shapes.
5. Trace persistence is asynchronous and must not block a successful model response.
6. Enforce tenant isolation for keys, budgets, traces, prompts, and semantic-cache entries.
7. Free model routes and vendor free tiers are best-effort. Surface quota/provider errors; never silently use a paid route.
8. Update README run/deploy instructions and this progress record as real implementation details become known.

## Progress

| Area | Status | Handoff notes |
| --- | --- | --- |
| Stack/deployment choices | Done | See confirmed decisions above. |
| README architecture and hosting trade-offs | Done | Includes implementation surface, PowerShell setup/call examples, hosting limits, and synthetic-data caveats. |
| Application scaffold and local services | Implemented; local startup smoke-tested | FastAPI services, Docker Compose, PostgreSQL schema bootstrap, env example. Health/readiness passed for gateway and control plane. |
| OpenAI-compatible gateway/providers | Implemented; live Groq completion verified | Groq uses the OpenAI-compatible API; a live `model: "auto"` request succeeded after recreating the services with the current `.env`. OpenRouter remains the fallback. |
| Routing/resilience/chaos behavior | Implemented; live fallback verified | `X-Tomato-Chaos: fail-provider=groq` returned a successful OpenRouter response; the async trace recorded `openrouter`, `success`, and `fallback=true`. Gemini remains only for embeddings. |
| Keys, budgets, rate limits, accounting | Implemented; local DB integration partial | Hashed per-team keys, per-key RPM, monthly token/INR accounting. Local team creation and authenticated gateway calls work. |
| PII/blocked topics/schema repair | Implemented; unit-tested | Redacts phone/email/Aadhaar/PAN from provider inputs; blocks topics; one repair attempt. |
| Semantic cache | Implemented; local hit verified | Repeated request returned a cache hit; team isolation, threshold/TTL, and hit-rate metric are implemented. |
| Prompts and evaluation runner | Implemented; local worker run completed | Prompt creation/listing/promotion worked. Earlier one-example eval used Gemini + OpenRouter; current defaults are Groq + OpenRouter and require a Groq key for live comparison. |
| Async traces and dashboard | Implemented; local queue verified | Trace persistence and eval processing ran through Redis Streams; a pending eval was recovered after worker restart and the queue drained. Hosted QStash remains unverified. |
| Refund agent | Implemented; local end-to-end flow verified | The agent used the gateway and invoked mock-order lookup/refund tools. |
| Eval hooks, tests, deploy docs | Implemented; deployment guides added | Hook routes remain present but currently return 404 because `EVAL_HOOKS_ENABLED=false`. Local admin routes are unavailable because `ADMIN_TOKEN=change-me`. Both are deliberate safe defaults; set them appropriately before judging/deploying. The GitHub repository is public, but these local changes are not committed or pushed. |

## Suggested execution order

1. Review the worktree, then commit/push the docs and implementation to the public repository when authorized.
2. Replace the local/default admin token with a strong secret; enable evaluation hooks only when the evaluator needs them.
3. Configure Neon, Upstash Redis/QStash, Vercel, and provider environment variables without exposing credentials.
4. Deploy the hosted app and run its readiness, gateway, queue callback, and evaluator-hook smoke tests.
5. Run a 50-stream load test and record measured gateway overhead before making any throughput claims.

## Handoff checklist

- [x] Read the latest README and inspect the worktree before editing.
- [x] Update the relevant progress row and record verification results.
- [x] Run focused tests for changed behavior; record exact commands and results below.
- [x] Do not claim a feature or hosting path is verified until it has actually been run.
- [x] Keep provider secrets out of tracked files and use synthetic data.

## Verification log

- Documentation baseline created before implementation; README now reflects the implemented surfaces and Windows-friendly local call example.
- Latest validation after the Groq provider migration: `python -m pytest -q` — 18 passed; `python -m ruff check app api tests`, `python -m ruff format --check app api tests`, and `python -m compileall -q app api tests` all passed.
- Latest validation: gateway/control-plane OpenAPI contract-path assertions — passed.
- Latest local Compose validation: config check and rebuild passed; gateway `/readyz` returned `ready`, Postgres/Redis reported healthy, and all five services remained up.
- Latest live provider check: recreated gateway/control-plane/worker to load the current `.env`; Groq key presence was confirmed without displaying it and `/readyz` returned `ready`. A Groq completion through `/v1/chat/completions` returned content and usage; a real SSE request returned HTTP 200 and `[DONE]`; forced Groq failure completed through OpenRouter. The worker persisted Groq and fallback traces. The direct `max_tokens=32` probe exhausted its budget on reasoning tokens (`finish_reason=length`, 30 reasoning tokens); use a larger completion budget for this model.
- Gemini diagnosis from official docs: the code's OpenAI-compatible URL/auth matches Google's sample. Google says `models.list` success does not prove inference eligibility; project verification/free-tier eligibility and Gemini 3.x thinking latency are plausible checks, not confirmed causes. Previous native and compatibility calls timed out. Gemini remains embeddings-only.
- API smoke: SSE ended with `[DONE]`; the refund agent used its lookup/refund tools; prompt versions were created/promoted; a repeated request hit the semantic cache; both opt-in eval hooks returned the expected shapes.
- Evaluation smoke before migration: the worker completed four comparisons (two prompt versions × Gemini/OpenRouter). OpenRouter was correct on the one judged example for each version; Gemini had one provider error per version. Current eval defaults have been changed to Groq/OpenRouter.
- Eval latency reporting now includes elapsed time for failed provider attempts; its regression test passes.
- Local deployment gating discovered during that check: `EVAL_HOOKS_ENABLED=false` makes the test-hook endpoints return 404, and `ADMIN_TOKEN=change-me` makes admin APIs return 503. The workspace `.env` was not modified; set a unique admin token and opt in to hooks only if needed.
- The GitHub repository is currently public, but this worktree has not been committed or pushed; the repo's creation date was not checked against the brief unlock date. External deployment still requires configuring Neon/Upstash/QStash/Vercel environment and deploying. Hosted deployment, hosted queue callbacks, and a 50-stream load test are not verified. No secrets were copied into this file or printed.
