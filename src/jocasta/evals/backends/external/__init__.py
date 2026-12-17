"""External-framework subprocess backends (Hermes Agent, OpenClaw)."""

from jocasta.evals.backends.external.hermes_agent import HermesBackend
from jocasta.evals.backends.external.openclaw import OpenClawBackend

__all__ = ["HermesBackend", "OpenClawBackend"]
