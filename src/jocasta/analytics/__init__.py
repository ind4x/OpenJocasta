"""External anonymous usage analytics.

Sends anonymized events to PostHog so the Jocasta team can measure
setup success, retention, feature usage, and churn — without ever
collecting chat content, prompts, file paths, emails, IPs, or hardware
identifiers.

Distinct from :mod:`jocasta.telemetry`, which stores local FLOPs and
energy metrics in a SQLite DB and never leaves the machine.

Disable: set ``[analytics] enabled = false`` in ``~/.openjarvis/config.toml``.
"""

from jocasta.analytics.aggregator import SessionAggregator
from jocasta.analytics.bridge import EventBridge
from jocasta.analytics.client import AnalyticsClient
from jocasta.analytics.identity import (
    get_or_create_anon_id,
    is_analytics_enabled,
    reset_anon_id,
)
from jocasta.analytics.redaction import hash_id, redact

__all__ = [
    "AnalyticsClient",
    "EventBridge",
    "SessionAggregator",
    "get_or_create_anon_id",
    "is_analytics_enabled",
    "reset_anon_id",
    "redact",
    "hash_id",
]
