"""Backward-compatibility shim aliasing `eutectic.audit_packet`."""
from __future__ import annotations

import sys as _sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eutectic.audit_packet import *  # noqa: F403
else:
    import eutectic.audit_packet as _target

    _sys.modules[__name__] = _target
