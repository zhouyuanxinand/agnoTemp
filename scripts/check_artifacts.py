"""按 .gitattributes 的 local-only 规则拒绝提交或推送本机产物。只读文件名。"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str, data: bytes = b"") -> bytes:
    return subprocess.run(
        ["git", *args], cwd=ROOT, input=data, stdout=subprocess.PIPE, check=True
    ).stdout


def outgoing(destination: str) -> bytes:
    """Git 通过标准输入传入每个待更新引用。逐提交检查，覆盖先添加再删除的文件。"""
    paths = set()
    for update in sys.stdin:
        _, local, _, remote = update.split()
        if not local.strip("0"):
            continue
        revisions = [local]
        if remote.strip("0"):
            revisions.append("^" + remote)
        elif re.fullmatch(r"[\w.-]+", destination):
            # 新引用没有旧 SHA。仅排除同一远端已知的历史，不使用其他仓库的分支。
            revisions.extend(["--not", f"--remotes={destination}"])
        names = git(
            "log",
            "--format=",
            "--name-only",
            "--relative",
            "--no-renames",
            "--diff-filter=AMT",
            "-m",
            "-z",
            *revisions,
            "--",
            ".",
        )
        paths.update(filter(None, names.split(b"\0")))
    return b"".join(name + b"\0" for name in sorted(paths))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="只检查本次暂存的新增和修改")
    mode.add_argument(
        "--push", nargs="?", const="", metavar="REMOTE", help="从 pre-push 读取本次推送的提交范围"
    )
    args = parser.parse_args()
    if args.push is not None:
        paths = outgoing(args.push)
    elif args.staged:
        paths = git(
            "diff",
            "--cached",
            "--relative",
            "--name-only",
            "--no-renames",
            "--diff-filter=AMT",
            "-z",
            "--",
            ".",
        )
    else:
        paths = git("ls-files", "-z", "--", ".")
    if not paths:
        return 0
    result = git("check-attr", "--cached", "-z", "--stdin", "local-only", data=paths)
    fields = iter(result.rstrip(b"\0").split(b"\0"))
    private = [
        name for name, _, value in zip(fields, fields, fields, strict=True) if value == b"set"
    ]
    if private:
        print(
            "已阻止本机日志、追踪库或私有配置进入仓库。请检查暂存区和待推送提交。", file=sys.stderr
        )
        for name in private:
            print(repr(name.decode("utf-8", "replace")), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
