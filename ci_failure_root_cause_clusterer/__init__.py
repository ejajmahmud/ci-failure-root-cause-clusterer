"""CI Failure Root-Cause Clusterer: normalizes and clusters CI logs across agent PRs."""
from .core import (
    CiClusteringError,
    CiClusteringReport,
    CiRunRecord,
    FailureCluster,
    cluster_ci_failures,
    extract_error_signature,
    normalize_log_text,
)

__version__ = "0.1.0"
__all__ = [
    "CiClusteringError",
    "CiClusteringReport",
    "CiRunRecord",
    "FailureCluster",
    "cluster_ci_failures",
    "extract_error_signature",
    "normalize_log_text",
]
