"""Repository locations. The package is installed editable, so they are relative to this file."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
PROXY_SRC = REPO_ROOT / "proxy" / "src"
PROXY_CLI = REPO_ROOT / "proxy" / "dist" / "cli.js"
POLICIES_DIR = REPO_ROOT / "eval" / "policies"
RESULTS_DIR = REPO_ROOT / "results"
