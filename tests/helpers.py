"""Shared fixtures and helpers for Eutectic unit tests."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
HOOK_PATH = REPO_ROOT / "hooks" / "eutectic_hook.py"
LEGACY_HOOK_PATH = REPO_ROOT / "hooks" / "model_stack_router.py"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def iso_utc(ts: float) -> str:
    """Format a POSIX epoch timestamp as an ISO-8601 UTC string."""
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def make_swarm_models_line(
    step_ts: float,
    claude_pct: str | None,
    gemini_pct: str = "93%",
    claude_reset_ts: float | None = None,
    gemini_reset_ts: float | None = None,
    gpt_pct: str | None = None,
    gpt_reset_ts: float | None = None,
    quota_note: str | None = None,
) -> str:
    """Build a synthetic transcript_full.jsonl TOOL_RESULT line matching swarm(action='models')."""
    rst_c = iso_utc(claude_reset_ts if claude_reset_ts is not None else step_ts + 3600.0)
    rst_g = iso_utc(gemini_reset_ts if gemini_reset_ts is not None else step_ts + 3600.0)
    rst_gpt = iso_utc(gpt_reset_ts if gpt_reset_ts is not None else step_ts + 3600.0)
    quotas: dict[str, dict[str, str]] = {
        "gemini-4-neon-xhigh": {"quota_remaining": gemini_pct, "quota_resets": rst_g},
        "gemini-4-hydrogen-high": {"quota_remaining": gemini_pct, "quota_resets": rst_g},
    }
    models: list[str] = [
        "gemini-4-carbon-high",
        "gemini-4-neon-xhigh",
        "gemini-4-hydrogen-high",
    ]
    if claude_pct is not None:
        models = ["claude-sonnet-5-5-high", "claude-sonnet-5-5-low", *models]
        quotas["claude-sonnet-5-5-high"] = {"quota_remaining": claude_pct, "quota_resets": rst_c}
        quotas["claude-sonnet-5-5-low"] = {"quota_remaining": claude_pct, "quota_resets": rst_c}
    if gpt_pct is not None:
        models.append("gpt-5")
        quotas["gpt-5"] = {"quota_remaining": gpt_pct, "quota_resets": rst_gpt}
    inner = {
        "models": models,
        "display_names": {
            "claude-sonnet-5-5-high": "Claude Sonnet 5.5 High",
            "gemini-4-neon-xhigh": "Gemini 4 Neon XHigh",
            "gpt-5": "GPT-5",
        },
        "quotas": quotas,
    }
    if quota_note is not None:
        inner["quota_note"] = quota_note
    outer = {
        "step_index": 42,
        "type": "TOOL_RESULT",
        "created_at": iso_utc(step_ts),
        "content": json.dumps(inner),
    }
    return json.dumps(outer)


def make_system_quota_error_line(
    step_ts: float,
    content: str,
    source: str = "SYSTEM",
    msg_type: str = "SYSTEM_MESSAGE",
) -> str:
    """Build a synthetic transcript_full.jsonl SYSTEM_MESSAGE (or prose) quota error line."""
    rec: dict[str, Any] = {
        "step_index": 55,
        "type": msg_type,
        "source": source,
        "created_at": iso_utc(step_ts),
        "content": content,
    }
    return json.dumps(rec)


def swarm_payload(
    name: str,
    brief: str,
    model: str = "",
    last_input: str = "",
    transcript_path: str = "",
    action: str = "add",
    cwd: str = "",
    conv_id: str = "",
) -> dict[str, Any]:
    """Build a synthetic Antigravity PreToolUse hook payload for a swarm call."""
    args: dict[str, Any] = {"action": action, "name": name, "brief": brief}
    if model:
        args["model"] = model
    payload: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "modelName": "orchestrator (carbon)",
        "lastUserInput": last_input,
        "transcriptPath": transcript_path,
        "toolCall": {"name": "swarm", "args": args},
    }
    if cwd:
        payload["cwd"] = cwd
    if conv_id:
        payload["conversationId"] = conv_id
    return payload


class RouterTestBase(unittest.TestCase):
    """Hermetic base test case isolating cache paths, env vars, and global config."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.cache_path = self.tmp_dir / "quota_cache.json"
        self.edit_state_path = self.tmp_dir / "edit_state.json"
        self.prose_rounds_path = self.tmp_dir / "prose_audit_rounds.json"
        self.roster_state_path = self.tmp_dir / "worker_roster.json"
        self.state_hmac_key_path = self.tmp_dir / "state_hmac.key"
        self.cache_dir = self.tmp_dir / "cache"
        self.brain_dir = self.tmp_dir / "brain"
        self.brain_dir.mkdir(parents=True, exist_ok=True)
        self.transcript_path = self.brain_dir / "conv1" / ".system_generated" / "logs" / "transcript.jsonl"
        self.transcript_full_path = self.transcript_path.with_name("transcript_full.jsonl")
        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)

        self._env_patcher = mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CACHE_DIR": str(self.cache_dir),
                "EUTECTIC_QUOTA_CACHE_PATH": str(self.cache_path),
                "EUTECTIC_EDIT_STATE_PATH": str(self.edit_state_path),
                "EUTECTIC_PROSE_STATE_PATH": str(self.prose_rounds_path),
                "EUTECTIC_ROSTER_STATE_PATH": str(self.roster_state_path),
                "EUTECTIC_STATE_HMAC_KEY_PATH": str(self.state_hmac_key_path),
                "EUTECTIC_BRAIN_DIR": str(self.brain_dir),
                "EUTECTIC_CLAUDE_QUOTA": "0.55",
                "EUTECTIC_GEMINI_QUOTA": "0.93",
                "EUTECTIC_GEMINI_RESET_TS": "",
                "EUTECTIC_GPT_QUOTA": "",
                "EUTECTIC_OPUS_QUOTA": "",
                "EUTECTIC_PRESET": "",
                "EUTECTIC_TRACE_HOOKS": "",
                "EUTECTIC_HEALTH_LOG_PATH": "",
                "EUTECTIC_DISABLE_GLOBAL_CONFIG": "1",
                "EUTECTIC_CONFIG_PATH": "",
                "EUTECTIC_SUITE_ROOTS": "",
                "MODEL_ROUTER_CACHE_DIR": "",
                "MODEL_ROUTER_PRESET": "",
                "MODEL_ROUTER_QUOTA_CACHE_PATH": "",
                "MODEL_ROUTER_EDIT_STATE_PATH": "",
                "MODEL_ROUTER_PROSE_STATE_PATH": "",
                "MODEL_ROUTER_ROSTER_STATE_PATH": "",
                "MODEL_ROUTER_STATE_HMAC_KEY_PATH": "",
                "MODEL_ROUTER_BRAIN_DIR": "",
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "MODEL_ROUTER_GEMINI_QUOTA": "",
                "MODEL_ROUTER_GEMINI_RESET_TS": "",
                "MODEL_ROUTER_GPT_QUOTA": "",
                "MODEL_ROUTER_DISABLE_GLOBAL_CONFIG": "",
                "MODEL_ROUTER_CONFIG_PATH": "",
                "MODEL_ROUTER_SUITE_ROOTS": "",
                "AGY_ROUTER_CACHE_DIR": "",
                "AGY_ROUTER_QUOTA_CACHE_PATH": "",
                "AGY_ROUTER_EDIT_STATE_PATH": "",
                "AGY_ROUTER_PROSE_STATE_PATH": "",
                "AGY_ROUTER_ROSTER_STATE_PATH": "",
                "AGY_ROUTER_STATE_HMAC_KEY_PATH": "",
                "AGY_ROUTER_BRAIN_DIR": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_GEMINI_QUOTA": "",
                "AGY_ROUTER_GEMINI_RESET_TS": "",
                "AGY_ROUTER_GPT_QUOTA": "",
                "AGY_ROUTER_DISABLE_GLOBAL_CONFIG": "",
                "AGY_ROUTER_CONFIG_PATH": "",
                "PLUGIN_DATA": "",
                "CLAUDE_MODEL": "",
                "ANTIGRAVITY_LS_ADDRESS": "",
                "ANTIGRAVITY_CSRF_TOKEN": "",
            },
            clear=False,
        )
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()
        self._tmp.cleanup()
