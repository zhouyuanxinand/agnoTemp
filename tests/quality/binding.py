"""在一次性进程中核对项目投影与真实 Agno 消费者，禁止从默认值推断已加载版本。"""

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from app import skills

from skillhub.contract import description, digest, encode, parse, require, split
from skillhub.install import checksum, receipt
from skillhub.source import safe, selection, validate_lock
from tests.scaffold.skillhub_baseline import CTX, destination

from .provenance import compare_lock, source_expectations


@dataclass(frozen=True)
class Identity:
    name: str
    version: str
    commit: str
    artifact: str
    installed: str
    body: str


@dataclass(frozen=True)
class Observation:
    """消费者实际返回的字段只有名称和正文。"""

    name: str
    body: str


@dataclass(frozen=True)
class Binding:
    expected: Identity
    consumer: skills.InstructionSkills | Path
    source: Identity | None

    def read(self):
        """每次请求都从同一个消费者重新读取正文，包括跨升级持有的实例。"""
        if self.source is not None:
            require(self.expected == self.source, "source identity drift")
        if isinstance(self.consumer, Path):
            # 开发包仅由离线驱动显式读取，绝不暴露给 Agno。
            text = safe(self.consumer).read_bytes().decode()
            description(text, self.expected.name)
            observed = Observation(
                text.splitlines()[1].removeprefix("name: "),
                digest(text.split("---", 2)[2].strip().encode()),
            )
            require(
                observed.body == self.expected.body
                and "python -m tests selfcheck --group skill-effectiveness" in text,
                "development drift",
            )
            return observed
        (tool,) = self.consumer.get_tools()
        require(tool.name == "get_skill_instructions", "unexpected tool")
        loaded = parse(tool.entrypoint(self.expected.name))
        if not loaded.get("instructions") or not loaded.get("skill_name"):
            raise LookupError
        observed = Observation(loaded["skill_name"], digest(loaded["instructions"].encode()))
        require(
            observed.name == self.expected.name and observed.body == self.expected.body,
            "stale consumer",
        )
        return observed


def bind(root, sid=CTX, *, sources=None):
    locked = parse(safe(root / "skills.lock").read_bytes())
    data = safe(root / "skills.yaml").read_bytes()
    validate_lock(data, locked)
    state = parse(safe(root / "skills.snapshot").read_bytes())
    require(state == receipt(locked), "stale snapshot")
    row = next((r for r in locked["packages"] if r["skill_id"] == sid), None)
    if not row or not row.get("version"):
        raise LookupError
    kind, name = split(sid)
    folder = destination(root, sid)
    text = safe(folder / "SKILL.md").read_bytes().decode()
    actual = digest(encode({"SKILL.md": text}))
    require(checksum(folder) == actual == row["installed_sha256"], "projection drift")
    require(description(text, name) == row["description"], "description drift")
    body = digest(text.split("---", 2)[2].strip().encode())
    identity = Identity(
        name, row["version"], locked["commit"], row["artifact_sha256"], actual, body
    )
    repo = root.parent / "agnoTempSkills"
    ref = locked["commit"]
    source = None
    if sources is not None or repo.exists():
        # 回退断源时只允许使用断源前对同一 Git 对象的独立读数。
        packages = (
            sources.get(ref)
            if sources is not None
            else source_expectations(repo, ref, selection(data))
        )
        compare_lock(data, locked, ref, packages)
        package = packages[sid]
        projected = package.projection
        source = Identity(
            name,
            package.version,
            package.ref,
            package.artifact,
            digest(encode(projected)),
            digest(projected["SKILL.md"].split("---", 2)[2].strip().encode()),
        )
        require(identity == source, "source mismatch")
    if kind == "development":
        require(name == "skill-effectiveness", "unsupported development probe")
        return Binding(identity, folder / "SKILL.md", source)
    with patch.object(skills, "ROOT", folder.parent):
        consumer = skills.load_skills((name,))
    require(consumer.get_skill_names() == [name], "candidate mismatch")
    return Binding(identity, consumer, source)
