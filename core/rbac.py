"""Role -> approval scope, loaded from config/rbac.yaml (design doc section 10.2)."""

from __future__ import annotations

from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "rbac.yaml"
_ROLES = yaml.safe_load(CONFIG_PATH.read_text())["roles"]

# TODO: replace with a real user -> role lookup (Slack user groups, an internal
# directory, ...). Everyone is an "observer" (can't approve anything) until then.
_USER_ROLES: dict[str, str] = {}


def role_for(user_id: str) -> str:
    return _USER_ROLES.get(user_id, "observer")


def can_approve(user_id: str, severity: str, risk: str) -> bool:
    role = _ROLES.get(role_for(user_id), {})
    return severity in role.get("can_approve", []) and risk in role.get("can_approve_risk", [])
