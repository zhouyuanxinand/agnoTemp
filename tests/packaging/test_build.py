"""用临时替身验证构建与容器入口，不触碰真实镜像和归档。"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def find_bash() -> str | None:
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            bash = Path(git).parents[1] / "bin/bash.exe"
            if bash.is_file():
                return str(bash)
        return None
    return shutil.which("bash")


BASH = find_bash()
MOVE = """#!/bin/bash
set -eu
case "$FAIL:${!#}" in
    publish-tar:*.tar|publish-report:*.verification.json)
        exit 18 ;;
esac
exec "$REAL_MV" "$@"
"""
DOCKER = """#!/bin/bash
set -eu
case "$1" in
    version)
        test "$3" = '{{.Server.Version}}'
        if [[ "$FAIL" == engine ]]; then echo 1.11.1; else echo 29.7.2; fi
        exit 0 ;;
    image)
        test "$2" = inspect
        if [[ "$FAIL" == mismatch && -f loaded ]]; then echo other; else echo expected; fi
        exit 0 ;;
    load)
        test "$2" = -i
        test -f "$3.verification.json"
        if [[ "$FAIL" == load ]]; then exit 17; fi
        touch loaded
        exit 0 ;;
esac
echo "$1" >> calls
case "$1" in
    build)
        if [[ "$FAIL" == build ]]; then exit 13; fi
        ;;
    save)
        test "$2" = -o
        echo 'new archive' > "$3"
        if [[ "$FAIL" == save ]]; then exit 14; fi
        ;;
    *) exit 15 ;;
esac
"""

# 只在本文件替换归档工具，保留原来的文本哨兵。真实 TAR 转换见 test_docker_archive.py。
PACKER = """#!/bin/bash
set -eu
if [[ "$1" == scripts/check_boundaries.py ]]; then
    test "$2" = --action
    test "$3" = docker
    if [[ "$FAIL" == boundary ]]; then exit 2; fi
    exit 0
fi
test "$1" = scripts/docker_archive.py
case "$2" in
    check-engine)
        if [[ "$3" == 1.11.1 ]]; then exit 15; fi ;;
    convert)
        cp "$3" "$4"
        if [[ "$FAIL" == convert ]]; then exit 16; fi
        test "$6" = 29.7.2
        test "${10}" = expected
        echo digest > "$4.sha256"
        echo verified > "$4.verification.json" ;;
    *) exit 20 ;;
esac
"""


def run_entrypoint(environment: dict[str, str], *, nginx_first=False) -> subprocess.CompletedProcess:
    # 只替换进程和容器工作目录，保留入口脚本的环境设置与退出处理。
    if nginx_first:
        services = """
python() { exec sleep 15; }
nginx() { return 0; }
"""
    else:
        services = """
python() { echo "$AGENT_HOST:$AGENT_PORT"; return 23; }
nginx() { exec sleep 15; }
"""
    command = 'cd() { [[ "$1" == /app ]]; }\n' + services + 'source deploy/entrypoint.sh\n'
    return subprocess.run(
        [BASH, "-c", command],
        cwd=ROOT,
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


@unittest.skipUnless(BASH, "需要 Bash，Windows 可使用 Git Bash")
class BuildTest(unittest.TestCase):
    def test_nginx_exiting_on_its_own_stops_backend(self):
        result = run_entrypoint({}, nginx_first=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Nginx exited (status 0)", result.stderr)

    def test_container_uses_nginx_upstream_with_local_env(self):
        result = run_entrypoint({"AGENT_HOST": "0.0.0.0", "AGENT_PORT": "7778"})
        self.assertEqual(result.returncode, 23, result.stderr)
        listener = result.stdout.strip()
        self.assertEqual(listener, "127.0.0.1:7777")
        nginx = (ROOT / "deploy/nginx.conf").read_text(encoding="utf-8")
        # 只匹配生效的单行指令，允许缩进、额外空白和行尾注释。
        active = {" ".join(line.partition("#")[0].split()) for line in nginx.splitlines()}
        for directive in (
            f"proxy_pass http://{listener};",
            "client_max_body_size 1m;",
            "include /etc/nginx/agno-routes/*.conf;",
            "proxy_set_header Host $http_host;",
            "gzip off;",
            "proxy_next_upstream off;",
            "proxy_buffering off;",
            "proxy_read_timeout 120s;",
            "proxy_hide_header X-Run-Key;",
        ):
            self.assertIn(directive, active)

    def run_script(self, stage: str, expected: int, calls: list[str], *, existing=True):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            project = work / "project with spaces"
            project.mkdir()
            script = project / "build_.sh"
            shutil.copy(ROOT / "build_.sh", script)
            # 服务副本可能使用不同的归档名。
            name = next(
                line.removeprefix("archive=")
                for line in script.read_text(encoding="utf-8").splitlines()
                if line.startswith("archive=")
            )
            archive = project / name
            if existing:
                archive.write_text("previous archive", encoding="utf-8")
            fake = work / "bin/docker"
            fake.parent.mkdir()
            fake.write_text(DOCKER, encoding="utf-8", newline="\n")
            fake.chmod(0o755)
            packer = work / "bin/fake-packer"
            packer.write_text(PACKER, encoding="utf-8", newline="\n")
            packer.chmod(0o755)
            move = work / "bin/mv"
            move.write_text(MOVE, encoding="utf-8", newline="\n")
            move.chmod(0o755)
            (project / "calls").touch()
            checksum = project / f"{name}.sha256"
            report = project / f"{name}.verification.json"
            if existing:
                for path in (checksum, report):
                    path.write_text("previous", encoding="utf-8")
            completed = subprocess.run(
                [
                    BASH,
                    "--noprofile",
                    "--norc",
                    "-c",
                    'export REAL_MV="$(command -v mv)"; '
                    'export PATH="$PWD/bin:$PATH"; '
                    '[[ "$(command -v docker)" == "$PWD/bin/docker" ]] || exit 99; '
                    'bash "project with spaces/build_.sh"',
                ],
                cwd=work,
                env={**os.environ, "FAIL": stage, "PYTHON": "fake-packer"},
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(completed.returncode, expected, completed.stderr)
            self.assertEqual((project / "calls").read_text().splitlines(), calls)
            if not existing:
                self.assertEqual(list(project.glob(f"{name}*")), [])
                self.assertEqual(list(project.glob(f".{name}.*")), [])
                return
            self.assertEqual(
                archive.read_text(encoding="utf-8").strip(),
                "previous archive" if stage else "new archive",
            )
            self.assertEqual(list(project.glob(f".{name}.*")), [])
            self.assertEqual(checksum.read_text().strip(), "previous" if stage else "digest")
            self.assertEqual(report.read_text().strip(), "previous" if stage else "verified")

    def test_boundary_refusal_stops_before_build(self):
        self.run_script("boundary", 2, [])

    def test_old_engine_stops_before_build(self):
        self.run_script("engine", 15, [])

    def test_build_failure_skips_save(self):
        self.run_script("build", 13, ["build"])

    def test_save_failure_preserves_archive(self):
        self.run_script("save", 14, ["build", "save"])

    def test_success_replaces_archive(self):
        self.run_script("", 0, ["build", "save"])

    def test_conversion_failure_preserves_archive(self):
        self.run_script("convert", 16, ["build", "save"])

    def test_load_failure_preserves_archive(self):
        self.run_script("load", 17, ["build", "save"])

    def test_load_id_mismatch_preserves_archive(self):
        self.run_script("mismatch", 1, ["build", "save"])

    def test_failed_publication_restores_previous_trio(self):
        for stage in ("publish-report", "publish-tar"):
            with self.subTest(stage=stage):
                self.run_script(stage, 18, ["build", "save"])

    def test_first_publication_failure_leaves_no_sidecars(self):
        self.run_script("publish-tar", 18, ["build", "save"], existing=False)
