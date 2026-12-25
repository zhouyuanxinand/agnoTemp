"""Create a fresh Docker staging tree, never modify the source tree."""

import shutil
from pathlib import Path

from .contract import parse, require
from .install import STATE, checksum, expected, receipt, target
from .source import CONFIG, LOCK, ROOT, safe, validate_lock


def stage(output):
    locked = parse(safe(LOCK).read_bytes())
    validate_lock(safe(CONFIG).read_bytes(), locked)
    require(
        parse(safe(STATE).read_bytes()) == receipt(locked), "stale installation: run sync --frozen"
    )
    app = ROOT / "backend/app"
    selected = {"__init__.py"}
    for sid, sha in expected(locked).items():
        if sid.startswith("runtime/"):
            folder = target(sid)
            require(
                checksum(folder) == sha,
                f"{sid}: restore verified runtime instructions before build",
            )
            selected.add(folder.name)

    def exclude(directory, names):
        return set(names) - selected if Path(directory) == app / "skills" else set()

    shutil.copytree(app, output, ignore=exclude)


if __name__ == "__main__":
    stage(ROOT / "selected/app")
