#!/usr/bin/env python3
"""
NovaFetch — Internet Download Manager
====================================
Main entry point for the NovaFetch Windows Desktop Application.
"""

import sys
import os

# Ensure project root is on sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from ui.app import NovaFetchApp

def main():
    app = NovaFetchApp()
    app.mainloop()

if __name__ == "__main__":
    main()
