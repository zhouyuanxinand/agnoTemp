"""Project commands for a reviewed local checkout."""

import argparse
import json
import subprocess
import sys

from .contract import digest, encode, immutable, parse, require, split
from .host import compatible
from .install import STATE, checksum, exclusive, inspect_install, install, receipt, target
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
    validate_digest,
    validate_lock,
    validate_structure,
    verify_source,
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


def list_packages(args, data, ids, locked):
    ref = args.ref if args.ref is not None else locked and locked["commit"]
    require(ref, "list --ref <full commit> or lock first")
    rows = {r["skill_id"]: r for r in read_source(ref)[0]}
    prior = {r["skill_id"]: r for r in locked["packages"]} if locked else {}
    state = {}
    if safe(STATE).exists():
        state = parse(STATE.read_bytes())
        require(
            isinstance(state, dict)
            and state.keys() == {"managed", "lock_sha256"}
            and isinstance(state["managed"], dict),
            "invalid skills.snapshot",
        )
        validate_digest(state["lock_sha256"])
    managed = state.get("managed", {})
    for sid, sha in managed.items():
        split(sid)
        validate_digest(sha)

    manifest_drift = (
        None if not locked else (digest(data) != locked["manifest_sha256"] or ids != list(prior))
    )
    snapshot_drift = state != receipt(locked) if locked else None
    for sid in sorted(rows.keys() | prior.keys() | managed.keys() | set(ids)):
        row = rows.get(sid, {"skill_id": sid, "kind": split(sid)[0], "version": None})
        if (
            (args.kind and args.kind != row["kind"])
            or (args.tag and args.tag not in row.get("tags", []))
            or (
                args.capability
                and args.capability not in row.get("requires", {}).get("capabilities", [])
            )
        ):
            continue
        desired = sid in ids
        previous = prior.get(sid)
        pinned = sid in prior if locked else None
        # A lock can be ahead of disk. Only count a managed projection we actually read.
        try:
            actual = checksum(target(sid))
            installed = False if actual is None else True if actual == managed.get(sid) else None
        except (ValueError, OSError):
            installed, actual = None, None
        drift = (
            None
            if not locked
            else (
                desired != pinned
                or installed != pinned
                or installed != (sid in managed)
                or (pinned and actual != previous["installed_sha256"])
            )
        )
        print(
            json.dumps(
                dict(
                    row,
                    catalog_ref=ref,
                    in_catalog=sid in rows,
                    desired=desired,
                    selected=desired,
                    locked=pinned,
                    locked_commit=locked and locked["commit"],
                    locked_version=previous and previous["version"],
                    installed=installed,
                    actual_sha256=actual,
                    drift=drift,
                    manifest_drift=manifest_drift,
                    snapshot_drift=snapshot_drift,
                ),
                ensure_ascii=False,
            )
        )


def execute(args):
    command = args.command
    if command == "rollback":
        ref = commit(ROOT, args.ref)
        data = git(ROOT, "show", f"{ref}:skills.yaml")
        raw = git(ROOT, "show", f"{ref}:skills.lock")
    else:
        data = safe(CONFIG).read_bytes()
        raw = safe(LOCK).read_bytes() if safe(LOCK).exists() else None
    locked = parse(raw) if raw is not None else None
    if raw is not None and command in {"list", "lock"}:
        validate_structure(locked)
    ids = selection(data)
    if command == "list":
        return list_packages(args, data, ids, locked)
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
    if command == "check":
        if args.ref is not None:
            verify_source(data, locked, args.ref)
        else:
            validate_lock(data, locked)
        inspect_install(locked, checking=True)
        compatible(locked)
        print(
            "source=fixed-ref verified" if args.ref is not None else "local-only source=unverified"
        )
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
        if name == "check":
            cmd.add_argument("--ref", help="verify against an independently reviewed source SHA")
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
        IndexError,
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
