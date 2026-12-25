"""独立变异关键证据和策略，验证探针不会因缺项、错误原因或空跑误报。"""

import asyncio
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from scripts.check_boundaries import ROOT
from skillhub.contract import encode, parse
from tests.scaffold.skillhub_baseline import DEV
from tests.scaffold.test_delivery import local_env
from tests.scaffold.test_skillhub import command, commit_source, git, sample, select
from tests.scaffold.test_template import copy_template
from tests.selfcheck import OPTIONAL

from . import FAIL, PASS, UNKNOWN, Report, replay


class QualityTest(unittest.TestCase):
    def test_cli(self):
        for group in OPTIONAL:
            with self.subTest(group=group):
                result = subprocess.run(
                    [sys.executable, "-m", "tests", "selfcheck", "--group", group],
                    cwd=ROOT,
                    env=local_env(),
                    text=True,
                    capture_output=True,
                    timeout=210,
                )
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("FAIL=0 UNKNOWN=0 exit=0", result.stdout)
                self.assertIn("expected=FAIL actual=FAIL", result.stdout)
                self.assertNotIn("首个问题", result.stdout)

    def test_group_capabilities_before_lock_or_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            root = copy_template(str(parent / "host"))
            repo = parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            packages = {}
            for name in OPTIONAL:
                sid = "development/" + name
                files = sample(DEV)
                meta = parse(files["manifest.yaml"])
                meta["requires"]["capabilities"].append("selfcheck-" + name)
                files["manifest.yaml"] = encode({**meta, "skill_id": sid}).decode()
                files["SKILL.md"] = files["SKILL.md"].replace("agno-selfcheck", name)
                packages[sid] = files
            ref = commit_source(repo, packages)
            select(root, list(packages))
            lock = root / "skills.lock"
            before = lock.read_bytes()
            module = root / "tests/quality/replay.py"
            saved = module.read_bytes()
            module.unlink()
            command(root, "lock", "--ref", ref, fail="selfcheck-badcase-replay")
            self.assertEqual(lock.read_bytes(), before)
            module.write_bytes(saved)
            command(root, "lock", "--ref", ref)
            before = lock.read_bytes()
            module.unlink()
            command(root, "sync", "--frozen", fail="selfcheck-badcase-replay")
            self.assertEqual(lock.read_bytes(), before)
            self.assertTrue((root / ".agents/skills/agno-selfcheck/SKILL.md").exists())
            self.assertFalse(any((root / ".agents/skills" / name).exists() for name in OPTIONAL))
            module.write_bytes(saved)
            command(root, "sync", "--frozen")
            command(root, "check")

    def test_missing_dependency(self):
        result = subprocess.run(
            [sys.executable, "-S", "-m", "tests", "selfcheck", "--group", "skill-effectiveness"],
            cwd=ROOT,
            env=local_env(),
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("UNKNOWN=1 exit=1", result.stdout)
        self.assertIn("next=", result.stdout)

    def test_missing_evidence_and_known_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = copy_template(tmp)

            def verify(group, verdict):
                result = command(
                    root,
                    "selfcheck",
                    "--group",
                    group,
                    prefix=["-m", "tests"],
                    fail="actual=" + verdict,
                )
                self.assertIn("exit=1", result)
                self.assertIn("next=", result)

            snapshot = root / "skills.snapshot"
            saved = snapshot.read_bytes()
            snapshot.unlink()
            verify("skill-effectiveness", UNKNOWN)
            snapshot.write_bytes(saved)
            skill = root / "backend/app/skills/task-context/SKILL.md"
            skill.write_text(skill.read_text() + "\nsynthetic drift\n")
            verify("skill-effectiveness", FAIL)
            (root / "tests/quality/replay_cases.jsonl").unlink()
            verify("badcase-replay", UNKNOWN)

    def test_coverage(self):
        for samples in ([], [UNKNOWN], [PASS], [PASS, PASS]):
            with self.subTest(samples=samples), redirect_stdout(io.StringIO()):
                report = Report("probe")
                for value in samples:
                    report.at("a", "sample")
                    report.check(value, value)
                required = {("a", "sample")}
                if samples == [PASS]:
                    required.add(("a", "skipped"))
                self.assertEqual(report.finish(required), 1)
                self.assertIn("next=", report.first)

    def test_crossed_evidence(self):
        with patch.object(sys, "path", [str(ROOT / "backend"), *sys.path]):
            from .effectiveness import assess, business, collect

            e = asyncio.run(collect())
        self.assertEqual(assess(e)[0], PASS)
        for key, value in dict(
            run="other", invocation="other", call="retry", tool="unrelated", target="other", page=1
        ).items():
            with self.subTest(key=key):
                receipt = replace(e.receipt, attempt=replace(e.action, **{key: value}))
                self.assertEqual(assess(replace(e, receipt=receipt))[0], FAIL)
        for field in (
            "loaded",
            "receipt",
            "terminal",
            "invocation",
            "candidate",
            "action",
            "stages",
        ):
            with self.subTest(missing=field):
                self.assertEqual(assess(replace(e, **{field: None}))[0], UNKNOWN)
        for key in ("version", "body", "artifact", "installed", "commit", "name"):
            identity = replace(e.loaded.identity, **{key: "different"})
            self.assertEqual(
                assess(replace(e, loaded=replace(e.loaded, identity=identity)))[0], FAIL
            )
        swapped = ("candidate", "action", "load", "receipt", "finished")
        self.assertEqual(assess(replace(e, stages=swapped))[0], FAIL)
        self.assertEqual(business(replace(e, terminal=(e.run, "error"))), FAIL)
        self.assertEqual(business(replace(e, result=None)), UNKNOWN)

    def test_broken_strategies(self):
        for name, broken in (
            ("fixed", replay.legacy),
            ("legacy", replay.fixed),
            ("fixed", lambda answer: ("wait", None)),
            ("fixed", lambda answer: ("notify", "other")),
        ):
            with (
                self.subTest(name=name),
                patch.object(replay, name, broken),
                redirect_stdout(io.StringIO()),
            ):
                report = Report("probe")
                replay.verify(report)
                self.assertEqual(report.finish(replay.REQUIRED), 1)
                self.assertIn("case=delayed", report.first)
        _, actual = replay.replay({"target": "D7", "responses": ["pending"]}, replay.fixed)
        self.assertEqual(actual["result"], "missing-response")

    def test_missing_receipt_never_recovers(self):
        with patch.object(sys, "path", [str(ROOT / "backend"), *sys.path]):
            from .release import Identity, resume
        identity = Identity("name", "2.0.1", "ref", "artifact", "installed", "body")
        ledger = {"old": "accepted"}
        self.assertEqual(resume(identity, {}, ledger), UNKNOWN)
        self.assertEqual(resume(identity, {"schema": "2.0.0", "operation": "old"}, ledger), FAIL)
        self.assertEqual(
            resume(identity, {"schema": "2.0.1", "operation": "missing"}, ledger), UNKNOWN
        )
        self.assertEqual(ledger, {"old": "accepted"})
