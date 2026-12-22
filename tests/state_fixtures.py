"""Disposable workspaces and public CLI operations for state-backed test suites."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
STATE_SCRIPT = PROJECT / "scripts" / "longtask_state.py"
sys.path.insert(0, str(PROJECT / "scripts"))
SPEC = importlib.util.spec_from_file_location("longtask_state", STATE_SCRIPT)
assert SPEC and SPEC.loader
STATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STATE)


class StateTestCase(unittest.TestCase):
    """Only fixtures belong here. Each test gets its own workspace and task identity."""

    def setUp(self) -> None:
        self.new_workspace()

    def new_workspace(self) -> None:
        """Start an isolated case without calling a test's lifecycle methods by hand."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task_id = None

    def inventory(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def write(self, path: str, text: str) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def run_cli(self, *arguments: str, ok: bool = True) -> dict:
        mutations = {
            "checkpoint", "approve", "transition", "package", "handoff", "evidence",
            "blocker", "review", "goal", "modify", "reconcile-events", "finish",
        }
        if arguments and arguments[0] in mutations and "--expected-task-id" not in arguments:
            arguments = (arguments[0], "--expected-task-id", self.task_id, *arguments[1:])
        result = subprocess.run(
            [sys.executable, str(STATE_SCRIPT), *arguments],
            capture_output=True,
            text=True,
            check=False,
        )
        if ok and result.returncode != 0:
            self.fail(f"command failed: {result.stderr}")
        if not ok and result.returncode == 0:
            self.fail(f"command unexpectedly passed: {result.stdout}")
        return json.loads(result.stdout if result.returncode == 0 else result.stderr)

    def route(self, choice: str | None = None) -> dict:
        args = ["route", "--root", str(self.root)]
        if choice is not None:
            args.extend(["--resume-choice", choice])
        return self.run_cli(*args)

    def init(self, mode: str = "setup") -> dict:
        state = self.run_cli(
            "init", "--root", str(self.root), "--task-id", "example-task", "--mode", mode,
            "--goal", "Verify durable orchestration",
        )
        self.task_id = state["task_id"]
        return state

    @staticmethod
    def package(package_id: str, **overrides: object) -> dict:
        value = {
            "id": package_id,
            "objective": f"Implement {package_id}",
            "status": "planned",
            "dependencies": [],
            "affected_modules": ["workflow"],
            "write_set": [f"{package_id}.py"],
            "acceptance_checks": [f"test {package_id}"],
            "base_revision": "sha256:" + "0" * 64,
            "risk": "low",
            "risk_level": "low",
            "required_review_roles": ["independent-quality"],
            "rollback": "revert the package",
            "stopping_condition": "acceptance check fails twice",
            "owner": None,
            "lease_expires": None,
            "contributors": ["worker"],
        }
        value.update(overrides)
        if value["status"] == "active":
            value["baseline_manifest"] = {
                "artifact_digest": value["base_revision"],
                "files": {},
            }
        return value

    def review_details(self, digest: str, covered_package_ids: list[str] | None = None) -> str:
        frozen = json.loads((self.root / ".longtask/state.json").read_text())
        return json.dumps({
            **{key: frozen[key] for key in ("task_id", "evidence_epoch", "head_commit")},
            "reviewer": "reviewer",
            "role": "independent-quality",
            "scope": ["integrated artifact"],
            "base_revision": digest,
            "artifact_digest": digest,
            "status": "approved",
            "findings": [],
            "evidence": ["deterministic checks"],
            "coverage_gaps": [],
            "assumptions": [],
            "covered_package_ids": covered_package_ids or [],
        })

    def handoff_payload(self, intent: str = "execute", target_kind: str = "task", target_ref: str | None = None) -> str:
        target_ref = target_ref or self.task_id
        return json.dumps({
            "intent": intent,
            "objective": f"Perform the next {intent} step.",
            "reason": "The prior window reached a durable boundary.",
            "target": {"kind": target_kind, "ref": target_ref},
            "required_inputs": ["state:current", "docs/ARCHITECTURE.md"],
            "acceptance_checks": [f"The {intent} step has version-bound evidence."],
            "next_if_pass": {"intent": "review", "objective": "Review the resulting artifact."},
            "next_if_fail": {"intent": "decide", "objective": "Resolve the failed step before continuing."},
        })

    def mutation(self, state: dict, command: str, *arguments: str, ok: bool = True, actor: str = "worker") -> dict:
        return self.run_cli(
            command, "--root", str(self.root), "--expected-task-id", state["task_id"],
            "--expected-revision", str(state["revision"]), "--actor", actor, *arguments, ok=ok,
        )

    def start_pair(self) -> tuple[dict, list[dict]]:
        state = self.init("continue")
        packages = [self.package(name, status="active", base_revision=state["artifact_digest"],
                                 write_set=[name], owner=name,
                                 lease_expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
                    for name in ("first", "second")]
        for package in packages:
            state = self.mutation(state, "package", "--data", json.dumps(package), actor=package["owner"])
        return state, packages

    def approve_review(self, state: dict, covered_package_ids: list[str] | None = None) -> dict:
        state = self.mutation(state, "evidence", "--kind", "review", "--summary", "Independent review passed",
                              "--result", "pass", "--details", self.review_details(state["artifact_digest"], covered_package_ids),
                              actor="reviewer")
        state = self.mutation(state, "evidence", "--kind", "phase:review", "--summary", "Review exit checks passed",
                              "--result", "pass", actor="reviewer")
        return self.mutation(state, "approve", "--scope", "review", actor="integrator")

    def complete_review_checkpoint(self, *, knowledge: bool = True) -> dict:
        self.write("docs/ARCHITECTURE.md", "# Current project content\n")
        state = self.init("review")
        if knowledge:
            state = self.mutation(state, "evidence", "--kind", "knowledge", "--check-id", "project-content-merged",
                                  "--summary", "Current project facts merged into architecture", "--result", "pass")
        state = self.approve_review(state)
        return self.mutation(state, "transition", "--phase", "complete", "--status", "complete")
