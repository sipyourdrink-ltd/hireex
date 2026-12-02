"""Regression eval harness for the scoring prompt.

Rescores jobs the user has labeled ``applied`` / ``skipped`` / ``next`` in
the dashboard, compares the new ``unified_score`` against the implied
bucket-from-action, and reports MAE, a confusion matrix, and the top-10
largest disagreements. Intended as a smoke detector for prompt edits.
"""

from __future__ import annotations

from core.eval.runner import Bucket, EvalResult, EvalRow, run_eval

__all__ = ["Bucket", "EvalResult", "EvalRow", "run_eval"]
