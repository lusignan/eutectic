"""Backward-compatibility shim aliasing `eutectic.config`."""
from __future__ import annotations

import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eutectic.config import *  # noqa: F403
else:
    import eutectic.config as _target

    _sys.modules[__name__] = _target
