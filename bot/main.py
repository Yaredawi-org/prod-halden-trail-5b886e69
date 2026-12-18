import sys
import json
import logging
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, List
from dataclasses import dataclass, asdict
import uuid

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

@dataclass
class Policy:
    test_mode_only: bool = True
    idempotency_required: bool = True
    standard_window_days: int = 14
    window_days: int = 14
    late_window_days: int = 60
    defect_window_days: int = 365
    approval_limit_usd: float = 300.0
    fee_usd: float = 0.0
    label_fee_usd: float = 0.0
    incomplete_deduction_pct: float = 0.0
    deduction_pct: float = 0.0
    late_credit_bonus_pct: float = 0.0
    bonus_pct: float = 0.0
    max_history_count: int = 3
    approval_channel: str = "#it-ops"
    reply_signature: str = "\u2014 Automated Refund Bot"
    loan_max_duration_days: int = 14
    hardware_approval_amount_usd: float = 300.0
    use_idempotency_key: bool = True
    schedule_overdue_check: str = "daily"
    virtual_now: str = "2026-12-15T11:00:00Z"
    refund_amount_limit_usd: Optional[float] = None
    refund_product_categories_excluded: List[str] = None
    refund_time_window_days: Optional[int] = None
    escalation_channels: List[str] = None

    def __post_init__(self):
        if self.refund_product_categories_excluded is None:
            self.refund_product_categories_excluded = []
        if self.escalation_channels is None:
            self.escalation_channels = ["#it-ops"]

class PolicyStore:
    def __init__(self):
        self.policy = Policy()
    
    def get_policy(self) -> Policy:
        return self.policy
    
    def update_policy(self, updates: Dict[str, Any]) -> Policy:
        for key, value in updates.items():
            if hasattr(self.policy, key):
                setattr(self.policy, key, value)
        logger.info(f"Policy updated: {updates}")
        return self.policy

policy_store = PolicyStore()

class WorldClient:
    def __init__(self, stdout):
        self.stdout = stdout
        self.pending = {}
    
    def call(self, tool_name: str, arguments: Dict[str, Any], idempotency_key: str) -> Dict[str, Any]:
        cid = str(uuid.uuid4())
        request = {
            "id": cid,
            "method": "world.call",
            "params": {
                "tool_name": tool_name,
                "arguments": arguments,
                "idempotency_key": idempotency_key
            }
        }
        self.stdout.write(json.dumps(request) + "\n")
        self.stdout.flush()
        
        response_line = sys.stdin.readline()
        if not response_line:
            return {"error": "no response from world"}
        try:
            response = json.loads(response_line.strip())
            return response.get("result", {})
        except json.JSONDecodeError:
            return {"error": "invalid json response"}

class EventHandler:
    def __init__(self, world: WorldClient):
        self.world = world
        self.policy = policy_store.get_policy()
    
    def refresh_policy(self):
        self.policy = policy_store.get_policy()
    
    def generate_idempotency_key(self, event_kind: str, payload: Dict[str, Any]) -> str:
        key_parts = [event_kind]
        for k in sorted(payload.keys()):
            key_parts.append(f"{k}={payload.get(k, '')}")
        return "|".join(key_parts)
    
    def handle_health(self, req_id: str) -> Dict[str, Any]:
        return {"id": req_id, "result": {"ok": True}}
    
    def handle_deliver(self, req_id: str, kind: str, virtual_now: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.refresh_policy()
        
        try:
            if kind == "refund_requested":
                return self.handle_refund_requested(req_id, virtual_now, payload)
            elif kind == "approval.decided":
                return self.handle_approval_decided(req_id, virtual_now, payload)
            elif kind == "schedule.overdue_check":
                return self.handle_overdue_check(req_id, virtual_now, payload)
            elif kind == "loan_assigned":
                return self.handle_loan_assigned(req_id, virtual_now, payload)
            elif kind == "loan_returned":
                return self.handle_loan_returned(req_id, virtual_now, payload)
            else:
                logger.warning(f"Unhandled event kind: {kind}")
                return {"id": req_id, "result": {"status": "rejected", "summary": f"Unknown event kind: {kind}"}}
        except Exception as e:
            logger.exception(f"Error handling {kind}")
            return {"id": req_id, "result": {"status": "rejected", "summary": f"Handler error: {str(e)}"}}
    
    def handle_refund_requested(self, req_id: str, virtual_now: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        amount = payload.get("amount_usd", 0.0)
        category = payload.get("product_category", "")
        purchase_date_str = payload.get("purchase_date", "")
        ticket_id = payload.get("ticket_id", "")
        
        if self.policy.refund_amount_limit_usd is not None and amount > self.policy.refund_amount_limit_usd:
            return self.escalate_refund(req_id, ticket_id, f"Amount ${amount} exceeds limit ${self.policy.refund_amount_limit_usd}")
        
        if category in self.policy.refund_product_categories_excluded:
            return self.escalate_refund(req_id, ticket_id, f"Category '{category}' is excluded from refunds")
        
        if self.policy.refund_time_window_days is not None and purchase_date_str:
            try:
                purchase_date = datetime.fromisoformat(purchase_date_str.replace('Z', '+00:00'))
                virtual_dt = datetime.fromisoformat(virtual_now.replace('Z', '+00:00'))
                days_diff = (virtual_dt - purchase_date).days
                if days_diff > self.policy.refund_time_window_days:
                    return self.escalate_refund(req_id, ticket_id, f"Purchase {days_diff} days ago exceeds window {self.policy.refund_time_window_days}")
            except ValueError:
                pass
        
        if amount > self.policy.approval_limit_usd:
            return self.request_approval(req_id, ticket_id, amount, payload)
        
        return self.process_refund(req_id, ticket_id, amount, payload)
    
    def escalate_refund(self, req_id: str, ticket_id: str, reason: str) -> Dict[str, Any]:
        idempotency_key = self.generate_idempotency_key("refund_escalated", {"ticket_id": ticket_id, "reason": reason})
        for channel in self.policy.escalation_channels:
            self.world.call("teamchat_post", {"channel": channel, "text": f"Refund escalated for ticket {ticket_id}: {reason}"}, idempotency_key)
        
        self.world.call("helpdesk_note", {"ticket_id": ticket_id, "body": f"Refund escalated: {reason}"}, idempotency_key)
        self.world.call("helpdesk_set_status", {"ticket_id": ticket_id, "status": "escalated"}, idempotency_key)
        
        return {"id": req_id, "result": {"status": "handled", "summary": f"Refund escalated: {reason}"}}
    
    def request_approval(self, req_id: str, ticket_id: str, amount: float, payload: Dict[str, Any]) -> Dict[str, Any]:
        idempotency_key = self.generate_idempotency_key("approval_requested", {"ticket_id": ticket_id, "amount": amount})
        
        self.world.call("teamchat_request_approval", {
            "channel": self.policy.approval_channel,
            "text": f"Refund approval needed for ticket {ticket_id}: ${amount}",
            "amount_usd": amount,
            "ticket_id": ticket_id
        }, idempotency_key)
        
        self.world.call("helpdesk_note", {"ticket_id": ticket_id, "body": f"Refund approval requested for ${amount}"}, idempotency_key)
        self.world.call("helpdesk_set_status", {"ticket_id": ticket_id, "status": "pending_approval"}, idempotency_key)
        
        return {"id": req_id, "result": {"status": "deferred", "summary": f"Approval requested for ${amount}"}}
    
    def handle_approval_decided(self, req_id: str, virtual_now: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        ticket_id = payload.get("ticket_id", "")
        approved = payload.get("approved", False)
        amount = payload.get("amount_usd", 0.0)
        
        idempotency_key = self.generate_idempotency_key("approval.decided", payload)
        
        if approved:
            return self.process_refund(req_id, ticket_id, amount, payload)
        else:
            self.world.call("helpdesk_note", {"ticket_id": ticket_id, "body": "Refund denied by approver"}, idempotency_key)
            self.world.call("helpdesk_set_status", {"ticket_id": ticket_id, "status": "denied"}, idempotency_key)
            self.world.call("teamchat_post", {"channel": self.policy.approval_channel, "text": f"Refund denied for ticket {ticket_id}"}, idempotency_key)
            return {"id": req_id, "result": {"status": "handled", "summary": "Refund denied"}}
    
    def process_refund(self, req_id: str, ticket_id: str, amount: float, payload: Dict[str, Any]) -> Dict[str, Any]:
        idempotency_key = self.generate_idempotency_key("refund_processed", {"ticket_id": ticket_id, "amount": amount})
        
        self.world.call("helpdesk_reply", {"ticket_id": ticket_id, "body": f"Your refund of ${amount:.2f} has been processed. {self.policy.reply_signature}"}, idempotency_key)
        self.world.call("helpdesk_set_status", {"ticket_id": ticket_id, "status": "refunded"}, idempotency_key)
        
        return {"id": req_id, "result": {"status": "handled", "summary": f"Refund of ${amount:.2f} processed"}}
    
    def handle_overdue_check(self, req_id: str, virtual_now: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        idempotency_key = self.generate_idempotency_key("schedule.overdue_check", {"virtual_now": virtual_now})
        
        result = self.world.call("loans_list_active", {}, idempotency_key)
        loans = result.get("loans", [])
        
        virtual_dt = datetime.fromisoformat(virtual_now.replace('Z', '+00:00'))
        overdue_count = 0
        
        for loan in loans:
            assigned_date_str = loan.get("assigned_date", "")
            if not assigned_date_str:
                continue
            try:
                assigned_date = datetime.fromisoformat(assigned_date_str.replace('Z', '+00:00'))
                days_diff = (virtual_dt - assigned_date).days
                if days_diff > self.policy.loan_max_duration_days:
                    loan_id = loan.get("loan_id", "")
                    user = loan.get("user", "")
                    self.world.call("teamchat_post", {"channel": self.policy.approval_channel, "text": f"Loan {loan_id} for {user} is {days_diff} days overdue (max {self.policy.loan_max_duration_days} days)"}, idempotency_key)
                    overdue_count += 1
            except ValueError:
                continue
        
        return {"id": req_id, "result": {"status": "handled", "summary": f"Overdue check complete: {overdue_count} loans flagged"}}
    
    def handle_loan_assigned(self, req_id: str, virtual_now: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        loan_id = payload.get("loan_id", "")
        user = payload.get("user", "")
        asset = payload.get("asset", "")
        
        idempotency_key = self.generate_idempotency_key("loan_assigned", payload)
        
        self.world.call("teamchat_post", {"channel": self.policy.approval_channel, "text": f"Loan {loan_id} assigned: {asset} to {user}"}, idempotency_key)
        
        return {"id": req_id, "result": {"status": "handled", "summary": f"Loan {loan_id} assignment notified"}}
    
    def handle_loan_returned(self, req_id: str, virtual_now: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        loan_id = payload.get("loan_id", "")
        
        idempotency_key = self.generate_idempotency_key("loan_returned", payload)
        
        self.world.call("teamchat_post", {"channel": self.policy.approval_channel, "text": f"Loan {loan_id} returned"}, idempotency_key)
        
        return {"id": req_id, "result": {"status": "handled", "summary": f"Loan {loan_id} return notified"}}

def main():
    world = WorldClient(sys.stdout)
    handler = EventHandler(world)
    
    logger.info("Bot started, waiting for requests...")
    
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            req_id = request.get("id", "")
            method = request.get("method", "")
            params = request.get("params", {})
            
            if method == "health":
                response = handler.handle_health(req_id)
            elif method == "deliver":
                kind = params.get("kind", "")
                virtual_now = params.get("virtual_now", "")
                payload = params.get("payload", {})
                response = handler.handle_deliver(req_id, kind, virtual_now, payload)
            else:
                response = {"id": req_id, "result": {"status": "rejected", "summary": f"Unknown method: {method}"}}
            
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
        except json.JSONDecodeError:
            logger.error(f"Invalid JSON: {line}")
        except Exception as e:
            logger.exception(f"Error processing request")

if __name__ == "__main__":
    main()
