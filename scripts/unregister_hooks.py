#!/usr/bin/env python3
"""setup.onDisable: remove exactly the two hook ids Ossuary installed. Standard library only.

Tolerates their absence. Leaves every other hook and every other top-level key of hooks.json as it was. The MCP
entry in ~/.kiro/agents/kirocrew.json is the host's to remove, after this script runs, so it is not touched or
checked here.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import register_hooks  # noqa: E402


def main() -> int:
    path = register_hooks.hooks_file()
    try:
        for hook_id, action in register_hooks.remove_hooks(path):
            print(f"ossuary: ok hook {hook_id} {action} in {path}")
    except Exception as exc:
        print(f"ossuary: FAIL hooks: {type(exc).__name__}: {exc}")
        return 1
    if register_hooks.gateway_pid() is not None:
        print("ossuary: note a running gateway keeps the hooks it loaded until `kirocrew restart`")
    return 0


if __name__ == "__main__":
    sys.exit(main())
