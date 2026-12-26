"""独立变异采集记录、策略和配对锁。只在临时目录内安装。"""

import asyncio
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import patch

from scripts.check_boundaries import ROOT
from skillhub.contract import encode, parse
from skillhub.install import receipt
from tests.scaffold.skillhub_baseline import CTX
from tests.scaffold.test_skillhub import git

from . import FAIL, PASS, UNKNOWN, Report, paired


class EvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", [str(ROOT / "backend"), *sys.path]):
            from . import effectiveness, release

        cls.effect = effectiveness
        cls.release = release

    def test_issuance_is_checked_for_both_inputs(self):
        fx = self.effect
        e = asyncio.run(fx.collect())
        another = asyncio.run(fx.collect())
        denial = asyncio.run(fx.collect(denied=True))
        for value, verdict in (
            (e.receipt.receipt_id, PASS),
            ("unissued", UNKNOWN),
            (another.receipt.receipt_id, FAIL),
            (denial.receipt.receipt_id, FAIL),
            ("", UNKNOWN),
            (None, UNKNOWN),
        ):
            with self.subTest(receipt=value):
                record = replace(e.receipt, receipt_id=value)
                self.assertEqual(fx.assess(replace(e, receipt=record))[0], verdict)
                self.assertEqual(fx.attributed(replace(e, receipt=None), [record]), verdict)
                if verdict != PASS:
                    self.assertNotEqual(
                        fx.attributed(replace(e, receipt=record), [e.receipt]), PASS
                    )
        for forged in (
            replace(e.receipt, success=False),
            replace(e.receipt, attempt=replace(e.action, run="another"), success=False),
            replace(e.receipt, attempt=replace(e.action, invocation="another")),
        ):
            for pool in ([e.receipt, forged], [forged, e.receipt]):
                self.assertEqual(fx.attributed(replace(e, receipt=None), pool), FAIL)
        self.assertEqual(fx.attributed(e, [e.receipt, e.receipt]), FAIL)
        self.assertEqual(fx.attributed(e, [another.receipt]), UNKNOWN)
        self.assertEqual(fx.attributed(e, [denial.receipt, e.receipt]), PASS)
        forged = replace(denial.receipt, success=True)
        self.assertEqual(fx.assess(replace(denial, receipt=forged))[0], FAIL)
        self.assertEqual(fx.attributed(replace(denial, receipt=None), [forged]), FAIL)

    def test_async_delivery_after_retry(self):
        fx = self.effect
        original = fx.page_adapter
        log = []

        async def record(actor, attempt, **options):
            log.append(("start", attempt, asyncio.current_task()))
            value = await original(actor, attempt, **options)
            log.append(("end", attempt, asyncio.current_task()))
            return value

        delayed = []
        with patch.object(fx, "page_adapter", record):
            e = asyncio.run(fx.collect(delayed=delayed))
        (late,) = delayed
        self.assertIsNot(log[0][2], log[1][2])
        self.assertEqual(
            [(phase, item) for phase, item, _ in log],
            [
                ("start", late.attempt),
                ("start", e.action),
                ("end", e.action),
                ("end", late.attempt),
            ],
        )
        self.assertEqual(late.attempt.call, e.action.call)
        self.assertNotEqual(late.attempt.attempt_id, e.action.attempt_id)
        self.assertEqual(fx.attributed(e, [late]), UNKNOWN)
        for pool in ([late, e.receipt], [e.receipt, late]):
            self.assertEqual(fx.attributed(e, pool), PASS)
        self.assertEqual(fx.attributed(e, [replace(e.receipt, receipt_id=late.receipt_id)]), FAIL)

    def test_embedded_conflicts_survive_incomplete_actions(self):
        fx = self.effect
        e = asyncio.run(fx.collect())
        denied = asyncio.run(fx.collect(denied=True))
        self.assertEqual(fx.attributed(replace(denied, action=None), []), FAIL)
        for action in (
            e.action,
            None,
            replace(e.action, attempt_id=None),
            replace(e.action, attempt_id=" "),
        ):
            for record in (
                replace(e.receipt, success=False),
                *(
                    replace(e.receipt, attempt=replace(e.action, **diff))
                    for diff in ({"run": "other"}, {"invocation": "other"}, {"page": 1})
                ),
            ):
                sample = replace(e, action=action, receipt=record)
                for pool in ([], [e.receipt], [denied.receipt]):
                    self.assertEqual(fx.attributed(sample, pool), FAIL)
            if action != e.action:
                sample = replace(e, action=action, receipt=None)
                self.assertEqual(fx.attributed(sample, [denied.receipt, e.receipt]), UNKNOWN)

    def test_known_release_conflicts(self):
        judge = self.release.judge
        for expected, actual in product((None, "v"), repeat=2):
            for available, record in product(
                (None, True, False), (None, UNKNOWN, "receipt-x", FAIL, "wrong")
            ):
                if available is False or record in (FAIL, "wrong"):
                    verdict = FAIL
                elif expected and actual and available and record == "receipt-x":
                    verdict = PASS
                else:
                    verdict = UNKNOWN
                self.assertEqual(judge(expected, actual, available, record, "x"), verdict)
        for key in (None, "", " "):
            self.assertEqual(judge("v", "v", True, f"receipt-{key}", key), UNKNOWN)
        self.assertEqual(judge("v1", "v2", None, None, "x"), FAIL)

    def test_first_error_and_all_missing_steps(self):
        for values in ((FAIL,), (UNKNOWN,), (PASS, PASS)):
            report = Report("required")
            with redirect_stdout(io.StringIO()) as log:
                for value in values:
                    report.at("case", "a")
                    report.check(value)
                first = report.first
                self.assertEqual(report.finish({("case", step) for step in "abc"}), 1)
            self.assertTrue(first)
            self.assertEqual(report.first, first)
            for step in "bc":
                self.assertEqual(report.observed.get(("case", step)), UNKNOWN)
                self.assertIn(f"未测 case=case required={step} actual=UNKNOWN", log.getvalue())

    def test_independent_source_and_observation(self):
        rel = self.release
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            root, repo = parent / "A", parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            policy = rel.publish(repo, "2.1.0")
            rel.provision(root, policy)
            binding = rel.bind(root)
            read = binding.read()
            self.assertFalse(hasattr(read, "version"))
            self.assertEqual((read.name, read.body), (policy.name, policy.body))
            for field in ("name", "version", "artifact", "body"):
                altered = replace(binding.expected, **{field: "wrong"})
                with self.assertRaises((ValueError, LookupError)):
                    replace(binding, expected=altered).read()
            # 保持来源和绑定不变，独立变异消费者的实际读数。
            for name, text in (
                (policy.name, "drift"),
                ("other", "Read verified history using schema 2.1.0."),
            ):
                with patch.object(binding.consumer, "get_tools") as tools:
                    tool = unittest.mock.Mock()
                    tool.name = "get_skill_instructions"
                    tool.entrypoint.return_value = encode(
                        {"skill_name": name, "instructions": text}
                    )
                    tools.return_value = [tool]
                    with self.assertRaises(ValueError):
                        binding.read()
            expected = paired.source_expectations(repo, policy.commit, [CTX])
            paired.verify_installed(root, policy.commit, expected)
            lock = root / "skills.lock"
            original = lock.read_bytes()
            for key, value in (
                ("owner", "elsewhere"),
                ("version", "9.8.7"),
                ("version", None),
                ("artifact_sha256", "0" * 64),
                ("catalog_sha256", "0" * 64),
            ):
                changed = parse(original)
                row = changed if key == "catalog_sha256" else changed["packages"][0]
                if value is None:
                    del row[key]
                else:
                    row[key] = value
                lock.write_bytes(encode(changed))
                (root / "skills.snapshot").write_bytes(encode(receipt(changed)))
                with self.assertRaises(ValueError):
                    paired.verify_installed(root, policy.commit, expected)
                if key == "version" and value:
                    forged = replace(policy, version=value)
                    report = Report("pair")
                    with redirect_stdout(io.StringIO()):
                        rel.matrix(
                            report,
                            (root,),
                            "before",
                            forged,
                            forged,
                            rel.BriefHistory(["schema", "operation"]),
                            {},
                            {"A": {}},
                        )
                    self.assertEqual(report.observed.get(("A-before", "before")), FAIL)
            self.assertEqual(lock.read_bytes(), encode(changed))

    def test_pairing_inventory_is_not_client_coverage(self):
        rows = [{"input": "positive", "expect": "PASS｜step", "select": True}] + [
            {"input": str(i), "select": False, "expect": "不选本技能，不运行该组"} for i in range(3)
        ]
        with patch.object(paired, "git", return_value=encode(rows)), redirect_stdout(
            io.StringIO()
        ) as log:
            paired.compare_cases(None, None, "sample", [("positive", PASS, "step")])
        self.assertIn("已核对=1", log.getvalue())
        self.assertIn("拒选样例库存=3", log.getvalue())
        self.assertIn("实际拒选未测", log.getvalue())
        self.assertIn("自动路由未测", log.getvalue())
        rows[-1]["expect"] = ""
        with patch.object(paired, "git", return_value=encode(rows)), self.assertRaises(ValueError):
            paired.compare_cases(None, None, "sample", [("positive", PASS, "step")])

    def test_duplicate_attempt_invalidates_even_a_single_success(self):
        fx = self.effect
        adapter = fx.page_adapter

        async def scenario(deny_first, concurrent):
            saved = []

            async def duplicate(reader, attempt):
                actors = [reader, fx.Agent(id="unbound")]
                if deny_first:
                    actors.reverse()
                if concurrent:
                    responses = await asyncio.gather(*(adapter(a, attempt) for a in actors))
                else:
                    responses = [await adapter(a, attempt) for a in actors]
                if deny_first:
                    responses.reverse()
                saved.extend(record for record, _ in responses)
                # Replay the success again after a conflict, then make a genuine new attempt.
                saved.append((await adapter(reader, attempt))[0])
                return await adapter(reader, attempt.retry())

            with patch.object(fx, "page_adapter", duplicate):
                retried = await fx.collect()
            allowed, refused, replayed = saved
            self.assertTrue(allowed.success and replayed.success)
            self.assertFalse(refused.success)
            self.assertEqual(allowed.attempt, refused.attempt)
            self.assertEqual(allowed.attempt.call, retried.receipt.attempt.call)
            self.assertNotEqual(allowed.attempt.attempt_id, retried.receipt.attempt.attempt_id)
            original = replace(retried, action=allowed.attempt, receipt=allowed)
            self.assertEqual(fx.assess(original)[0], FAIL)
            for pool in ([allowed], [refused], [replayed], [allowed, refused], [refused, allowed]):
                for embedded in (None, allowed, refused):
                    self.assertEqual(fx.attributed(replace(original, receipt=embedded), pool), FAIL)
            # The conflict is permanent only for the reused key.
            fresh = replace(retried, action=retried.receipt.attempt)
            self.assertEqual(fx.assess(fresh)[0], PASS)
            self.assertEqual(fx.attributed(fresh, [allowed, fresh.receipt]), PASS)
            self.assertFalse(any(r.attempt.key == original.action.key for r in fx._issued.values()))

        for first, concurrent in product((False, True), repeat=2):
            with self.subTest(denial_first=first, concurrent=concurrent):
                asyncio.run(scenario(first, concurrent))

    def test_cancelled_delivery_and_identical_duplicate(self):
        fx = self.effect
        adapter = fx.page_adapter
        cancelled = []

        async def cancel_first(reader, attempt):
            entered, release = asyncio.Event(), asyncio.Event()
            cancelled.append(attempt)
            pending = asyncio.create_task(adapter(reader, attempt, delay=(entered, release)))
            await asyncio.wait_for(entered.wait(), 5)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            return await adapter(reader, attempt.retry())

        with patch.object(fx, "page_adapter", cancel_first):
            sample = asyncio.run(fx.collect())
        self.assertFalse(any(r.attempt == cancelled[0] for r in fx._issued.values()))
        self.assertEqual(fx.assess(replace(sample, action=sample.receipt.attempt))[0], PASS)

        async def twice(reader, attempt):
            first = await adapter(reader, attempt)
            await adapter(reader, attempt)
            return first

        with patch.object(fx, "page_adapter", twice):
            repeated = asyncio.run(fx.collect())
        self.assertEqual(fx.assess(repeated)[0], FAIL)

    def test_conflict_precedes_filter_and_missing_action(self):
        fx = self.effect
        e, other = asyncio.run(fx.collect()), asyncio.run(fx.collect())
        for key, success in product(("run", "invocation", "call", "attempt_id"), (True, False)):
            altered = replace(e.action, **{key: getattr(other.action, key)})
            bad = replace(e.receipt, attempt=altered, success=success)
            for action in (None, e.action, replace(e.action, attempt_id=None)):
                sample = replace(e, action=action)
                self.assertEqual(fx.attributed(sample, [bad]), FAIL)
                self.assertEqual(fx.attributed(replace(sample, receipt=bad), [e.receipt]), FAIL)
                for pool in ([bad, e.receipt], [e.receipt, bad]):
                    self.assertEqual(fx.attributed(replace(sample, receipt=None), pool), FAIL)
            self.assertEqual(fx.attributed(e, [other.receipt]), UNKNOWN)
            self.assertEqual(fx.attributed(replace(e, receipt=None), [bad]), UNKNOWN)

    def test_preloaded_git_proof_cannot_be_rewritten_with_the_lock(self):
        from copy import deepcopy

        from skillhub.contract import digest

        rel = self.release
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo, project = root / "agnoTempSkills", root / "A"
            repo.mkdir()
            git(repo, "init", "-q")
            policy = rel.publish(repo, "2.1.0")
            rel.provision(project, policy)
            real = paired.source_expectations(repo, policy.commit, [CTX])
            repo.rename(root / "offline")
            self.assertIsNone(rel.bind(project).source)
            self.assertEqual(
                rel.bind(project, sources={policy.commit: deepcopy(real)}).source, policy
            )
            forged = deepcopy(real)
            forged[CTX].rows[0]["version"] = "9.8.7"
            forged[CTX] = replace(forged[CTX], version="9.8.7")
            locked = parse((project / "skills.lock").read_bytes())
            locked["packages"][0]["version"] = "9.8.7"
            locked["catalog_sha256"] = digest(encode(forged[CTX].rows))
            (project / "skills.lock").write_bytes(encode(locked))
            (project / "skills.snapshot").write_bytes(encode(receipt(locked)))
            for packages in (forged, real):
                with self.assertRaises(ValueError):
                    rel.bind(project, sources={policy.commit: packages})

    def test_invalid_release_identity_cannot_confirm_or_invent_a_mismatch(self):
        rel = self.release
        for bad in ("", "  ", True, 1, [], {}, rel.Identity("x", "", "c", "a", "i", "b")):
            for expected, actual in ((bad, bad), ("v", bad), (bad, "v")):
                self.assertEqual(rel.judge(expected, actual, True, "receipt-x", "x"), UNKNOWN)
                for available, record in ((False, None), (True, FAIL), (None, "wrong")):
                    self.assertEqual(rel.judge(expected, actual, available, record, "x"), FAIL)

    def test_receipt_conflicts_are_independent_of_pool_order(self):
        from itertools import permutations

        fx = self.effect
        sample = asyncio.run(fx.collect())
        original = sample.receipt
        incomplete = replace(sample, action=None, receipt=None)

        def partial(field, value, missing):
            attempt = replace(original.attempt, **{missing: None})
            if field == "success":
                return replace(original, attempt=attempt, success=value)
            return replace(original, attempt=replace(attempt, **{field: value}))

        keys = ("run", "invocation", "call", "attempt_id")
        for field in (*keys, "tool", "target", "page", "success"):
            different = {"page": 1, "success": False}.get(field, "other")
            gaps = {
                "page": (None, " ", "2", True, 1.0, [], {}),
                "success": (None, " ", "true", 1, [], {}),
            }.get(field, (None, " ", False, 1, [], {}))
            # Neither partial record can match the current attempt; do not remove
            # the field under comparison when dropping a different identity key.
            drop = [key for key in keys if key != field]
            for left, right in product(drop, repeat=2):
                for gap in gaps:
                    bridge = partial(field, gap, left)
                    wrong = partial(field, different, right)
                    with self.subTest(field=field, left=left, right=right, gap=gap):
                        for pool in permutations((original, bridge, wrong)):
                            self.assertEqual(fx.attributed(sample, pool), FAIL)
                            self.assertEqual(fx.attributed(incomplete, pool), FAIL)
                            embedded = replace(incomplete, receipt=pool[0])
                            self.assertEqual(fx.attributed(embedded, pool[1:]), FAIL)
        self.assertEqual(fx.assess(sample)[0], PASS)

    def test_partial_and_independent_receipts_do_not_invent_a_conflict(self):
        from itertools import permutations

        fx = self.effect
        sample = asyncio.run(fx.collect())
        original = sample.receipt
        others = [asyncio.run(fx.collect()).receipt for _ in range(2)]
        for pool in permutations((original, *others)):
            self.assertEqual(fx.attributed(sample, pool), PASS)
        self.assertEqual(fx.attributed(sample, others), UNKNOWN)
        self.assertEqual(fx.attributed(sample, [original, original]), FAIL)

        partial = replace(original, attempt=replace(original.attempt, attempt_id=None))
        missing = replace(sample, receipt=None, action=None)
        for gap in (None, " ", "2", True, 1.0, [], {}):
            unknown = replace(partial, attempt=replace(partial.attempt, page=gap))
            self.assertEqual(fx.attributed(missing, [unknown, partial]), UNKNOWN)
            self.assertEqual(fx.attributed(sample, [unknown]), UNKNOWN)
            for pool in permutations([original, unknown, partial]):
                self.assertEqual(fx.attributed(sample, pool), PASS)

        # The contradiction is on a different number. It still has to be
        # reported if submitted, but a single unrelated record is not a denial.
        other = others[0]
        changed = replace(other, attempt=replace(other.attempt, page=1))
        malformed = replace(other, attempt=replace(other.attempt, page="2"))
        for pool in permutations((other, changed, malformed)):
            self.assertEqual(fx.attributed(sample, [original, *pool]), FAIL)
        self.assertEqual(fx.attributed(sample, [original, other]), PASS)
