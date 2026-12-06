"""Backward-compatibility shim aliasing `eutectic.cli`."""
from __future__ import annotations

import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eutectic.cli import *  # noqa: F403
else:
    import eutectic.cli as _target

    if __name__ == "__main__":
        raise SystemExit(_target.main())
    _sys.modules[__name__] = _target
