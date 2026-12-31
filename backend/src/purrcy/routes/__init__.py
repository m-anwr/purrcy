"""FastAPI APIRouter adapters over the typed HostNodeRuntime seam."""

from purrcy.routes.automation import router as automation_router
from purrcy.routes.device_events import router as device_events_router
from purrcy.routes.push import router as push_router

__all__ = ["automation_router", "device_events_router", "push_router"]
