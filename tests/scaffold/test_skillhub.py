"""Offline consumer CI with a disposable, independent local Git origin."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skillhub.contract import LIMIT, catalog, digest, encode, parse, validate
from skillhub.install import receipt
from skillhub.source import CONFIG, LOCK, selection, validate_lock
from tests.scaffold.skillhub_baseline import CTX, DEV, clean, destination, tools
from tests.scaffold.test_delivery import local_env


def command(root, *args, fail="", prefix=None):
    result = subprocess.run(
        [sys.executable, *(prefix or ["-m", "skillhub"]), *args],
        cwd=root,
        env=local_env(),
        text=True,
        capture_output=True,
        timeout=60,
    )
    output = result.stdout + result.stderr
    if (result.returncode != 0) != bool(fail) or fail not in output:
        raise AssertionError((args, result.returncode, output))
    return output


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Local", "-c", "user.email=local@localhost", *args],
        cwd=root,
        text=True,
        timeout=30,
    ).strip()


def save(root, *paths):
    git(root, "add", *paths)
    git(root, "commit", "-qm", "local synthetic revision")
    return git(root, "rev-parse", "HEAD")


def select(root, ids):
    (root / "skills.yaml").write_bytes(encode({"source": "../agnoTempSkills", "skills": ids}))


def sample(sid, description="Offline probe only"):
    kind, name = sid.split("/")
    manifest = dict(
        schema_version=1,
        skill_id=sid,
        kind=kind,
        owner="sample",
        tags=["demo"],
        version="2.0.0",
        requires=dict(
            host="agno-starter",
            capabilities=(
                ["offline-selfcheck"] if sid == DEV else ["paged-context", "history-recall"]
            ),
            host_contract="1",
            tool_contract="1",
        ),
        tools=[] if sid == DEV else ["read_result_page", "recall_history"],
        data_class="synthetic",
        evals="evals/cases.json",
    )
    return {
        "manifest.yaml": json.dumps(manifest),
        "SKILL.md": f"---\nname: {name}\ndescription: {description}\n---\n\nRead only.",
        "evals/cases.json": json.dumps(
            [dict(select=b, input=str(b), expect="decision") for b in (True, False)]
        ),
    }


def commit_source(repo, packages):
    for sid, files in packages.items():
        for path, value in files.items():
            target = repo / "skills" / sid / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
    (repo / "catalog.json").write_bytes(encode(catalog(packages)) + b"\n")
    return save(repo, "skills", "catalog.json")


class SkillHubTest(unittest.TestCase):
    def test_agno_description_and_resources(self):
        from agno.skills import LocalSkills

        cases = parse(Path(__file__).with_name("skillhub_cases.json").read_bytes())
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "task-context"
            folder.mkdir()
            for raw, expected in cases["valid"]:
                with self.subTest(raw=raw):
                    files = sample(CTX, raw)
                    (folder / "SKILL.md").write_text(files["SKILL.md"])
                    loaded = LocalSkills(path=str(folder), validate=True).load()
                    self.assertEqual(loaded[0].description, expected)
                    self.assertEqual(validate(CTX, files)["description"], loaded[0].description)
        for sid in (DEV, CTX):
            for line in cases["bad_autolinks"]:
                files = sample(sid)
                files["SKILL.md"] += "\n\n" + line + "\n"
                with (
                    self.subTest(sid=sid, line=line),
                    self.assertRaisesRegex(ValueError, "URI autolink"),
                ):
                    validate(sid, files)
            for line in cases["literal_text"]:
                files = sample(sid)
                files["SKILL.md"] += "\n\n" + line + "\n"
                with self.subTest(sid=sid, literal=line):
                    validate(sid, files)
            for raw in cases["invalid"]:
                with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "description"):
                    validate(sid, sample(sid, raw))
            for target in cases["bad_links"]:
                files = sample(sid)
                files["SKILL.md"] += f"\n[资料]({target})"
                with (
                    self.subTest(target=target),
                    self.assertRaisesRegex(ValueError, "invalid link"),
                ):
                    validate(sid, files)
        files = sample(CTX)
        files["SKILL.md"] += "\n[资料](references/guide.md)"
        files["references/guide.md"] = "synthetic"
        with self.assertRaisesRegex(ValueError, "runtime"):
            validate(CTX, files)

    def test_autolink_rejection_preserves_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            repo = parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            root = clean(parent / "demo")
            select(root, [DEV, CTX])
            packages = {sid: sample(sid) for sid in (DEV, CTX)}
            packages[DEV]["SKILL.md"] += "\n[资料](references/guide.md)\n"
            packages[DEV]["references/guide.md"] = "valid text"
            first = commit_source(repo, packages)
            command(root, "lock", "--ref", first)
            command(root, "sync", "--frozen")

            def snapshot():
                paths = [root / name for name in ("skills.yaml", "skills.lock", "skills.snapshot")]
                for folder in (".agents/skills", "backend/app/skills"):
                    paths.extend((root / folder).rglob("*"))
                return {
                    path.relative_to(root): (
                        path.stat().st_mtime_ns,
                        path.read_bytes() if path.is_file() else None,
                    )
                    for path in paths
                }

            before = snapshot()
            for sid in (DEV, CTX):
                with self.subTest(sid=sid):
                    # Construct a consistent index without invoking the source validator on bad data.
                    git(repo, "restore", "--source", first, "--", "skills")
                    changed = dict(packages[sid])
                    changed["SKILL.md"] += "\n<https://example.invalid/>\n"
                    changed["manifest.yaml"] = changed["manifest.yaml"].replace("2.0.0", "2.0.1")
                    for name in ("SKILL.md", "manifest.yaml"):
                        (repo / "skills" / sid / name).write_text(changed[name])
                    rows = catalog(packages)
                    row = next(r for r in rows if r["skill_id"] == sid)
                    row.update(version="2.0.1", artifact_sha256=digest(encode(changed)))
                    (repo / "catalog.json").write_bytes(encode(rows) + b"\n")
                    bad = save(repo, "skills", "catalog.json")
                    for args in (("lock",), ("update", sid)):
                        output = command(root, *args, "--ref", bad, fail="URI autolink")
                        self.assertIn(sid, output)
                        self.assertEqual(snapshot(), before)
                    command(root, "check")

    def test_development_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            repo = parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            root = clean(parent / "demo")
            git(root, "init", "-q")
            select(root, [DEV])
            files = sample(DEV, '"取证: 材料 #1"')
            docs = {
                "references/guide.md": "first",
                "references/notes.txt": "notes",
                "assets/table.txt": "A",
                "assets/report.md": "report",
            }
            for name, text in docs.items():
                files["SKILL.md"] += f"\n[资料]({name})"
                files[name] = text
            first = commit_source(repo, {DEV: files})
            command(root, "lock", "--ref", first)
            base = save(root, "skills.yaml", "skills.lock")
            command(root, "sync", "--frozen")
            command(root, "check")
            installed = destination(root, DEV)

            def read_links():
                import re

                doc = installed / "SKILL.md"
                self.assertFalse((installed / "manifest.yaml").exists())
                self.assertFalse((installed / "evals").exists())
                return {
                    n: (doc.parent / n).read_text()
                    for n in re.findall(r"\]\(([^)]+)\)", doc.read_text())
                }

            self.assertEqual(read_links(), docs)
            self.assertFalse(destination(root, CTX).exists())
            tools(root)
            guide = installed / "references/guide.md"
            guide.unlink()
            command(root, "check", fail="conflict")
            guide.write_text("edited")
            command(root, "sync", "--frozen", fail="conflict")
            self.assertEqual(guide.read_text(), "edited")
            guide.unlink()
            guide.symlink_to(root / "skills.yaml")
            command(root, "check", fail="symlink")
            guide.unlink()
            guide.write_text("first")
            lock = (root / "skills.lock").read_bytes()
            sha = parse(lock)["packages"][0]["artifact_sha256"]
            cached = next((root / ".skillhub/cache").rglob(sha))
            payload = cached.read_bytes()
            cached.write_bytes(encode({**parse(payload), "references/guide.md": "tampered"}))
            command(root, "sync", "--frozen", "--offline", fail="digest mismatch")
            self.assertEqual(read_links(), docs)
            self.assertEqual((root / "skills.lock").read_bytes(), lock)
            cached.write_bytes(payload)
            shutil.rmtree(installed)
            repo.rename(parent / "away")
            command(root, "sync", "--frozen", "--offline")
            self.assertEqual(read_links(), docs)
            (parent / "away").rename(repo)
            files["manifest.yaml"] = files["manifest.yaml"].replace("2.0.0", "2.0.1")
            files["references/guide.md"] = "second"
            second = commit_source(repo, {DEV: files})
            command(root, "update", DEV, "--ref", second)
            command(root, "sync", "--frozen")
            self.assertEqual(read_links(), {**docs, "references/guide.md": "second"})
            command(root, "rollback", "--offline", "--ref", base)
            self.assertEqual(read_links(), docs)
            self.assertEqual((root / "skills.lock").read_bytes(), lock)
            select(root, [])
            command(root, "lock", "--ref", first)
            guide.write_text("manual")
            command(root, "sync", "--frozen", fail="conflict")
            self.assertEqual(guide.read_text(), "manual")
            guide.write_text("first")
            command(root, "sync", "--frozen")
            self.assertFalse(installed.exists())

    def test_template(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            from tests.scaffold.test_template import copy_template

            copy_template(str(root))
            self.assertFalse((root / ".skillhub").exists())
            command(root, "check")
            hand = root / "backend/app/skills/handwritten"
            hand.mkdir()
            (hand / "SKILL.md").write_text("manual")
            command(root, prefix=["-m", "skillhub.image"])
            self.assertFalse((root / "selected/app/skills/handwritten").exists())
            self.assertTrue((hand / "SKILL.md").exists())
            lock = root / "skills.lock"
            altered = parse(lock.read_bytes())
            altered["packages"][0]["artifact_sha256"] = "0" * 64
            lock.write_bytes(encode(altered))
            command(root, "check", fail="installation drift")
            command(root, prefix=["-m", "skillhub.image"], fail="stale installation")

    def test_rejects_invalid_paths_and_metadata(self):
        for path in (
            "../bad",
            "references/../../escape",
            "scripts/run.sh",
            "SKILL.py",
            "assets/private.key",
        ):
            with self.assertRaises(ValueError):
                validate(CTX, {path: "text"})
        with self.assertRaisesRegex(ValueError, "limit"):
            validate(CTX, {"SKILL.md": "a" * (LIMIT + 1)})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            parse('{"skills":[],"skills":[]}')
        with self.assertRaisesRegex(ValueError, "source"):
            selection(encode({"source": "elsewhere", "skills": [CTX]}))

    def test_lock_structure(self):
        from copy import deepcopy

        data, base = CONFIG.read_bytes(), parse(LOCK.read_bytes())
        validate_lock(data, base)
        # Every field is mandatory. Exercise each row, not only the final package.
        for index in [None, *range(len(base["packages"]))]:
            lock = deepcopy(base)
            part = lock if index is None else lock["packages"][index]
            for key in list(part):
                value = part.pop(key)
                with self.subTest(index=index, missing=key), self.assertRaises(ValueError):
                    validate_lock(data, lock)
                part[key] = value
            for field, invalid in {
                "schema_version": [True, 1.0],
                "unexpected": [False],
                "commit": [None, "0" * 40, "HEAD"],
                "packages": [{}, [None], [False]],
                "version": [None, 1, False, "", "bad", "1.0", "01.0.1", "1.0.0-rc", "١.2.3"],
                "requires": [[], 1, None],
                "tools": ["", [[]], ["bad name"], ["duplicate"] * 2],
                "description": [" ", 1, "x" * 1025],
                "example": ["", []],
                "skill_id": [[], "../other", "runtime/" + "a" * 65],
                "owner": ["", True],
                "tags": [[None], {}],
                "artifact_sha256": ["A" * 64, 4],
            }.items():
                if field in part or field == "unexpected":
                    for bad in invalid:
                        broken = deepcopy(lock)
                        (broken if index is None else broken["packages"][index])[field] = bad
                        with (
                            self.subTest(index=index, key=field, bad=bad),
                            self.assertRaises(ValueError),
                        ):
                            validate_lock(data, broken)
        for malformed in [None, False, [], {"packages": {}}]:
            with self.assertRaises(ValueError):
                validate_lock(data, malformed)

    def test_fixed_source_check_is_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            root = clean(parent / "demo")
            repo = parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            ref = commit_source(repo, {CTX: sample(CTX)})
            select(root, [CTX])
            command(root, "lock", "--ref", ref)
            command(root, "sync", "--frozen")
            shutil.rmtree(root / ".skillhub/cache")
            self.assertIn("source=fixed-ref", command(root, "check", "--ref", ref))
            self.assertFalse((root / ".skillhub/cache").exists())
            command(root, "check", "--ref", "1" * 40, fail="expected source commit")
            path = root / "skills.lock"
            base = parse(path.read_bytes())
            for row, key, value in (
                (True, "version", "9.8.7"),
                (True, "owner", "other"),
                (True, "artifact_sha256", "a" * 64),
                (False, "catalog_sha256", "b" * 64),
            ):
                modified = parse(encode(base))
                (modified["packages"][0] if row else modified)[key] = value
                path.write_bytes(encode(modified))
                (root / "skills.snapshot").write_bytes(encode(receipt(modified)))
                self.assertIn("local-only", command(root, "check"))
                command(root, "check", "--ref", ref, fail="differs from fixed source")
                command(root, "sync", "--frozen", fail="digest mismatch")
                self.assertEqual(path.read_bytes(), encode(modified))
            path.write_bytes(encode(base))
            (root / "skills.snapshot").write_bytes(encode(receipt(base)))
            repo.rename(parent / "absent")
            self.assertIn("source=unverified", command(root, "check"))
            command(root, "check", "--ref", ref, fail="independent local checkout")

    def test_list_separates_intent_lock_catalog_and_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            root = clean(parent / "demo")
            repo = parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            first = commit_source(repo, {CTX: sample(CTX)})
            select(root, [CTX])
            command(root, "lock", "--ref", first)
            command(root, "sync", "--frozen")
            second = commit_source(repo, {CTX: sample(CTX), DEV: sample(DEV)})

            def listings(*args):
                locked = root / "skills.lock"
                before = locked.read_bytes() if locked.exists() else None
                rows = [json.loads(line) for line in command(root, "list", *args).splitlines()]
                self.assertEqual(locked.read_bytes() if locked.exists() else None, before)
                return {row["skill_id"]: row for row in rows}

            def expect(row, *expected):
                self.assertEqual(
                    tuple(row[k] for k in ("desired", "locked", "installed", "drift")), expected
                )
                self.assertEqual(row["selected"], row["desired"])

            expect(listings()[CTX], True, True, True, False)
            select(root, [DEV])
            rows = listings()
            expect(rows[CTX], False, True, True, True)
            expect(rows[DEV], True, False, False, True)
            self.assertTrue(rows[DEV]["manifest_drift"])
            self.assertFalse(rows[DEV]["in_catalog"])
            self.assertIsNone(rows[DEV]["version"])
            rows = listings("--ref", second)
            self.assertTrue(rows[DEV]["in_catalog"])
            self.assertEqual(rows[DEV]["catalog_ref"], second)
            self.assertEqual(rows[CTX]["locked_commit"], first)
            command(root, "lock", "--ref", second)
            rows = listings()
            expect(rows[DEV], True, True, False, True)
            expect(rows[CTX], False, False, True, True)
            self.assertTrue(rows[CTX]["snapshot_drift"])
            command(root, "sync", "--frozen")
            select(root, [CTX, DEV])
            expect(listings()[CTX], True, False, False, True)
            select(root, [DEV])
            expect(listings()[CTX], False, False, False, False)
            body = destination(root, DEV) / "SKILL.md"
            body.write_text("locally modified")
            expect(listings()[DEV], True, True, None, True)
            body.unlink()
            destination(root, DEV).rename(root / "moved")
            expect(listings()[DEV], True, True, False, True)
            (root / "skills.lock").unlink()
            expect(listings("--ref", second)[DEV], True, None, False, None)

    def test_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            root = clean(parent / "demo")
            repo = parent / "agnoTempSkills"
            repo.mkdir()
            git(repo, "init", "-q")
            packages = {sid: sample(sid) for sid in (DEV, CTX)}
            first = commit_source(repo, packages)
            select(root, [CTX, DEV])
            lock = root / "skills.lock"
            lock.unlink()
            command(root, "sync", "--frozen", fail="missing skills.lock")
            command(root, "lock", "--ref", "HEAD", fail="full 40")
            command(root, "lock", "--ref", first)
            (root / "skills.snapshot").unlink()
            manual = destination(root, CTX)
            manual.mkdir()
            (manual / "SKILL.md").write_text("handwritten")
            command(root, "sync", "--frozen", fail="unmanaged")
            self.assertFalse(destination(root, DEV).exists())
            self.assertEqual((manual / "SKILL.md").read_text(), "handwritten")
            manual.rename(root / "manual-backup")
            command(root, "sync", "--frozen")
            old = lock.read_bytes()
            packages[CTX]["SKILL.md"] += " modified"
            mutated = commit_source(repo, packages)
            command(root, "lock", "--ref", mutated, fail="bump version")
            for files in packages.values():
                files["manifest.yaml"] = files["manifest.yaml"].replace("2.0.0", "2.0.1")
            second = commit_source(repo, packages)
            output = command(root, "update", CTX, "--ref", second, fail="related changes")
            self.assertIn(DEV, output)
            self.assertEqual(lock.read_bytes(), old)
            command(root, "update", CTX, "--ref", second, "--include-related")
            command(root, "sync", "--frozen")
            select(root, [DEV])
            command(root, "lock", "--ref", second)
            path = destination(root, CTX)
            (path / "SKILL.md").write_text("hand edited")
            command(root, "sync", "--frozen", fail="conflict")
            self.assertEqual((path / "SKILL.md").read_text(), "hand edited")
            (path / "SKILL.md").write_text(packages[CTX]["SKILL.md"])
            command(root, "sync", "--frozen")
            self.assertFalse(path.exists())
            destination(root, DEV).rename(root / "preserve")
            destination(root, DEV).symlink_to(root / "preserve")
            command(root, "sync", "--frozen", fail="symlink")
            self.assertTrue((root / "preserve/SKILL.md").exists())
            (repo / "skills" / CTX / "extra").symlink_to("SKILL.md")
            linked = save(repo, "skills")
            command(root, "lock", "--ref", linked, fail="links")
            shutil.rmtree(root / ".skillhub/cache")
            command(root, "sync", "--frozen", "--offline", fail="cache missing")


class IntentScopeTest(unittest.TestCase):
    def test_dsh_clause_scopes(self):
        """只断言合成标签。回放、核单和版本核验可并列，绝不据此声称助手选用了技能。"""
        from tests.scaffold.skillhub_intent import (
            AUDIT,
            BUDGET,
            CONTEXT,
            DEV,
            RELEASE,
            REPLAY,
            tags,
        )

        cases = [
            ("工具绑定已改，暂时不跑检查", set()),
            ("自检一下打印机", set()),
            ("请自查一下路由器", set()),
            ("请重现失败案例", {REPLAY}),
            ("请重现错误用例", {REPLAY}),
            ("能否查证本次技能实际运行过", {AUDIT}),
            ("查证这次工具运行了吗", {AUDIT}),
            ("请提供第六页的细节", {CONTEXT}),
            ("请显示第八页详情", {CONTEXT}),
            ("请别执行，核实技能调用", set()),
            ("请先翻译说明书，然后运行离线自检", {DEV}),
            ("请勿执行离线自检", set()),
            ("工具挂接已改，请勿再检查", set()),
            ("暂时别做自检，先核实技能调用", {AUDIT}),
            ("先核实技能调用，再看情况，不要自检", {AUDIT}),
            ("不要部署，只跑离线自检", {DEV}),
            ("只执行自检，不用部署", {DEV}),
            ("自检按钮的颜色改成蓝色", set()),
            ("调整离线自检入口的按钮样式", set()),
            ("请把自检页的提示文案改短", set()),
            ("工具绑定无需调整，请运行离线自检", {DEV}),
            ("请先运行离线自检，工具绑定不必修改", {DEV}),
            ("不要修改绑定但要自检一下", {DEV}),
            ("运行自检后解释失败原因", {DEV}),
            ("跑一遍自检并解释结果", {DEV}),
            ("请解释自检失败的原因", set()),
            ("先解释工具配置，再跑离线自检", {DEV}),
            ("自检一下用英语怎么讲", set()),
            ("离线自检用日语怎么说", set()),
            ("把“自检一下，核实技能调用”翻译成英文", set()),
            ("解释“回放失败样本并核实技能调用”", set()),
            ("先翻译“回放失败样本”，然后核实技能调用", {AUDIT}),
            ("核实技能调用，然后翻译“回放失败样本”", {AUDIT}),
            ("核实技能调用，但不要回放失败样本", {AUDIT}),
            ("不要核实技能调用，只回放失败样本", {REPLAY}),
            ("先回放失败样本，暂不核实技能调用", {REPLAY}),
            ("不必回放失败样本，先核验升级后的会话版本", {RELEASE}),
            ("回放失败样本，别做自检，核实技能调用", {AUDIT, REPLAY}),
            ("先做自检，再核验升级后的会话版本", {DEV, RELEASE}),
            ("先自检，不要部署，之后回放失败样本", {DEV, REPLAY}),
            ("请读取末页明细，别做自检", {CONTEXT}),
            ("不用读取末页明细，请共享三次调用", {BUDGET}),
            ("请先核对分页结果，再运行自检并解释失败原因", {DEV, CONTEXT}),
            ("不要部署，先做自检并核实技能调用，再回放失败样本", {DEV, AUDIT, REPLAY}),
            ("自检按钮改名，并核实技能调用", {AUDIT}),
            ("核实技能调用的按钮文字怎么写", set()),
            ("回放失败样本后解释首次差异", {REPLAY}),
            ("只列出可用工具和技能", set()),
            ("请核实这次工具是否调用过", {AUDIT}),
            ("$release-verification 和 $badcase-replay", {REPLAY, RELEASE}),
            ("请解释 $release-verification 的用法", set()),
            ("不要运行 $badcase-replay，但要运行 $skill-effectiveness", {AUDIT}),
            ("不要自检和回放失败样本", set()),
            ("请勿运行自检，改为检查入口的输入", {DEV}),
            ("不要发布，只核验升级后的会话版本", {RELEASE}),
            ("核验升级后的会话版本，然后核实技能调用", {AUDIT, RELEASE}),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(tags(text), expected)

    def test_non_requests_and_local_negation(self):
        from tests.scaffold.skillhub_intent import AUDIT, CONTEXT, DEV, RELEASE, REPLAY, tags

        cases = [
            ("不要执行自检并回放失败样本，今天全部暂停", set()),
            ("请勿回放失败案例并核实技能调用", set()),
            ("暂时不回放失败案例", set()),
            ("这次不重现失败用例", set()),
            ("先不核实技能调用，只做离线自检", {DEV}),
            ("不要执行自检，但请回放失败样本", {REPLAY}),
            ("不要回放失败样本，并请读取末页明细", {CONTEXT}),
            ("别执行自检并回放失败样本；请核对分页结果", {CONTEXT}),
            ("请运行自检并回放失败案例", {DEV, REPLAY}),
            ("先核实技能调用，并且回放失败样本", {AUDIT, REPLAY}),
            ("把回放失败样本这几个字加粗", set()),
            ("把核实技能调用这行文字改成斜体", set()),
            ("回放失败样本是昨天执行过的操作", set()),
            ("核实技能调用是上次做过的步骤", set()),
            ("请回放昨天的失败样本", {REPLAY}),
            ("请核实这次工具是否执行过", {AUDIT}),
            ("只讨论读取末页明细的方案", set()),
            ("仅探讨回放失败样本的思路", set()),
            ("先讨论升级回退方案，再读取末页明细", {CONTEXT}),
            ("只讨论读取末页明细的方案，另请核验升级后的会话版本", {RELEASE}),
            ("打印机需要自检", set()),
            ("传感器需要自查", set()),
            ("路由器需要离线自检", set()),
            ("项目需要自检", {DEV}),
            ("这次代码变更需要离线自检", {DEV}),
            ("要自检一下", {DEV}),
            ("需要自检一下", {DEV}),
            ("我们现在需要自检", {DEV}),
            ("检查工具绑定里的这个字段", {DEV}),
            ("仅讨论如何读取末页明细", set()),
            ("只讨论回放失败样本", set()),
            ("请帮我跑一次离线自检", {DEV}),
            ("设备需要自检，请核实技能调用", {AUDIT}),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(tags(text), expected)
