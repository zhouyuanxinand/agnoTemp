"""显式投影业务事实，按主题回忆或按页读取。禁止将原始消息交给存储。"""

import json
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from secrets import token_hex
from threading import Lock
from time import monotonic

from agno.agent import Agent
from agno.compression.manager import CompressionManager

from app.harness.execution import active_run

_MISSING = '{"available":false}'
_scope = ContextVar("history_scope", default=None)
_PAGE_SIZE = 5


def _project(row: Mapping, fields: Sequence[str]) -> dict:
    if not fields or isinstance(fields, str) or len(fields) > 12:
        raise ValueError("请显式选择最多 12 个非敏感字段")
    result = {}
    for key in fields:
        if not isinstance(key, str) or not 1 <= len(key) <= 64 or key not in row:
            raise ValueError("上下文字段无效或缺失")
        value = row[key]
        if type(value) not in (str, int, float, bool) or len(str(value)) > 256:
            raise ValueError("只允许短标量，长字段请先提炼")
        result[key] = value
    json.dumps(result, allow_nan=False)
    return result


class BriefHistory:
    """每个已授权主体、会话、组件和主题只保留最后一份结构化摘要。"""

    def __init__(self, fields: Sequence[str], *, ttl_seconds: int = 900, capacity: int = 128):
        if any(type(n) is not int or n <= 0 for n in (ttl_seconds, capacity)):
            raise ValueError("保留时间和容量必须为正整数")
        if isinstance(fields, str) or not fields:
            raise ValueError("请显式指定摘要字段")
        self.fields = tuple(fields)
        self.ttl = ttl_seconds
        self.capacity = capacity
        self._items = OrderedDict()
        self._lock = Lock()

    @contextmanager
    def bind(self, *, principal: str, session: str, component: str):
        """仅由已完成归属校验的服务端调用，禁止绑定请求中的自报身份。"""
        key = (principal, session, component)
        if not all(isinstance(s, str) and s.strip() and len(s) <= 128 for s in key):
            raise ValueError("缺少有效的会话归属")
        token = _scope.set((self, key))
        try:
            yield
        finally:
            _scope.reset(token)

    def _expire(self):
        now = monotonic()
        while self._items and next(iter(self._items.values()))[0] <= now:
            self._items.popitem(last=False)

    def remember(self, topic: str, verified: Mapping):
        """仅供业务代码在核验终态后调用，不注册为模型工具。"""
        scope = _scope.get()
        if not scope or scope[0] is not self or not topic.strip() or len(topic) > 128:
            raise ValueError("缺少有效会话或主题")
        key = (*scope[1], topic)
        brief = _project(verified, self.fields)
        with self._lock:
            self._expire()
            self._items[key] = (monotonic() + self.ttl, brief)
            self._items.move_to_end(key)
            if len(self._items) > self.capacity:
                self._items.popitem(last=False)

    def _lookup(self, key):
        with self._lock:
            self._expire()
            item = self._items.get(key)
            return (
                json.dumps({"available": True, "facts": item[1]}, ensure_ascii=False)
                if item
                else _MISSING
            )


def recall_history(agent: Agent, topic: str) -> str:
    """按精确主题读取本会话最新核实的事实。不可用时请求补充信息。"""
    scope = _scope.get()
    if not scope or scope[1][2] != agent.id:
        return _MISSING
    return scope[0]._lookup((*scope[1], topic))


async def summarize_rows(
    agent: Agent, rows: Sequence[Mapping], *, fields: Sequence[str], key_facts: Mapping
) -> str:
    """由业务工具调用。仅保留白名单列和业务端提炼的必要事实。"""
    run = active_run.get()
    if run is None or len(rows) > 1000 or len(run.pages) >= 4:
        return _MISSING
    facts = _project(key_facts, tuple(key_facts))
    projected = [_project(row, fields) for row in rows]
    handle = token_hex(16)
    run.pages[handle] = (agent, projected)
    return json.dumps(
        {
            "available": True,
            "handle": handle,
            "facts": facts,
            "count": len(rows),
            "pages": (len(rows) + _PAGE_SIZE - 1) // _PAGE_SIZE,
        },
        ensure_ascii=False,
    )


async def read_result_page(agent: Agent, handle: str, page: int) -> str:
    """按摘要中的句柄和从 1 开始的页码读取本次查询的结果。"""
    run = active_run.get()
    item = run.pages.get(handle) if run else None
    if not item or item[0] is not agent or page < 1:
        return _MISSING
    start = (page - 1) * _PAGE_SIZE
    rows = item[1][start : start + _PAGE_SIZE]
    if not rows:
        return _MISSING
    return json.dumps(
        {"available": True, "handle": handle, "page": page, "rows": rows}, ensure_ascii=False
    )


class PageCompression(CompressionManager):
    """使用 Agno 的模型调用前扩展点，保留摘要与最新一页，不调用摘要模型。"""

    @staticmethod
    def _old_pages(messages):
        # 同一批并行读取的页都应至少展示一轮。只折叠较早批次。
        latest = None
        old = []
        batch = 0
        for message in reversed(messages):
            if message.role == "assistant":
                batch += 1
            if (
                message.role == "tool"
                and message.tool_name == "read_result_page"
                and not message.tool_call_error
            ):
                if latest is None:
                    latest = batch
                elif batch != latest:
                    old.append(message)
        return old

    def should_compress(self, messages, *args, **kwargs):
        return any(m.compressed_content is None for m in self._old_pages(messages))

    async def ashould_compress(self, messages, *args, **kwargs):
        return self.should_compress(messages)

    def compress(self, messages, **kwargs):
        for msg in self._old_pages(messages):
            if msg.compressed_content is None:
                # 工具调用和结果须成对保留。原始调用中已有句柄及页码。
                msg.content = msg.compressed_content = "旧页已收起，需要时重新读取。"

    async def acompress(self, messages, **kwargs):
        self.compress(messages)
