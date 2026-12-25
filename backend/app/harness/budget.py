"""由服务端选择限额，每次最外层运行独立分配。仅在同一个事件循环内共享。"""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from starlette.types import ASGIApp, Receive, Scope, Send


@dataclass(frozen=True, kw_only=True)
class RunLimits:
    tools: int | None = None
    concurrency: int | None = None
    tokens: int | None = None
    per_turn: int | None = None

    def __post_init__(self):
        for n in (self.tools, self.concurrency, self.tokens, self.per_turn):
            if n is not None and (type(n) is not int or n < 1):
                raise ValueError("执行预算需要正整数")
        if (self.tokens is None) != (self.per_turn is None) or (
            self.tokens and self.per_turn > self.tokens
        ):
            raise ValueError("请同时指定 tokens 和不超过它的 per_turn")

    @contextmanager
    def activate(self):
        token = _policy.set(self)
        try:
            yield
        finally:
            _policy.reset(token)


_policy = ContextVar[RunLimits | None]("run_limits", default=None)
_slot_owner = ContextVar("slot_owner", default=None)


class BudgetMiddleware:
    """覆盖完整 ASGI 响应，包括最后一个流式事件。客户端不能修改限额。"""

    def __init__(self, app: ASGIApp, limits: RunLimits):
        self.app = app
        self.limits = limits

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        with self.limits.activate():
            await self.app(scope, receive, send)


class BudgetExceeded(Exception):
    """只包含稳定的内部错误码。"""


class Budget:
    def __init__(self, limits: RunLimits):
        self.limits = limits
        self.remaining = limits.tokens
        self.calls = 0
        self.failure = None
        self.slots = asyncio.BoundedSemaphore(limits.concurrency) if limits.concurrency else None

    def check(self):
        if self.failure:
            raise BudgetExceeded(self.failure)

    def _stop(self, code):
        self.failure = code
        raise BudgetExceeded(code)

    def reserve_tool(self):
        # 同一事件循环中，检查与扣减之间没有 await。即便工具失败也耗用次数。
        self.check()
        if self.limits.tools and self.calls >= self.limits.tools:
            self._stop("TOOL_BUDGET_EXCEEDED")
        self.calls += 1

    @asynccontextmanager
    async def slot(self, name):
        # 协调器等待成员时不占叶子工具槽，避免单槽委派自锁。
        if not self.slots or name in {"delegate_task_to_member", "delegate_task_to_members"}:
            yield
            return
        if _slot_owner.get() is self:
            self._stop("NESTED_TOOL_LIMIT")
        async with self.slots:
            self.check()
            token = _slot_owner.set(self)
            try:
                yield
            finally:
                _slot_owner.reset(token)

    def reserve_turn(self):
        self.check()
        if self.remaining is not None:
            if self.remaining < self.limits.per_turn:
                self._stop("TOKEN_BUDGET_EXCEEDED")
            self.remaining -= self.limits.per_turn

    def settle(self, incoming, outgoing):
        # 缺少任一分项或调用中断均不退款。已知下界比预留更高时补扣。
        if self.remaining is None:
            return
        used = (incoming or 0) + (outgoing or 0)
        if incoming is None or outgoing is None or incoming < 0 or outgoing < 0:
            used = max(self.limits.per_turn, incoming or 0, outgoing or 0)
        self.remaining += self.limits.per_turn - used
        if self.remaining < 0:
            # 让 SDK 先登记已经发生的模型用量。后续工具、模型与成功终态均会检查。
            self.failure = "TOKEN_BUDGET_EXCEEDED"


def current_budget() -> Budget | None:
    limits = _policy.get()
    return Budget(limits) if limits else None
