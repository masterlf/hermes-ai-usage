from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


class CandidateWorkflowTests(unittest.TestCase):
    def test_candidate_workflow_is_read_only_and_checks_the_pr_head_on_native_hosts(self):
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/package-candidate.yml").read_text(encoding="utf-8")
        )
        self.assertEqual(workflow[True], {"pull_request": {"branches": ["main"]}})
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        job = workflow["jobs"]["package-contract"]
        self.assertEqual(job["runs-on"], "${{ matrix.os }}")
        self.assertFalse(job["strategy"]["fail-fast"])
        self.assertEqual(
            job["strategy"]["matrix"]["os"], ["ubuntu-24.04", "windows-2022", "macos-15"]
        )
        self.assertNotIn("if", job)
        self.assertNotIn("permissions", job)
        steps = job["steps"]
        self.assertTrue(all("if" not in step and "continue-on-error" not in step for step in steps))
        self.assertEqual(
            steps[0]["with"],
            {"ref": "${{ github.event.pull_request.head.sha }}", "persist-credentials": False},
        )
        for step in steps:
            if "uses" in step:
                self.assertIsNotNone(re.fullmatch(r"[^@]+@[0-9a-f]{40}", step["uses"]))
        self.assertEqual(steps[-1]["run"], "python tests/package_candidate.py")
        self.assertEqual(
            steps[-1]["env"]["CANDIDATE_SHA"], "${{ github.event.pull_request.head.sha }}"
        )
