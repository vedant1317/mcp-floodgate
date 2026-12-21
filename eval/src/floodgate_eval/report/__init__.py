"""Turns case records into summary.json and report.md (PLAN.md 5.6)."""

from floodgate_eval.report.bypass import classify_bypass
from floodgate_eval.report.files import compare_runs, read_run, write_run
from floodgate_eval.report.render import render_report
from floodgate_eval.report.stats import wilson
from floodgate_eval.report.summary import build_summary

__all__ = [
    "build_summary",
    "classify_bypass",
    "compare_runs",
    "read_run",
    "render_report",
    "wilson",
    "write_run",
]
