"""Structural protocols for substituting fakes in place of JocastaSystem."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List, Optional, Protocol

if TYPE_CHECKING:
    from jocasta.core.config import JocastaConfig
    from jocasta.core.events import EventBus
    from jocasta.engine._stubs import InferenceEngine
    from jocasta.security.capabilities import CapabilityPolicy
    from jocasta.sessions.session import SessionStore
    from jocasta.tools._stubs import BaseTool
    from jocasta.tools.storage._stubs import MemoryBackend
    from jocasta.traces.collector import TraceCollector
    from jocasta.traces.store import TraceStore


class OrchestratorDeps(Protocol):
    """Minimum surface of JocastaSystem that QueryOrchestrator depends on.

    Tests can satisfy this with a lightweight class — no need to construct
    the full JocastaSystem dataclass or materialize every subsystem.
    """

    config: JocastaConfig
    bus: EventBus
    engine: InferenceEngine
    engine_key: str
    model: str
    agent_name: str
    tools: List[BaseTool]
    memory_backend: Optional[MemoryBackend]
    capability_policy: Optional[CapabilityPolicy]
    rate_limiter: Optional[Any]
    session_store: Optional[SessionStore]
    trace_store: Optional[TraceStore]
    trace_collector: Optional[TraceCollector]  # written by _run_agent

    # Optional attribute (getattr with default) — declared for type clarity.
    _skill_few_shot_examples: Any
