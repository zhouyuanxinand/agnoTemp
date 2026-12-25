"""Project commands for a reviewed local checkout."""

import argparse
import json
import subprocess
import sys

from .contract import encode, immutable, parse, require
from .host import compatible
from .install import exclusive, inspect_install, install, target
from .source import (
    CONFIG,
    LOCK,
    ROOT,
    commit,
    git,
    make_lock,
    read_source,
    resolve,
    safe,
    selection,
    validate_lock,
    write,
)


def diff(old, new):
    previous = {r["skill_id"]: r for r in old}
    current = {r["skill_id"]: r for r in new}
    changed = set()
    for sid in sorted(previous.keys() | current.keys()):
        a, b = previous.get(sid, {}), current.get(sid, {})
        if a == b:
            continue
        changed.add(sid)
        print(
            sid,
            "add" if not a else "remove" if not b else "replace",
            a.get("version"),
            "->",
            b.get("version"),
        )
        for key in ("tools", "requires", "data_class", "owner", "artifact_sha256"):
            if a.get(key) != b.get(key):
                print(" ", key, a.get(key), "->", b.get(key))
    return changed


def execute(args):
    command = args.command
    if command == "rollback":
        ref = commit(ROOT, args.ref)
        data = git(ROOT, "show", f"{ref}:skills.yaml")
        raw = git(ROOT, "show", f"{ref}:skills.lock")
    else:
        data = safe(CONFIG).read_bytes()
        raw = safe(LOCK).read_bytes() if safe(LOCK).exists() else None
    locked = parse(raw) if raw else None
    ids = selection(data)
    if command == "list":
        ref = args.ref or (locked and locked["commit"])
        require(ref, "list --ref <full commit> or lock first")
        for row in read_source(ref)[0]:
            if (
                (not args.kind or args.kind == row["kind"])
                and (not args.tag or args.tag in row["tags"])
                and (not args.capability or args.capability in row["requires"]["capabilities"])
            ):
                print(json.dumps(dict(row, selected=row["skill_id"] in ids), ensure_ascii=False))
        return
    if command in {"lock", "update"}:
        if command == "update":
            require(locked and args.id in ids, "lock selected skills first")
            validate_lock(data, locked)
        candidate = make_lock(data, args.ref, *read_source(args.ref))
        prior = locked["packages"] if locked else []
        immutable(prior, candidate["packages"])
        changed = diff(prior, candidate["packages"])
        compatible(candidate)
        print("commit", args.ref)
        if args.dry_run:
            return
        if command == "update":
            require(args.id in changed, "target unchanged")
            require(
                changed == {args.id} or args.include_related,
                "related changes: review and pass --include-related",
            )
        write(LOCK, encode(candidate) + b"\n")
        return
    require(locked, "missing skills.lock: restore reviewed pair or run lock --ref <commit>")
    validate_lock(data, locked)
    if command == "check":
        inspect_install(locked, checking=True)
        compatible(locked)
    else:
        files = resolve(data, locked, args.offline)
        compatible(locked)
        restore = {"lock": raw, "config": data} if command == "rollback" else None
        install(locked, files, restore)
    print("commit", locked["commit"])
    for row in locked["packages"]:
        print(
            row["skill_id"],
            row["version"],
            target(row["skill_id"]).relative_to(ROOT),
            row["artifact_sha256"],
        )


def main():
    parser = argparse.ArgumentParser(prog="python -m skillhub")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "lock", "update", "rollback", "sync", "check"):
        cmd = commands.add_parser(name)
        if name == "list":
            for field in ("kind", "tag", "capability"):
                cmd.add_argument("--" + field)
        if name == "update":
            cmd.add_argument("id")
            cmd.add_argument("--include-related", action="store_true")
        if name in {"lock", "update", "rollback", "list"}:
            cmd.add_argument("--ref", required=name != "list")
        if name in {"lock", "update"}:
            cmd.add_argument("--dry-run", action="store_true")
        if name == "sync":
            cmd.add_argument("--frozen", action="store_true", required=True)
        if name in {"sync", "rollback"}:
            cmd.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    try:
        with exclusive():
            execute(args)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ImportError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
    ) as e:
        print(
            f"SkillHub {args.command}: {e}. Check approved local checkout, locked dependencies and reviewed files.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
