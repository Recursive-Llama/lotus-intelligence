"""Re-exec via project venv if current Python lacks third-party deps.

Why: Hermes (and ad-hoc shells) often invoke our scripts via the default
`python3` in PATH — which on the VPS is /usr/bin/python3, where our project
dependencies (google-auth, playwright, tavily-python, etc.) are not installed.
This shim transparently re-executes the script under /root/lotus-pipeline/.venv
when needed, so callers never need to know which interpreter to pick.

Usage — add to the top of any script that uses our venv deps:

    from _ensure_venv import ensure_project_venv
    ensure_project_venv("tavily")   # name a module the script needs

If the current interpreter lacks `tavily`, the script re-execs under the venv
Python. If we're already in the right venv (or no venv exists), this is a no-op.
"""

from __future__ import annotations

import importlib
import os
import sys


def ensure_project_venv(probe_module: str) -> None:
    """Re-exec under the project venv if `probe_module` isn't importable.

    `probe_module` is the name of a dep this script needs. Common picks:
      - "tavily"          — for Tavily-using scripts
      - "google.oauth2"   — for Gmail/OAuth scripts
      - "playwright"      — for Playwright-using scripts
    """
    try:
        importlib.import_module(probe_module)
        return
    except ImportError:
        pass

    here = os.path.dirname(os.path.abspath(sys.argv[0] or __file__))
    # Walk up looking for `.venv/bin/python3`
    candidate = here
    for _ in range(4):
        venv_py = os.path.join(candidate, ".venv", "bin", "python3")
        if os.path.exists(venv_py):
            # Compare ABSOLUTE paths, not realpaths — a venv's python3 is
            # usually a symlink to the system Python, and Python activates
            # venv mode based on the invoked path (via pyvenv.cfg lookup),
            # not the binary's real path. So realpath comparison would
            # falsely say "already in right interpreter" when in fact
            # we're running the system Python without venv activation.
            if os.path.abspath(venv_py) != os.path.abspath(sys.executable):
                os.execv(venv_py, [venv_py] + sys.argv)
            return  # already in right venv; let the real ImportError fire
        parent = os.path.dirname(candidate)
        if parent == candidate:
            break
        candidate = parent
    # No venv found — return; original ImportError will fire when caller imports
