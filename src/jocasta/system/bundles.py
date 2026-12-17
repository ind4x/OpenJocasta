"""Bundle dataclasses that group cohesive subsystems of JocastaSystem."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from jocasta.agents._stubs import BaseAgent
    from jocasta.agents.executor import AgentExecutor
    from jocasta.agents.manager import AgentManager
    from jocasta.agents.scheduler import AgentScheduler
    from jocasta.scheduler.scheduler import TaskScheduler
    from jocasta.scheduler.store import SchedulerStore
    from jocasta.security.audit import AuditLogger
    from jocasta.security.boundary import BoundaryGuard
    from jocasta.security.capabilities import CapabilityPolicy
    from jocasta.telemetry.gpu_monitor import GpuMonitor
    from jocasta.telemetry.store import TelemetryStore
    from jocasta.traces.collector import TraceCollector
    from jocasta.traces.store import TraceStore


@dataclass
class SecurityContext:
    """Security policy, audit, and boundary enforcement."""

    capability_policy: Optional[CapabilityPolicy] = None
    audit_logger: Optional[AuditLogger] = None
    boundary_guard: Optional[BoundaryGuard] = None
    rate_limiter: Optional[Any] = None


@dataclass
class Observability:
    """Telemetry, traces, and hardware monitoring."""

    telemetry_store: Optional[TelemetryStore] = None
    trace_store: Optional[TraceStore] = None
    trace_collector: Optional[TraceCollector] = None
    gpu_monitor: Optional[GpuMonitor] = None


@dataclass
class AgentRuntime:
    """Active agent and agent lifecycle managers."""

    agent: Optional[BaseAgent] = None
    agent_name: str = ""
    manager: Optional[AgentManager] = None
    scheduler: Optional[AgentScheduler] = None
    executor: Optional[AgentExecutor] = None


@dataclass
class Scheduling:
    """Task scheduler and its persistent store."""

    store: Optional[SchedulerStore] = None
    runner: Optional[TaskScheduler] = None
