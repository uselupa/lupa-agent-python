"""Starts the Lupa agent in every Python process that the launcher's program starts.

``python -m lupa_agent`` puts this folder on PYTHONPATH, so that worker processes which are started
fresh rather than forked (uvicorn with --workers or --reload, Django's reloading runserver,
multiprocessing with spawn) are watched too. It does nothing unless the launcher set LUPA_AUTOSTART.
"""
import os

import sys

# Older Pythons are left alone without a word: a helper script on the system's own Python should not
# be told about Lupa every time it runs.
if os.environ.get("LUPA_AUTOSTART") == "1" and sys.version_info >= (3, 12):
    try:
        import lupa_agent
        lupa_agent.start(quiet=os.environ.get("LUPA_QUIET") == "1", launched=True)
    except Exception:
        pass
