"""Cross-platform runtime utilities for AI_trader."""

import os
import threading
from typing import Optional


def start_watchdog_timer(seconds: int, message: str = "Script exceeded maximum runtime limit.") -> threading.Timer:
    """
    Start a cross-platform daemon watchdog timer (replaces Unix-only signal.SIGALRM).
    Works on Windows, macOS, and Linux.
    """
    def _on_timeout():
        print(f"CRITICAL: {message}", flush=True)
        os._exit(1)

    timer = threading.Timer(seconds, _on_timeout)
    timer.daemon = True
    timer.start()
    return timer


def cancel_watchdog_timer(timer: Optional[threading.Timer]) -> None:
    """Cancel an active watchdog timer cleanly."""
    if timer is not None:
        timer.cancel()
