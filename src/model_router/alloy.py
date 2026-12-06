"""Backward-compatibility shim aliasing `eutectic.alloy`."""
from __future__ import annotations

import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eutectic.alloy import *  # noqa: F403
else:
    import eutectic.alloy as _target

    _sys.modules[__name__] = _target
