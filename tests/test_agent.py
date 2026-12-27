from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agent import _run_tool


class FakeSession:
    def __init__(self, order) -> None:
        self.order = order
        self.committed = False

    async def scalar(self, _statement):
        return self.order

    async def commit(self) -> None:
        self.committed = True

    def in_transaction(self) -> bool:
        return False

    async def rollback(self) -> None:
        return None


@pytest.mark.asyncio
async def test_refund_tool_updates_only_delivered_mock_orders() -> None:
    order = SimpleNamespace(
        order_id="TOM-1001",
        item="Headphones",
        amount_inr=Decimal("2499.00"),
        status="delivered",
        refund_status="not_requested",
    )
    session = FakeSession(order)

    result = await _run_tool("issue_refund", {"order_id": "TOM-1001"}, session)

    assert result["refund_status"] == "refunded"
    assert result["amount_inr"] == 2499.0
    assert order.refund_status == "refunded"
    assert session.committed


@pytest.mark.asyncio
async def test_refund_tool_rejects_orders_that_have_not_been_delivered() -> None:
    order = SimpleNamespace(
        order_id="TOM-1003",
        item="Desk lamp",
        amount_inr=Decimal("1299.00"),
        status="shipped",
        refund_status="not_requested",
    )
    session = FakeSession(order)

    result = await _run_tool("issue_refund", {"order_id": "TOM-1003"}, session)

    assert result == {"error": "Only delivered orders can be refunded"}
    assert order.refund_status == "not_requested"
    assert not session.committed
