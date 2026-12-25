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

    def test_retry_receipts_are_scoped_to_one_attempt(self):
        with patch.object(sys, "path", [str(ROOT / "backend"), *sys.path]):
            from .effectiveness import assess, attributed, collect

            delayed = []
            retry = asyncio.run(collect(delayed=delayed))
        (late,) = delayed
        fresh = retry.receipt
        self.assertTrue(late.success)
        self.assertNotEqual(late.attempt.attempt_id, retry.action.attempt_id)
        self.assertEqual(replace(late.attempt, attempt_id=retry.action.attempt_id), retry.action)
        self.assertNotEqual(late.receipt_id, fresh.receipt_id)
        self.assertEqual(attributed(retry, [late]), UNKNOWN)
        self.assertEqual(assess(replace(retry, receipt=late)), (FAIL, "wrong-receipt"))
        for pool in ([fresh, late], [late, fresh]):
            self.assertEqual(attributed(retry, pool), PASS)
        failed = replace(fresh, success=False)
        self.assertEqual(attributed(retry, [late, failed]), FAIL)
        self.assertEqual(attributed(retry, [fresh, failed]), FAIL)
        other = replace(fresh, attempt=replace(retry.action, invocation="other"))
        self.assertEqual(attributed(retry, [other]), UNKNOWN)
        self.assertEqual(attributed(retry, [other, fresh]), PASS)
        changed = replace(fresh, attempt=replace(retry.action, target="elsewhere"))
        self.assertEqual(attributed(retry, [changed]), FAIL)

    def test_missing_receipt_keys_never_match(self):
        with patch.object(sys, "path", [str(ROOT / "backend"), *sys.path]):
            from .effectiveness import assess, attributed, collect

            e = asyncio.run(collect())
        self.assertEqual(attributed(replace(e, action=None), [e.receipt]), UNKNOWN)
        self.assertEqual(attributed(e, [None, replace(e.receipt, attempt=None)]), UNKNOWN)
        for value in (None, "", "  ", True, 1):
            with self.subTest(receipt_id=value):
                self.assertEqual(attributed(e, [replace(e.receipt, receipt_id=value)]), UNKNOWN)
            for key in ("run", "invocation", "call", "attempt_id", "target", "tool"):
                with self.subTest(key=key, value=value):
                    action = replace(e.action, **{key: value})
                    receipt = replace(e.receipt, attempt=action)
                    self.assertEqual(assess(replace(e, receipt=receipt))[0], UNKNOWN)
                    self.assertEqual(assess(replace(e, action=action, receipt=receipt))[0], UNKNOWN)
                    self.assertEqual(attributed(replace(e, action=action), [receipt]), UNKNOWN)

    def test_conflicts_precede_missing_data_and_require_a_plan(self):
        with patch.object(sys, "path", [str(ROOT / "backend"), *sys.path]):
            from . import effectiveness as effect

            e = asyncio.run(effect.collect())
            refused = asyncio.run(effect.collect(denied=True))
            summarize = effect.summarize_rows

            async def wrong_page(*args, **kwargs):
                summary = parse(await summarize(*args, **kwargs))
                return encode({**summary, "pages": 1})

            with patch.object(effect, "summarize_rows", wrong_page):
                drift = asyncio.run(effect.collect())
        self.assertEqual(drift.action, drift.receipt.attempt)
        self.assertTrue(drift.receipt.success)
        self.assertEqual(effect.assess(drift), (FAIL, "wrong-action"))
        self.assertEqual(effect.assess(replace(e, requested=None))[0], UNKNOWN)
        self.assertEqual(effect.business(replace(e, result=False, terminal=None)), FAIL)
        self.assertEqual(effect.business(replace(e, result=None, terminal=(e.run, "error"))), FAIL)
        for key in ("artifact", "body", "installed", "version"):
            changed = replace(e.loaded, identity=replace(e.loaded.identity, **{key: "different"}))
            self.assertEqual(
                effect.assess(replace(e, loaded=changed, terminal=None, receipt=None))[0], FAIL
            )
        for key in ("terminal", "stages", "loaded", "candidate"):
            self.assertEqual(effect.assess(replace(refused, **{key: None}))[0], FAIL)
        for key, value in (("page", 1), ("target", "other"), ("tool", "other")):
            action = replace(e.action, **{key: value})
            self.assertEqual(
                effect.assess(
                    replace(e, action=action, receipt=replace(e.receipt, attempt=action))
                )[0],
                FAIL,
            )

    def test_trace_contract_and_first_mismatch(self):
        data = {"target": "synthetic-export", "responses": ["pending", "ready"]}
        before = (data, *replay.replay(data, replay.legacy))
        trace, actual = replay.replay(data, replay.fixed)

        def check(events, summary=actual):
            return replay.compare(before, (data, events, summary), "premature", "sent")

        self.assertEqual(check(trace), (PASS, "第 2 步决策"))
        noisy = [dict(event, event_id=str(i), observed_at=i + 7) for i, event in enumerate(trace)]
        self.assertEqual(check(noisy)[0], PASS)
        self.assertIsNone(replay.first_difference(trace, noisy))
        for events, index in (
            (trace[:-1], 4),
            (trace[::-1], 1),
            (trace + [trace[-1]], 5),
            ([*trace[:2], dict(trace[2], response="pending"), trace[3]], 3),
            ([dict(trace[0], target="other"), *trace[1:]], 1),
            ([*trace[:3], dict(trace[3], attempt=2)], 4),
            ([*trace[:3], dict(trace[3], accepted=False)], 4),
            ([*trace[:3], dict(trace[3], at=9)], 4),
        ):
            self.assertEqual(check(events), (FAIL, f"第 {index} 步轨迹"))
        self.assertEqual(check([trace[0], None, *trace[2:]])[0], UNKNOWN)
        for change in (
            dict(accepted=0),
            dict(attempts=[]),
            dict(polls=[0]),
            dict(result="timeout"),
        ):
            self.assertEqual(check(trace, dict(actual, **change))[0], FAIL)
        old = (data, before[1] + [trace[-1]], before[2])
        self.assertEqual(replay.compare(old, (data, trace, actual), "premature", "sent")[0], FAIL)
        missing = dict(data, responses=["pending"])
        self.assertEqual(
            replay.compare(
                (missing, *replay.replay(missing, replay.legacy)),
                (missing, *replay.replay(missing, replay.fixed)),
                "premature",
                "sent",
            )[0],
            UNKNOWN,
        )

    def test_cli_rejects_extra_events_and_missing_recordings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = copy_template(tmp)
            path = root / "tests/quality/replay.py"
            code = path.read_text()
            path.write_text(
                code.replace(
                    "    return trace, observed",
                    "    return trace + [dict(action='synthetic-extra')], observed",
                )
            )

            def run(verdict):
                result = command(
                    root,
                    "selfcheck",
                    "--group",
                    "badcase-replay",
                    prefix=["-m", "tests"],
                    fail="actual=" + verdict,
                )
                self.assertIn("exit=1", result)
                self.assertNotIn("synthetic-extra", result)
                return result

            self.assertIn("第 3 步轨迹", run(FAIL))
            path.write_text(code)
            cases = path.with_name("replay_cases.jsonl")
            rows = [parse(line) for line in cases.read_bytes().splitlines()]
            rows[0]["input"]["responses"] = ["pending"]
            cases.write_bytes(b"\n".join(encode(row) for row in rows))
            self.assertIn("缺录制响应", run(UNKNOWN))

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
