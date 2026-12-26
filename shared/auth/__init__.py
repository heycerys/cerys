"""Shared local entry gate (ADR-0017)."""

from .entry_gate import (  # noqa: F401
    AuthError,
    EntryGate,
    Session,
    is_unlocked,
    lock,
    prompt_login,
    runtime_root,
    state_root,
    SESSION_IDLE,
    SESSION_TTL,
)

__all__ = [
    "AuthError", "EntryGate", "Session", "is_unlocked", "lock", "prompt_login",
    "state_root", "runtime_root", "SESSION_TTL", "SESSION_IDLE",
]
