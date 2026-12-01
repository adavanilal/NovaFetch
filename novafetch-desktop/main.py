#!/usr/bin/env python3
"""
NovaFetch — Internet Download Manager
=====================================
Dual-mode entry point for NovaFetch:
  1. Native Messaging Host mode (`--native-host` or `chrome-extension://` arg):
     Communicates via Chrome/Edge stdio framing with zero GUI initialization.
  2. Desktop GUI + HTTP Listener mode (default):
     Auto-registers the Native Messaging host manifest/registry and launches the UI.
"""

import os
import sys

# Ensure project desktop root is on sys.path both from source and frozen builds
if not getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)


def _is_native_host_invocation(argv: list[str]) -> bool:
    for arg in argv[1:]:
        if arg == "--native-host" or arg.startswith("chrome-extension://"):
            return True
    return False


def main() -> None:
    if _is_native_host_invocation(sys.argv):
        from engine.native_host import run_native_host
        sys.exit(run_native_host())

    if "--register-extension" in sys.argv[1:]:
        idx = sys.argv.index("--register-extension")
        ext_id = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else ""
        from engine.native_host_setup import ensure_native_host_registered
        res = ensure_native_host_registered(extension_id=ext_id or None)
        sys.exit(0 if res.get("ok") else 1)

    from engine.native_host_setup import ensure_native_host_registered
    ensure_native_host_registered()

    from ui.app import NovaFetchApp
    app = NovaFetchApp()
    app.mainloop()


if __name__ == "__main__":
    main()
