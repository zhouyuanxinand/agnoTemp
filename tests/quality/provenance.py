"""从指定 Git 对象独立取包，不能从待验锁或本机快照反推来源。"""

from dataclasses import asdict, dataclass

from skillhub.contract import LIMIT, catalog, digest, encode, require
from skillhub.source import commit, git, make_lock, validate_lock


@dataclass(frozen=True)
class Package:
    ref: str
    rows: list
    files: dict
    projection: dict
    version: str
    artifact: str


# 只由真实 Git 读取路径登记，独立保存不可变摘要。即使调用方修改嵌套字典也不能自证。
_verified: dict[tuple[str, str], str] = {}


def _fingerprint(package):
    return digest(encode(asdict(package)))


def source_expectations(repo, ref, ids):
    commit(repo, ref)
    packages = {}
    entries = git(repo, "ls-tree", "-rlz", ref, "--", "skills", "catalog.json").split(b"\0")[:-1]
    require(len(entries) <= 1024, "source size limit")
    size = 0
    index = None
    for entry in entries:
        meta, path = entry.decode().split("\t", 1)
        mode, kind, oid, length = meta.split()
        require(mode == "100644" and kind == "blob", "source mode")
        size += int(length)
        require(size <= 8 * 1024 * 1024 and int(length) <= LIMIT, "source size limit")
        data = git(repo, "cat-file", "blob", oid)
        if path == "catalog.json":
            index = data
            continue
        prefix, stage, name, relative = path.split("/", 3)
        files = packages.setdefault(f"{stage}/{name}", {})
        require(prefix == "skills" and relative not in files, "source path")
        files[relative] = data.decode()
    rows = catalog(packages)
    require(index == encode(rows) + b"\n", "source catalog")
    expected = {}
    for row in rows:
        sid = row["skill_id"]
        if sid not in ids:
            continue
        files = packages[sid]
        projected = {k: v for k, v in files.items() if k not in ("manifest.yaml", row["evals"])}
        expected[sid] = Package(ref, rows, files, projected, row["version"], digest(encode(files)))
    require(sorted(expected) == sorted(ids), "source selection")
    for sid, package in expected.items():
        _verified[ref, sid] = _fingerprint(package)
    return expected


def compare_lock(data, locked, ref, expected):
    require(isinstance(expected, dict) and expected, "source missing")
    for sid, package in expected.items():
        require(
            isinstance(package, Package)
            and package.ref == ref
            and _verified.get((ref, sid)) == _fingerprint(package),
            "unverified source package",
        )
    require(
        isinstance(locked, dict)
        and locked.get("commit") == ref
        and isinstance(locked.get("packages"), list)
        and all(isinstance(r, dict) for r in locked["packages"])
        and [r.get("skill_id") for r in locked["packages"]] == sorted(expected),
        "lock selection",
    )
    validate_lock(data, locked)
    files = {sid: p.files for sid, p in expected.items()}
    rows = next(iter(expected.values())).rows
    rebuilt = make_lock(data, ref, rows, files)
    for row, original in zip(locked["packages"], rebuilt["packages"], strict=True):
        require(row["installed_sha256"] == original["installed_sha256"], "projection drift")
    require(encode(locked) == encode(rebuilt), "package identity drift")
