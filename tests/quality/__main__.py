"""在 selfcheck 隔离子进程中按需装载，缺少依赖时也给出组摘要。"""

import os
import shutil
import subprocess
import sys
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version

from scripts.check_boundaries import ROOT
from tests.selfcheck import OPTIONAL

from . import FAIL, UNKNOWN, Report


def run(group):
    report = Report(group)
    required = ()
    try:
        if group != "badcase-replay":
            if sys.platform not in ("linux", "darwin") or version("agno") != "2.5.5":
                raise NotImplementedError
            sys.path.insert(0, str(ROOT / "backend"))
        if group == "release-verification":
            if not shutil.which("git"):
                raise FileNotFoundError
            # 临时 Git 仓不继承调用方的索引、钩子或签名设置。
            for key in list(os.environ):
                if key.startswith("GIT_"):
                    del os.environ[key]
            os.environ.update(
                GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL=""
            )
        module = import_module(f"tests.quality.{OPTIONAL[group]}")
        required = module.REQUIRED
        module.verify(report)
    except (ImportError, PackageNotFoundError, FileNotFoundError, NotImplementedError, LookupError):
        report.check(UNKNOWN, hint="检查平台、模板文件、Git 和 backend 锁定依赖")
    except (OSError, subprocess.SubprocessError):
        report.check(UNKNOWN, hint="检查临时目录权限、原子交换与子进程时限")
    except Exception:
        # 包括子命令的输出、夹具正文和绝对路径均不进入用户报告。
        report.check(FAIL, hint="复验该步的锁、契约和探针")
    return report.finish(required)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1]))
