"""Data source connectors for Deep Research."""

from jocasta.connectors._stubs import (
    Attachment,
    BaseConnector,
    Document,
    SyncStatus,
)
from jocasta.connectors.store import KnowledgeStore

__all__ = ["Attachment", "BaseConnector", "Document", "KnowledgeStore", "SyncStatus"]

# Auto-register built-in connectors
import jocasta.connectors.obsidian  # noqa: F401

try:
    import jocasta.connectors.gmail  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.gmail_imap  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.gdrive  # noqa: F401
except ImportError:
    pass  # httpx may not be installed

try:
    import jocasta.connectors.notion  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.granola  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.gcontacts  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.imessage  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.apple_notes  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.apple_music  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.apple_contacts  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.apple_calendar  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.slack_connector  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.outlook  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.imap  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.gcalendar  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.dropbox  # noqa: F401
except ImportError:
    pass  # httpx may not be installed

try:
    import jocasta.connectors.whatsapp  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.oura  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.apple_health  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.strava  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.spotify  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.google_tasks  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.weather  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.github_notifications  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.hackernews  # noqa: F401
except ImportError:
    pass

try:
    import jocasta.connectors.news_rss  # noqa: F401
except ImportError:
    pass
