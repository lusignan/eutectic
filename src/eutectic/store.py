"""HMAC-authenticated, flock-serialized curriculum store with wave sealing."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

fcntl: Any
try:
    import fcntl as _fcntl

    fcntl = _fcntl
except ImportError:
    fcntl = None

T = TypeVar("T")
_STORE_VERSION = 1
_HMAC_KEY_BYTES = 32
_ENVELOPE_KEYS = frozenset({"version", "data", "hmac"})
_O_NOFOLLOW = int(getattr(os, "O_NOFOLLOW", 0))


def _chmod_path(path: Path, mode: int) -> None:
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.chmod(path, mode)


def _chmod_fd(fd: int, mode: int) -> None:
    fchmod = getattr(os, "fchmod", None)
    if os.name == "posix" and callable(fchmod):
        with contextlib.suppress(OSError):
            fchmod(fd, mode)


class StoreIntegrityError(RuntimeError):
    """Raised when store authentication, JSON structure, or wave sealing fails."""


def canonical_json(value: Any) -> str:
    """Return deterministic compact JSON with sorted keys and strict RFC 8259 numbers."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def sha256_json(value: Any) -> str:
    """Return lowercase hex SHA-256 digest of the canonical JSON for value."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _normalize_mappings(items: Sequence[Mapping[str, Any]], label: str) -> list[dict[str, Any]]:
    if isinstance(items, (str, bytes)) or not all(isinstance(item, Mapping) for item in items):
        raise StoreIntegrityError(f"{label} entries must be mappings")
    try:
        parsed: Any = json.loads(canonical_json([dict(item) for item in items]))
    except (TypeError, ValueError) as exc:
        raise StoreIntegrityError(f"{label} entries must be JSON-serializable") from exc
    return [dict(item) for item in parsed]


def _compute_mac(key: bytes, version: int, data: Mapping[str, Any]) -> str:
    payload = canonical_json({"data": data, "version": version}).encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _scope_wave_state(
    data: dict[str, Any], scope_id: str, *, create: bool
) -> tuple[dict[str, Any], list[Any]]:
    waves = data.setdefault("waves", {}) if create else data.get("waves")
    if not isinstance(waves, dict):
        raise StoreIntegrityError(f"Missing or corrupt wave state for scope {scope_id!r}")
    scope = waves.setdefault(scope_id, {"journal": [], "pending": None}) if create else waves.get(scope_id)
    if not isinstance(scope, dict) or not isinstance(scope.get("journal"), list):
        raise StoreIntegrityError(f"Missing or corrupt wave journal for scope {scope_id!r}")
    return scope, scope["journal"]


class CurriculumStore:
    """Authenticated, process-safe JSON store supporting two-phase verified wave admission."""

    def __init__(self, workspace: Path, state_dir: Path | None = None) -> None:
        self.workspace: Path = Path(workspace).resolve()
        env_dir = os.environ.get("EUTECTIC_CURRICULUM_DIR", "").strip()
        digest = hashlib.sha256(str(self.workspace).encode("utf-8")).hexdigest()[:16]
        default_dir = (
            Path(env_dir).expanduser()
            if env_dir
            else Path.home() / ".local" / "share" / "eutectic" / "curriculum" / digest
        )
        self.state_dir: Path = Path(state_dir) if state_dir is not None else default_dir
        self.key_path: Path = self.state_dir / "state_hmac.key"
        self.lock_path: Path = self.state_dir / "store.lock"
        self.store_path: Path = self.state_dir / "curriculum_store.json"
        with self._locked():
            self._ensure_key_unlocked()

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        if self.state_dir.is_symlink():
            raise StoreIntegrityError("State directory must not be a symlink")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.state_dir.is_symlink() or not self.state_dir.is_dir():
            raise StoreIntegrityError("State directory must be a regular directory")
        _chmod_path(self.state_dir, 0o700)
        if self.lock_path.is_symlink():
            raise StoreIntegrityError("Lock path must not be a symlink")
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | _O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise StoreIntegrityError(f"Unable to open store lock: {exc}") from exc
        try:
            _chmod_fd(fd, 0o600)
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _atomic_write_bytes(self, target: Path, payload: bytes, prefix: str) -> None:
        if target.is_symlink():
            raise StoreIntegrityError(f"Target path must not be a symlink: {target.name}")
        fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(self.state_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                _chmod_fd(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise

    def _ensure_key_unlocked(self) -> bytes:
        if self.key_path.is_symlink() or (self.key_path.exists() and not self.key_path.is_file()):
            raise StoreIntegrityError("HMAC key path must be a regular file")
        if self.key_path.exists():
            _chmod_path(self.key_path, 0o600)
            key = self.key_path.read_bytes()
            if len(key) < _HMAC_KEY_BYTES:
                raise StoreIntegrityError("HMAC key is shorter than 32 bytes")
            return key
        if self.store_path.exists():
            raise StoreIntegrityError("Missing HMAC key for existing curriculum store")
        key = os.urandom(_HMAC_KEY_BYTES)
        self._atomic_write_bytes(self.key_path, key, ".state_hmac.")
        return key

    def _read_unlocked(self, key: bytes) -> dict[str, Any]:
        if self.store_path.is_symlink() or (self.store_path.exists() and not self.store_path.is_file()):
            raise StoreIntegrityError("Store path must be a regular file")
        if not self.store_path.exists():
            return {}
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise StoreIntegrityError("Corrupt curriculum store JSON") from exc
        if not isinstance(raw, dict) or set(raw.keys()) != _ENVELOPE_KEYS:
            raise StoreIntegrityError("Invalid curriculum store envelope")
        version, data, mac = raw["version"], raw["data"], raw["hmac"]
        if type(version) is not int or version != _STORE_VERSION or not isinstance(data, dict) or not isinstance(mac, str):
            raise StoreIntegrityError("Invalid curriculum store envelope fields")
        if not hmac.compare_digest(_compute_mac(key, version, data), mac):
            raise StoreIntegrityError("Curriculum store HMAC verification failed")
        return data

    def read_snapshot(self) -> dict[str, Any]:
        """Verify HMAC under exclusive lock and return the decoded store mapping."""
        with self._locked():
            return self._read_unlocked(self._ensure_key_unlocked())

    def transact(self, fn: Callable[[dict[str, Any]], T]) -> T:
        """Reload and verify store under exclusive lock, apply fn(data), re-sign, and atomically save."""
        with self._locked():
            key = self._ensure_key_unlocked()
            data = self._read_unlocked(key)
            result = fn(data)
            env = {"version": _STORE_VERSION, "data": data, "hmac": _compute_mac(key, _STORE_VERSION, data)}
            payload = (canonical_json(env) + "\n").encode("utf-8")
            self._atomic_write_bytes(self.store_path, payload, ".curriculum_store.")
            return result

    def seal_wave(self, scope_id: str, wave_index: int, proposals: Sequence[Mapping[str, Any]]) -> str:
        """Seal an ordered proposal wave for independent verification and return its SHA-256 seal."""
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise StoreIntegrityError("scope_id must be a non-empty string")
        if isinstance(wave_index, bool) or not isinstance(wave_index, int) or wave_index < 0:
            raise StoreIntegrityError("wave_index must be a non-negative integer")
        frozen = _normalize_mappings(proposals, "proposal")

        def _apply(data: dict[str, Any]) -> str:
            scope, journal = _scope_wave_state(data, scope_id, create=True)
            if scope.get("pending") is not None or wave_index != len(journal):
                raise StoreIntegrityError(f"Cannot seal wave {wave_index} for scope {scope_id!r}")
            prev = str(journal[-1].get("seal", "")) if journal and isinstance(journal[-1], dict) else ""
            seal = sha256_json({"scope_id": scope_id, "wave_index": wave_index, "prev_seal": prev, "proposals": frozen})
            now = datetime.now(timezone.utc).isoformat()
            scope["pending"] = {"wave_index": wave_index, "proposals": frozen, "seal": seal, "sealed_at": now}
            return seal

        return self.transact(_apply)

    def ingest_verified_wave(
        self,
        scope_id: str,
        seal_sha256: str,
        independent_verdicts: Sequence[Mapping[str, Any]],
        verifier_id: str,
    ) -> dict[str, Any]:
        """Admit only accepted proposals from a matching sealed wave and append a journal receipt."""
        if not isinstance(scope_id, str) or not scope_id.strip() or not isinstance(verifier_id, str) or not verifier_id.strip() or not isinstance(seal_sha256, str) or not seal_sha256.strip():
            raise StoreIntegrityError("scope_id, seal_sha256, and verifier_id must be non-empty strings")
        verdicts = _normalize_mappings(independent_verdicts, "verdict")

        def _apply(data: dict[str, Any]) -> dict[str, Any]:
            scope, journal = _scope_wave_state(data, scope_id, create=False)
            pending = scope.get("pending")
            pending_seal = pending.get("seal") if isinstance(pending, dict) else None
            if not isinstance(pending, dict) or not isinstance(pending_seal, str) or not hmac.compare_digest(pending_seal, seal_sha256):
                raise StoreIntegrityError("Missing pending wave or wave seal mismatch")
            if pending.get("wave_index") != len(journal) or any(isinstance(e, dict) and e.get("seal") == seal_sha256 for e in journal):
                raise StoreIntegrityError("Out-of-order or replayed wave rejected")
            proposals = pending.get("proposals")
            if not isinstance(proposals, list) or not all(isinstance(p, dict) for p in proposals) or len(verdicts) != len(proposals):
                raise StoreIntegrityError("Verdict count must match sealed proposal count")
            admitted_root = data.setdefault("admitted", {})
            admitted_scope = admitted_root.setdefault(scope_id, []) if isinstance(admitted_root, dict) else None
            if not isinstance(admitted_scope, list):
                raise StoreIntegrityError(f"Corrupt admitted list for scope {scope_id!r}")
            accepted = [dict(p) for p, v in zip(proposals, verdicts) if bool(v.get("accepted")) is True]
            admitted_scope.extend(accepted)
            receipt: dict[str, Any] = {
                "scope_id": scope_id, "wave_index": len(journal), "seal": seal_sha256,
                "verifier_id": verifier_id.strip(), "proposal_count": len(proposals),
                "admitted_count": len(accepted), "rejected_count": len(proposals) - len(accepted),
                "verdicts_sha256": sha256_json(verdicts), "ingested_at": datetime.now(timezone.utc).isoformat(),
            }
            journal.append(receipt)
            scope["pending"] = None
            return dict(receipt)

        return self.transact(_apply)
