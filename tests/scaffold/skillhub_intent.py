"""Offline labels for synthetic examples only. This module is never installed or routed."""

import re
import unicodedata

DEV = "development/agno-selfcheck"
CONTEXT = "runtime/task-context"
BUDGET = "runtime/bounded-investigation"

AUDIT = "development/skill-effectiveness"
REPLAY = "development/badcase-replay"
RELEASE = "development/release-verification"
QUALITY = {
    AUDIT: re.compile(
        r"(?:核实|核对|确认|查证|验证).{0,8}(?:技能|工具).{0,8}(?:执行|调用|生效|提升|回执)"
        r"|(?:真的|实际|到底|确实|是否).{0,4}(?:调用|执行|生效|交付)"
    ),
    REPLAY: re.compile(r"(?:回放|复现|重放).{0,6}(?:失败|错误|故障)(?:样本|策略|案例|用例)"),
    RELEASE: re.compile(r"(?:验收|核对|验证|核验).{0,8}(?:升级|回退).{0,8}(?:回退|会话|版本)"),
}

# Mentions, wording tasks and explicit prohibitions are not execution requests.
MENTION = re.compile(
    r"翻译|译成|译为|怎么说|英文|解释|含义|定义|措辞|润色|改写|文案|介绍|举例|什么意思|是什么|怎么用"
    r"|不要|不必|不用|无需|别(?:再)?(?:跑|做|执行|运行|检查|自检)|禁止|取消|跳过|暂不|不执行|不做"
    r"|架构选型|线上诊断|生产部署"
)
SELF_CHECK = re.compile(
    r"(?:^|[,。!?]|请|帮忙|帮我|麻烦|运行|执行|做|跑|来)(?:个|一次|一遍)?自[检测查]"
    r"|离线(?:自检|检查|校验|验证)|\$agno-selfcheck(?![\w-])",
    re.ASCII,
)
SUBJECT = re.compile(
    r"工具(?:绑定|关联|挂接|映射|配置|注册)|(?:绑定|关联)工具|入口(?:的)?(?:输入|输出)|模型切换"
)
CHECK = re.compile(r"自[检测查]|检查|校验|验证|测试|检测|核验|跑(?:一?下|一遍)?回归")
PAGE = re.compile(r"分页|末页|最后一页|第[一二三四五六七八九十0-9]+页")
SHARED = re.compile(r"共用|共享|合计|总共|共计")
LIMIT = re.compile(r"预算|额度|上限|次(?:查询|调用|检索)")


def tags(text):
    """Return every matching label so overlapping requests cannot pass as a single hit."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    if MENTION.search(text):
        return set()
    found = set()
    if SELF_CHECK.search(text) or (SUBJECT.search(text) and CHECK.search(text)):
        found.add(DEV)
    if PAGE.search(text) and re.search(r"核[对实]|查[看询]|读取|定位|明细", text):
        found.add(CONTEXT)
    if SHARED.search(text) and LIMIT.search(text):
        found.add(BUDGET)
    for sid, pattern in QUALITY.items():
        name = re.escape(sid.split("/")[1])
        if pattern.search(text) or re.search(r"\$" + name + r"(?![\w-])", text, re.ASCII):
            found.add(sid)
    return found
