"""Read fixed objects only. Never check out a package or execute source-repo code."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

from .contract import (
    LIMIT,
    MANIFEST_FIELDS,
    RESOURCE,
    RULE,
    catalog,
    digest,
    encode,
    parse,
    require,
    split,
    validate_manifest,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "../agnoTempSkills"
REPO = ROOT.parent / "agnoTempSkills"
HOME = ROOT / ".skillhub"
CONFIG = ROOT / "skills.yaml"
LOCK = ROOT / "skills.lock"


def safe(path):
    require(path.resolve() == path and not path.is_symlink(), f"refuse symlink: {path}")
    return path


def write(path, data):
    safe(path)
    if path.is_file() and path.stat().st_size == len(data) and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="",
    )
    return subprocess.check_output(
        ["git", "-C", str(safe(repo)), *args], env=env, timeout=15, stderr=subprocess.PIPE
    )


def commit(repo, ref):
    require(
        isinstance(ref, str) and re.fullmatch("[0-9a-f]{40}", ref),
        "supply a full 40-character commit SHA",
    )
    require(
        safe(repo / ".git").exists()
        and git(repo, "rev-parse", "--show-toplevel").decode().strip() == str(repo),
        "use an independent local checkout",
    )
    require(git(repo, "cat-file", "-t", ref) == b"commit\n", "expected a commit")
    return ref


def read_source(ref):
    commit(REPO, ref)
    entries = git(REPO, "ls-tree", "-rlz", ref, "--", "skills", "catalog.json").split(b"\0")[:-1]
    require(len(entries) <= 1024, "source limit exceeded")
    packages = {}
    index = None
    size = 0
    for line in entries:
        meta, path = line.decode().split("\t", 1)
        mode, kind, oid, length = meta.split()
        require(
            mode == "100644" and kind == "blob",
            f"{path}: remove links, submodules or executable modes",
        )
        size += int(length)
        require(int(length) <= LIMIT and size <= 8 * 1024 * 1024, f"{path}: size limit")
        data = git(REPO, "cat-file", "blob", oid)
        if path == "catalog.json":
            require(index is None, "duplicate index")
            index = data
            continue
        prefix, stage, name, relative = path.split("/", 3)
        sid = f"{stage}/{name}"
        split(sid)
        files = packages.setdefault(sid, {})
        require(prefix == "skills" and relative not in files, f"{path}: duplicate or invalid path")
        files[relative] = data.decode()
    rows = catalog(packages)
    require(
        index == encode(rows) + b"\n", "catalog drift: regenerate at source and review a new commit"
    )
    return rows, packages


def selection(data):
    config = parse(data)
    require(
        isinstance(config, dict)
        and set(config) == {"source", "skills"}
        and config["source"] == SOURCE,
        "source not approved: use ../agnoTempSkills",
    )
    ids = config["skills"]
    require(isinstance(ids, list), "expected a list of skill IDs")
    for sid in ids:
        split(sid)
    require(len(ids) == len(set(ids)), "use unique skill IDs")
    return sorted(ids)


def projection(files):
    """Only validated development packages may include interface or text resources."""
    return {
        name: text
        for name, text in files.items()
        if name in {"SKILL.md", "agents/openai.yaml"} or RESOURCE.fullmatch(name)
    }


def make_lock(data, ref, rows, packages):
    items = []
    for sid in selection(data):
        row = next((r for r in rows if r["skill_id"] == sid), None)
        require(row and sid in packages, f"{sid} unavailable: review selected commit")
        items.append({**row, "installed_sha256": digest(encode(projection(packages[sid])))})
    return {
        "schema_version": 1,
        "source": SOURCE,
        "commit": ref,
        "manifest_sha256": digest(data),
        "catalog_sha256": digest(encode(rows)),
        "build_rule": RULE,
        "tool_contract": "1",
        "packages": items,
    }


LOCK_FIELDS = {
    "schema_version",
    "source",
    "commit",
    "manifest_sha256",
    "catalog_sha256",
    "build_rule",
    "tool_contract",
    "packages",
}
ROW_FIELDS = MANIFEST_FIELDS | {"description", "example", "artifact_sha256", "installed_sha256"}


def validate_digest(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value), "invalid digest")


def validate_structure(locked):
    """Validate the previous lock independently of the user's current selection."""
    require(isinstance(locked, dict) and locked.keys() == LOCK_FIELDS, "invalid lock fields")
    require(
        locked["source"] == SOURCE
        and type(locked["schema_version"]) is int
        and locked["schema_version"] == 1
        and locked["build_rule"] == RULE
        and locked["tool_contract"] == "1",
        "unsupported source or contract",
    )
    ref = locked["commit"]
    require(
        isinstance(ref, str) and re.fullmatch("[a-f0-9]{40}", ref) and ref != "0" * 40,
        "invalid commit",
    )
    validate_digest(locked["manifest_sha256"])
    validate_digest(locked["catalog_sha256"])
    require(isinstance(locked["packages"], list), "invalid packages")
    ids = []
    for row in locked["packages"]:
        require(isinstance(row, dict) and row.keys() == ROW_FIELDS, "invalid lock package fields")
        sid = row["skill_id"]
        validate_manifest(sid, {k: row[k] for k in MANIFEST_FIELDS})
        summary, example = row["description"], row["example"]
        require(
            isinstance(summary, str)
            and summary.strip()
            and summary.isprintable()
            and len(summary) <= 1024
            and isinstance(example, str)
            and example.strip(),
            f"{sid}: invalid description/example",
        )
        validate_digest(row["artifact_sha256"])
        validate_digest(row["installed_sha256"])
        ids.append(sid)
    require(ids == sorted(set(ids)), "duplicate or unsorted locked packages")
    return ids


def validate_lock(data, locked):
    ids = validate_structure(locked)
    require(
        locked["manifest_sha256"] == digest(data) and ids == selection(data),
        "manifest drift: review and lock --ref <commit>",
    )


def verify_source(data, locked, ref):
    """Rebuild from a separately supplied pin without reading or populating the cache."""
    validate_lock(data, locked)
    require(ref == locked["commit"], "lock differs from expected source commit")
    rebuilt = make_lock(data, ref, *read_source(ref))
    require(encode(rebuilt) == encode(locked), "lock differs from fixed source")


def resolve(data, locked, offline):
    validate_lock(data, locked)
    ref = locked["commit"]
    cache = HOME / "cache" / digest(SOURCE.encode()) / ref
    paths = {r["skill_id"]: cache / r["artifact_sha256"] for r in locked["packages"]}
    index = cache / locked["catalog_sha256"]
    if offline:
        missing = [sid for sid, path in paths.items() if not safe(path).is_file()]
        require(
            not missing and safe(index).is_file(),
            f"offline cache missing {missing or list(paths)}: restore local Git source and run sync --frozen",
        )
        for sid, path in paths.items():
            require(path.stat().st_size <= LIMIT, f"{sid}: cache size limit")
        require(index.stat().st_size <= LIMIT, "catalog size limit")
        packages = {sid: parse(path.read_bytes()) for sid, path in paths.items()}
        rows = parse(index.read_bytes())
        require(digest(encode(rows)) == locked["catalog_sha256"], "cache catalog digest mismatch")
        if packages:
            require(
                encode(catalog(packages)) == encode([r for r in rows if r["skill_id"] in paths]),
                "cached package digest mismatch: rerun sync --frozen",
            )
    else:
        rows, packages = read_source(ref)
    require(
        encode(make_lock(data, ref, rows, packages)) == encode(locked),
        "lock digest mismatch: restore reviewed files",
    )
    if not offline:
        write(index, encode(rows))
        for sid, path in paths.items():
            write(path, encode(packages[sid]))
    return {sid: projection(packages[sid]) for sid in paths}
