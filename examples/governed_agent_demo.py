"""Short tour: one support agent hits every governance outcome.

Run:
    uv run python examples/governed_agent_demo.py

Set DEMO_PAUSE_SECONDS=0 to run without the pauses used for terminal recordings.
"""

from __future__ import annotations

import os
import tempfile
import time
from decimal import Decimal
from pathlib import Path

from agent_control_plane.mcp import (
    ApprovalRequiredError,
    McpGateway,
    McpGatewayConfig,
    McpGovernanceError,
    ToolCallContext,
    ToolCallResult,
    ToolPolicyMap,
)
from agent_control_plane.sync import ControlPlaneFacade, SyncControlPlane
from agent_control_plane.types.policies import ActionTiers, PolicySnapshot

PAUSE_SECONDS = float(os.environ.get("DEMO_PAUSE_SECONDS", "1.2"))

POLICY = PolicySnapshot(
    action_tiers=ActionTiers(
        auto_approve=["search_orders"],
        always_approve=["refund_order"],
        blocked=["delete_customer"],
    )
)
TOOLS = ToolPolicyMap({name: name for name in ("search_orders", "refund_order", "delete_customer")})


class SupportTools:
    """The data plane: runs a tool only after the control plane allows it."""

    def execute(self, context: ToolCallContext) -> ToolCallResult:
        return ToolCallResult(ok=True, output={"tool": context.tool_name}, cost=Decimal("2.00"))


def main() -> None:
    db_path = Path(tempfile.mkdtemp()) / "governed_agent_demo.db"
    cp = SyncControlPlane(f"sqlite:///{db_path}")
    cp.setup()
    operator = ControlPlaneFacade(cp)
    gateway = McpGateway(cp, SupportTools(), TOOLS, config=McpGatewayConfig(policy_snapshot=POLICY))

    session_id = cp.create_session("support-agent", max_cost=Decimal("5"), max_action_count=10)
    print("Agent session opened with a $5 budget.\n")

    def call(tool_name: str, note: str) -> None:
        time.sleep(PAUSE_SECONDS)
        print(f"agent calls {tool_name}  ({note})")
        context = ToolCallContext(
            tool_name=tool_name, session_id=session_id, agent_id="support-agent", estimated_cost=Decimal("2.00")
        )
        try:
            gateway.handle_tool_call(context)
        except ApprovalRequiredError as exc:
            print(f"  PAUSED   waiting for a human, ticket {str(exc.ticket_id)[:8]}")
            ticket = operator.approvals.approve_ticket(exc.ticket_id, decided_by="ops@example.com")
            print(f"  APPROVED by {ticket.decided_by}")
        except McpGovernanceError as exc:
            print(f"  STOPPED  {type(exc).__name__}: {exc}")
        else:
            remaining = cp.get_remaining_budget(session_id)["remaining_cost"]
            print(f"  ALLOWED  executed, ${remaining} left")

    call("search_orders", "read-only, auto-approved")
    call("refund_order", "moves money, needs approval")
    call("delete_customer", "blocked by policy")
    call("drop_database", "not a known tool")
    call("search_orders", "second lookup")
    call("search_orders", "third lookup would exceed the budget")

    time.sleep(PAUSE_SECONDS)
    print("\noperator pulls the kill switch")
    cp.kill(session_id, reason="suspicious behaviour")
    call("search_orders", "after the kill switch")

    time.sleep(PAUSE_SECONDS)
    print("\nAudit trail:")
    for event in cp.replay_events(session_id, limit=100):
        detail = event.payload.get("reason") or event.payload.get("tool_name") or ""
        print(f"  {event.seq:>2}  {event.kind.value:<26} {detail}")
    cp.close()


if __name__ == "__main__":
    main()
