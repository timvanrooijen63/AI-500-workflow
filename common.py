"""Shared helper for the workflow files: a safe way to read settings.

Not run on its own. (The agents in agents/ are self-contained and have their own copy,
because each agent folder is deployed on its own.)
"""

import os


def setting(name: str) -> str:
    """Return an environment variable, or fail with a clear message."""
    if value := os.environ.get(name):
        return value
    raise RuntimeError(f"Missing setting {name} (in .env locally, in azure.yaml for Foundry)")
