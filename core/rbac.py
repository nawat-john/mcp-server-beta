"""Role -> approval scope, loaded from config/rbac.yaml (design doc section 10.2)."""

from __future__ import annotations

from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "rbac.yaml"
_ROLES = yaml.safe_load(CONFIG_PATH.read_text())["roles"]

# config/user_roles.yaml is a stand-in for a real user directory (Slack user
# groups, an internal directory, ...) - see that file's header. Anyone not
# listed there falls back to "observer" (can't approve anything).
USER_ROLES_PATH = Path(__file__).resolve().parent.parent / "config" / "user_roles.yaml"
_USER_ROLES: dict[str, str] = yaml.safe_load(USER_ROLES_PATH.read_text()) or {}


def role_for(user_id: str) -> str:
    return _USER_ROLES.get(user_id, "observer")


def can_approve(user_id: str, severity: str, risk: str) -> bool:
    role = _ROLES.get(role_for(user_id), {})
    return severity in role.get("can_approve", []) and risk in role.get("can_approve_risk", [])
