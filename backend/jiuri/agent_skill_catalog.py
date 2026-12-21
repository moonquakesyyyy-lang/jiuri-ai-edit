"""Deterministic metadata projection of the built-in tool registry."""
from __future__ import annotations

import hashlib
import json

from . import agent_tool_policy, agent_tool_registry


CATALOG_VERSION = 1


def skill_catalog() -> dict:
    registry = agent_tool_registry.TOOLS
    groups = agent_tool_policy.TOOL_GROUPS
    ui_groups = agent_tool_policy.UI_TOOL_GROUPS
    ui_only = agent_tool_policy.UI_ONLY_TOOLS
    group_names = sorted(set(groups) | set(ui_groups))
    memberships = {
        name: sorted(set(groups.get(name, ())) | set(ui_groups.get(name, ())))
        for name in group_names
    }
    declarations = {
        "catalog_version": CATALOG_VERSION,
        "tools": registry,
        "groups": memberships,
        "group_labels": agent_tool_policy.GROUP_LABELS,
        "ui_only_tools": sorted(ui_only),
    }
    encoded = json.dumps(declarations, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return {
        "catalog_version": CATALOG_VERSION,
        "registry_digest": hashlib.sha256(encoded).hexdigest(),
        "groups": [{"name": group, "label": agent_tool_policy.GROUP_LABELS.get(group, group),
                    "tools": [name for name in memberships[group] if name in registry]}
                   for group in group_names],
        "tools": [{"name": name, "label": spec["label"], "capability": spec["capability"],
                   "read_only": spec["read_only"],
                   "requires_confirmation": spec["requires_confirmation"],
                   "ui_only": name in ui_only or bool(spec.get("ui_only")),
                   "groups": [group for group in group_names if name in memberships[group]]}
                  for name, spec in sorted(registry.items())],
    }
