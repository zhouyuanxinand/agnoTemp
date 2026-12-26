"""按入口核对人工编写的 JSONL 用例，不从被测实现生成预期结果。"""

import json
import re
import sys
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from hashlib import sha256
from http.client import HTTPException
from itertools import islice
from pathlib import Path
from statistics import median
from time import perf_counter
from urllib.error import HTTPError
from uuid import uuid4

from tests.integration.smoke import check_target, local_service, same_json

MAX_CONCURRENCY = 16


def _cases(root: Path, entry_id: str) -> list[dict]:
    rules_path = Path(__file__).resolve().parents[2] / "backend/app/resources/agent_id.json"
    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    if (
        not re.fullmatch(rules["pattern"], entry_id)
        or entry_id in rules["reservedNames"]
        or any(part in rules["reservedParts"] for part in entry_id.split("_"))
    ):
        raise RuntimeError("入口 ID 无效")
    path = root / f"{entry_id}.jsonl"
    if not path.is_file() or path.is_symlink():
        raise RuntimeError(f"请先提供 tests/evals/{path.name}")
    rows = []
    ids = set()
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            raise RuntimeError(f"{path.name} 第 {number} 行不是有效 JSON") from None
        if (
            not isinstance(row, dict)
            or row.keys() != {"id", "input", "expected"}
            or not isinstance(row["id"], str)
            or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", row["id"])
            or row["id"] in ids
            or not isinstance(row["input"], dict)
            or not isinstance(row["expected"], dict)
        ):
            raise RuntimeError(f"{path.name} 第 {number} 行字段无效或 ID 重复")
        ids.add(row["id"])
        rows.append(row)
    if not rows:
        raise RuntimeError(f"{path.name} 缺少评测用例")
    return rows


def _run_cases(cases, execute, concurrency):
    if concurrency == 1:
        yield from map(execute, cases)
        return
    # 只提交有空位的用例。发生传输或交付检查异常时，等已发出的请求结束，不续发。
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        submissions = (pool.submit(execute, case) for case in cases)
        pending = set(islice(submissions, concurrency))
        failure = None
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                if error := future.exception():
                    failure = failure or error
                else:
                    yield future.result()
            if failure is None:
                pending.update(islice(submissions, len(done)))
        if failure is not None:
            raise failure


def evaluate(
    port: int,
    entry_id: str,
    root: Path = Path(__file__).parent,
    *,
    verify_delivery: Callable[[Callable, str, dict], bool | None] | None = None,
    concurrency: int = 1,
    run_timeout: int = 10,
    report_json: bool = False,
) -> None:
    """每条用例只执行一次。启用并发前须确保用例和交付检查互相独立。"""
    if not 1 <= concurrency <= MAX_CONCURRENCY or not 1 <= run_timeout <= 3600:
        raise ValueError("评测并发数或等待时限超出范围")
    cases = _cases(root, entry_id)
    request, entries, _ = local_service(port, run_timeout=run_timeout)
    if entry_id not in entries:
        raise RuntimeError(f"未注册入口 {entry_id}")
    check_target(entry_id, entries[entry_id], request)
    path = entries[entry_id]["json_path"]
    diagnostics = sys.stderr if report_json else sys.stdout

    def execute(case):
        # 等不到响应头时也能按客户端生成的标识联查服务日志。
        request_id = uuid4().hex
        started = perf_counter()
        try:
            with request(path, case["input"], correlation_id=request_id) as response:
                correlation = response.headers.get("X-Correlation-ID", "")
                result = json.load(response)
        except (OSError, HTTPException, ValueError) as exc:
            reason = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
            if isinstance(exc, HTTPError):
                exc.close()
            print(
                f"{case['id']} · JSON 未确认 · {reason} · correlation_id={request_id}",
                file=diagnostics,
            )
            if isinstance(exc, ValueError):
                raise RuntimeError("未收到有效 JSON，请核对服务日志。") from None
            raise
        accepted = same_json(result, case["expected"])
        checked = perf_counter()
        finished = checked
        stage = "JSON"
        if accepted and verify_delivery is not None:
            stage = "交付"
            try:
                accepted = verify_delivery(request, case["id"], result)
            except Exception as exc:
                # 使用方的异常可能包含文件内容或私有地址。结果未知时停止，不重发任务。
                line = f"{case['id']} · 交付检查异常 · {type(exc).__name__}"
                print(f"{line} · correlation_id={request_id}", file=diagnostics)
                raise RuntimeError(line) from None
            finished = perf_counter()
        status = "通过" if accepted is True else "失败" if accepted is False else "未验证"
        line = f"{case['id']} · {stage}{status} · {(finished - started) * 1000:.1f} ms"
        if stage == "交付":
            line += (
                f" · JSON {(checked - started) * 1000:.1f} ms"
                f" · 交付检查 {(finished - checked) * 1000:.1f} ms"
            )
        if re.fullmatch(r"[a-f0-9]{32}", correlation):
            line += f" · correlation_id={correlation}"
        record = {
            "id": case["id"],
            "passed": accepted,
            "duration_ms": round((finished - started) * 1000, 2),
            "correlation_id": request_id if correlation == request_id else None,
        }
        return case["id"], accepted, started, finished, record if report_json else line

    not_passed = []
    unverified = 0
    passed_ms = []
    records = []
    batch_start, batch_end = float("inf"), 0.0
    try:
        for key, accepted, started, finished, detail in _run_cases(cases, execute, concurrency):
            if report_json:
                records.append(detail)
            else:
                print(detail)
            batch_start = min(batch_start, started)
            batch_end = max(batch_end, finished)
            if accepted is True:
                passed_ms.append((finished - started) * 1000)
            else:
                not_passed.append(key)
                if accepted is not False:
                    unverified += 1
    except (OSError, HTTPException, RuntimeError):
        # 仅把已完成项写到诊断流。stdout 留给完整批次，异常和失败退出码保持不变。
        if records:
            partial = {"complete": False, "cases": sorted(records, key=lambda row: row["id"])}
            print(json.dumps(partial), file=diagnostics)
        raise
    scope = "仅 JSON" if verify_delivery is None else "JSON 与交付"
    seconds = batch_end - batch_start
    throughput = f"{len(passed_ms) / seconds:.3f} 次/秒" if seconds > 0 else "无"
    latency = f"{median(passed_ms):.1f} ms" if passed_ms else "无"
    if report_json:
        dataset = json.dumps(cases, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        print(
            json.dumps(
                {
                    "entry_id": entry_id,
                    "dataset_sha256": sha256(dataset.encode()).hexdigest(),
                    "delivery_checked": verify_delivery is not None,
                    "concurrency": concurrency,
                    "run_timeout": run_timeout,
                    "passed": len(passed_ms),
                    "failed": len(not_passed) - unverified,
                    "unverified": unverified,
                    "batch_ms": round(seconds * 1000, 2),
                    "passed_median_ms": round(median(passed_ms), 2) if passed_ms else None,
                    "passed_per_second": (
                        round(len(passed_ms) / seconds, 3) if seconds > 0 else None
                    ),
                    "cases": sorted(records, key=lambda row: row["id"]),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(
            f"{scope} · 通过 {len(passed_ms)}/{len(cases)} · 失败 {len(not_passed) - unverified}"
            f" · 未验证 {unverified} · 批次 {seconds * 1000:.1f} ms · 通过用例中位数 {latency}"
            f" · 并发上限 {concurrency} · 有效吞吐量 {throughput}"
        )
    if not_passed:
        raise RuntimeError("评测失败 · " + ", ".join(not_passed))
