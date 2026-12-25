"""离线证据断言。只输出探针定义的静态标签和计数，不打印工具原文。"""

from collections import Counter

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"


class Report:
    def __init__(self, group):
        self.group = group
        self.counts = Counter()
        self.observed = {}
        self.first = None
        self.case, self.step = "environment", "dependencies"

    def at(self, case, step):
        self.case, self.step = case, step

    def check(self, actual, expected=PASS, *, detail="", hint="核对该步的绑定、输入和回执"):
        """样本可以预期失败或未知；相同断言重复上报不能抵消漏测。"""
        key = self.case, self.step
        if key in self.observed:
            actual = "duplicate"
        valid = actual in (PASS, FAIL, UNKNOWN)
        if not valid:
            detail = f"reason={actual} {detail}"
            actual = FAIL
        self.observed[key] = actual
        verdict = PASS if valid and actual == expected else UNKNOWN if actual == UNKNOWN else FAIL
        self.counts[verdict] += 1
        line = f"case={self.case} step={self.step} expected={expected} actual={actual}"
        print(f"{line} {detail} 断言={verdict}")
        if verdict != PASS and self.first is None:
            self.first = f"{line} {detail} next={hint}"

    def finish(self, required):
        if not self.first:
            for key in sorted(set(required) - self.observed.keys()):
                self.at(*key)
                self.check(UNKNOWN, hint="补跑缺失的必验步骤")
            if not required or PASS not in self.observed.values():
                self.at("coverage", "positive")
                self.check(UNKNOWN, hint="至少取得一个完整正例")
        code = int(self.first is not None)
        if self.first:
            print(f"首个问题 {self.first}")
        print(
            f"[断言汇总] {self.group} PASS={self.counts[PASS]} FAIL={self.counts[FAIL]} "
            f"UNKNOWN={self.counts[UNKNOWN]} exit={code} · 仅限本次离线探针"
        )
        return code
