import glob
import multiprocessing
import os
import sys
import unittest
from typing import List

import cea.config
from cea.workflows.workflow import main as workflow_main
from cea.tests.paths import WORKFLOWS_DIR
import io
import threading


def _ensure_utf8_streams():
    """Ensure stdout/stderr use UTF-8 encoding on Windows."""
    try:
        if sys.stdout.encoding != 'utf-8':
            sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    except (AttributeError, TypeError):
        pass
    try:
        if sys.stderr.encoding != 'utf-8':
            sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
    except (AttributeError, TypeError):
        pass


class PrefixedWriter:
    """Wraps a stream and prefixes each line with a label, using locks for thread safety."""

    def __init__(self, stream, prefix: str):
        self._stream = stream
        self._prefix = prefix
        self._at_line_start = True
        self._lock = threading.Lock()

    def write(self, text: str):
        if not text:
            return

        with self._lock:
            lines = text.split('\n')

            for i, line in enumerate(lines):
                is_last_segment = (i == len(lines) - 1)

                # Skip empty trailing segment (from text ending with \n)
                if is_last_segment and line == '' and text.endswith('\n'):
                    self._at_line_start = True
                    break

                # Add prefix at the start of each new line (including empty lines)
                if self._at_line_start:
                    self._stream.write(f"{self._prefix} ")

                self._stream.write(line)

                # Add newline between lines (but not after the last segment)
                if not is_last_segment:
                    self._stream.write('\n')
                    self._at_line_start = True
                else:
                    self._at_line_start = False

    def flush(self):
        with self._lock:
            self._stream.flush()


def _run_workflow_with_prefix(config: cea.config.Configuration):
    """Run a workflow with prefixed stdout/stderr output."""
    from pathlib import Path
    from cea.tests.fixtures import materialize_reference_case

    # Ensure UTF-8 encoding before wrapping streams (fixes Windows cp1252 issues)
    _ensure_utf8_streams()

    workflow_path = config.workflow.workflow
    workflow_name = os.path.splitext(os.path.basename(workflow_path))[0]
    prefix = f"{workflow_name[:12]:<12} | "

    scenario_dir = Path(os.path.normpath(os.path.expanduser(config.general.project))).parent / workflow_name / "reference-case-open" / "baseline"
    config.workflow.resume = False
    materialize_reference_case(scenario_dir, overwrite=True)

    original_stdout = sys.stdout
    original_stderr = sys.stderr

    try:
        sys.stdout = PrefixedWriter(original_stdout, prefix)
        sys.stderr = PrefixedWriter(original_stderr, prefix)
        workflow_main(config)
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr


class TestWorkflows(unittest.TestCase):
    @staticmethod
    def get_test_workflows() -> List[str]:
        dirname = str(WORKFLOWS_DIR)
        workflows = [workflow for workflow in glob.glob(os.path.join(dirname, "*.yml"))]

        return [os.path.join(dirname, workflow) for workflow in workflows]

    @staticmethod
    def get_workflow_config(workflow: str) -> cea.config.Configuration:
        config = cea.config.Configuration()
        config.workflow.workflow = workflow

        return config

    def _test_workflows(self):
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool() as p:
            # Ensure fast fail on first exception
            list(p.imap(_run_workflow_with_prefix, [self.get_workflow_config(workflow) for workflow in self.get_test_workflows()]))

if __name__ == '__main__':
    unittest.main()
