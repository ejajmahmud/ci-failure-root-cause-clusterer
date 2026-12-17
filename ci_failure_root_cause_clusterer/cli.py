"""CLI entrypoint for ci-failure-root-cause-clusterer."""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core import CiClusteringError, CiRunRecord, cluster_ci_failures


def _build_demo_runs() -> List[Dict[str, Any]]:
    return [
        {
            "run_id": "run-101",
            "pr_id": "pr-42",
            "job_name": "unit-tests",
            "passed": False,
            "changed_files": ["src/auth/tokens.py"],
            "log_text": (
                "2026-12-17T01:12:00Z ERROR running /tmp/ws-123/test_auth.py\n"
                "File \"src/auth/tokens.py\", line 88, in verify_jwt\n"
                "ValueError: invalid signature for token 0x7ff91a2b\n"
            ),
        },
        {
            "run_id": "run-102",
            "pr_id": "pr-49",
            "job_name": "unit-tests",
            "passed": False,
            "changed_files": ["src/auth/tokens.py"],
            "log_text": (
                "2026-12-17T01:14:22Z ERROR running /tmp/ws-999/test_auth.py\n"
                "File \"src/auth/tokens.py\", line 92, in verify_jwt\n"
                "ValueError: invalid signature for token 0x7ff00c11\n"
            ),
        },
        {
            "run_id": "run-103",
            "pr_id": "pr-51",
            "job_name": "integration",
            "passed": False,
            "changed_files": ["src/api/client.py"],
            "log_text": "2026-12-17T01:15:01Z TimeoutError: upstream timed out after 30.2s (pid=4121)",
        },
        {
            "run_id": "run-104",
            "pr_id": "pr-51",
            "job_name": "integration",
            "passed": True,
            "changed_files": ["src/api/client.py"],
            "log_text": "All integration checks passed in 4.1s",
        },
    ]


def _to_records(items: List[Dict[str, Any]]) -> List[CiRunRecord]:
    return [
        CiRunRecord(
            run_id=str(item["run_id"]),
            pr_id=str(item["pr_id"]),
            job_name=str(item.get("job_name", "ci")),
            passed=bool(item["passed"]),
            log_text=str(item.get("log_text", "")),
            changed_files=tuple(str(f) for f in item.get("changed_files", ())),
            commit_sha=str(item.get("commit_sha", "")),
        )
        for item in items
    ]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ci-failure-root-cause-clusterer",
        description="Cluster noisy/flaky CI logs across parallel agent PR runs.",
    )
    parser.add_argument("--demo", action="store_true", help="Run built-in CI failure clustering demo")
    parser.add_argument("--input", type=str, help="Path to JSON file with list of CI run records")
    parser.add_argument("--threshold", type=float, default=0.68, help="Jaccard similarity threshold [0-1]")
    args = parser.parse_args(argv)

    try:
        if args.demo:
            raw = _build_demo_runs()
        elif args.input:
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        else:
            parser.error("Provide --input <runs.json> or --demo")
            return 2
        if not isinstance(raw, list):
            raise CiClusteringError("Input JSON must be a list of CI run objects")
        report = cluster_ci_failures(_to_records(raw), similarity_threshold=args.threshold)
    except (OSError, KeyError, TypeError, ValueError, CiClusteringError) as exc:
        print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(report.to_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
