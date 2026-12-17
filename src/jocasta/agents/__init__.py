"""Agents primitive — multi-turn reasoning and tool use."""

from __future__ import annotations

import logging

from jocasta.agents._stubs import (
    AgentContext,
    AgentResult,
    BaseAgent,
    ToolUsingAgent,
)

logger = logging.getLogger(__name__)

# Import agent modules to trigger @AgentRegistry.register() decorators
try:
    import jocasta.agents.simple  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.jocasta  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.orchestrator  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.native_react  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.native_openhands  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.react  # noqa: F401 -- backward-compat shim
except ImportError:
    pass

try:
    import jocasta.agents.openhands  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.rlm  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.claude_code  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.opencode  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.operative  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.monitor  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.monitor_operative  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.deep_research  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.agents.morning_digest  # noqa: F401
except ImportError:
    pass

# Hybrid local+cloud paradigm agents (Minions, Conductor, Archon, Advisors,
# SkillOrchestra, ToolOrchestra). Each module registers under its own name
# via @AgentRegistry.register(). Optional deps may make some unavailable.
try:
    import jocasta.agents.hybrid  # noqa: F401
except ImportError:
    pass

# Registry alias: "react" -> NativeReActAgent (for backward compat)
try:
    from jocasta.core.registry import AgentRegistry

    if AgentRegistry.contains("native_react") and not AgentRegistry.contains("react"):
        AgentRegistry.register_value("react", AgentRegistry.get("native_react"))
except Exception as exc:
    logger.debug("Registry alias 'react' creation skipped: %s", exc)

__all__ = ["AgentContext", "AgentResult", "BaseAgent", "ToolUsingAgent"]
