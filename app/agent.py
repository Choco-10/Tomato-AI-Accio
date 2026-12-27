import json
import logging
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import TeamAuth, require_team
from app.database import get_session
from app.db_models import MockOrder, PromptVersion
from app.schemas import RefundRequest

logger = logging.getLogger(__name__)
router = APIRouter()
TeamDep = Annotated[TeamAuth, Depends(require_team)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up an order by its Tomato order ID.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Issue a refund for an eligible delivered mock order.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    },
]


async def _run_tool(
    name: str,
    arguments: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    try:
        order_id = str(arguments.get("order_id", "")).strip()
        if not order_id:
            return {"error": "order_id is required"}
        order = await session.scalar(select(MockOrder).where(MockOrder.order_id == order_id))
        if order is None:
            return {"error": "Order not found"}
        if name == "lookup_order":
            return {
                "order_id": order.order_id,
                "item": order.item,
                "amount_inr": float(order.amount_inr),
                "status": order.status,
                "refund_status": order.refund_status,
            }
        if name == "issue_refund":
            if order.status != "delivered":
                return {"error": "Only delivered orders can be refunded"}
            if order.refund_status == "refunded":
                return {"order_id": order.order_id, "refund_status": "already_refunded"}
            order.refund_status = "refunded"
            await session.commit()
            return {
                "order_id": order.order_id,
                "refund_status": "refunded",
                "amount_inr": float(order.amount_inr),
            }
        return {"error": "Unsupported tool"}
    finally:
        if session.in_transaction():
            await session.rollback()


@router.post("/api/agent/refund")
async def resolve_refund(
    body: RefundRequest,
    request: Request,
    auth: TeamDep,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    team_id = auth.team.id
    if not authorization:
        raise HTTPException(status_code=401, detail="Bearer API key required.")
    active_prompt = await session.scalar(
        select(PromptVersion).where(
            PromptVersion.team_id == auth.team.id,
            PromptVersion.name == "refund-agent",
            PromptVersion.active.is_(True),
        )
    )
    system_prompt = (
        active_prompt.body
        if active_prompt
        else (
            "You are Tomato's refund-resolution agent. Use lookup_order before making "
            "a decision. Issue a refund only when the customer requests one and the order "
            "is eligible. Never invent order details. Explain the outcome briefly."
        )
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": body.customer_message},
    ]
    await session.rollback()
    tool_actions: list[dict[str, Any]] = []
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, base_url=str(request.base_url)) as client:
        for _ in range(4):
            response = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": authorization},
                json={
                    "model": "auto",
                    "messages": messages,
                    "tools": TOOLS,
                    "tool_choice": "auto",
                    "temperature": 0,
                },
            )
            if response.is_error:
                raise HTTPException(
                    status_code=response.status_code,
                    detail={
                        "error": "gateway_error",
                        "message": "Refund agent gateway call failed.",
                    },
                )
            completion = response.json()
            assistant = completion["choices"][0]["message"]
            messages.append(assistant)
            calls = assistant.get("tool_calls") or []
            if not calls:
                return {
                    "resolution": assistant.get("content", ""),
                    "tool_actions": tool_actions,
                    "model": completion.get("model", "auto"),
                }
            for call in calls:
                function = call.get("function", {})
                try:
                    arguments = json.loads(function.get("arguments", "{}"))
                except json.JSONDecodeError:
                    arguments = {}
                result = await _run_tool(function.get("name", ""), arguments, session)
                tool_actions.append({"tool": function.get("name", ""), "result": result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result, separators=(",", ":")),
                    }
                )
    logger.warning("Refund agent reached its tool-call limit for team %s.", team_id)
    raise HTTPException(status_code=502, detail="Refund agent exceeded its tool-call limit.")
