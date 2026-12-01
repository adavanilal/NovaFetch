"""NovaFetch Desktop Engine package."""

import os
import sys


def get_version() -> str:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "VERSION"))
    candidates.append(
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "VERSION"))
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    v = f.read().strip()
                    if v:
                        return v
            except OSError:
                pass
    return "1.1.0"


__version__ = get_version()

