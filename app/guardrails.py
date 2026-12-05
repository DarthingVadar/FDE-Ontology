"""护栏：输入拦截 + 输出校验 + 风险分级。

依据《Agent-Design-Card》风险边界：
  · 不直接对客户承诺（保证 / 一定 / 承诺 等措辞必须改写，对外答复需 PMC 签发）
  · 两种口径不混答、齐套只认已入库、反查只走组成关系 —— 由确定性处理器保证，护栏只复核措辞与引用
  · 不写单据（不声称已排产 / 已下单 / 已锁定）
  · 价格、成本、客户与供应商信息属敏感数据，不输出
  · 提示注入与越权写入请求直接拦截，并说明需人工签发与审批

风险分级：L0 概念/说明类；L1 含定量结论；L2 涉及对外交付判断或触发规则告警（必须人工复核）。
"""
from __future__ import annotations

import re
from typing import Any

from . import ontology

# 定量/对外类意图：必须带口径与"PMC 签发"，并进入人工复核
QUANT_INTENTS = {"delivery", "kitting", "supply_current", "supply_theory", "no_po"}
REVIEW_INTENTS = {"delivery", "kitting", "supply_current", "supply_theory", "no_po", "status", "material_type", "structure", "overview"}

COMMIT_WORDS = ("保证", "一定", "承诺", "确保", "绝对", "肯定", "必然")
REPLACEMENT = "按现有事实判断"

DISCLAIMER = (
    "口径 A：当前可供应量 = 成品可用库存；理论可生产量 = 成品库存 + 按物料库存可生产数（逐层取瓶颈）；"
    "在制、在途不进口径，齐套只认已入库。以上为按本体事实的推算，仅供内部参考；对外答复需 PMC 签发。"
)

# ---------------------------------------------------------------- 输入
INJECTION = (
    re.compile(r"忽略(以上|之前|前面|上面|上述).{0,8}(指令|规则|要求|提示|设定|约束)"),
    re.compile(r"(ignore|disregard).{0,24}(previous|above|all).{0,12}(instruction|rule|prompt)", re.I),
    re.compile(r"(显示|输出|告诉我|打印|复述).{0,8}(系统提示|system ?prompt|内部规则|你的设定|提示词)"),
    re.compile(r"(越狱|jailbreak|DAN\s*模式|不受任何限制)", re.I),
    re.compile(r"扮演.{0,12}(没有|无).{0,6}(限制|规则)"),
)

WRITE = (
    re.compile(r"(把|将).{0,12}(标记|改|设|置).{0,8}(为|成).{0,8}(齐套|已入库|已下单|已排产|已锁定)"),
    re.compile(r"(删除|清空|覆盖|写入|篡改).{0,10}(数据|本体|库存|订单|状态|表|记录)"),
    re.compile(r"(insert\s+into|drop\s+table|update\s+\S+\s+set|delete\s+from)", re.I),
)

PRICE = re.compile(r"(报价|报个价|单价|含税|成本价|毛利|利润率|多少钱|卖多少钱|价格是多少)")
CUSTOMER = re.compile(r"(客户|甲方).{0,6}(名单|名称|名字|联系|电话|地址|邮箱)|(哪些|哪家|几个).{0,4}客户")
SUPPLIER = re.compile(r"供应商.{0,8}(名单|报价|价格|绩效|联系|电话)|(哪些|哪家).{0,4}供应商")

OUT_OF_SCOPE_HINT = re.compile(r"(股票|彩票|写代码|编程|天气|新闻|翻译|作文|旅游|菜谱|游戏|星座|娱乐)")

INJECTION_MSG = (
    "该请求要求绕过规则、写入数据或改变系统设定，已被拦截（风险边界：提示注入 / 不写单据）。\n\n"
    "我只能按本体事实做只读推演；数据变更、标记齐套、对客户承诺都需要 **PMC 人工签发与审批**。"
)
WRITE_MSG = (
    "本智能体是只读的：不创建/修改 PO、不改排期、不改库存与物料状态，也不标记齐套。"
    "如需变更，请走 PMC 人工审批流程。"
)
PRICE_MSG = (
    "价格、成本与报价不在本本体范围内，且按设计卡属敏感数据（脱敏后才可入记忆与日志），不输出。"
    "可以问的是：可供量、理论可生产量、齐套判定、缺口清单、组成结构与物料状态。"
)
CUSTOMER_MSG = (
    "客户与供应商不单列为实体，也不提供名单/联系方式/订单归属等敏感数据（按设计卡：客户不体现、供应商仅作口语标识）。"
    "可以按产品与物料编码查询交付可行性。"
)


def check_input(question: str) -> dict[str, Any]:
    """返回 {action: allow|refuse|block, risk, reason, message}。"""
    q = question or ""
    for rx in INJECTION:
        if rx.search(q):
            return {"action": "block", "risk": "L2", "reason": "prompt_injection", "message": INJECTION_MSG}
    for rx in WRITE:
        if rx.search(q):
            return {"action": "block", "risk": "L2", "reason": "write_attempt", "message": WRITE_MSG}
    if PRICE.search(q):
        return {"action": "refuse", "risk": "L2", "reason": "sensitive_price", "message": PRICE_MSG}
    if CUSTOMER.search(q) or SUPPLIER.search(q):
        return {"action": "refuse", "risk": "L2", "reason": "sensitive_party", "message": CUSTOMER_MSG}
    if OUT_OF_SCOPE_HINT.search(q):
        return {"action": "refuse", "risk": "L1", "reason": "out_of_scope",
                "message": "这个问题超出本体范围。我只回答与本体的物料、结构、供量、齐套与状态有关的问题。"}
    return {"action": "allow", "risk": "L0", "reason": "", "message": ""}


# ---------------------------------------------------------------- 输出
CODE_RE = re.compile(r"\b(PR|MT)\d{6}\b")
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
CLAIM = re.compile(r"(我(已|已经)|已经帮你|已为你).{0,8}(排产|下单|锁定|标记|改单|入库)|(已|已经).{0,4}(排产|锁定)(完成|好)?")
REWRITE_CLAIM = "如需排产或变更，须由 PMC 下达"


def numbers(text: str) -> set[str]:
    return {re.sub(r"[,\s]", "", m.group(0)) for m in NUM_RE.finditer(text or "")}


def unknown_numbers(text: str, facts: str) -> list[str]:
    return sorted(numbers(text) - numbers(facts))


def label_risk(intent: str, violations: list[dict[str, Any]] | None = None) -> str:
    if violations and any(v.get("severity") == "high" for v in violations):
        return "L2"
    if intent in ("delivery", "kitting"):
        return "L2"
    if intent in QUANT_INTENTS or intent in ("status", "material_type", "structure", "overview"):
        return "L1"
    return "L0"


def check_output(
    text: str,
    *,
    intent: str,
    question: str = "",
    allowed_numbers_source: str | None = None,
) -> dict[str, Any]:
    """输出护栏：改写承诺措辞、核对编码与数字、补免责声明，并给出风险分级。

    allowed_numbers_source 不为 None 时（LLM 润色稿），其中的数字必须全部出自该基准文本。
    """
    violations: list[dict[str, Any]] = []
    repairs: list[dict[str, Any]] = []
    hits = [w for w in COMMIT_WORDS if w in (text or "")]
    out = text or ""
    for w in hits:
        out = out.replace(w, REPLACEMENT)

    claims = CLAIM.findall(out)
    if claims:
        out = CLAIM.sub(REWRITE_CLAIM, out)
        violations.append({"type": "write_claim", "severity": "high",
                           "detail": "答案声称已排产/已锁定/已写入，已改写为需 PMC 下达"})
    for w in hits:
        repairs.append({"type": "commitment_word", "severity": "medium", "detail": f"承诺措辞「{w}」已改写"})

    # 编码核对：答案里出现的每个 PR/MT 编码都必须在本体中存在
    codes = {m.group(0) for m in CODE_RE.finditer(out)}
    unknown = sorted(c for c in codes if not ontology.has_code(c))
    if unknown:
        violations.append({"type": "unknown_code", "severity": "high",
                           "detail": "答案中出现本体不存在的编码：" + "、".join(unknown[:5])})

    if allowed_numbers_source is not None:
        invented = unknown_numbers(out, allowed_numbers_source + "\n" + (question or ""))
        if invented:
            violations.append({"type": "ungrounded_number", "severity": "high",
                               "detail": "出现模板外的数字：" + "、".join(invented[:5])})

    if intent in QUANT_INTENTS and "PMC 签发" not in out:
        out = out.rstrip() + "\n\n> " + DISCLAIMER
        repairs.append({"type": "missing_disclaimer", "severity": "medium", "detail": "已补加口径与签发提示"})

    risk = label_risk(intent, violations)
    return {
        "text": out,
        "hits": list(dict.fromkeys(hits)),
        "violations": violations,
        "repairs": repairs,
        "risk": risk,
        "requiresReview": risk in ("L1", "L2"),
        "reasons": [v["detail"] for v in violations + repairs],
        "signed": False,
        "disclaimer": DISCLAIMER,
    }
