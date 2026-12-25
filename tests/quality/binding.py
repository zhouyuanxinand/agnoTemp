"""在一次性进程中核对项目投影与真实 Agno 消费者，禁止从默认值推断已加载版本。"""

import re
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from app import skills

from skillhub.contract import description, digest, encode, parse, require, split
from skillhub.install import checksum, receipt
from skillhub.source import safe, validate_lock
from tests.scaffold.skillhub_baseline import CTX, destination


@dataclass(frozen=True)
class Identity:
    name: str
    version: str
    commit: str
    artifact: str
    installed: str
    body: str


@dataclass(frozen=True)
class Binding:
    expected: Identity
    consumer: skills.InstructionSkills | Path

    def read(self):
        """每次请求都从同一个消费者重新读取正文，包括跨升级持有的实例。"""
        if isinstance(self.consumer, Path):
            # 开发包仅由离线驱动显式读取，绝不暴露给 Agno。
            text = safe(self.consumer).read_bytes().decode()
            require(
                description(text, self.expected.name)
                and digest(text.split("---", 2)[2].strip().encode()) == self.expected.body
                and "python -m tests selfcheck --group skill-effectiveness" in text,
                "development drift",
            )
            return self.expected
        (tool,) = self.consumer.get_tools()
        require(tool.name == "get_skill_instructions", "unexpected tool")
        loaded = parse(tool.entrypoint(self.expected.name))
        if not loaded.get("instructions") or not loaded.get("skill_name"):
            raise LookupError
        require(
            loaded["skill_name"] == self.expected.name
            and digest(loaded["instructions"].encode()) == self.expected.body,
            "stale consumer",
        )
        return self.expected


def bind(root, sid=CTX):
    locked = parse(safe(root / "skills.lock").read_bytes())
    validate_lock(safe(root / "skills.yaml").read_bytes(), locked)
    state = parse(safe(root / "skills.snapshot").read_bytes())
    require(state == receipt(locked), "stale snapshot")
    row = next((r for r in locked["packages"] if r["skill_id"] == sid), None)
    if not row or not row.get("version"):
        raise LookupError
    kind, name = split(sid)
    require(re.fullmatch(r"\d+\.\d+\.\d+", row["version"]), "identity")
    folder = destination(root, sid)
    text = safe(folder / "SKILL.md").read_bytes().decode()
    actual = digest(encode({"SKILL.md": text}))
    require(checksum(folder) == actual == row["installed_sha256"], "projection drift")
    require(description(text, name) == row["description"], "description drift")
    body = digest(text.split("---", 2)[2].strip().encode())
    identity = Identity(
        name, row["version"], locked["commit"], row["artifact_sha256"], actual, body
    )
    if kind == "development":
        require(name == "skill-effectiveness", "unsupported development probe")
        return Binding(identity, folder / "SKILL.md")
    with patch.object(skills, "ROOT", folder.parent):
        consumer = skills.load_skills((name,))
    require(consumer.get_skill_names() == [name], "candidate mismatch")
    return Binding(identity, consumer)
