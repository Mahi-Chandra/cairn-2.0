"""Web console package for Cairn."""

from app.console.routes import CONSOLE_STATIC_DIR
from app.console.routes import router as console_router

__all__ = ["CONSOLE_STATIC_DIR", "console_router"]
