"""Guard the agents' nested sandbox seccomp policy against broad exceptions."""

import json
from pathlib import Path
from typing import Any


def test_cursor_seccomp_keeps_sensitive_syscalls_restricted() -> None:
    profile: dict[str, Any] = json.loads(
        (Path(__file__).resolve().parents[3] / "agents" / "cursor-seccomp.json").read_text()
    )
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    rules = profile["syscalls"]
    sensitive = {"bpf", "ptrace", "setns", "clone", "clone3", "unshare"}
    for rule in rules:
        if rule["action"] == "SCMP_ACT_ALLOW" and sensitive.intersection(rule["names"]):
            assert rule.get("args") or rule.get("includes"), rule["names"]

    unshare = [
        rule
        for rule in rules
        if "unshare" in rule["names"] and rule["action"] == "SCMP_ACT_ALLOW" and rule.get("args")
    ]
    assert {rule["args"][0]["value"] for rule in unshare} == {0x10000000, 0x5C020000}
    assert all(rule["args"][0]["op"] == "SCMP_CMP_EQ" for rule in unshare)
