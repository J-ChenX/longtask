"""State runtime: goal coverage, single-item eligibility and read-only progress.

Only longtask_state owns disk access, CAS, evidence and completion. Text in a
contract is a locator or a declared requirement, never an executable operation.
"""
from __future__ import annotations

from typing import Any


def parse_criteria(value: dict[str, Any]) -> dict[str, Any]:
    """Normalize only optional fields. Never accept a caller-supplied self-check grant."""
    if not isinstance(value, dict) or set(value) - {"checks", "constraints", "challenge", "source", "supersedes"}:
        raise ValueError("unexpected criteria fields")
    result = {"constraints": [], "challenge": None, "supersedes": None, **value}
    if not result.get("checks"):
        raise ValueError("criteria.checks must declare at least one hard check")
    seen = set()
    for key in ("checks", "constraints"):
        if not isinstance(result[key], list):
            raise ValueError(f"criteria.{key} must be an array")
        for check in result[key]:
            if not isinstance(check, str) or not check.strip() or check != check.strip() or check in seen:
                raise ValueError("check and constraint IDs must be nonblank, trimmed and distinct")
            seen.add(check)
    for key in ("challenge", "source", "supersedes"):
        text = result.get(key)
        if text is None and key != "source":
            continue
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"criteria.{key} needs nonblank text")
    return result


def required_checks(criteria: dict[str, Any]) -> list[str]:
    return criteria["checks"] + criteria["constraints"]


def missing_coverage(state: dict[str, Any]) -> list[str]:
    """IDs bound to a current work package. Passing evidence is checked separately."""
    if "criteria" not in state:
        return []
    covered = {check for p in state["work_packages"] if p["status"] != "superseded"
               for check in p["acceptance_checks"]}
    return [check for check in required_checks(state["criteria"]) if check not in covered]


def item_contract(raw: dict[str, Any], state: dict[str, Any], actor: str, baseline: dict[str, Any],
                  group: str) -> dict[str, Any]:
    """Start a bounded, single-writer package after the user confirmed an existing design."""
    if set(raw) != {"write_set", "risk_level", "risk", "rollback", "required_review_roles"}:
        raise ValueError("item requires write_set, risk_level, risk, rollback and required_review_roles")
    if not raw["write_set"] or not all(isinstance(raw[k], str) and raw[k].strip() for k in ("risk", "rollback")):
        raise ValueError("single item needs a write scope, risk basis and rollback plan")
    return {**raw, "id": "item", "objective": state["goal"], "status": "active",
            "acceptance_checks": required_checks(state["criteria"]),
            "stopping_condition": "Verify all goal checks and constraints; stop on scope or risk change.",
            "affected_modules": [], "dependencies": [], "owner": actor, "lease_expires": None,
            "contributors": [actor], "base_revision": baseline["artifact_digest"],
            "baseline_manifest": baseline, "execution_group": group}


def single_item(state: dict[str, Any]) -> dict[str, Any] | None:
    if "criteria" not in state or len(state["work_packages"]) != 1:
        return None
    item = state["work_packages"][0]
    if (item["id"] == "item" and not item["dependencies"] and item.get("baseline_manifest")
            and item["acceptance_checks"] == required_checks(state["criteria"])):
        return item
    return None


def self_check_eligible(state: dict[str, Any]) -> bool:
    item = single_item(state)
    actor = state.get("self_check_actor")
    return bool(actor and item and state["mode"] == "continue" and state["approval_policy"] != "interactive"
                and not state["lifecycle"]["retired_package_ids"] and not state["lifecycle"]["contributors"]
                and item["risk_level"] == "low" and not item["required_review_roles"]
                and item["write_set"] and item["owner"] == actor and item["contributors"] == [actor]
                and not state["blockers"] and not state["resolved_blockers"]
                and not state["approval"] and not state["approved_digest"]
                and not state["review"]["unresolved_blockers"] and not state["review"]["reviewed_digest"]
                and (state["phase"], state["status"], item["status"], state["review"]["status"]) in {
                    ("execution", "active", "active", "not_started"),
                    ("complete", "complete", "complete", "self_checked")}
                and all(e["result"] == "pass" and e["actor"] == actor and e["kind"] != "review"
                        for e in state["validation_evidence"] + item.get("evidence", [])))


def validate(state: dict[str, Any]) -> list[str]:
    """Called after structural validation of packages and evidence."""
    if "criteria" in state:
        if "lifecycle" not in state:
            return ["criteria require a managed checkpoint"]
        try:
            if parse_criteria(state["criteria"]) != state["criteria"]:
                return ["incomplete criteria"]
        except ValueError as exc:
            return [str(exc)]
    if "self_check_actor" in state or state["review"]["status"] == "self_checked":
        if not self_check_eligible(state):
            return ["self-check requires explicit opt-in and one low-risk, reversible single-writer item without mandatory review"]
    return []


def package_verdicts(package: dict[str, Any], digest: str, epoch: int) -> dict[str, dict[str, Any]]:
    """Keep unresolved failures by original kind, plus passes after the last invalidation."""
    latest = {}
    observed = {}
    cutoff = package.get("acceptance_evidence_start", 0)
    for index, row in enumerate(package.get("evidence", [])):
        if row["artifact_digest"] != digest or row["evidence_epoch"] != epoch:
            continue
        check = row["check_id"]
        latest[row["kind"], check] = row
        if index >= cutoff:
            observed[check] = row
    for (_, check), row in latest.items():
        if row["result"] == "fail":
            observed[check] = row
    return observed


def progress(result: dict[str, Any], state: dict[str, Any] | None,
             offset: int = 0, limit: int = 10) -> dict[str, Any]:
    """Present the same read-only observation. Never derive permission or a percentage."""
    view = {k: result[k] for k in ("current_task", "read_only", "trust", "consistency", "assurance", "healthy")}
    view.update(view="progress", executable=False, verified=[], pending=[], failed=[], blocked=[],
                coverage="unknown", user_decision=None, truncated=False, verification="unknown")
    # Bound long strings and lists independently. Partial IDs must never be used as selectors.
    def excerpt(text: str, limit: int = 160) -> str:
        if len(text) > limit:
            view["truncated"] = True
            return text[:limit] + "…"
        return text

    counts = dict.fromkeys(("verified", "pending", "failed", "blocked"), 0)

    def add(key: str, value: dict[str, Any]) -> None:
        counts[key] += 1
        if offset < counts[key] <= offset + limit:
            view[key].append(value)
        else:
            view["truncated"] = True

    issues = result["diagnostics"]
    codes = list(dict.fromkeys(issue["code"] for issue in issues))
    view["diagnostic_codes"] = codes
    view["detail_query"] = {"view": "default"} if state else None
    if state is None:
        route = result["route"]
        view["next"] = ({"kind": "diagnose", "reason": excerpt(route["reason"], 512)}
                        if route["entry"] == "error" else {"kind": "assess", "entry": route["entry"]})
        return view

    view.update(goal=excerpt(state["goal"], 512), phase=state["phase"], status=state["status"],
                binding=result["binding"], verification="incomplete",
                review=state["review"]["status"], self_check_available=result.get("self_check_available", False))
    drift = any(code in codes for code in ("workspace_drift", "head_drift", "execution_scope_drift"))
    if drift:
        view["verification"] = "stale"
    if "criteria" in state:
        missing = missing_coverage(state)
        view["coverage"] = "unmapped" if missing else "mapped"
        for check in missing:
            add("pending", {"package_id": None, "check_id": excerpt(check), "reason": "unmapped"})
        if state["criteria"]["challenge"]:
            view["challenge"] = excerpt(state["criteria"]["challenge"])
    blocked = {i["next_operation"].get("package_id") for i in issues
               if i["code"] in {"dependency_unmet", "replacement_required", "lease_expired"}}
    for issue in issues:
        if issue["code"] == "global_check_failed" and not drift:
            op = issue["next_operation"]
            add("failed", {"package_id": None, "check_id": excerpt(op["check_id"]) if op["check_id"] is not None else None, "kind": excerpt(op["kind"])})
    ready = []
    for blocker in state["blockers"]:
        add("blocked", {"id": excerpt(blocker["id"]), "summary": excerpt(blocker["summary"])})
    for index, p in enumerate(state["work_packages"]):
        if p["status"] == "superseded":
            continue
        pid = p["id"]
        if pid in blocked or p["status"] in {"blocked", "failed"}:
            add("blocked", {"package_id": excerpt(pid), "status": p["status"]})
        current = {} if drift else package_verdicts(
            p, result["binding"]["artifact_digest"], state["evidence_epoch"])
        locations = {id(row): pos for pos, row in enumerate(p.get("evidence", []))}
        for check in p["acceptance_checks"]:
            e = current.get(check, {})
            key = {"fail": "failed", "pass": "verified"}.get(e.get("result"), "pending")
            record = {"package_id": excerpt(pid), "check_id": excerpt(check)}
            if key != "pending":
                record["summary"] = excerpt(e["summary"])
                record["source"] = f"state:/work_packages/{index}/evidence/{locations[id(e)]}"
            add(key, record)
        if pid not in blocked and p["status"] in {"active", "ready"}:
            ready.append(pid)

    if drift or set(codes) & {"stale_handoff", "handoff_phase_conflict", "lease_expired"}:
        kind = "reconcile"
    elif state["phase"] == "complete":
        kind = "finish" if result["healthy"] else "reconcile"
        if result["healthy"]:
            view["verification"] = "self_checked" if state["review"]["status"] == "self_checked" else "reviewed"
    elif state["blockers"] or state["status"] != "active":
        kind = "inspect_blockers"
    elif view["coverage"] == "unmapped":
        kind = "map_checks"
    elif counts["failed"] or set(codes) & {"review_blockers", "verification_recovery", "package_check_failed"}:
        kind = "remediate"
    elif state["phase"] == "review":
        kind = "review"
    elif state["phase"] == "execution" and ready:
        kind = "inspect_item" if len(ready) == 1 else "select_item"
    else:
        kind = "inspect"
    if offset and offset >= max(counts.values()):
        raise ValueError("progress offset outside available results")
    view["counts"] = counts
    view["next_page"] = ({"view": "progress", "offset": offset + limit, "limit": limit}
                         if max(counts.values()) > offset + limit else None)
    view["next"] = {"kind": kind}
    if kind == "inspect_item" and len(ready[0]) <= 160:
        view["next"]["detail_query"] = {"view": "package", "package_id": ready[0]}
        frame = state["handoff"]
        if frame["intent"] == "execute" and frame["target"] == {"kind": "work_package", "ref": ready[0]}:
            view["next"]["objective_hint"] = excerpt(frame["objective"])
    return view
