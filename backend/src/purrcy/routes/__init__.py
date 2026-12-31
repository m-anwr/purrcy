"""FastAPI APIRouter adapters over the typed HostNodeRuntime seam."""

from purrcy.routes.automation import router as automation_router
from purrcy.routes.device_events import router as device_events_router
from purrcy.routes.extensions import router as extensions_router
from purrcy.routes.memory import router as memory_router
from purrcy.routes.push import router as push_router
from purrcy.routes.settings import router as settings_router
from purrcy.routes.system import router as system_router
from purrcy.routes.timeline import router as timeline_router

__all__ = [
    "automation_router",
    "device_events_router",
    "extensions_router",
    "memory_router",
    "push_router",
    "settings_router",
    "system_router",
    "timeline_router",
]
