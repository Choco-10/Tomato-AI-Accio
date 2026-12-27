import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse
from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TeamAuth, create_api_key, hash_api_key, require_admin, require_team
from app.database import get_session
from app.db_models import (
    ApiKey,
    EvalDataset,
    EvalRun,
    PromptVersion,
    ShadowComparison,
    Team,
    Trace,
)
from app.job_queue import QueueError, enqueue_job
from app.schemas import (
    EvalDatasetRequest,
    EvalRunRequest,
    PromptCreateRequest,
    TeamCreateRequest,
    TeamUpdateRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter()
AdminDep = Annotated[None, Depends(require_admin)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
TeamDep = Annotated[TeamAuth, Depends(require_team)]


def _team_dict(team: Team) -> dict[str, Any]:
    return {
        "id": team.id,
        "name": team.name,
        "rpm": team.rpm,
        "budget_inr": float(team.budget_inr),
        "spent_inr": float(team.spent_inr),
        "token_budget": team.token_budget,
        "tokens_used": team.tokens_used,
        "blocked_topics": team.blocked_topics or [],
        "routing_policy": team.routing_policy,
        "active": team.active,
    }


@router.get("/admin", response_class=HTMLResponse)
async def admin_page() -> str:
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="theme-color" content="#090b12">
<title>Tomato AI // Control Room</title>
<style>
:root{
color-scheme:dark;
--bg:#090b12;
--panel:#10141f;
--line:#252c3b;
--muted:#8992a8;
--text:#edf0f7;
--lime:#c7ff4a;
--pink:#ff4fd8;
--cyan:#4de6ff;
--red:#ff657a}

*{
box-sizing:border-box}
body{
margin:0;
min-height:100vh;
color:var(--text);
font:15px 'Space Grotesk',
system-ui,
sans-serif;
background:radial-gradient(ellipse at 12% 0%,
#162331 0,
transparent 36%),
radial-gradient(ellipse at 90% 8%,
#24152c 0,
transparent 28%),
var(--bg)}

body:before{
position:fixed;
inset:0;
z-index:-1;
content:"";
pointer-events:none;
background-image:linear-gradient(#ffffff05 1px,
transparent 1px),
linear-gradient(90deg,
#ffffff05 1px,
transparent 1px);
background-size:36px 36px;
mask-image:linear-gradient(to bottom,
#0008,
transparent 85%)}

.shell{
width:min(1180px,
calc(100% - 40px));
margin:auto;
padding:34px 0 64px}
.topbar{
display:flex;
justify-content:space-between;
align-items:center;
gap:20px;
margin-bottom:42px}

.brand{
display:flex;
align-items:center;
gap:12px;
font:500 13px 'DM Mono',
monospace;
letter-spacing:.12em;
text-transform:uppercase}
.brand-mark{
display:grid;
place-items:center;
width:38px;
height:38px;
color:var(--bg);
font-weight:700;
background:var(--lime);
clip-path:polygon(0 0,
100% 0,
100% 78%,
78% 100%,
0 100%)}

.status{
display:flex;
align-items:center;
gap:9px;
color:var(--muted);
font:12px 'DM Mono',
monospace;
text-transform:uppercase;
letter-spacing:.08em}
.status:before{
width:8px;
height:8px;
border-radius:50%;
background:var(--pink);
box-shadow:0 0 12px var(--pink);
content:""}

.eyebrow{
margin:0 0 10px;
color:var(--lime);
font:12px 'DM Mono',
monospace;
letter-spacing:.16em;
text-transform:uppercase}
h1{
max-width:760px;
margin:0;
font-size:clamp(36px,
6vw,
68px);
line-height:.98;
letter-spacing:-.055em}
h1 span{
color:var(--lime)}
.intro{
max-width:650px;
margin:18px 0 30px;
color:#aab2c5;
font-size:16px;
line-height:1.65}

.auth{
display:grid;
grid-template-columns:minmax(220px,
1fr) auto;
align-items:end;
gap:14px;
padding:18px;
border:1px solid #39424f;
background:#0d111bd9;
box-shadow:0 0 28px #c7ff4a0a}

.auth-copy{
grid-column:1/-1}
.auth-copy > strong{
display:block;
font-size:15px}
.auth-copy p strong{
display:inline;
color:var(--pink)}
.auth-copy p,
.hint{
margin:5px 0 0;
color:var(--muted);
font-size:13px;
line-height:1.5}
.auth-copy code,
.hint code{
color:var(--cyan);
font:12px 'DM Mono',
monospace}

.grid{
display:grid;
grid-template-columns:repeat(12,
minmax(0,
1fr));
gap:18px;
margin-top:22px}
.panel{
min-width:0;
padding:22px;
border:1px solid var(--line);
background:linear-gradient(145deg,
#131925f2,
#0d1119f2);
box-shadow:0 14px 45px #0003}
.panel h2{
margin:0;
font-size:19px;
letter-spacing:-.02em}
.panel-head{
display:flex;
align-items:center;
gap:12px;
margin-bottom:17px}
.index{
color:var(--pink);
font:12px 'DM Mono',
monospace}
.dashboard{
grid-column:span 5}
.teams{
grid-column:span 7}
.create{
grid-column:span 6}
.keys{
grid-column:span 6}
.prompts{
grid-column:1/-1}
.traces,
.shadow,
.evals,
.agent{
grid-column:1/-1}

.metrics{
display:grid;
grid-template-columns:repeat(2,minmax(0,1fr));
gap:10px;
margin:16px 0}
.metric{
min-width:0;
padding:13px;
border:1px solid #283142;
background:#0b0f18}
.metric span{
display:block;
color:var(--muted);
font:10px 'DM Mono',monospace;
letter-spacing:.08em;
text-transform:uppercase}
.metric strong{
display:block;
margin-top:7px;
color:var(--lime);
font:600 21px 'DM Mono',monospace;
overflow-wrap:anywhere}
.team-spend{
margin:10px 0}
.table-wrap{
max-width:100%;
overflow:auto;
border:1px solid #202838;
background:#090c13}
table{
width:100%;
border-collapse:collapse;
font:11px/1.5 'DM Mono',monospace;
text-align:left}
th,
td{
padding:10px 12px;
border-bottom:1px solid #202838;
vertical-align:top;
white-space:nowrap}
th{
position:sticky;
top:0;
background:#111722;
color:var(--cyan);
font-size:10px;
text-transform:uppercase}
td{
color:#c9d2e5}
tr:last-child td{
border-bottom:0}
.nav{
display:flex;
flex-wrap:wrap;
gap:8px;
margin:-20px 0 24px}
.nav a{
padding:8px 10px;
border:1px solid var(--line);
color:#b6bfd1;
font:10px 'DM Mono',monospace;
text-decoration:none;
text-transform:uppercase}
.nav a:hover,
.nav a:focus-visible{
border-color:var(--cyan);
color:var(--cyan)}
.auth-actions{
display:flex;
flex-wrap:wrap;
gap:10px}
.status.connected:before{
background:var(--lime);
box-shadow:0 0 12px var(--lime)}
.status.failed:before{
background:var(--red);
box-shadow:0 0 12px var(--red)}
.data.compact{
min-height:54px;
max-height:260px}
.notice{
margin:12px 0 0;
padding:10px 12px;
border-left:2px solid var(--cyan);
background:#4de6ff0b;
color:#aab2c5;
font-size:12px;
line-height:1.55}

.field-grid{
display:grid;
grid-template-columns:repeat(2,
minmax(0,
1fr));
gap:13px}
.field{
display:flex;
min-width:0;
flex-direction:column;
gap:7px}
.field.full{
grid-column:1/-1}
label{
color:#c7ccda;
font-size:12px;
font-weight:600;
letter-spacing:.03em}
.field-note{
color:var(--muted);
font-size:11px;
font-weight:400}

input,
select,
textarea{
width:100%;
min-height:42px;
padding:10px 12px;
border:1px solid #30394a;
border-radius:2px;
outline:none;
background:#0a0d15;
color:var(--text);
font:13px 'DM Mono',
monospace}
textarea{
min-height:105px;
resize:vertical}
input:focus,
select:focus,
textarea:focus{
border-color:var(--cyan);
box-shadow:0 0 0 2px #4de6ff1a}
input::placeholder,
textarea::placeholder{
color:#687187}

button{
min-height:42px;
padding:10px 15px;
border:1px solid var(--lime);
border-radius:2px;
background:var(--lime);
color:#11150b;
font:700 12px 'DM Mono',
monospace;
letter-spacing:.04em;
text-transform:uppercase;
cursor:pointer;
transition:transform .15s,
box-shadow .15s}
button:hover{
transform:translateY(-1px);
box-shadow:0 0 18px #c7ff4a36}
button.secondary{
border-color:#414b5d;
background:#171d29;
color:var(--text)}
button.secondary:hover{
border-color:var(--cyan);
box-shadow:0 0 18px #4de6ff20}
.actions{
display:flex;
flex-wrap:wrap;
gap:10px;
margin-top:16px}

.data{
min-height:92px;
max-height:310px;
margin:12px 0 0;
padding:14px;
overflow:auto;
border:1px solid #202838;
background:#090c13;
color:#c9d2e5;
white-space:pre-wrap;
overflow-wrap:anywhere;
font:12px/1.6 'DM Mono',
monospace}
.empty{
color:#778198}
.divider{
height:1px;
margin:21px 0;
background:var(--line)}

.key-dialog{
width:min(560px,
calc(100% - 28px));
max-width:560px;
padding:0;
border:1px solid var(--pink);
background:linear-gradient(145deg,
#171522,
#0d1119);
color:var(--text);
box-shadow:0 0 50px #ff4fd833}
.key-dialog::backdrop{
background:#05060be8;
backdrop-filter:blur(7px)}
.key-dialog-content{
padding:24px}
.key-dialog h2{
margin:4px 0 10px;
font-size:24px;
line-height:1.15}
.key-title{
margin:0 0 7px;
color:var(--lime);
font:12px 'DM Mono',
monospace;
letter-spacing:.08em;
text-transform:uppercase}
.key-warning{
margin:0 0 12px;
color:#c4bbca;
font-size:12px;
line-height:1.5}
.key-value{
display:block;
margin:14px 0;
padding:12px;
border:1px solid #3a3444;
background:#090b12;
color:var(--cyan);
overflow-wrap:anywhere;
font:12px/1.6 'DM Mono',
monospace;
user-select:all;
cursor:text}
.key-copy-status{
min-height:20px;
margin:8px 0;
color:var(--lime);
font-size:12px}

.error{
color:var(--red)}
.footer{
margin-top:28px;
color:#667087;
font:11px 'DM Mono',
monospace;
letter-spacing:.05em}

@media(max-width:760px){
.shell{
width:min(100% - 26px,
600px);
padding-top:20px}
.topbar{
margin-bottom:34px}
.auth{
grid-template-columns:1fr}
.auth-copy{
grid-column:auto}
.auth button{
width:100%}
.dashboard,
.teams,
.create,
.keys{
grid-column:1/-1}
.metrics{
grid-template-columns:repeat(2,minmax(0,1fr))}
.panel{
padding:18px}
}

@media(max-width:430px){
.field-grid{
grid-template-columns:1fr}
.field.full{
grid-column:auto}
.brand{
font-size:11px}
.status{
font-size:10px}
.key-dialog-content{
padding:18px}
}

</style></head>
<body>
<main class="shell">
<header class="topbar">
<div class="brand">
<span class="brand-mark">T</span>
<span>TOMATO AI <span style="color:var(--muted)">/ CONTROL ROOM</span>
</span>
</div>
<div class="status" id="connection-status" role="status" aria-live="polite">Not connected</div>
</header>
<p class="eyebrow">Gateway operations // 01</p>
<h1>Command your<br>
<span>AI platform.</span>
</h1>
<p class="intro">Manage teams, access keys, budgets, routing policies, and prompts from one
control surface. Explore telemetry, evaluation runs, shadow comparisons, and the synthetic
refund agent from this responsive operations console.</p>
<nav class="nav" aria-label="Control room sections">
<a href="#overview">Overview</a>
<a href="#team-management">Teams</a>
<a href="#trace-explorer">Traces</a>
<a href="#shadow-report">Shadow</a>
<a href="#evaluation-tools">Evaluations</a>
<a href="#refund-demo">Refund demo</a>
</nav>
<section class="auth" aria-label="Admin authentication">
 <div class="auth-copy">
<strong>Admin access</strong>
<p>This token unlocks this dashboard only. It is <strong>not</strong> the Team API key used
by your app to call the gateway.</p>
</div>
 <div class="field">
<label for="token">ADMIN_TOKEN <span class="field-note">from deployment settings</span>
</label>
<input id="token" type="password" autocomplete="current-password"
placeholder="Enter your admin token">
</div>
 <div class="auth-actions">
 <button type="button" onclick="loadDashboard()">Connect dashboard</button>
 <button type="button" class="secondary" onclick="disconnectDashboard()">Disconnect</button>
 </div>
</section>
<div class="grid">
 <section class="panel dashboard" id="overview">
<div class="panel-head">
<span class="index">01</span>
<h2>Live metrics</h2>
</div>
<p class="hint">Rolling 24-hour latency, errors, spend, and spend by team.</p>
<div class="metrics" aria-label="24-hour platform metrics">
<div class="metric"><span>Latency p50</span><strong id="metric-p50">--</strong></div>
<div class="metric"><span>Latency p95</span><strong id="metric-p95">--</strong></div>
<div class="metric"><span>Error rate</span><strong id="metric-errors">--</strong></div>
<div class="metric"><span>Spend / 24h</span><strong id="metric-spend">--</strong></div>
</div>
<h3 class="hint">Spend by team</h3>
<div class="table-wrap team-spend" id="spend-by-team" aria-live="polite">
Connect to load spend.</div>
<pre class="data empty" id="dashboard">Awaiting admin authentication...</pre>
</section>
 <section class="panel teams" id="team-management">
<div class="panel-head">
<span class="index">02</span>
<h2>Teams &amp; policies</h2>
</div>
<p class="hint">Team IDs appear in the list below. Use an ID to update settings or create a
key.</p>
<div class="table-wrap" id="teams" aria-live="polite">Connect to load teams...</div>
  <div class="divider">
</div>
<form id="update-team">
<div class="field-grid">
   <div class="field">
<label for="update-team-id">TEAM ID</label>
<input id="update-team-id" name="team_id" placeholder="Paste a team ID" required>
</div>
   <div class="field">
<label for="update-rpm">REQUESTS / MINUTE</label>
<input id="update-rpm" name="rpm" type="number" min="1" placeholder="Keep unchanged">
</div>
   <div class="field">
<label for="update-budget">MONTHLY BUDGET (INR)</label>
<input id="update-budget" name="budget_inr" type="number" min="0" step="0.01"
placeholder="Keep unchanged">
</div>
   <div class="field">
<label for="update-tokens">MONTHLY TOKEN BUDGET</label>
<input id="update-tokens" name="token_budget" type="number" min="0"
placeholder="Keep unchanged">
</div>
   <div class="field">
<label for="update-routing">ROUTING POLICY</label>
<select id="update-routing" name="routing_policy">
<option value="">Keep current</option>
<option value="cheapest">Cheapest</option>
<option value="fastest">Fastest</option>
<option value="best_quality">Best quality</option>
</select>
</div>
   <div class="field">
<label for="blocked-topics">BLOCKED TOPICS <span class="field-note">comma separated</span>
</label>
<input id="blocked-topics" name="blocked_topics" placeholder="Optional policy list">
</div>
  </div>
<div class="actions">
<button>Save team settings</button>
</div>
</form>
 </section>
 <section class="panel create">
<div class="panel-head">
<span class="index">03</span>
<h2>Create a team</h2>
</div>
<p class="hint">A new Team API key will be generated once. Copy and save it securely when
shown.</p>
  <form id="create-team">
<div class="field-grid">
   <div class="field full">
<label for="team-name">TEAM NAME</label>
<input id="team-name" name="name" placeholder="e.g. hackathon-demo" required>
</div>
   <div class="field">
<label for="team-rpm">REQUESTS / MINUTE</label>
<input id="team-rpm" name="rpm" type="number" min="1" value="60" required>
</div>
   <div class="field">
<label for="team-routing">ROUTING POLICY</label>
<select id="team-routing" name="routing_policy">
<option value="cheapest">Cheapest</option>
<option value="fastest">Fastest</option>
<option value="best_quality">Best quality</option>
</select>
</div>
   <div class="field">
<label for="team-budget">MONTHLY BUDGET (INR) <span class="field-note">0 = unlimited</span>
</label>
<input id="team-budget" name="budget_inr" type="number" min="0" step="0.01" value="0">
</div>
   <div class="field">
<label for="team-tokens">MONTHLY TOKEN BUDGET <span class="field-note">0 = unlimited</span>
</label>
<input id="team-tokens" name="token_budget" type="number" min="0" value="0">
</div>
  </div>
<div class="actions">
<button>Create team &amp; API key</button>
</div>
</form>
  <pre class="data empty" id="team-create-result" aria-live="polite">Team creation result
will appear here.</pre>
 </section>
 <section class="panel keys">
<div class="panel-head">
<span class="index">04</span>
<h2>Team API keys</h2>
</div>
<p class="hint">Create a replacement key if you lost the original. Store it securely; only
its prefix is retained for later identification.</p>
  <form id="create-key">
<div class="field-grid">
<div class="field full">
<label for="key-team-id">TEAM ID</label>
<input id="key-team-id" name="team_id" placeholder="Paste a team ID from Teams & policies"
required>
</div>
</div>
<div class="actions">
<button>Create new Team API key</button>
</div>
</form>
  <form id="list-keys">
<div class="field-grid">
<div class="field full">
<label for="list-keys-team-id">LIST KEYS FOR TEAM ID</label>
<input id="list-keys-team-id" name="team_id" placeholder="Paste a team ID" required>
</div>
</div>
<div class="actions">
<button class="secondary">List key IDs</button>
</div>
</form>
<pre class="data empty" id="key-list" aria-live="polite">Key IDs and status will appear here.</pre>
  <div class="divider">
</div>
<form id="revoke-key">
<div class="field-grid">
<div class="field full">
<label for="revoke-key-id">KEY ID TO REVOKE</label>
<input id="revoke-key-id" name="key_id" placeholder="Paste a key ID from the keys list"
required>
</div>
</div>
<div class="actions">
<button class="secondary">Revoke key</button>
</div>
</form>
<pre class="data empty" id="key-action-result" aria-live="polite">Key action results will
appear here.</pre>
 </section>
 <section class="panel prompts">
<div class="panel-head">
<span class="index">05</span>
<h2>Prompt registry</h2>
</div>
<p class="hint">Create prompt versions, promote a version, or inspect a team's prompt
history.</p>
  <form id="create-prompt">
<div class="field-grid">
<div class="field">
<label for="prompt-team-id">TEAM ID</label>
<input id="prompt-team-id" name="team_id" placeholder="Team ID" required>
</div>
<div class="field">
<label for="prompt-name">PROMPT NAME</label>
<input id="prompt-name" name="name" placeholder="e.g. refund-assistant" required>
</div>
<div class="field full">
<label for="prompt-body">PROMPT BODY</label>
<textarea id="prompt-body" name="body" placeholder="Write the prompt. Variables use {{variable}}."
required>
</textarea>
</div>
</div>
<div class="actions">
<button>Create prompt version</button>
</div>
</form>
  <div class="divider">
</div>
<div class="field-grid">
<form id="promote-prompt">
<div class="field-grid">
<div class="field">
<label for="promote-team-id">TEAM ID</label>
<input id="promote-team-id" name="team_id" placeholder="Team ID" required>
</div>
<div class="field">
<label for="promote-name">PROMPT NAME</label>
<input id="promote-name" name="name" placeholder="Prompt name" required>
</div>
<div class="field">
<label for="promote-version">VERSION</label>
<input id="promote-version" name="version" type="number" min="1"
placeholder="Version number" required>
</div>
</div>
<div class="actions">
<button class="secondary">Promote version</button>
</div>
</form>
  <form id="list-prompts">
<div class="field-grid">
<div class="field">
<label for="list-team-id">TEAM ID</label>
<input id="list-team-id" name="team_id" placeholder="Team ID" required>
</div>
<div class="field">
<label for="list-name">PROMPT NAME</label>
<input id="list-name" name="name" placeholder="Prompt name" required>
</div>
</div>
<div class="actions">
<button class="secondary">List versions</button>
</div>
</form>
</div>
<pre class="data empty" id="prompt-result" aria-live="polite">Prompt actions will appear
here.</pre>
 </section>
 <section class="panel traces" id="trace-explorer">
<div class="panel-head"><span class="index">06</span><h2>Recent request traces</h2></div>
<p class="hint">Inspect provider, latency, token usage, fallback, cache, and status metadata.
Trace rows do not include request prompts.</p>
<div class="field-grid">
<div class="field">
<label for="trace-team-id">OPTIONAL TEAM ID FILTER</label>
<input id="trace-team-id" placeholder="All teams">
</div>
<div class="field">
<label for="trace-limit">ROWS</label>
<select id="trace-limit">
<option>50</option><option selected>100</option><option>250</option>
</select>
</div>
</div>
<div class="actions"><button type="button" onclick="loadTraces()">Refresh traces</button></div>
<div class="table-wrap data compact" id="trace-results" aria-live="polite">
Connect to load traces.</div>
 </section>
 <section class="panel shadow" id="shadow-report">
<div class="panel-head"><span class="index">07</span><h2>Shadow comparison report</h2></div>
<p class="hint">Opt-in candidate-model comparisons. Only metadata and exact-match status are
shown; raw prompts and responses are not stored in this report.</p>
<div class="field-grid">
<div class="field">
<label for="shadow-team-id">OPTIONAL TEAM ID FILTER</label>
<input id="shadow-team-id" placeholder="All teams">
</div>
</div>
<div class="actions">
<button type="button" onclick="loadShadowReport()">Refresh report</button>
</div>
<div class="metrics" aria-label="Shadow comparison summary">
<div class="metric"><span>Comparisons</span><strong id="shadow-count">--</strong></div>
<div class="metric"><span>Exact agreement</span><strong id="shadow-agreement">--</strong></div>
<div class="metric"><span>Avg primary latency</span>
<strong id="shadow-primary-latency">--</strong></div>
<div class="metric"><span>Avg candidate latency</span>
<strong id="shadow-candidate-latency">--</strong></div>
</div>
<div class="table-wrap data compact" id="shadow-results" aria-live="polite">
Connect to load comparisons.</div>
 </section>
 <section class="panel evals" id="evaluation-tools">
<div class="panel-head"><span class="index">08</span><h2>Evaluation runner</h2></div>
<p class="hint">Use a Team API key. Dataset examples accept <code>input</code> and an optional
<code>expected_contains</code> or <code>expected_output</code>. A run requires at least two
versions of the named prompt.</p>
<div class="field-grid">
<div class="field">
<label for="eval-team-key">TEAM API KEY
<span class="field-note">kept only in this page's memory</span></label>
<input id="eval-team-key" type="password" autocomplete="off" placeholder="Team API key">
</div>
<div class="field">
<label for="eval-prompt-name">PROMPT NAME</label>
<input id="eval-prompt-name" value="refund-agent" placeholder="e.g. refund-agent">
</div>
<div class="field">
<label for="eval-dataset-name">DATASET NAME</label>
<input id="eval-dataset-name" value="control-room-demo">
</div>
<div class="field">
<label for="eval-dataset-id">DATASET ID</label>
<input id="eval-dataset-id" placeholder="Create a dataset or paste its ID">
</div>
<div class="field full">
<label for="eval-examples">EXAMPLES (JSON ARRAY)</label>
<textarea id="eval-examples">
[{"input":"Reply with the word READY.","expected_contains":"READY"}]
</textarea>
</div>
<div class="field full">
<label for="eval-models">MODELS / PROVIDERS
<span class="field-note">comma-separated; at least two distinct providers</span></label>
<input id="eval-models" value="groq,openrouter">
</div>
</div>
<div class="actions">
<button type="button" onclick="createEvalDataset()">Create dataset</button>
<button type="button" class="secondary" onclick="startEvalRun()">Queue evaluation</button>
</div>
<pre class="data compact empty" id="eval-result" aria-live="polite">
Dataset and run status will appear here.</pre>
 </section>
 <section class="panel agent" id="refund-demo">
<div class="panel-head"><span class="index">09</span><h2>Refund-agent demo</h2></div>
<p class="hint">Send a synthetic order question through the configured gateway tools. Use a
Team API key; this is not a real order or payment system.</p>
<div class="field-grid">
<div class="field">
<label for="agent-team-key">TEAM API KEY <span class="field-note">not saved</span></label>
<input id="agent-team-key" type="password" autocomplete="off" placeholder="Team API key">
</div>
<div class="field full">
<label for="agent-message">CUSTOMER MESSAGE</label>
<textarea id="agent-message" maxlength="4000">What is the status of order TOM-1001?</textarea>
</div>
</div>
<p class="notice">Synthetic order IDs: TOM-1001, TOM-1002, and TOM-1003. Asking to refund an
eligible order changes only the demo database's refund state.</p>
<div class="actions"><button type="button" onclick="runRefundDemo()">Run refund agent</button></div>
<pre class="data compact empty" id="agent-result" aria-live="polite">
Agent resolution will appear here.</pre>
 </section>
</div>
<dialog class="key-dialog" id="one-time-key-dialog" aria-labelledby="one-time-key-title"
 aria-describedby="one-time-key-description">
<div class="key-dialog-content">
<p class="key-title">ONE-TIME SECRET</p>
<h2 id="one-time-key-title">Copy your Team API key now</h2>
<p class="key-warning" id="one-time-key-description">This key is shown only once. Copy and
save it securely. Closing this dialog clears it from the page; it cannot be viewed again.</p>
<p class="hint">Use it in your app's <code>Authorization: Bearer</code> header.</p>
<code class="key-value" id="one-time-key-value"></code>
<p class="key-copy-status" id="key-copy-status" aria-live="polite"></p>
<div class="actions">
<button type="button" onclick="copyTeamKey()" autofocus>Copy Team API key</button>
<button type="button" class="secondary" onclick="closeTeamKey()">Close &amp; hide key</button>
</div>
</div>
</dialog>
<p class="footer">TOMATO AI // CONTROL PLANE // USE SYNTHETIC DATA ONLY</p><script>
const token=document.querySelector("#token");
token.value=sessionStorage.getItem("tomato-admin-token")||"";
const output=(id,value)=>document.getElementById(id).textContent=JSON.stringify(value,null,2);
const fields=form=>Object.fromEntries(new FormData(form).entries());
const keyDialog=document.querySelector("#one-time-key-dialog");
const keyValue=document.querySelector("#one-time-key-value");
const keyCopyStatus=document.querySelector("#key-copy-status");
function showTeamKey(key){
 keyValue.textContent=key;
 keyCopyStatus.textContent="Copy the key before closing this dialog.";
 keyDialog.showModal();
}
function closeTeamKey(){
 keyDialog.close();
}
keyDialog.addEventListener("close",()=>{
 keyValue.textContent="";
 keyCopyStatus.textContent="";
});
keyDialog.addEventListener("cancel",event=>{
 event.preventDefault();
 closeTeamKey();
});
async function copyTeamKey(){
 try{
  await navigator.clipboard.writeText(keyValue.textContent);
  keyCopyStatus.textContent="Copied. Save it somewhere secure before closing.";
 }catch(error){
  keyCopyStatus.textContent="Copy was blocked. Select the key above and copy it manually.";
 }
}
const readResponse=async response=>{
 const raw=await response.text();
 let result=null;
 if(raw){
  try{result=JSON.parse(raw)}
  catch{if(response.ok)throw new Error("The server returned an invalid JSON response");
   result={detail:raw}}
 }
 if(!response.ok){
  const detail=result?.detail;
  throw new Error(typeof detail==="string"?detail:detail?.message||"HTTP "+response.status);
 }
 return result;
};
const call=async(path,method="GET",body)=>{
 const response=await fetch(path,{method,headers:{
  Authorization:"Bearer "+token.value.trim(),"Content-Type":"application/json"
 },body:body===undefined?undefined:JSON.stringify(body)});
 return readResponse(response);
};
const teamCall=async(path,key,method="GET",body)=>{
 const response=await fetch(path,{method,headers:{
  Authorization:"Bearer "+key.trim(),"Content-Type":"application/json"
 },body:body===undefined?undefined:JSON.stringify(body)});
 return readResponse(response);
};
const setConnection=(message,state="")=>{
 const element=document.getElementById("connection-status");
 element.textContent=message;
 element.classList.remove("connected","failed");
 if(state)element.classList.add(state);
};
function renderTable(id,columns,rows){
 const host=document.getElementById(id);
 host.replaceChildren();
 if(!rows.length){
  host.textContent="No records found.";
  host.classList.add("empty");
  return;
 }
 const table=document.createElement("table");
 const head=document.createElement("thead");
 const headerRow=document.createElement("tr");
 for(const column of columns){
  const cell=document.createElement("th");
  cell.scope="col";
  cell.textContent=column.label;
  headerRow.append(cell);
 }
 head.append(headerRow);
 const body=document.createElement("tbody");
 for(const row of rows){
  const tr=document.createElement("tr");
  for(const column of columns){
   const cell=document.createElement("td");
   const value=row[column.key];
   cell.textContent=value===null||value===undefined?"--":
    typeof value==="object"?JSON.stringify(value):String(value);
   tr.append(cell);
  }
  body.append(tr);
 }
 table.append(head,body);
 host.append(table);
 host.classList.remove("empty");
}
const inr=value=>new Intl.NumberFormat("en-IN",{style:"currency",currency:"INR",
 maximumFractionDigits:2}).format(value||0);
const latency=value=>value===null||value===undefined?"--":Math.round(value)+" ms";
async function loadDashboard(){
 const adminToken=token.value.trim();
 if(!adminToken){setConnection("Admin token required","failed");return}
 sessionStorage.setItem("tomato-admin-token",adminToken);
 setConnection("Connecting...");
 try{
  const [metrics,teamResult]=await Promise.all([
   call("/api/admin/dashboard"),call("/api/admin/teams")
  ]);
  document.getElementById("metric-p50").textContent=latency(metrics.p50_latency_ms);
  document.getElementById("metric-p95").textContent=latency(metrics.p95_latency_ms);
  document.getElementById("metric-errors").textContent=
   ((metrics.error_rate||0)*100).toFixed(1)+"%";
  document.getElementById("metric-spend").textContent=inr(metrics.spend_inr);
  renderTable("spend-by-team",[
   {key:"team",label:"Team"},{key:"spend_inr",label:"Spend"}
  ],(metrics.spend_by_team||[]).map(row=>({...row,spend_inr:inr(row.spend_inr)})));
  output("dashboard",metrics);
  renderTable("teams",[
   {key:"name",label:"Team"},{key:"id",label:"Team ID"},
   {key:"routing_policy",label:"Policy"},{key:"rpm",label:"RPM"},
   {key:"spent_inr",label:"Spent (INR)"},{key:"active",label:"Active"}
  ],teamResult.teams||[]);
  setConnection("Connected","connected");
  await Promise.all([loadTraces(),loadShadowReport()]);
 }catch(error){
   clearPrivilegedViews("Unavailable: "+error.message);
  output("dashboard",{error:error.message});
  setConnection("Connection failed","failed");
 }
}
function disconnectDashboard(){
 sessionStorage.removeItem("tomato-admin-token");
 token.value="";
 setConnection("Not connected");
  if(keyDialog.open)closeTeamKey();
 clearPrivilegedViews("Connect to load this data.");
}
function clearPrivilegedViews(message){
  document.getElementById("dashboard").textContent=message;
  for(const id of ["metric-p50","metric-p95","metric-errors","metric-spend",
   "shadow-count","shadow-agreement","shadow-primary-latency","shadow-candidate-latency"])
   document.getElementById(id).textContent="--";
  for(const id of ["teams","spend-by-team","trace-results","shadow-results"]){
   const element=document.getElementById(id);
   element.replaceChildren();
   element.textContent=message;
  }
  for(const id of ["team-create-result","key-list","key-action-result","prompt-result",
   "eval-result","agent-result"])
   document.getElementById(id).textContent=message;
 document.getElementById("eval-team-key").value="";
 document.getElementById("agent-team-key").value="";
}
async function loadTraces(){
 try{
  const query=new URLSearchParams({limit:document.getElementById("trace-limit").value});
  const teamId=document.getElementById("trace-team-id").value.trim();
  if(teamId)query.set("team_id",teamId);
  const result=await call("/api/admin/traces?"+query.toString());
  const rows=(result.traces||[]).map(trace=>({
   ...trace,created_at:(trace.created_at||"").replace("T"," ").slice(0,19),
   tokens:(trace.input_tokens||0)+" / "+(trace.output_tokens||0),
   cost_inr:inr(trace.cost_inr)
  }));
  renderTable("trace-results",[
   {key:"created_at",label:"Created"},{key:"team_id",label:"Team"},
   {key:"route",label:"Route"},{key:"provider",label:"Provider"},
   {key:"model",label:"Model"},{key:"latency_ms",label:"Latency ms"},
   {key:"tokens",label:"In / out tokens"},{key:"cost_inr",label:"Cost"},
   {key:"cache_hit",label:"Cache"},{key:"fallback",label:"Fallback"},
   {key:"status",label:"Status"}
  ],rows);
 }catch(error){output("trace-results",{error:error.message})}
}
async function loadShadowReport(){
 try{
  const query=new URLSearchParams({limit:"100"});
  const teamId=document.getElementById("shadow-team-id").value.trim();
  if(teamId)query.set("team_id",teamId);
  const report=await call("/api/admin/shadow/report?"+query.toString());
  const summary=report.summary||{};
  document.getElementById("shadow-count").textContent=summary.comparisons??0;
  document.getElementById("shadow-agreement").textContent=
   summary.agreement_rate===null||summary.agreement_rate===undefined?"--":
   (summary.agreement_rate*100).toFixed(1)+"%";
  document.getElementById("shadow-primary-latency").textContent=
   latency(summary.primary_latency_ms_avg);
  document.getElementById("shadow-candidate-latency").textContent=
   latency(summary.candidate_latency_ms_avg);
  const rows=(report.comparisons||[]).map(row=>({
   ...row,created_at:(row.created_at||"").replace("T"," ").slice(0,19),
   providers:row.primary_provider+" to "+row.candidate_provider,
   latency:latency(row.primary_latency_ms)+" / "+latency(row.candidate_latency_ms),
   cost_inr:inr(row.cost_inr),
   exact_match:row.exact_match===null?"not scored":row.exact_match?"match":"different"
  }));
  renderTable("shadow-results",[
   {key:"created_at",label:"Created"},{key:"team_id",label:"Team"},
   {key:"providers",label:"Primary to candidate"},{key:"latency",label:"Latency"},
   {key:"input_tokens",label:"Input tokens"},{key:"output_tokens",label:"Output tokens"},
   {key:"cost_inr",label:"Candidate cost"},{key:"exact_match",label:"Agreement"},
   {key:"status",label:"Status"}
  ],rows);
 }catch(error){output("shadow-results",{error:error.message})}
}
async function createEvalDataset(){
 const key=document.getElementById("eval-team-key").value;
 try{
  const examples=JSON.parse(document.getElementById("eval-examples").value);
  if(!Array.isArray(examples)||examples.length===0)
   throw new Error("Examples must be a non-empty JSON array.");
  const result=await teamCall("/api/evals/datasets",key,"POST",{
   name:document.getElementById("eval-dataset-name").value,
   examples
  });
  document.getElementById("eval-dataset-id").value=result.dataset_id;
  output("eval-result",{status:"dataset created",dataset_id:result.dataset_id});
  document.getElementById("eval-result").classList.remove("error","empty");
 }catch(error){
  output("eval-result",{error:error.message});
  document.getElementById("eval-result").classList.add("error");
 }
}
async function startEvalRun(){
 const key=document.getElementById("eval-team-key").value;
 try{
  const models=document.getElementById("eval-models").value.split(",")
   .map(value=>value.trim()).filter(Boolean);
  const result=await teamCall("/api/evals/runs",key,"POST",{
   prompt_name:document.getElementById("eval-prompt-name").value.trim(),
   dataset_id:document.getElementById("eval-dataset-id").value.trim(),
   models
  });
  output("eval-result",result);
  document.getElementById("eval-result").classList.remove("error","empty");
  await pollEvalRun(result.run_id,key);
 }catch(error){
  output("eval-result",{error:error.message});
  document.getElementById("eval-result").classList.add("error");
 }
}
async function pollEvalRun(runId,key){
 for(let attempt=0;attempt<20;attempt++){
  await new Promise(resolve=>setTimeout(resolve,1500));
  const result=await teamCall("/api/evals/runs/"+encodeURIComponent(runId),key);
  output("eval-result",result);
  if(!["queued","running"].includes(result.status))return;
 }
 output("eval-result",{run_id:runId,status:"still queued",
  detail:"Refresh or check the worker/queue before retrying."});
}
async function runRefundDemo(){
 const key=document.getElementById("agent-team-key").value;
 const message=document.getElementById("agent-message").value;
 try{
  const result=await teamCall("/api/agent/refund",key,"POST",{customer_message:message});
  output("agent-result",result);
  document.getElementById("agent-result").classList.remove("error","empty");
 }catch(error){
  output("agent-result",{error:error.message});
  document.getElementById("agent-result").classList.add("error");
 }
}
document.querySelector("#create-team").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target);
 try{const result=await call("/api/admin/teams","POST",{...data,rpm:Number(data.rpm),
  budget_inr:Number(data.budget_inr),token_budget:Number(data.token_budget),blocked_topics:[]});
  showTeamKey(result.api_key);
  output("team-create-result",{team:result.team});document.getElementById("team-create-result").classList.remove("empty");loadDashboard()}
 catch(error){output("team-create-result",{error:error.message});document.getElementById("team-create-result").classList.add("error")}
};
document.querySelector("#update-team").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target),teamId=data.team_id;delete data.team_id;
 const body={};for(const key of ["rpm","budget_inr","token_budget"])
  if(data[key]!=="")body[key]=Number(data[key]);
 if(data.routing_policy)body.routing_policy=data.routing_policy;
 if(data.blocked_topics!==undefined)body.blocked_topics=data.blocked_topics.split(",").map(x=>x.trim()).filter(Boolean);
 try{output("teams",await call("/api/admin/teams/"+teamId,"PATCH",body));loadDashboard()}
 catch(error){output("teams",{error:error.message})}
};
document.querySelector("#create-key").onsubmit=async event=>{
 event.preventDefault();const {team_id}=fields(event.target);
 try{const result=await call("/api/admin/teams/"+team_id+"/keys","POST",{});
  showTeamKey(result.api_key);
  output("key-action-result",{status:"New Team API key created. The one-time key dialog is open."});
  document.getElementById("key-action-result").classList.remove("empty")}
 catch(error){output("key-action-result",{error:error.message});document.getElementById("key-action-result").classList.add("error")}
};
document.querySelector("#list-keys").onsubmit=async event=>{
 event.preventDefault();const {team_id}=fields(event.target);
 try{output("key-list",await call("/api/admin/teams/"+team_id+"/keys"));
  document.getElementById("key-list").classList.remove("empty")}
 catch(error){output("key-list",{error:error.message});
  document.getElementById("key-list").classList.add("error")}
};
document.querySelector("#revoke-key").onsubmit=async event=>{
 event.preventDefault();const {key_id}=fields(event.target);
 try{await call("/api/admin/keys/"+key_id,"DELETE");
  output("key-action-result",{revoked:key_id});
  document.getElementById("key-action-result").classList.remove("empty")}
 catch(error){output("key-action-result",{error:error.message});document.getElementById("key-action-result").classList.add("error")}
};
document.querySelector("#create-prompt").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target);
 try{output("prompt-result",await call("/api/admin/teams/"+data.team_id+"/prompts","POST",
  {name:data.name,body:data.body}))}
 catch(error){output("prompt-result",{error:error.message})}
};
document.querySelector("#promote-prompt").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target);
 try{output("prompt-result",await call("/api/admin/teams/"+data.team_id+"/prompts/"+
  data.name+"/promote/"+data.version,"POST",{}))}
 catch(error){output("prompt-result",{error:error.message})}
};
document.querySelector("#list-prompts").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target);
 try{output("prompt-result",await call("/api/admin/teams/"+data.team_id+
  "/prompts/"+encodeURIComponent(data.name)))}
 catch(error){output("prompt-result",{error:error.message})}
};
</script></body></html>"""


@router.get("/api/admin/teams")
async def list_teams(_: AdminDep, session: SessionDep) -> dict[str, list[dict[str, Any]]]:
    teams = (await session.scalars(select(Team).order_by(Team.created_at.desc()))).all()
    return {"teams": [_team_dict(team) for team in teams]}


@router.post("/api/admin/teams", status_code=status.HTTP_201_CREATED)
async def create_team(
    body: TeamCreateRequest,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, Any]:
    if body.routing_policy not in {"cheapest", "fastest", "best_quality"}:
        raise HTTPException(status_code=422, detail="Unsupported routing policy.")
    raw_key = create_api_key()
    team = Team(
        name=body.name,
        rpm=body.rpm,
        budget_inr=Decimal(str(body.budget_inr)),
        token_budget=body.token_budget,
        blocked_topics=body.blocked_topics,
        routing_policy=body.routing_policy,
    )
    session.add(team)
    await session.flush()
    session.add(
        ApiKey(
            team_id=team.id,
            key_hash=hash_api_key(raw_key),
            prefix=raw_key[:12],
            rpm=body.rpm,
        )
    )
    await session.commit()
    return {"team": _team_dict(team), "api_key": raw_key}


@router.patch("/api/admin/teams/{team_id}")
async def update_team(
    team_id: str,
    body: TeamUpdateRequest,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, Any]:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    changes = body.model_dump(exclude_unset=True)
    key_rpm = changes.pop("rpm", None)
    for name, value in changes.items():
        if name == "budget_inr":
            value = Decimal(str(value))
        setattr(team, name, value)
    if key_rpm is not None:
        team.rpm = key_rpm
        await session.execute(update(ApiKey).where(ApiKey.team_id == team_id).values(rpm=key_rpm))
    await session.commit()
    return _team_dict(team)


@router.post("/api/admin/teams/{team_id}/keys")
async def create_team_key(
    team_id: str,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, str]:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    raw_key = create_api_key()
    session.add(
        ApiKey(
            team_id=team_id,
            key_hash=hash_api_key(raw_key),
            prefix=raw_key[:12],
            rpm=team.rpm,
        )
    )
    await session.commit()
    return {"api_key": raw_key}


@router.get("/api/admin/teams/{team_id}/keys")
async def list_team_keys(
    team_id: str,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, list[dict[str, Any]]]:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    keys = (
        await session.scalars(
            select(ApiKey).where(ApiKey.team_id == team_id).order_by(ApiKey.created_at.desc())
        )
    ).all()
    return {
        "keys": [
            {
                "id": key.id,
                "prefix": key.prefix,
                "rpm": key.rpm,
                "active": key.active,
                "created_at": key.created_at.isoformat(),
            }
            for key in keys
        ]
    }


@router.get("/api/admin/teams/{team_id}/prompts/{name}")
async def admin_list_prompt_versions(
    team_id: str,
    name: str,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, list[dict[str, Any]]]:
    prompts = (
        await session.scalars(
            select(PromptVersion)
            .where(PromptVersion.team_id == team_id, PromptVersion.name == name)
            .order_by(PromptVersion.version)
        )
    ).all()
    return {
        "versions": [
            {"version": prompt.version, "active": prompt.active, "body": prompt.body}
            for prompt in prompts
        ]
    }


@router.delete("/api/admin/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(key_id: str, _: AdminDep, session: SessionDep) -> None:
    key = await session.get(ApiKey, key_id)
    if key is None:
        raise HTTPException(status_code=404, detail="API key not found.")
    key.active = False
    await session.commit()


@router.get("/api/admin/dashboard")
async def dashboard(_: AdminDep, session: SessionDep) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(hours=24)
    latency_result = await session.execute(
        select(
            func.percentile_cont(0.50).within_group(Trace.latency_ms),
            func.percentile_cont(0.95).within_group(Trace.latency_ms),
        ).where(Trace.created_at >= since)
    )
    p50, p95 = latency_result.one()

    counts = await session.execute(
        select(
            func.count(Trace.id),
            func.sum(case((Trace.status != "success", 1), else_=0)),
            func.sum(Trace.cost_inr),
        ).where(Trace.created_at >= since)
    )
    total, errors, spend = counts.one()
    by_team_result = await session.execute(
        select(Team.name, func.sum(Trace.cost_inr))
        .join(Trace, Trace.team_id == Team.id)
        .where(Trace.created_at >= since)
        .group_by(Team.name)
        .order_by(func.sum(Trace.cost_inr).desc())
    )
    by_team = [{"team": name, "spend_inr": float(amount or 0)} for name, amount in by_team_result]
    return {
        "window_hours": 24,
        "p50_latency_ms": round(p50 or 0),
        "p95_latency_ms": round(p95 or 0),
        "error_rate": (int(errors or 0) / int(total)) if total else 0.0,
        "spend_inr": float(spend or 0),
        "spend_by_team": by_team,
    }


@router.get("/api/admin/traces")
async def list_traces(
    _: AdminDep,
    session: SessionDep,
    team_id: str | None = None,
    limit: int = 100,
) -> dict[str, list[dict[str, Any]]]:
    if not 1 <= limit <= 1000:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 1000.")
    query = select(Trace).order_by(Trace.created_at.desc()).limit(limit)
    if team_id:
        query = query.where(Trace.team_id == team_id)
    traces = (await session.scalars(query)).all()
    return {
        "traces": [
            {
                "id": trace.id,
                "team_id": trace.team_id,
                "route": trace.route,
                "provider": trace.provider,
                "model": trace.model,
                "input_tokens": trace.input_tokens,
                "output_tokens": trace.output_tokens,
                "cost_inr": float(trace.cost_inr),
                "latency_ms": trace.latency_ms,
                "cache_hit": trace.cache_hit,
                "fallback": trace.fallback,
                "status": trace.status,
                "created_at": trace.created_at.isoformat(),
            }
            for trace in traces
        ]
    }


@router.get("/api/admin/shadow/report")
async def shadow_report(
    _: AdminDep,
    session: SessionDep,
    team_id: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    if not 1 <= limit <= 1000:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 1000.")
    query = select(ShadowComparison).order_by(ShadowComparison.created_at.desc()).limit(limit)
    if team_id:
        query = query.where(ShadowComparison.team_id == team_id)
    rows = (await session.scalars(query)).all()
    successful = [row for row in rows if row.status == "success"]
    judged = [row for row in successful if row.exact_match is not None]
    return {
        "summary": {
            "comparisons": len(rows),
            "successful": len(successful),
            "errors": sum(row.status != "success" for row in rows),
            "agreement_rate": (
                sum(row.exact_match is True for row in judged) / len(judged) if judged else None
            ),
            "primary_latency_ms_avg": (
                sum(row.primary_latency_ms for row in successful) / len(successful)
                if successful
                else None
            ),
            "candidate_latency_ms_avg": (
                sum(row.candidate_latency_ms for row in successful) / len(successful)
                if successful
                else None
            ),
            "candidate_cost_inr": float(sum((row.cost_inr for row in rows), Decimal("0"))),
        },
        "comparisons": [
            {
                "team_id": row.team_id,
                "primary_provider": row.primary_provider,
                "candidate_provider": row.candidate_provider,
                "primary_model": row.primary_model,
                "candidate_model": row.candidate_model,
                "exact_match": row.exact_match,
                "primary_latency_ms": row.primary_latency_ms,
                "candidate_latency_ms": row.candidate_latency_ms,
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
                "cost_inr": float(row.cost_inr),
                "status": row.status,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ],
    }


@router.post("/api/prompts/{name}/versions", status_code=status.HTTP_201_CREATED)
async def create_prompt_version(
    name: str,
    body: PromptCreateRequest,
    auth: TeamDep,
    session: SessionDep,
) -> dict[str, Any]:
    if name != body.name:
        raise HTTPException(status_code=422, detail="Prompt name in path and body must match.")
    existing = await session.scalars(
        select(PromptVersion).where(
            PromptVersion.team_id == auth.team.id,
            PromptVersion.name == name,
        )
    )
    versions = existing.all()
    version = max((item.version for item in versions), default=0) + 1
    prompt = PromptVersion(
        team_id=auth.team.id,
        name=name,
        version=version,
        body=body.body,
        active=not versions,
    )
    session.add(prompt)
    await session.commit()
    return {
        "id": prompt.id,
        "name": prompt.name,
        "version": prompt.version,
        "active": prompt.active,
    }


@router.post("/api/admin/teams/{team_id}/prompts", status_code=status.HTTP_201_CREATED)
async def admin_create_prompt_version(
    team_id: str,
    body: PromptCreateRequest,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, Any]:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    existing = (
        await session.scalars(
            select(PromptVersion).where(
                PromptVersion.team_id == team_id,
                PromptVersion.name == body.name,
            )
        )
    ).all()
    prompt = PromptVersion(
        team_id=team_id,
        name=body.name,
        version=max((item.version for item in existing), default=0) + 1,
        body=body.body,
        active=not existing,
    )
    session.add(prompt)
    await session.commit()
    return {"name": prompt.name, "version": prompt.version, "active": prompt.active}


@router.post("/api/admin/teams/{team_id}/prompts/{name}/promote/{version}")
async def admin_promote_prompt_version(
    team_id: str,
    name: str,
    version: int,
    _: AdminDep,
    session: SessionDep,
) -> dict[str, Any]:
    prompt = await session.scalar(
        select(PromptVersion).where(
            PromptVersion.team_id == team_id,
            PromptVersion.name == name,
            PromptVersion.version == version,
        )
    )
    if prompt is None:
        raise HTTPException(status_code=404, detail="Prompt version not found.")
    await session.execute(
        update(PromptVersion)
        .where(PromptVersion.team_id == team_id, PromptVersion.name == name)
        .values(active=False)
    )
    prompt.active = True
    await session.commit()
    return {"name": name, "version": version, "active": True}


@router.get("/api/prompts/{name}/versions")
async def list_prompt_versions(
    name: str,
    auth: TeamDep,
    session: SessionDep,
) -> dict[str, list[dict[str, Any]]]:
    prompts = (
        await session.scalars(
            select(PromptVersion)
            .where(PromptVersion.team_id == auth.team.id, PromptVersion.name == name)
            .order_by(PromptVersion.version)
        )
    ).all()
    return {
        "versions": [
            {
                "id": prompt.id,
                "name": prompt.name,
                "version": prompt.version,
                "body": prompt.body,
                "active": prompt.active,
            }
            for prompt in prompts
        ]
    }


@router.post("/api/prompts/{name}/promote/{version}")
async def promote_prompt_version(
    name: str,
    version: int,
    auth: TeamDep,
    session: SessionDep,
) -> dict[str, Any]:
    prompt = await session.scalar(
        select(PromptVersion).where(
            PromptVersion.team_id == auth.team.id,
            PromptVersion.name == name,
            PromptVersion.version == version,
        )
    )
    if prompt is None:
        raise HTTPException(status_code=404, detail="Prompt version not found.")
    await session.execute(
        update(PromptVersion)
        .where(PromptVersion.team_id == auth.team.id, PromptVersion.name == name)
        .values(active=False)
    )
    prompt.active = True
    await session.commit()
    return {"name": name, "version": version, "active": True}


@router.post("/api/evals/datasets", status_code=status.HTTP_201_CREATED)
async def create_eval_dataset(
    body: EvalDatasetRequest,
    auth: TeamDep,
    session: SessionDep,
) -> dict[str, str]:
    dataset = EvalDataset(team_id=auth.team.id, name=body.name, examples=body.examples)
    session.add(dataset)
    await session.commit()
    return {"dataset_id": dataset.id}


@router.post("/api/evals/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_eval_run(
    body: EvalRunRequest,
    auth: TeamDep,
    session: SessionDep,
) -> dict[str, str]:
    if len(set(body.models)) < 2:
        raise HTTPException(
            status_code=422, detail="An evaluation must compare at least two models."
        )
    dataset = await session.scalar(
        select(EvalDataset).where(
            EvalDataset.id == body.dataset_id,
            EvalDataset.team_id == auth.team.id,
        )
    )
    if dataset is None:
        raise HTTPException(status_code=404, detail="Evaluation dataset not found.")
    prompts = (
        await session.scalars(
            select(PromptVersion).where(
                PromptVersion.team_id == auth.team.id,
                PromptVersion.name == body.prompt_name,
            )
        )
    ).all()
    if len(prompts) < 2:
        raise HTTPException(status_code=400, detail="At least two prompt versions are required.")
    run = EvalRun(team_id=auth.team.id, status="queued")
    session.add(run)
    await session.commit()
    try:
        await enqueue_job(
            "eval",
            {
                "run_id": run.id,
                "team_id": auth.team.id,
                "dataset_id": dataset.id,
                "prompt_name": body.prompt_name,
                "models": body.models,
            },
        )
    except QueueError as exc:
        run.status = "failed"
        run.results = {"error": "Could not enqueue evaluation."}
        await session.commit()
        raise HTTPException(status_code=503, detail="Evaluation queue is unavailable.") from exc
    return {"run_id": run.id, "status": "queued"}


@router.get("/api/evals/runs/{run_id}")
async def get_eval_run(
    run_id: str,
    auth: TeamDep,
    session: SessionDep,
) -> dict[str, Any]:
    run = await session.scalar(
        select(EvalRun).where(EvalRun.id == run_id, EvalRun.team_id == auth.team.id)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Evaluation run not found.")
    return {"run_id": run.id, "status": run.status, "results": run.results}
