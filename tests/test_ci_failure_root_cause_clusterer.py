"""Unit tests for ci-failure-root-cause-clusterer."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ci_failure_root_cause_clusterer import (
    CiClusteringError,
    CiRunRecord,
    cluster_ci_failures,
    extract_error_signature,
    normalize_log_text,
)
from ci_failure_root_cause_clusterer.cli import main as cli_main


class TestCiFailureRootCauseClusterer(unittest.TestCase):
    def test_normalization_strips_volatile_tokens(self) -> None:
        raw = "2026-12-17T01:00:00Z /tmp/build-88/a.py:42 ptr=0xdeadbeef uuid=123e4567-e89b-12d3-a456-426614174000"
        norm = normalize_log_text(raw)
        self.assertNotIn("0xdeadbeef", norm)
        self.assertNotIn("123e4567", norm)
        self.assertIn("<TS>", norm)
        self.assertIn("<HEX>", norm)
        self.assertIn("<UUID>", norm)

    def test_identical_root_causes_cluster_across_prs(self) -> None:
        r1 = CiRunRecord("1", "pr-1", "test", False, 'File "a.py", line 10, in fn\nKeyError: missing_id', ("a.py",))
        r2 = CiRunRecord("2", "pr-2", "test", False, 'File "a.py", line 14, in fn\nKeyError: missing_id', ("a.py",))
        rep = cluster_ci_failures([r1, r2])
        self.assertEqual(rep.cluster_count, 1)
        self.assertEqual(rep.clusters[0].occurrence_count, 2)
        self.assertEqual(rep.clusters[0].classification, "code_regression")
        self.assertEqual(rep.clusters[0].suspected_files[0][0], "a.py")

    def test_flaky_retry_classification(self) -> None:
        fail = CiRunRecord("r1", "pr-9", "e2e", False, "TimeoutError: timed out waiting for port 8080")
        ok = CiRunRecord("r2", "pr-9", "e2e", True, "Passed")
        rep = cluster_ci_failures([fail, ok])
        self.assertEqual(rep.cluster_count, 1)
        self.assertGreaterEqual(rep.clusters[0].flakiness_score, 0.7)
        self.assertEqual(rep.clusters[0].classification, "flaky_infra")

    def test_all_passing_returns_zero_clusters(self) -> None:
        rep = cluster_ci_failures([CiRunRecord("r1", "pr-1", "lint", True, "OK")])
        self.assertEqual(rep.failed_runs, 0)
        self.assertEqual(rep.cluster_count, 0)

    def test_invalid_inputs_raise_error(self) -> None:
        with self.assertRaises(CiClusteringError):
            cluster_ci_failures([])
        with self.assertRaises(CiClusteringError):
            cluster_ci_failures([CiRunRecord("1", "pr", "j", False, "err")], similarity_threshold=1.5)

    def test_extract_signature_handles_go_and_js_frames(self) -> None:
        js_log = "TypeError: cannot read x\n    at render (src/ui/card.ts:12:4)"
        sig, err, toks = extract_error_signature(js_log)
        self.assertIn("FRAMES[", sig)
        self.assertIn("TypeError", err)
        self.assertTrue(len(toks) > 0)

    def test_cli_demo_and_input(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--demo"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["failed_runs"], 3)
        self.assertEqual(out["cluster_count"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "runs.json"
            p.write_text(
                json.dumps([{"run_id": "x", "pr_id": "p1", "passed": False, "log_text": "AssertionError: bad"}]),
                encoding="utf-8",
            )
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(["--input", str(p)])
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(buf2.getvalue())["cluster_count"], 1)
