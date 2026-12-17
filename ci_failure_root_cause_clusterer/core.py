"""Core log normalizer, traceback fingerprinter, and PR line-delta clusterer."""
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple


TIMESTAMP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?Z?\b")
UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
TMP_PATH_RE = re.compile(r"(?:/tmp/|/var/folders/|C:\\Users\\[^\\]+\\AppData\\Local\\Temp\\)[^\s:'\"]+")
LINE_NUM_RE = re.compile(r"(line\s+)\d+|\b(:\d+)(?::\d+)?\b", re.I)
PORT_PID_RE = re.compile(r"\b(pid|port)[=:\s]+\d+\b", re.I)
DURATION_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds)\b", re.I)

FRAME_RE = re.compile(
    r"(?:File\s+\"([^\"]+)\",\s+line\s+\d+(?:,\s+in\s+(\S+))?)"
    r"|(?:at\s+([^\s(]+)\s*\(([^):]+):\d+:\d+\))"
    r"|(?:([A-Za-z0-9_./\\-]+\.(?:go|rs|py|ts|js)):\d+)"
)
ERROR_LINE_RE = re.compile(
    r"^(?:E\s+|FAILED\s+|ERROR[:\s]|FATAL[:\s]|panic:\s*|AssertionError|TypeError|ValueError|RuntimeError|TimeoutError|Exception).*",
    re.I,
)


class CiClusteringError(ValueError):
    """Raised when CI run records are empty or structurally invalid."""


@dataclass(frozen=True)
class CiRunRecord:
    """Single CI execution record for a PR or job."""

    run_id: str
    pr_id: str
    job_name: str
    passed: bool
    log_text: str
    changed_files: Tuple[str, ...] = ()
    commit_sha: str = ""


@dataclass(frozen=True)
class FailureCluster:
    """Group of CI failures sharing a normalized root-cause signature."""

    cluster_id: str
    fingerprint: str
    representative_error: str
    normalized_signature: str
    run_ids: Tuple[str, ...]
    pr_ids: Tuple[str, ...]
    occurrence_count: int
    flakiness_score: float
    classification: str
    suspected_files: Tuple[Tuple[str, float], ...]

    def to_dict(self) -> Dict[str, object]:
        return {
            "cluster_id": self.cluster_id,
            "fingerprint": self.fingerprint,
            "representative_error": self.representative_error,
            "normalized_signature": self.normalized_signature,
            "run_ids": list(self.run_ids),
            "pr_ids": list(self.pr_ids),
            "occurrence_count": self.occurrence_count,
            "flakiness_score": self.flakiness_score,
            "classification": self.classification,
            "suspected_files": [{"file": f, "correlation": s} for f, s in self.suspected_files],
        }


@dataclass(frozen=True)
class CiClusteringReport:
    """Aggregate report of all clustered CI failures."""

    total_runs: int
    failed_runs: int
    cluster_count: int
    deduplication_ratio: float
    clusters: Tuple[FailureCluster, ...]

    def to_dict(self) -> Dict[str, object]:
        return {
            "total_runs": self.total_runs,
            "failed_runs": self.failed_runs,
            "cluster_count": self.cluster_count,
            "deduplication_ratio": self.deduplication_ratio,
            "clusters": [c.to_dict() for c in self.clusters],
        }


def normalize_log_text(log_text: str) -> str:
    """Normalize timestamps, memory addresses, UUIDs, temp paths, and line numbers."""
    text = TIMESTAMP_RE.sub("<TS>", log_text)
    text = UUID_RE.sub("<UUID>", text)
    text = HEX_ADDR_RE.sub("<HEX>", text)
    text = TMP_PATH_RE.sub("<TMP_PATH>", text)
    text = PORT_PID_RE.sub(lambda m: f"{m.group(1)}=<NUM>", text)
    text = DURATION_RE.sub("<DUR>", text)
    text = LINE_NUM_RE.sub(lambda m: (m.group(1) + "<LINE>") if m.group(1) else ":<LINE>", text)
    return text


def extract_error_signature(log_text: str) -> Tuple[str, str, Set[str]]:
    """
    Extract (normalized_signature, representative_error, token_set) from raw CI logs.
    """
    norm = normalize_log_text(log_text)
    lines = [ln.strip() for ln in norm.splitlines() if ln.strip()]
    frames: List[str] = []
    errors: List[str] = []

    for raw_ln in log_text.splitlines():
        m = FRAME_RE.search(raw_ln)
        if m:
            groups = [g for g in m.groups() if g]
            if groups:
                frames.append(":".join(groups[:2]))

    for ln in lines:
        if ERROR_LINE_RE.match(ln):
            errors.append(ln)

    rep_error = errors[-1] if errors else (lines[-1] if lines else "UNKNOWN_CI_FAILURE")
    sig_parts = []
    if frames:
        sig_parts.append("FRAMES[" + " -> ".join(frames[-4:]) + "]")
    if errors:
        sig_parts.append("ERR[" + " | ".join(errors[-2:]) + "]")
    if not sig_parts:
        sig_parts.append("TAIL[" + " | ".join(lines[-3:]) + "]")

    signature = " ".join(sig_parts)
    tokens = set(re.findall(r"[a-z0-9_./:-]{3,}", signature.lower()))
    return signature, rep_error, tokens


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _compute_flakiness(cluster_runs: List[CiRunRecord], all_runs: Sequence[CiRunRecord]) -> float:
    """
    Estimate flakiness in [0.0, 1.0]:
    - If same PR/job has both passing and failing runs, flakiness rises.
    - If log explicitly mentions timeout/connection/rate limit, bias upward.
    """
    pr_jobs = {(r.pr_id, r.job_name) for r in cluster_runs}
    mixed_outcomes = 0
    for pr_id, job in pr_jobs:
        outcomes = {r.passed for r in all_runs if r.pr_id == pr_id and r.job_name == job}
        if True in outcomes and False in outcomes:
            mixed_outcomes += 1
    mixed_ratio = mixed_outcomes / max(1, len(pr_jobs))

    transient_hits = 0
    transient_kw = ("timeout", "timed out", "econnreset", "rate limit", "429", "flaky", "temporarily unavailable")
    for r in cluster_runs:
        low = r.log_text.lower()
        if any(k in low for k in transient_kw):
            transient_hits += 1
    transient_ratio = transient_hits / max(1, len(cluster_runs))
    return round(min(1.0, 0.7 * mixed_ratio + 0.3 * transient_ratio), 3)


def cluster_ci_failures(
    runs: Sequence[CiRunRecord],
    similarity_threshold: float = 0.68,
) -> CiClusteringReport:
    """Cluster failed CI runs by normalized traceback fingerprint and token similarity."""
    if not runs:
        raise CiClusteringError("At least one CiRunRecord is required")
    if not (0.0 <= similarity_threshold <= 1.0):
        raise CiClusteringError("similarity_threshold must be within [0.0, 1.0]")

    failed = [r for r in runs if not r.passed]
    if not failed:
        return CiClusteringReport(
            total_runs=len(runs),
            failed_runs=0,
            cluster_count=0,
            deduplication_ratio=0.0,
            clusters=(),
        )

    buckets: List[Dict[str, object]] = []
    for rec in failed:
        sig, rep, toks = extract_error_signature(rec.log_text)
        fp = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]

        matched_bucket = None
        best_sim = 0.0
        for bucket in buckets:
            if bucket["fp"] == fp:
                matched_bucket = bucket
                best_sim = 1.0
                break
            sim = _jaccard(toks, bucket["tokens"])  # type: ignore[arg-type]
            if sim >= similarity_threshold and sim > best_sim:
                matched_bucket = bucket
                best_sim = sim

        if matched_bucket is None:
            buckets.append(
                {
                    "fp": fp,
                    "sig": sig,
                    "rep": rep,
                    "tokens": set(toks),
                    "runs": [rec],
                }
            )
        else:
            matched_bucket["runs"].append(rec)  # type: ignore[attr-defined]

    clusters: List[FailureCluster] = []
    for idx, bucket in enumerate(
        sorted(buckets, key=lambda b: len(b["runs"]), reverse=True),  # type: ignore[arg-type]
        start=1,
    ):
        c_runs: List[CiRunRecord] = bucket["runs"]  # type: ignore[assignment]
        file_counts: Counter = Counter()
        for r in c_runs:
            for f in r.changed_files:
                file_counts[f] += 1
        n_runs = len(c_runs)
        suspected = tuple(
            (fname, round(cnt / n_runs, 3))
            for fname, cnt in file_counts.most_common(5)
        )
        flake = _compute_flakiness(c_runs, runs)
        if flake >= 0.5:
            cls = "flaky_infra"
        elif suspected and suspected[0][1] >= 0.6:
            cls = "code_regression"
        else:
            cls = "shared_dependency_failure"

        clusters.append(
            FailureCluster(
                cluster_id=f"cluster-{idx:03d}",
                fingerprint=str(bucket["fp"]),
                representative_error=str(bucket["rep"]),
                normalized_signature=str(bucket["sig"]),
                run_ids=tuple(r.run_id for r in c_runs),
                pr_ids=tuple(sorted({r.pr_id for r in c_runs})),
                occurrence_count=n_runs,
                flakiness_score=flake,
                classification=cls,
                suspected_files=suspected,
            )
        )

    dedup_ratio = round(1.0 - (len(clusters) / len(failed)), 3) if failed else 0.0
    return CiClusteringReport(
        total_runs=len(runs),
        failed_runs=len(failed),
        cluster_count=len(clusters),
        deduplication_ratio=dedup_ratio,
        clusters=tuple(clusters),
    )
