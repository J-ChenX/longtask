"""Public CLI journeys for state-runtime goal coverage, progress and review separation."""
import json
import os
import unittest

if __package__:
    from . import test_longtask_state as fixtures
else:
    import test_longtask_state as fixtures


class TaskContractTests(unittest.TestCase):
    setUp = fixtures.LongtaskStateTests.setUp
    tearDown = fixtures.LongtaskStateTests.tearDown
    run_cli = fixtures.LongtaskStateTests.run_cli
    mutation = fixtures.LongtaskStateTests.mutation
    review_details = fixtures.LongtaskStateTests.review_details
    package = staticmethod(fixtures.LongtaskStateTests.package)

    def criteria(self):
        return dict(checks=["duration"], constraints=["rows"], source="user request, turn 2", challenge="10x")

    def start(self, allow=False, *, ok=True, **overrides):
        item = dict(criteria=self.criteria(), risk_level="low", risk="local script", rollback="restore export.py",
                    write_set=["export.py"], required_review_roles=[])
        item.update(overrides)
        return self.run_cli("init", "--managed", "--mode", "continue", "--goal", "export in five seconds",
                            "--actor", "worker", "--root", str(self.root), "--item", json.dumps(item),
                            *(["--allow-self-check"] if allow else []), ok=ok)

    def progress(self):
        return self.run_cli("context", "--root", str(self.root), "--view", "progress")

    def observations(self):
        return dict(binding=self.run_cli("context", "--root", str(self.root))["binding"], checks={"duration": "median 4s", "rows": "100000 rows"},
                    execution="five cold runs against same input", knowledge="no persistent change")

    def verify(self, state, data, *, self_check=True, ok=True, actor="worker"):
        return self.mutation(state, "verify-item", "--data", json.dumps(data),
                             *(["--self-check"] if self_check else []), actor=actor, ok=ok)

    def snapshot(self):
        return {p.name: p.read_bytes() for p in (self.root / ".longtask").iterdir()}

    def test_self_check_retains_constraints_and_never_claims_independent_approval(self):
        s = self.start(True)
        self.assertEqual(s["schema_version"], 5)
        self.assertEqual(s["phase"], "execution")
        (self.root / "export.py").write_text("export()")
        s = self.mutation(s, "checkpoint", "--next-action", "run original example", "--managed")
        p = self.progress()
        self.assertEqual(p["coverage"], "mapped")
        self.assertEqual([r["check_id"] for r in p["pending"]], ["duration", "rows"])
        self.assertEqual(p["challenge"], "10x")
        self.assertEqual(p["next"]["objective_hint"], "run original example")
        self.assertFalse(p["executable"])
        view = self.run_cli("context", "--root", str(self.root), "--resume-choice", "resume")
        self.assertTrue(view["recovery"]["selection_available"])
        self.assertEqual(view["handoff"]["frame"]["objective"], "run original example")
        done = self.verify(s, self.observations())
        self.assertTrue(done["finished"])
        self.assertEqual(done["verification"], "self_checked")
        self.assertFalse(done["independently_reviewed"])
        self.assertEqual(set(self.snapshot()), {".state.lock"})
        self.assertFalse(self.progress()["current_task"])

    def test_single_item_defaults_to_strict_and_requires_independent_evidence(self):
        s = self.start()
        data = self.observations()
        self.assertIn("independent review", self.verify(s, data, ok=False)["error"])
        s = self.verify(s, data, self_check=False)
        self.assertEqual(s["phase"], "review")
        self.assertEqual(s["review"]["status"], "not_started")
        self.assertEqual(s["handoff"]["intent"], "review")
        self.mutation(s, "approve", "--scope", "review", actor="integrator", ok=False)
        s = self.mutation(s, "evidence", "--kind", "review", "--result", "pass",
                          "--details", self.review_details(s["artifact_digest"], ["item"]),
                          "--summary", "independent review", actor="reviewer")
        s = self.mutation(s, "evidence", "--kind", "phase:review", "--result", "pass",
                          "--summary", "covered", actor="reviewer")
        self.assertTrue(self.mutation(s, "approve", "--scope", "review", actor="integrator")["finished"])

    def test_no_self_check_on_missing_observations_drift_or_transferred_evidence(self):
        s = self.start(True)
        data = self.observations()
        before = self.snapshot()
        for payload in (dict(data, checks={"duration": "4s"}), dict(data, knowledge=" "),
                        dict(data, binding=dict(data["binding"], revision=False)),
                        dict(data, binding=dict(data["binding"], evidence_epoch=1))):
            self.verify(s, payload, ok=False)
        self.verify(s, data, actor="other", ok=False)
        self.verify(dict(s, revision=5), data, ok=False)
        self.verify(dict(s, task_id="different"), data, ok=False)
        (self.root / "export.py").write_text("more()")
        self.assertIn("binding", self.verify(s, data, ok=False)["error"])
        (self.root / "other.py").write_text("unrelated")
        self.assertIn("scope drift", self.verify(s, self.observations(), ok=False)["error"])
        for options in ([], ["--view", "progress"], ["--view", "package", "--package-id", "item"]):
            view = self.run_cli("context", "--root", str(self.root), *options)
            self.assertFalse(view["self_check_available"])
        self.assertEqual(before, self.snapshot())

    def test_risk_and_remapping_cannot_reenable_self_check(self):
        for override in (dict(risk_level="medium"), dict(required_review_roles=["security"]),
                         dict(write_set=[]), dict(risk_level="high", required_review_roles=["security", "product"]),
                         dict(criteria=dict(self.criteria(), constraints=["duration"])),
                         dict(criteria=dict(self.criteria(), source=" "))):
            self.start(True, ok=False, **override)
        s = self.start(True)
        s = self.mutation(s, "checkpoint", "--require-review")
        self.assertNotIn("self_check_actor", s)
        s = self.mutation(s, "checkpoint", "--managed")
        self.verify(s, self.observations(), ok=False)
        s = self.mutation(s, "package", "--data", json.dumps(self.package("permissions", risk_level="high",
                          required_review_roles=["security", "product"])))
        self.assertEqual(len(s["work_packages"]), 2)
        self.verify(s, self.observations(), self_check=False, ok=False)

    def test_progress_revokes_stale_success_and_retains_last_user_correction(self):
        s = self.start(True)
        s = self.mutation(s, "evidence", "--kind", "test", "--package-id", "item", "--check-id", "duration",
                          "--summary", "median 4s", "--result", "pass")
        before = self.snapshot()
        self.assertEqual(self.progress()["verified"][0]["summary"], "median 4s")
        self.assertEqual(before, self.snapshot())
        (self.root / "export.py").write_text("changed")
        p = self.progress()
        self.assertFalse(p["verified"])
        self.assertEqual(p["verification"], "stale")
        self.assertNotIn("objective_hint", p["next"])
        self.assertTrue(p["self_check_available"])
        criteria = dict(self.criteria(), constraints=["rows", "no_cache"], supersedes="cached output")
        s = self.mutation(s, "checkpoint", "--criteria", json.dumps(criteria))
        p = self.progress()
        self.assertEqual(p["binding"]["evidence_epoch"], 1)
        self.assertEqual(s["criteria"], criteria)
        self.assertFalse(p["self_check_available"])
        self.assertEqual(len(p["pending"]), 3)
        self.verify(s, self.observations(), self_check=False, ok=False)
        self.mutation(s, "goal", "--goal", "different", ok=False)
        s = self.mutation(s, "goal", "--goal", "different", "--criteria", json.dumps(self.criteria()))
        self.assertEqual(self.progress()["coverage"], "unmapped")
        self.assertFalse(self.progress()["verified"])

    def test_no_empty_or_incompatible_package_navigation(self):
        for raw in (None, "bad", "4.8.0"):
            if raw:
                directory = self.root / ".longtask"
                directory.mkdir(exist_ok=True)
                if raw == "bad":
                    state = self.start()
                state["skill_version"] = raw
                (directory / "state.json").write_text(json.dumps(state))
            view = self.run_cli("context", "--root", str(self.root), "--view", "overview")
            self.assertIsNone(view["consumption"]["next_query"])
            if raw:
                self.assertIsNone(view["current_task"])
                self.assertEqual(self.progress()["next"]["kind"], "diagnose")
                self.assertEqual(view["diagnostics"][0]["next_operation"]["kind"], "guidance")
            else:
                self.assertEqual(self.progress()["next"]["kind"], "assess")
                self.assertFalse((self.root / ".longtask").exists())

    @unittest.skipUnless(os.name == "nt", "Windows secure path policy")
    def test_unc_is_environment_failure_without_storage_access(self):
        view = self.run_cli("context", "--root", r"\\wsl.localhost\example\project", "--view", "progress")
        self.assertIsNone(view["current_task"])
        self.assertEqual(view["diagnostic_codes"], ["unsupported_workspace"])
        self.assertNotIn("package_id", view["next"])

    def pending_self_check(self):
        from unittest import mock

        state = self.start(True)
        runtime = fixtures.STATE
        args = runtime.parser().parse_args([
            "verify-item", "--self-check", "--root", str(self.root), "--actor", "worker",
            "--expected-task-id", state["task_id"], "--expected-revision", "0",
            "--data", json.dumps(self.observations()),
        ])
        with mock.patch.object(runtime, "finish_managed", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                runtime.cmd_verify_item(args)
        return json.loads((self.root / ".longtask/state.json").read_bytes())

    def test_review_escalation_precedes_pending_self_cleanup(self):
        complete = self.pending_self_check()
        reopened = self.mutation(complete, "checkpoint", "--require-review")
        self.assertNotIn("finished", reopened)
        self.assertNotIn("self_check_actor", reopened)
        self.assertEqual(reopened["phase"], "review")
        self.assertEqual(reopened["review"]["status"], "superseded")
        self.mutation(reopened, "approve", "--scope", "review", actor="integrator", ok=False)

    def test_drift_before_cleanup_reopens_self_check_without_approval(self):
        complete = self.pending_self_check()
        (self.root / "export.py").write_text("changed after verification")
        reopened = self.mutation(complete, "checkpoint")
        self.assertNotIn("self_check_actor", reopened)
        self.assertEqual(reopened["phase"], "review")
        self.assertFalse(self.progress()["verified"])
        self.mutation(reopened, "finish", ok=False)

    def test_review_escalation_does_not_silently_finish_after_marker(self):
        complete = self.pending_self_check()
        marker = self.root / ".longtask/.finishing.json"
        marker.with_name("state.json").rename(marker)
        before = self.snapshot()
        self.mutation(complete, "checkpoint", "--require-review", ok=False)
        self.assertEqual(self.snapshot(), before)
        receipt = self.mutation(complete, "finish")
        self.assertEqual(receipt["verification"], "self_checked")

    def test_batch_cannot_mask_a_failing_phase_exit(self):
        s = self.start(True)
        s = self.mutation(s, "evidence", "--kind", "phase:execution", "--check-id", "exit",
                          "--result", "fail", "--summary", "fixed-sample exit")
        self.assertNotIn("self_check_actor", s)
        self.verify(s, self.observations(), self_check=False, ok=False)
        self.assertIn("exit", [x["check_id"] for x in self.progress()["failed"]])

    def test_batch_cannot_cover_a_failed_check_with_another_kind(self):
        s = self.start(True)
        item = s["work_packages"][0]
        raw = {key: item[key] for key in fixtures.STATE.PACKAGE_REQUIRED_KEYS}
        s = self.mutation(s, "evidence", "--package-id", "item", "--kind", "test", "--check-id", "rows",
                          "--result", "fail", "--summary", "row count")
        s = self.mutation(s, "package", "--data", json.dumps(raw))
        self.verify(s, self.observations(), self_check=False, ok=False)
        s = self.mutation(s, "evidence", "--package-id", "item", "--kind", "other", "--check-id", "rows",
                          "--result", "pass", "--summary", "another check")
        p = self.progress()
        self.assertIn("rows", [x["check_id"] for x in p["failed"]])
        self.assertNotIn("rows", [x["check_id"] for x in p["verified"]])
        s = self.mutation(s, "evidence", "--package-id", "item", "--kind", "test", "--check-id", "rows",
                          "--result", "pass", "--summary", "row count")
        s = self.verify(s, self.observations(), self_check=False)
        self.assertEqual(s["phase"], "review")
        self.assertNotIn("package_check_failed", self.progress()["diagnostic_codes"])

    def test_discovery_never_counts_as_package_or_phase_validation(self):
        s = self.start()
        before = self.snapshot()
        for kind, package_args in (("discovery", ["--package-id", "item"]),
                                   ("test", ["--package-id", "item"]), ("phase:execution", []),
                                   ("knowledge", [])):
            self.mutation(s, "evidence", "--kind", kind, *package_args, "--check-id", "rows",
                          "--result", "pass", "--summary", "investigation only",
                          "--details", '{"record_semantics":"non_validation"}', ok=False)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(self.progress()["verified"])
        s = self.mutation(s, "evidence", "--kind", "discovery", "--check-id", "observation",
                          "--result", "pass", "--summary", "investigation only",
                          "--details", '{"record_semantics":"non_validation"}')
        self.assertFalse(self.progress()["verified"])
        s["work_packages"][0]["evidence"] = [s["validation_evidence"][0]]
        self.assertTrue(fixtures.STATE.validate_state(s))

    def test_progress_pagination_keeps_check_identity_and_full_evidence_locator(self):
        checks = [f"case-{n}" for n in range(11)]
        s = self.start(criteria=dict(checks=checks, source="test"))
        data = self.observations()
        data["checks"] = {check: check + " observed " + ("x" * 250 if check == "case-10" else "")
                          for check in checks}
        s = self.verify(s, data, self_check=False)
        first = self.progress()
        self.assertTrue(first["truncated"])
        self.assertEqual(first["counts"]["verified"], 11)
        page = first["next_page"]
        other = self.run_cli("context", "--root", str(self.root), "--view", page["view"],
                             "--limit", str(page["limit"]), "--offset", str(page["offset"]))
        self.assertEqual(first["binding"], other["binding"])
        self.assertIsNone(other["next_page"])
        self.assertEqual([r["check_id"] for r in first["verified"] + other["verified"]], checks)
        self.assertEqual(other["verified"][0]["source"], "state:/work_packages/0/evidence/10")
        self.assertTrue(other["truncated"])
        self.assertEqual(s["work_packages"][0]["evidence"][10]["summary"], data["checks"]["case-10"])

    def test_unmapped_hard_requirement_blocks_strict_approval(self):
        s = self.start()
        s = self.mutation(s, "package", "--data", json.dumps(self.package(
            "item", status="active", write_set=["export.py"], acceptance_checks=["duration"],
            base_revision=s["artifact_digest"], owner="worker", required_review_roles=[])))
        self.assertEqual(self.progress()["coverage"], "unmapped")
        s = self.mutation(s, "evidence", "--kind", "test", "--package-id", "item", "--check-id", "duration",
                          "--summary", "4s", "--result", "pass")
        package = {k: s["work_packages"][0][k] for k in fixtures.STATE.PACKAGE_REQUIRED_KEYS}
        s = self.mutation(s, "package", "--data", json.dumps(dict(package, status="complete")))
        s = self.mutation(s, "evidence", "--kind", "phase:execution", "--summary", "local checks", "--result", "pass")
        s = self.mutation(s, "transition", "--phase", "review", "--status", "active")
        self.assertIn("coverage of all goal checks", self.mutation(
            s, "approve", "--scope", "review", actor="integrator", ok=False)["error"])
        self.assertIn("goal_coverage_missing", self.progress()["diagnostic_codes"])

    def test_batch_preserves_matching_independent_recovery_through_finish(self):
        s = self.start()
        for kind in ("phase:execution", "knowledge"):
            check = ["--kind", kind, "--summary", "original check"]
            s = self.mutation(s, "evidence", *check, "--result", "fail", actor="operator")
            s = self.mutation(s, "evidence", *check, "--result", "pass",
                              "--details", '{"recovery_observation":"fixture has been restored"}', actor="external")
        data = dict(self.observations(), execution="original check", knowledge="original check")
        s = self.verify(s, data, self_check=False)
        self.assertNotIn("verification_recovery", self.progress()["diagnostic_codes"])
        for kind in ("phase:execution", "knowledge"):
            current = fixtures.STATE.latest_current_checks(s, kind)
            self.assertEqual([item["actor"] for item in current], ["external"])
        s = self.mutation(s, "evidence", "--kind", "review", "--result", "pass",
                          "--details", self.review_details(s["artifact_digest"], ["item"]),
                          "--summary", "reviewed after recovery", actor="reviewer")
        s = self.mutation(s, "evidence", "--kind", "phase:review", "--summary", "covered",
                          "--result", "pass", actor="reviewer")
        receipt = self.mutation(s, "approve", "--scope", "review", actor="integrator")
        self.assertTrue(receipt["finished"])

    def test_nonvalidation_cannot_clear_a_global_failure(self):
        s = self.start()
        check = ["--kind", "test", "--check-id", "external", "--summary", "integration"]
        s = self.mutation(s, "evidence", *check, "--result", "fail", actor="operator")
        s = self.mutation(s, "evidence", *check, "--result", "pass",
                          "--details", '{"record_semantics":"non_validation","recovery_observation":"saved"}',
                          actor="external")
        self.assertIn("verification_recovery", self.progress()["diagnostic_codes"])
        self.assertEqual([row["check_id"] for row in self.progress()["failed"]], ["external"])
        self.verify(s, self.observations(), self_check=False, ok=False)
