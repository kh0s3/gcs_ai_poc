"""Dependency container injected into every agent node (no globals inside agents)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy.engine import Engine

from agents.llm import FallbackLLM
from core.config import HandoffRules, StaffDirectory
from core.email_bus import EmailBus
from core.models import utcnow
from core.rag_engine import StaticRAG
from core.security import PIIMasker, PIIVault, SlidingWindowRateLimiter


@dataclass
class AgentDeps:
    engine: Engine
    llm: FallbackLLM
    rag: StaticRAG
    bus: EmailBus
    staff: StaffDirectory
    rules: HandoffRules
    vault: PIIVault
    masker: PIIMasker
    limiter: SlidingWindowRateLimiter
    demo_fast_sla: Optional[bool] = None  # None -> read DEMO_FAST_SLA at call time
    clock: Callable[[], datetime] = field(default=utcnow)
    history_turns: int = 12
