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
        r"(?:核实|核对|确认|查证|验证).{0,8}(?:技能|工具).{0,8}(?:执行|运行|调用|生效|提升|回执)"
        r"|(?:真的|实际|到底|确实|是否).{0,4}(?:调用|执行|生效|交付)"
    ),
    REPLAY: re.compile(r"(?:回放|复现|重放|重现).{0,6}(?:失败|错误|故障)(?:样本|策略|案例|用例)"),
    RELEASE: re.compile(r"(?:验收|核对|验证|核验).{0,8}(?:升级|回退).{0,8}(?:回退|会话|版本)"),
}

# Keep conjunctions inside quoted copy out of the action stream.
QUOTED = re.compile(r"""“[^”]*”|‘[^’]*’|"[^"]*"|'[^']*'|「[^」]*」|『[^』]*』""")
BOUNDARY = re.compile(
    r"([,;。!?\n]+|但是?|不过|而是|然后|接着|随后|同时|改为|并且?|"
    r"(?<!最)后(?=再|请|用|帮|说明|解释|分析|核|查|读|翻译|执行|运行|做|跑|自检|回放)|"
    r"(?<![别勿请])(?<!不要|不用|无需|无须|不必|禁止|暂不)再(?=请|执行|运行|跑|做|检查|查看|核对|读取|自检)|"
    r"(?<=.)(?=(?:只|仅)(?:需|要)?(?:请|执行|运行|跑|做|检查|查看|核对|读取|自检)))"
)
NEGATIVE = re.compile(
    r"不要|不必|不用|无[需须]|勿|禁止|取消|跳过|暂不|避免|别(?:再)?(?:跑|做|执行|运行|检查|自检|读|查|核|回放|复现|重现|共享|共用)"
    r"|不(?:再)?(?:执行|做|跑|运行|检查|读取|核对|共享|自检|核实|回放|复现|重现|重放|验收|核验)"
)
MENTION = re.compile(
    r"翻译|翻成|译成|译为|怎么(?:说|讲|用|写|读|表达|运行|执行)|如何|英文|英语|外语|拼写|解释|含义|定义"
    r"|措辞|润色|改写|介绍|举例|什么意思|是什么|架构选型|线上诊断|生产部署"
)
# Describing a previous operation or discussing its design is not a request to run it.
DESCRIPTION = re.compile(
    r"(?:只|仅)(?:是|需|想)?(?:讨论|探讨)|(?:讨论|探讨|研究).{0,24}(?:方案|思路|计划|可行性)"
    r"|(?:是(?!否)|属于).{0,16}(?:执行|运行|做|完成|处理)(?:过|完|了).{0,6}(?:操作|步骤|任务|事情|记录)"
)
FORMAT_TEXT = re.compile(
    r"(?:这|那)(?:几|[一二三四五六七八九十0-9]+)?(?:个|行|段)?(?:字(?!段|符)|词|文字|短语)|加粗|斜体|下划线"
)
UI_COPY = re.compile(r"按钮|文案|提示语|菜单|图标|标签|标题|配色|颜色|字体|弹窗|占位符")
# “某对象需要自检”只有明确指向开发工作时才是项目自检。保留独立的简短祈使句。
CHECK_OBJECT = re.compile(
    r"^(.+?)(?:需要|需|(?<!需)要)(?:执行|运行|进行|做|跑)?(?:离线)?自[检测查]"
)
PERSONAL_REQUEST = re.compile(r"(?:我们?|请|帮我|麻烦|现在|这次|也|今天)+")
DEVELOPMENT = re.compile(r"项目|代码|仓库|工程|工具|模型|入口|开发|构建|脚手架|agno", re.I)
SELF_CHECK = re.compile(
    r"(?:^|先|请|只|仅|要|帮忙|帮我|麻烦|运行|执行|做|跑|来)(?:个|一次|一遍)?自[检测查](?:一下|下|一遍)?(?=$|吧|呀|啊|并|或|和|项目|代码|工具|入口|模型)"
    r"|离线(?:自检|检查|校验|验证)|\$agno-selfcheck(?![\w-])",
    re.ASCII,
)
SUBJECT = re.compile(
    r"工具(?:绑定|关联|挂接|映射|配置|注册)|(?:绑定|关联)工具|入口(?:的)?(?:输入|输出)|模型切换"
)
CHECK = re.compile(r"自[检测查]|检查|校验|验证|测试|检测|核验|跑(?:一?下|一遍)?回归")
FOLLOW_UP = re.compile(
    r"(?:请|麻烦|帮我|帮忙|再|做|跑|执行|运行|一下|次|个|相关|离线)*(?:检查|校验|验证|测试|核验|回归)(?:一下|下)?"
)
PAGE = re.compile(r"分页|末页|最后一页|第[一二三四五六七八九十0-9]+页")
SHARED = re.compile(r"共用|共享|合计|总共|共计")
LIMIT = re.compile(r"预算|额度|上限|次(?:查询|调用|检索)")


def tags(text):
    """Accumulate independent requests. An adjacent check can refer to a changed binding."""
    text = re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", text))
    # An explicitly invoked quoted name is an action, unlike quoted copy in a translation.
    text = QUOTED.sub(
        lambda m: m[0][1:-1] if m.string.endswith(("运行", "执行"), 0, m.start()) else "…", text
    )
    pieces = BOUNDARY.split(text)
    found = set()
    prior_subject = False
    pending_prohibition = False
    negated = False
    for i in range(0, len(pieces), 2):
        clause = pieces[i]
        if not clause:
            continue
        follow_up = prior_subject and pieces[i - 1] == "," and FOLLOW_UP.fullmatch(clause)
        prior_subject = False
        # 否定约束并列动作。“但”、分句或明确的新指令可以重新开始请求。
        separator = pieces[i - 1] if i else ""
        inherited = (pending_prohibition and separator == ",") or (
            negated and separator in {"并", "并且"}
        )
        negated = bool(NEGATIVE.search(clause)) or (
            inherited and not re.match(r"请|只|仅|改为|先|仍|照常|务必", clause)
        )
        pending_prohibition = bool(
            re.fullmatch(r"(?:请|先|暂时)*(?:勿|别|不要|禁止|暂不)(?:执行|运行|做|跑)", clause)
        )
        if negated or any(
            rule.search(clause) for rule in (MENTION, UI_COPY, FORMAT_TEXT, DESCRIPTION)
        ):
            continue
        prior_subject = bool(SUBJECT.search(clause))
        subject = CHECK_OBJECT.search(clause)
        self_check = (
            DEVELOPMENT.search(subject[1])
            if subject and not PERSONAL_REQUEST.fullmatch(subject[1])
            else SELF_CHECK.search(clause)
        )
        if self_check or (prior_subject and CHECK.search(clause)) or follow_up:
            found.add(DEV)
        if PAGE.search(clause) and re.search(
            r"核[对实]|查[看询]|读取|定位|明细|提供|显示|细节|详情", clause
        ):
            found.add(CONTEXT)
        if SHARED.search(clause) and LIMIT.search(clause):
            found.add(BUDGET)
        for sid, pattern in QUALITY.items():
            name = re.escape(sid.split("/")[1])
            if pattern.search(clause) or re.search(r"\$" + name + r"(?![\w-])", clause, re.ASCII):
                found.add(sid)
    return found
