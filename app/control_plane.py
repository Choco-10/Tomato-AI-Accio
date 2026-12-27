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
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Tomato AI Admin</title>
<style>
body{font:16px system-ui;max-width:1000px;margin:32px auto;padding:0 16px;color:#222}
input,button{padding:9px;margin:4px}button{cursor:pointer}pre{background:#f4f4f4;padding:16px;overflow:auto}
section{margin:24px 0}h1{color:#d84332}
</style></head><body>
<h1>Tomato AI Platform</h1><p>Admin dashboard (synthetic hackathon data only).</p>
<section><label>Admin token <input id="token" type="password" autocomplete="off"></label>
<button onclick="loadDashboard()">Load dashboard</button></section>
<section><h2>Dashboard</h2><pre id="dashboard">
Enter the admin token to load metrics.
</pre></section>
<section><h2>Create team</h2>
<form id="create-team">
<input name="name" placeholder="Team name" required>
<input name="rpm" type="number" min="1" value="60" aria-label="RPM">
<input name="budget_inr" type="number" min="0" step="0.01" value="0"
 aria-label="Monthly INR budget">
<input name="token_budget" type="number" min="0" value="0" aria-label="Monthly token budget">
<select name="routing_policy">
<option>cheapest</option><option>fastest</option><option>best_quality</option></select>
<button>Create team</button></form><pre id="new-team-key"></pre></section>
<section><h2>Teams, budgets, and policies</h2><pre id="teams"></pre>
<form id="update-team">
<input name="team_id" placeholder="Team ID" required>
<input name="rpm" type="number" min="1" placeholder="RPM">
<input name="budget_inr" type="number" min="0" step="0.01" placeholder="INR budget">
<input name="token_budget" type="number" min="0" placeholder="Token budget">
<select name="routing_policy">
<option value="">Keep policy</option><option>cheapest</option><option>fastest</option>
<option>best_quality</option></select>
<input name="blocked_topics" placeholder="Blocked topics, comma separated">
<button>Update team</button></form>
<form id="create-key"><input name="team_id" placeholder="Team ID" required>
<button>Create API key</button></form>
<pre id="key-result"></pre>
<form id="revoke-key"><input name="key_id" placeholder="Key ID" required>
<button>Revoke key</button></form></section>
<section><h2>Prompt registry</h2>
<form id="create-prompt"><input name="team_id" placeholder="Team ID" required>
<input name="name" placeholder="Prompt name" required>
<textarea name="body" placeholder="Prompt body; variables use {{variable}}" required></textarea>
<button>Create version</button></form>
<form id="promote-prompt"><input name="team_id" placeholder="Team ID" required>
<input name="name" placeholder="Prompt name" required>
<input name="version" type="number" min="1" placeholder="Version" required>
<button>Promote version</button></form><pre id="prompt-result"></pre></section>
<form id="list-prompts"><input name="team_id" placeholder="Team ID" required>
<input name="name" placeholder="Prompt name" required><button>List versions</button></form>
<script>
const token=document.querySelector("#token");
token.value=sessionStorage.getItem("tomato-admin-token")||"";
const output=(id,value)=>document.getElementById(id).textContent=JSON.stringify(value,null,2);
const fields=form=>Object.fromEntries(new FormData(form).entries());
const call=async(path,method="GET",body)=>{
 const response=await fetch(path,{method,headers:{
  Authorization:"Bearer "+token.value,"Content-Type":"application/json"
 },body:body?JSON.stringify(body):undefined});
 const result=await response.json();
 if(!response.ok)throw new Error(result.detail?.message||result.detail||"Request failed");
 return result;
};
async function loadDashboard(){
 sessionStorage.setItem("tomato-admin-token",token.value);
 try{output("dashboard",await call("/api/admin/dashboard"));
     output("teams",await call("/api/admin/teams"))}
 catch(error){output("dashboard",{error:error.message})}
}
document.querySelector("#create-team").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target);
 try{const result=await call("/api/admin/teams","POST",{...data,rpm:Number(data.rpm),
  budget_inr:Number(data.budget_inr),token_budget:Number(data.token_budget),blocked_topics:[]});
  output("new-team-key",{team:result.team,api_key:result.api_key});loadDashboard()}
 catch(error){output("new-team-key",{error:error.message})}
};
document.querySelector("#update-team").onsubmit=async event=>{
 event.preventDefault();const data=fields(event.target),teamId=data.team_id;delete data.team_id;
 const body={};for(const key of ["rpm","budget_inr","token_budget"])
  if(data[key])body[key]=Number(data[key]);
 if(data.routing_policy)body.routing_policy=data.routing_policy;
 if(data.blocked_topics!==undefined)body.blocked_topics=data.blocked_topics.split(",").map(x=>x.trim()).filter(Boolean);
 try{output("teams",await call("/api/admin/teams/"+teamId,"PATCH",body));loadDashboard()}
 catch(error){output("teams",{error:error.message})}
};
document.querySelector("#create-key").onsubmit=async event=>{
 event.preventDefault();const {team_id}=fields(event.target);
 try{output("key-result",await call("/api/admin/teams/"+team_id+"/keys","POST",{}))}
 catch(error){output("key-result",{error:error.message})}
};
document.querySelector("#revoke-key").onsubmit=async event=>{
 event.preventDefault();const {key_id}=fields(event.target);
 try{await call("/api/admin/keys/"+key_id,"DELETE");output("key-result",{revoked:key_id})}
 catch(error){output("key-result",{error:error.message})}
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
