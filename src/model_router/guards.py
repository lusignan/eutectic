"""Backward-compatibility shim aliasing `eutectic.guards`."""
from __future__ import annotations

import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eutectic.guards import *  # noqa: F403
else:
    import eutectic.guards as _target

    _sys.modules[__name__] = _target
