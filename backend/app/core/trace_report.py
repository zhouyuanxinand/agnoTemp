"""只读查询本机 Agno 追踪。用 python -m app.core.trace_report --help 查看参数。"""

import argparse
import json
import math
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .config import APP_DIR, REVISION_PATTERN, trace_path
from .observability import CORRELATION_ID, public_fields
from .profile import select_profile

_STAGE_FIELDS = {
    "model.finished": ("component_id", "provider", "model_id"),
    "tool.finished": ("component_id", "tool_name"),
    "workflow.step.finished": ("step_name",),
}
_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens")
_RUN_TOTALS = (
    "model_calls",
    "metered_calls",
    "tool_calls",
    "tool_errors",
    "workflow_steps",
    "step_errors",
    *_TOKENS,
)


def _metrics(rows, totals):
    counts = Counter(row["outcome"] for row in rows)
    item = {key: counts[key] for key in ("success", "error", "timeout", "cancelled")}
    for field, label in (("duration_ms", "p95_ms"), ("ttft_ms", "p95_ttft_ms")):
        if field == "ttft_ms" and not totals:
            continue
        values = sorted(row[field] for row in rows if field in row)
        item[label] = values[math.ceil(0.95 * len(values)) - 1] if values else None
    for field in totals:
        values = [row[field] for row in rows if field in row]
        item[field] = sum(values) if values else None
    return item


def _stages(details):
    groups = defaultdict(list)
    for name, row in details:
        labels = tuple((key, row[key]) for key in _STAGE_FIELDS[name] if key in row)
        groups[name, labels].append(row)
    result = []
    for (name, labels), rows in sorted(groups.items()):
        model = name == "model.finished"
        durations = [row["duration_ms"] for row in rows if "duration_ms" in row]
        item = dict(name=name, **dict(labels), calls=len(rows), timed_calls=len(durations))
        item["total_ms"] = round(sum(durations), 2) if durations else None
        item.update(_metrics(rows, _TOKENS if model else ()))
        if model:
            item["metered_calls"] = sum(
                "input_tokens" in row and "output_tokens" in row for row in rows
            )
            item["cache_read_reports"] = sum("cache_read_tokens" in row for row in rows)
            item["reasoning_reports"] = sum("reasoning_tokens" in row for row in rows)
        result.append(item)
    return result


def _summary(roots, *, by_protocol=False, by_revision=False, details=None):
    groups = defaultdict(list)
    labels = ["entry_kind", "entry_id"]
    if by_protocol:
        labels.append("protocol")
    if by_revision:
        labels.extend(("version", "revision", "config_revision"))
    for trace_id, row in roots:
        groups[tuple(row.get(key) or "" for key in labels)].append((trace_id, row))
    entries = []
    for keys, group in sorted(groups.items()):
        rows = [row for _, row in group]
        item = {key: value or None for key, value in zip(labels, keys, strict=True)}
        item["runs"] = len(rows)
        item.update(_metrics(rows, _RUN_TOTALS))
        # 旧追踪没有按轮计量的记录，不能把它们当成零轮。
        if any("metered_calls" not in row for row in rows):
            item["metered_calls"] = None
        if details is not None:
            item["stages"] = _stages(
                detail for trace_id, _ in group for detail in details[trace_id]
            )
        entries.append(item)
    return {"runs": len(roots), "entries": entries}


def _root_fields(data):
    fields = json.loads(data)
    item = public_fields(fields)
    version = fields.get("service.version")
    if isinstance(version, str) and re.fullmatch(REVISION_PATTERN, version):
        item["version"] = version
    identifier = fields.get("correlation_id")
    if isinstance(identifier, str) and CORRELATION_ID.fullmatch(identifier):
        item["correlation_id"] = identifier
    upstream = fields.get("upstream_trace_id")
    if isinstance(upstream, str) and re.fullmatch(r"[a-f0-9]{32}", upstream):
        item["upstream_trace_id"] = upstream
    return item


def report(
    path: Path,
    *,
    limit=100,
    trace_id=None,
    correlation_id=None,
    protocol=None,
    entry_id=None,
    outcome=None,
    error_code=None,
    revision=None,
    config_revision=None,
    min_ms=None,
    list_runs=False,
    sort=None,
    by_protocol=False,
    by_revision=False,
    by_stage=False,
    since=None,
    until=None,
):
    """只用根 Span 筛选、排序和统计公开运行。相同关联 ID 取最近结束的一条。"""
    empty = [] if trace_id or correlation_id else _summary([])
    if not path.exists():
        return {"store": "missing", "items": [], "has_more": False} if list_runs else empty
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agno_spans'"
        ).fetchone():
            return (
                {"store": "uninitialized", "items": [], "has_more": False} if list_runs else empty
            )
        if correlation_id:
            match = db.execute(
                "SELECT trace_id FROM agno_spans WHERE parent_span_id IS NULL "
                "AND json_extract(attributes, '$.correlation_id') = ? ORDER BY end_time DESC LIMIT 1",
                (correlation_id,),
            ).fetchone()
            if not match:
                return []
            trace_id = match[0]
        if trace_id:
            rows = db.execute(
                "SELECT name, span_id, parent_span_id, start_time, attributes "
                "FROM agno_spans WHERE trace_id = ? ORDER BY start_time",
                (trace_id,),
            )
            result = []
            for name, span, parent, start, data in rows:
                fields = public_fields(json.loads(data)) if parent else _root_fields(data)
                item = dict(
                    fields,
                    name=name,
                    trace_id=trace_id,
                    span_id=span,
                    parent_span_id=parent,
                    start_time=start,
                )
                result.append(item)
            return result
        query = "SELECT trace_id, attributes, end_time FROM agno_spans WHERE parent_span_id IS NULL"
        params = []
        for key, value in (
            ("protocol", protocol),
            ("entry_id", entry_id),
            ("outcome", outcome),
            ("error_code", error_code),
            ("revision", revision),
            ("config_revision", config_revision),
        ):
            if value is not None:
                query += f" AND json_extract(attributes, '$.{key}') = ?"
                params.append(value)
        if min_ms is not None:
            query += " AND json_extract(attributes, '$.duration_ms') >= ?"
            params.append(min_ms)
        if since:
            query += " AND end_time >= ?"
            params.append(since)
        if until:
            query += " AND end_time < ?"
            params.append(until)
        order = "end_time DESC, trace_id DESC"
        if sort == "slowest":
            order = "json_extract(attributes, '$.duration_ms') DESC, " + order
        rows = db.execute(query + f" ORDER BY {order} LIMIT ?", [*params, limit + int(list_runs)])
        if list_runs:
            items = [
                dict(_root_fields(data), trace_id=trace, end_time=end) for trace, data, end in rows
            ]
            return {"store": "ready", "items": items[:limit], "has_more": len(items) > limit}
        roots = [(trace, _root_fields(data)) for trace, data, _ in rows]
        details = None
        if by_stage and roots:
            # 先筛选根运行，再一次取齐它们的阶段。并行阶段、工具和步骤都不计入根用量。
            details = defaultdict(list)
            ids = [trace for trace, _ in roots]
            spans = db.execute(
                "SELECT trace_id, name, attributes FROM agno_spans WHERE parent_span_id IS NOT NULL "
                f"AND trace_id IN ({','.join('?' for _ in ids)})",
                ids,
            )
            for trace, name, data in spans:
                if name in _STAGE_FIELDS:
                    details[trace].append((name, public_fields(json.loads(data))))
        return _summary(
            roots,
            by_protocol=by_protocol or bool(protocol),
            by_revision=by_revision,
            details=details,
        )


def _utc_time(value: str) -> str:
    """与 Agno 存储的 UTC ISO 字符串对齐，保留微秒精度。"""
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is not None:
            return timestamp.astimezone(UTC).isoformat()
    except (ValueError, OverflowError):
        pass
    raise argparse.ArgumentTypeError("请使用带时区的 ISO 8601 时间，如 2026-01-01T00:00:00Z")


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读查询本机已采样的运行汇总、列表或单次 Span")
    parser.add_argument(
        "--profile", choices=["dev", "test", "prod"], help="默认跟随 SPRING_PROFILES_ACTIVE"
    )
    query = parser.add_mutually_exclusive_group()
    query.add_argument("--limit", type=int, default=100, help="根运行条数，默认 100，最多 1000")
    query.add_argument("--trace-id", type=str.lower, help="查询 32 位十六进制追踪 ID")
    query.add_argument("--correlation-id", help="查询关联 ID 对应的最近一次运行")
    parser.add_argument("--list", dest="list_runs", action="store_true", help="列出根运行及追踪 ID")
    parser.add_argument(
        "--sort", choices=["recent", "slowest"], help="列表按最近结束（默认）或耗时降序"
    )
    parser.add_argument("--entry-id", help="精确匹配入口 ID")
    parser.add_argument(
        "--protocol", choices=["json", "agui", "events", "native"], help="只选指定协议"
    )
    parser.add_argument("--outcome", choices=["success", "error", "timeout", "cancelled"])
    parser.add_argument("--error-code", help="根运行的错误码")
    parser.add_argument("--min-ms", type=float, help="根运行耗时下限，含该值")
    parser.add_argument("--revision", help="代码构建标识")
    parser.add_argument("--config-revision", help="配置版本标识")
    parser.add_argument("--by-protocol", action="store_true", help="按入口和协议分别汇总")
    parser.add_argument("--by-revision", action="store_true", help="按代码与配置版本分别汇总")
    parser.add_argument(
        "--by-stage", action="store_true", help="在每个入口下分列模型、工具和步骤的耗时与用量"
    )
    parser.add_argument("--since", type=_utc_time, help="运行结束时间下限，含该时刻，须带时区")
    parser.add_argument("--until", type=_utc_time, help="运行结束时间上限，不含该时刻，须带时区")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 1000:
        parser.error("--limit 必须在 1 至 1000 之间")
    if args.min_ms is not None and (not math.isfinite(args.min_ms) or args.min_ms < 0):
        parser.error("--min-ms 必须是非负有限数")
    if args.trace_id is not None and not re.fullmatch(r"[a-fA-F0-9]{32}", args.trace_id):
        parser.error("追踪 ID 格式不正确")
    if args.correlation_id is not None and not CORRELATION_ID.fullmatch(args.correlation_id):
        parser.error("关联 ID 格式不正确")
    grouping = args.by_protocol or args.by_stage or args.by_revision
    if args.sort and not args.list_runs:
        parser.error("--sort 只能用于 --list")
    if args.list_runs and grouping:
        parser.error("--list 不能与汇总分组同时使用")
    if args.trace_id or args.correlation_id:
        filters = (
            args.entry_id,
            args.protocol,
            args.outcome,
            args.error_code,
            args.min_ms,
            args.revision,
            args.config_revision,
            args.since,
            args.until,
        )
        if args.list_runs or grouping or any(value is not None for value in filters):
            parser.error("列表、分组和筛选不能与单次运行查询同时使用")
    if args.since and args.until and args.since >= args.until:
        parser.error("--since 必须早于 --until")
    try:
        options = vars(args)
        profile = options.pop("profile") or select_profile(os.environ)
        rows = report(trace_path(APP_DIR, profile), **options)
    except (sqlite3.Error, OSError, ValueError, KeyError):
        parser.error("无法查询，请检查环境、追踪库格式和读取权限")
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
