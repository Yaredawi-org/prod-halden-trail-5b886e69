from dataclasses import dataclass, asdict
from typing import Dict, Any, Optional, List
import json
import os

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
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Policy':
        return cls(**{k: v for k, v in data.items() if k in cls.__annotations__})

class PolicyStore:
    def __init__(self, policy_file: str = "policy.json"):
        self.policy_file = policy_file
        self.policy = Policy()
        self.load()
    
    def load(self) -> Policy:
        if os.path.exists(self.policy_file):
            try:
                with open(self.policy_file, 'r') as f:
                    data = json.load(f)
                self.policy = Policy.from_dict(data)
            except Exception as e:
                print(f"Failed to load policy: {e}")
        return self.policy
    
    def save(self) -> bool:
        try:
            with open(self.policy_file, 'w') as f:
                json.dump(self.policy.to_dict(), f, indent=2)
            return True
        except Exception as e:
            print(f"Failed to save policy: {e}")
            return False
    
    def get_policy(self) -> Policy:
        return self.policy
    
    def update_policy(self, updates: Dict[str, Any]) -> Policy:
        for key, value in updates.items():
            if hasattr(self.policy, key):
                setattr(self.policy, key, value)
        self.save()
        return self.policy
