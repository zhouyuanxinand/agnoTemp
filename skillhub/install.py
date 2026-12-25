"""Serialize installers and journal atomic directory exchanges on macOS and Linux."""

import ctypes
import fcntl
import os
import shutil
import sys
from contextlib import contextmanager

from .contract import LIMIT, RESOURCE, digest, encode, parse, require, split
from .source import CONFIG, HOME, LOCK, ROOT, safe, write

STATE = ROOT / "skills.snapshot"
META = {"config": CONFIG, "lock": LOCK, "snapshot": STATE}
STAGE = HOME / "staging"
JOURNAL = HOME / "pending"


def target(key):
    if key in META:
        return safe(META[key])
    kind, name = split(key)
    parent = ".agents/skills" if kind == "development" else "backend/app/skills"
    return safe(ROOT / parent / name)


def checksum(path):
    safe(path)
    if not path.exists():
        return None
    if path.is_file():
        return digest(path.read_bytes())
    require(path.is_dir(), f"{path}: unexpected object")
    development = path.parent in (ROOT / ".agents/skills", STAGE / "development")
    files = {}
    for child in path.rglob("*"):
        safe(child)
        name = child.relative_to(path).as_posix()
        if development and child.is_dir() and name in {"agents", "references", "assets"}:
            require(any(child.iterdir()), f"{path}: local conflict empty {name}")
            continue
        extra = development and (name == "agents/openai.yaml" or RESOURCE.fullmatch(name))
        require(
            child.is_file()
            and (name == "SKILL.md" or extra)
            and child.stat().st_size <= LIMIT
            and not child.stat().st_mode & 0o111,
            f"{path}: local conflict {name}",
        )
        files[name] = child.read_bytes().decode()
    return digest(encode(files))


def exchange(left, right):
    """Both objects exist. Exchange them in one syscall without an empty interval."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, fd = libc.renameatx_np, -2
    else:
        rename, fd = libc.renameat2, -100
    if rename(fd, os.fsencode(left), fd, os.fsencode(right), 2):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def switch(key, before, after):
    path = target(key)
    staged = safe(STAGE / key)
    require(
        checksum(path) == before and checksum(staged) == after,
        f"{key}: conflict during transaction, inspect staging",
    )
    if before is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged.rename(path)
    elif after is None:
        staged.parent.mkdir(parents=True, exist_ok=True)
        path.rename(staged)
    else:
        exchange(path, staged)


def recover():
    if safe(JOURNAL).exists():
        changes = parse(JOURNAL.read_bytes())
        for key, (before, after) in reversed(list(changes.items())):
            if checksum(target(key)) != before:
                switch(key, after, before)
        JOURNAL.unlink()
        print("recovered previous installation")
    if safe(STAGE).exists():
        shutil.rmtree(STAGE)


@contextmanager
def exclusive():
    safe(HOME).mkdir(exist_ok=True)
    with safe(HOME / "mutex").open("a") as mutex:
        try:
            fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ValueError("concurrent SkillHub operation: retry later") from e
        recover()
        yield


def expected(locked):
    return {r["skill_id"]: r["installed_sha256"] for r in locked["packages"]}


def receipt(locked):
    return {"lock_sha256": digest(encode(locked)), "managed": expected(locked)}


def inspect_install(locked, checking=False):
    state = parse(safe(STATE).read_bytes()) if safe(STATE).exists() else {}
    prior = state.get("managed", {})
    wanted = expected(locked)
    require(isinstance(prior, dict), "invalid skills.snapshot")
    changes = {}
    for sid in sorted(prior.keys() | wanted.keys()):
        split(sid)
        path = target(sid)
        actual = checksum(path)
        require(
            actual is None or (sid in prior and actual == prior[sid]),
            f"{sid}: unmanaged or locally modified conflict at {path}. Preserve it before sync",
        )
        if actual != wanted.get(sid):
            changes[sid] = (actual, wanted.get(sid))
    if checking:
        require(
            not changes and state == receipt(locked),
            f"installation drift {list(changes)}: run sync --frozen",
        )
    return changes


def install(locked, files, restore=None):
    changes = inspect_install(locked)
    metadata = {"snapshot": encode(receipt(locked)) + b"\n"}
    if restore:
        metadata.update(restore)
    for key, data in metadata.items():
        old = checksum(target(key))
        if old != digest(data):
            changes[key] = (old, digest(data))
    if not changes:
        print("unchanged")
        return
    try:
        for key, (_, after) in changes.items():
            staged = safe(STAGE / key)
            if after is not None:
                if key in metadata:
                    write(staged, metadata[key])
                else:
                    for name, content in files[key].items():
                        write(staged / name, content.encode())
                    if key.startswith("runtime/"):
                        from agno.skills import LocalSkills
                        from agno.skills.errors import SkillError

                        try:
                            loaded = LocalSkills(path=str(staged), validate=True).load()
                        except SkillError as error:
                            raise ValueError(f"{key}: validate SKILL.md against Agno") from error
                        require(
                            [s.name for s in loaded] == [staged.name],
                            f"{key}: invalid runtime instructions",
                        )
            require(checksum(staged) == after, f"{key}: staging failed")
        write(JOURNAL, encode(changes))
        for key, (before, after) in changes.items():
            switch(key, before, after)
        JOURNAL.unlink()
    finally:
        recover()
