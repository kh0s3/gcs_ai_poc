"""Typed loaders for config/staff_directory.json and config/handoff_rules.yaml.

Staff addresses and handoff thresholds live in structured config (never in
vector RAG). Both files are validated with Pydantic v2 so a typo fails fast at
startup instead of mid-conversation.
"""
from __future__ import annotations

import json
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from core.models import ActionType
from core.settings import CONFIG_DIR, get_bool

STAFF_DIRECTORY_PATH = CONFIG_DIR / "staff_directory.json"
HANDOFF_RULES_PATH = CONFIG_DIR / "handoff_rules.yaml"


# --------------------------------------------------------------------------
# Staff directory
# --------------------------------------------------------------------------
class Department(BaseModel):
    display_name: str
    email: str
    role: str
    can_unmask_pii: bool = False


class Technician(BaseModel):
    display_name: str
    email: str
    specialties: list[str] = Field(default_factory=list)


class ThreadRoute(BaseModel):
    to: list[str]
    cc: list[str] = Field(default_factory=list)


class StaffDirectory(BaseModel):
    version: int
    domain: str
    departments: dict[str, Department]
    technicians: dict[str, Technician]
    category_to_technician: dict[str, str]
    default_technician: str
    thread_routing: dict[ActionType, ThreadRoute]

    @model_validator(mode="after")
    def _check_references(self) -> "StaffDirectory":
        for addr in [d.email for d in self.departments.values()] + [t.email for t in self.technicians.values()]:
            if "@" not in addr or not addr.endswith("@" + self.domain):
                raise ValueError(f"staff email {addr!r} must be on @{self.domain}")
        for cat, tech in self.category_to_technician.items():
            if tech not in self.technicians:
                raise ValueError(f"category {cat!r} -> unknown technician {tech!r}")
        if self.default_technician not in self.technicians:
            raise ValueError("default_technician is not a known technician")
        known = set(self.departments) | {"technician"}
        for action, route in self.thread_routing.items():
            for dept in route.to + route.cc:
                if dept not in known:
                    raise ValueError(f"thread_routing[{action}] references unknown dept {dept!r}")
        return self

    # -- lookups ------------------------------------------------------------
    def email_for(self, dept: str) -> str:
        if dept in self.departments:
            return self.departments[dept].email
        raise KeyError(f"unknown department {dept!r}")

    def technician_for_category(self, category: Optional[str]) -> Technician:
        key = self.category_to_technician.get(category or "", self.default_technician)
        return self.technicians[key]

    def can_unmask(self, dept: str) -> bool:
        return dept in self.departments and self.departments[dept].can_unmask_pii

    def route(self, action_type: ActionType, category: Optional[str] = None) -> tuple[list[str], list[str]]:
        """Resolve (to, cc) email lists for a new internal thread."""
        r = self.thread_routing[action_type]

        def resolve(depts: list[str]) -> list[str]:
            return [self.technician_for_category(category).email if d == "technician" else self.email_for(d)
                    for d in depts]

        return resolve(r.to), resolve(r.cc)


# --------------------------------------------------------------------------
# Handoff rules
# --------------------------------------------------------------------------
class SlaRule(BaseModel):
    waiting_on_dept: str
    real_minutes: int = Field(gt=0)
    demo_seconds: int = Field(gt=0)


class ReminderRules(BaseModel):
    max_reminders: int = Field(ge=1)
    escalate_to: str
    second_level_escalation: str
    poll_interval_seconds: int = Field(gt=0)


class LockTriggers(BaseModel):
    explicit_human_request: bool
    profanity_or_slur: bool
    threat: bool
    anger_score_threshold: float = Field(ge=0, le=1)
    frustration_streak: int = Field(ge=1)
    repeated_injection_attempts: int = Field(ge=1)
    unlock_roles: list[str]


class BridgeRules(BaseModel):
    required_slots: list[str]
    max_clarifying_questions: int
    default_max_autoquote_qty: int = Field(gt=0)
    hot_quote_validity_hours: int = Field(gt=0)
    pm_quote_default_validity_hours: int = Field(gt=0)
    pm_quote_max_validity_hours: int = Field(gt=0)
    quote_currency: str
    quote_vat_default: str
    escalate_to_pricing_manager_when: list[str]

    @model_validator(mode="after")
    def _validity_order(self) -> "BridgeRules":
        if not self.pm_quote_default_validity_hours <= self.pm_quote_max_validity_hours:
            raise ValueError("pm default validity exceeds pm max validity")
        return self


class HandoffRules(BaseModel):
    version: int
    sla: dict[ActionType, SlaRule]
    reminders: ReminderRules
    business_hours: dict
    lock_triggers: LockTriggers
    atlas: dict
    bridge: BridgeRules
    course: dict
    dock: dict
    rate_limit: dict

    @field_validator("sla")
    @classmethod
    def _all_actions_have_sla(cls, v: dict[ActionType, SlaRule]) -> dict[ActionType, SlaRule]:
        missing = set(ActionType) - set(v)
        if missing:
            raise ValueError(f"missing SLA rules for {sorted(m.value for m in missing)}")
        return v

    def sla_window(self, action_type: ActionType, demo_fast: Optional[bool] = None) -> timedelta:
        """Deadline window for a new/renewed pending action (DEMO_FAST_SLA aware)."""
        if demo_fast is None:
            demo_fast = get_bool("DEMO_FAST_SLA", False)
        rule = self.sla[action_type]
        return timedelta(seconds=rule.demo_seconds) if demo_fast else timedelta(minutes=rule.real_minutes)

    def should_escalate(self, reminder_count: int) -> bool:
        return reminder_count >= self.reminders.max_reminders


# --------------------------------------------------------------------------
# Loaders (cached; pass an explicit path in tests)
# --------------------------------------------------------------------------
def load_staff_directory(path: Optional[Path] = None) -> StaffDirectory:
    p = Path(path) if path else STAFF_DIRECTORY_PATH
    return StaffDirectory.model_validate(json.loads(p.read_text(encoding="utf-8")))


def load_handoff_rules(path: Optional[Path] = None) -> HandoffRules:
    p = Path(path) if path else HANDOFF_RULES_PATH
    return HandoffRules.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def staff_directory() -> StaffDirectory:
    return load_staff_directory()


@lru_cache(maxsize=1)
def handoff_rules() -> HandoffRules:
    return load_handoff_rules()
