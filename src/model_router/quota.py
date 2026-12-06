"""Backward-compatibility shim aliasing `eutectic.quota`."""
from __future__ import annotations

import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eutectic.quota import *  # noqa: F403
else:
    import eutectic.quota as _target

    _sys.modules[__name__] = _target
