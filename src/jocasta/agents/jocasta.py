"""JocastaAgent — routes channel messages (Telegram) through the Jocasta brain.

The brain adds Gmail (read + approval-gated send) and live data tools on top
of the OmniRoute cloud combo; see ``jocasta.server.jocasta_brain``.
"""

from __future__ import annotations

from typing import Any, Optional

from jocasta.agents._stubs import AgentContext, AgentResult, BaseAgent
from jocasta.core.registry import AgentRegistry


@AgentRegistry.register("jocasta")
class JocastaAgent(BaseAgent):
    agent_id = "jocasta"

    def run(
        self, input: str, context: Optional[AgentContext] = None, **kwargs: Any
    ) -> AgentResult:
        from jocasta.engine._openai_compat import messages_to_dicts
        from jocasta.server.jocasta_brain import reply

        self._emit_turn_start(input)
        messages = messages_to_dicts(self._build_messages(input, context))
        # ponytail: one draft slot for the channel; Telegram is locked to one chat.
        text, _ = reply("telegram", messages)
        from jocasta.engine.openai_compat_engines import OmniRouteEngine

        text = OmniRouteEngine._persona(text)  # name swapped in by the channel
        self._emit_turn_end(content_length=len(text))
        return AgentResult(content=text, turns=1)


__all__ = ["JocastaAgent"]
