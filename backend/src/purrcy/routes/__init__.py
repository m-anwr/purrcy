"""FastAPI APIRouter adapters over the typed HostNodeRuntime seam."""

from purrcy.routes.device_events import router as device_events_router

__all__ = ["device_events_router"]
