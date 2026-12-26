"""Workspace backends for the module tabs (ADR-0019)."""

from .tmux import TmuxWorkspace, WorkspaceError
from .kitty import KittyPresenter
from .guard import Guardian

__all__ = ["Guardian", "KittyPresenter", "TmuxWorkspace", "WorkspaceError"]
