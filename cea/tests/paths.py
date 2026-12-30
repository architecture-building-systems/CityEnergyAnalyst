"""Shared filesystem anchors for the CEA test suite.

Centralises the repo/fixtures/workflows locations so individual test modules don't
recompute them from their own ``__file__`` (which breaks when tests move between
subfolders).
"""
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TESTS_ROOT.parent.parent  # cea/tests -> cea -> <repo root>
FIXTURES_DIR = TESTS_ROOT / "fixtures"
WORKFLOWS_DIR = TESTS_ROOT / "workflows"
