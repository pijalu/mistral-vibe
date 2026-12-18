"""Dragging across a rail window's text selects and copies it, like the loading row."""

from __future__ import annotations

from e2e.app_server.scenario import Timeline, take_snapshot
from scenarios.rail._fixtures import CTRL_X, SETUP, handshake

__all__ = ["handshake"]

env = {"SSH_TTY": "/dev/pts/0"}

# The in-progress todo is row 37, inside the plan window's left border (1-based SGR coordinates).
_DRAG = "\x1b[<0;3;37M\x1b[<32;22;37M\x1b[<0;22;37m"

timeline: Timeline = [*SETUP, CTRL_X, "t", _DRAG, take_snapshot()]

clipboard_contains = ("Run the parity",)
