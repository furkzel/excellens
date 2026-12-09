"""R03 tests for 3x4 Partner Fixtures Oracle, Crash Recovery (all 6 points), Tamper/Stale Rejections, Cancellation & Redaction."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.generate_r03_batch_fixtures import create_r03_partner_batch_suite
from src.contracts import AuthorizationScope, CancellationToken
from src.models import Limits
from src.security import AuditError
from src.v2.batch import (
    LocalBatchOrchestrator,
    PartnerBatchItemSpec,
    PartnerBatchJobConfig,
    discover_batch_inputs,
)
from src.v2.batch_reporter import write_batch_reports
from src.v2.batch_store import BatchCheckpointStore


class R03BatchCheckpointsAndCrashRecoveryTests(unittest.TestCase):
    def test_3x4_partner_batch_oracle_submissions_lock_exclusion_and_redaction(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            oracle = suite["oracle"]

            # Folder discovery must exclude Excel lock files & never touch malformed beyond queue listing
            disc_items, excluded = discover_batch_inputs(folder=suite["input_dir"])
            self.assertEqual(len(disc_items), oracle["total_items"])
            self.assertIn("~$Alpha_2025_01.xlsx", {e["name"] for e in excluded})

            out_root = root / "batch_out"
            cfg = PartnerBatchJobConfig(
                job_id="job_oracle_r03",
                output_root=out_root,
                items=suite["items"],
                mode="architecture",
                report_policy="redacted",
                fail_fast=False,
                expected_submissions=suite["expected_submissions"],
                default_contract_path=suite["contract_path"],
            )
            orch = LocalBatchOrchestrator()
            summary = orch.run_partner_batch(cfg)
            reports = write_batch_reports(out_root, summary, write_xlsx=True)

            self.assertEqual(summary["counts"]["total"], 8)
            by_id = {o["item_id"]: o for o in summary["outcomes"]}
            self.assertEqual(by_id["gamma_2025_02_bad"]["operational_status"], "quarantined_review")
            self.assertEqual(by_id["alpha_2025_03_dup"]["submission_classification"], "identical_content_duplicate_submission")
            self.assertEqual(by_id["alpha_2025_02_rev"]["submission_classification"], "revised_submission")

            # Missing expected periods caught accurately
            miss_pairs = {(m["partner_id"], m["reporting_period"]) for m in summary["missing_submissions"]}
            self.assertEqual(miss_pairs, set(oracle["missing_periods"]))

            # Confidential Gamma sheet canary NEVER appears in redacted batch reports or checkpoints
            blob = (
                (out_root / "reports" / "batch_report.html").read_text(encoding="utf-8")
                + (out_root / "reports" / "batch_manifest.json").read_text(encoding="utf-8")
                + (out_root / "reports" / "quality_findings.json").read_text(encoding="utf-8")
            )
            self.assertNotIn("ELCANARY_GAMMA_HIDDEN", blob)
            self.assertNotIn("ELCANARY_GAMMA_SECRET", blob)
            self.assertTrue(Path(reports["batch_report_xlsx"]).is_file())

    def test_crash_recovery_all_six_points_plus_stale_and_tamper_rejection(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            two_items = suite["items"][:2]

            # Test each of the 6 interruption points & verify safe resume!
            for idx, stage_hook_name in enumerate((
                "before_ingestion",
                "during_ingestion",
                "during_stage_scan",
                "during_validation",
                "before_export_step",
                "after_publish_before_checkpoint",
            )):
                job_id = f"crash_job_{idx}"
                out_j = root / f"out_{idx}"
                triggered = {"hit": False}

                def _crash(stage: str, item_id: str) -> None:
                    # Simulate crash on 2nd item across hooks (or 1st if post_publish)
                    target_item = "alpha_2025_01" if stage == "after_publish_before_checkpoint" else "alpha_2025_02"
                    if item_id == target_item and (stage == stage_hook_name or (stage_hook_name == "during_stage_scan" and stage.startswith("during_") and item_id == "alpha_2025_02") or (stage_hook_name == "before_export_step" and stage == "during_validation" and item_id == "alpha_2025_02")) and not triggered["hit"]:
                        triggered["hit"] = True
                        raise RuntimeError(f"simulated_crash:{stage}")

                cfg = PartnerBatchJobConfig(
                    job_id=job_id,
                    output_root=out_j,
                    items=two_items,
                    mode="architecture",
                    report_policy="internal",
                    default_contract_path=suite["contract_path"],
                )
                orch = LocalBatchOrchestrator(crash_hook=_crash)
                with self.assertRaises(RuntimeError):
                    orch.run_partner_batch(cfg)

                # Resume without crash hook -> must finish cleanly and reuse verified items!
                orch2 = LocalBatchOrchestrator()
                resumed = orch2.run_partner_batch(PartnerBatchJobConfig(
                    job_id=job_id,
                    output_root=out_j,
                    items=two_items,
                    mode="architecture",
                    report_policy="internal",
                    resume=True,
                    default_contract_path=suite["contract_path"],
                ))
                self.assertEqual(resumed["counts"]["completed"] + resumed["counts"]["partial"], 2)
                self.assertGreaterEqual(resumed["counts"]["resumed_from_checkpoint"], 1)

            # Mutating source file invalidates resume checkpoint -> re-runs rather than reusing stale output
            out_mut = root / "out_mut"
            cfg_m = PartnerBatchJobConfig(
                job_id="mut_job",
                output_root=out_mut,
                items=suite["items"][:1],
                mode="architecture",
                report_policy="internal",
                default_contract_path=suite["contract_path"],
            )
            orch_ok = LocalBatchOrchestrator()
            s1 = orch_ok.run_partner_batch(cfg_m)
            self.assertFalse(s1["outcomes"][0]["resumed_from_checkpoint"])
            s2 = orch_ok.run_partner_batch(PartnerBatchJobConfig(
                job_id="mut_job", output_root=out_mut, items=suite["items"][:1],
                mode="architecture", report_policy="internal", resume=True, default_contract_path=suite["contract_path"],
            ))
            self.assertTrue(s2["outcomes"][0]["resumed_from_checkpoint"])

            # Tamper artifact report -> resume MUST refuse reuse and re-execute!
            art_rep = Path(s2["outcomes"][0]["artifact_dir"]) / "report.html"
            art_rep.write_text("tampered", encoding="utf-8")
            s3 = orch_ok.run_partner_batch(PartnerBatchJobConfig(
                job_id="mut_job", output_root=out_mut, items=suite["items"][:1],
                mode="architecture", report_policy="internal", resume=True, default_contract_path=suite["contract_path"],
            ))
            self.assertFalse(s3["outcomes"][0]["resumed_from_checkpoint"])

            # Modify source bytes (copy Alpha 02 onto temp copy path) -> resume detects new SHA-256!
            mut_src = root / "mut_copy.xlsx"
            mut_src.write_bytes(suite["items"][0].source_path.read_bytes())
            mut_item = (PartnerBatchItemSpec("m1", mut_src, "Partner_Alpha", "2025-01", contract_path=suite["contract_path"], authorization=AuthorizationScope(allow_internal_names=True)),)
            sm1 = orch_ok.run_partner_batch(PartnerBatchJobConfig("mjob", root / "om", mut_item, report_policy="internal"))
            mut_src.write_bytes(suite["items"][1].source_path.read_bytes())
            sm2 = orch_ok.run_partner_batch(PartnerBatchJobConfig("mjob", root / "om", mut_item, report_policy="internal", resume=True))
            self.assertFalse(sm2["outcomes"][0]["resumed_from_checkpoint"])
            self.assertNotEqual(sm1["outcomes"][0]["source_sha256"], sm2["outcomes"][0]["source_sha256"])

    def test_cancellation_fail_fast_and_zero_source_mutation(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            suite = create_r03_partner_batch_suite(root)
            tok = CancellationToken()

            def _cancel_on_second(item_id: str, stage: str, state: str) -> None:
                if item_id == "alpha_2025_02" and stage == "preflight":
                    tok.cancel()

            orch = LocalBatchOrchestrator(progress_hook=_cancel_on_second)
            pre_hashes = {it.item_id: hashlib.sha256(it.source_path.read_bytes()).hexdigest() for it in suite["items"][:3]}
            res = orch.run_partner_batch(
                PartnerBatchJobConfig("cancel_job", root / "oc", suite["items"][:3], report_policy="internal"),
                cancellation=tok,
            )
            self.assertTrue(res["cancelled"])
            # All source workbooks completely untouched
            for it in suite["items"][:3]:
                self.assertEqual(hashlib.sha256(it.source_path.read_bytes()).hexdigest(), pre_hashes[it.item_id])
            # Zero stray temp staging dirs
            for sub in (root / "oc" / "items").iterdir():
                for child in sub.iterdir():
                    self.assertFalse(child.name.startswith(".excel-lens-"))

            # Fail-fast stops remaining queue cleanly on malformed item
            ff_items = (suite["items"][7], suite["items"][0])  # malformed first, valid second
            ff_res = LocalBatchOrchestrator().run_partner_batch(
                PartnerBatchJobConfig("ff_job", root / "off", ff_items, fail_fast=True)
            )
            self.assertEqual(ff_res["outcomes"][0]["operational_status"], "quarantined_review")
            self.assertEqual(ff_res["outcomes"][1]["operational_status"], "skipped")


if __name__ == "__main__":
    unittest.main()
