"""智能体问答：意图路由 → 工具调用（带 trace）→ 口径 A 合成 → 护栏检查。

设计要点：
  1) 只调用注册表里的只读工具（本体服务层），工具之间不互相调用；
  2) 每次问答产出 `trace`（步骤 / 工具 / 耗时 / 摘要），前端展示"任务拆解—工具调用—结论"；
  3) 结论必须带口径与出处（CQ 编号），不臆造数量；
  4) 护栏：不出现"保证 / 一定 / 承诺"等对外承诺措辞，注明"对外答复需 PMC 签发"；
  5) 会话上下文保存最近的产品 / 物料，支持"它还能生产多少"这类省略问法。

可选接入 LLM（见 app/llm.py），只做两件事：
  - 规划：把自然语言映射到已有的 11 类只读查询（PLANNER_MODE=llm）；
  - 润色：把已校验的模板结论改写成自然语言，且润色稿里的数字必须全部出自模板。
事实与数字始终由本体工具确定性产出；未配置密钥或调用失败时自动回退规则模式。
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from . import audit, guardrails, llm, memory, ontology
from .guardrails import DISCLAIMER

DEFAULT_PRODUCT = "PR000005"
DEFAULT_MATERIAL = "MT000569"

CODE_RE = re.compile(r"\b(PR|MT)\d{6}\b")
QTY_RE = re.compile(r"(\d+)\s*(?:套|台|件)")
DATE_RE = re.compile(r"\b(20\d{2}-\d{1,2}-\d{1,2})\b")
CN_DATE_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")

TYPE_LABEL = {
    "Product": "产品",
    "InHouseItem": "自制件",
    "PurchasedItem": "外购物料",
    "Material": "物料",
    "DemandForecast": "需求预测",
}


# ---------------------------------------------------------------- trace / tools
@dataclass
class TraceStep:
    step: str
    tool: str
    ok: bool
    ms: int = 0
    summary: str = ""
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    desc: str
    params: dict[str, str]
    fn: Callable[..., Any]
    side_effect: bool = False


class ToolRegistry:
    """最小工具注册表：参数少量、全只读、统一计时与错误摘要。"""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.calls: dict[str, int] = {}

    def register(self, name: str, desc: str, params: dict[str, str] | None = None, side_effect: bool = False):
        def deco(fn: Callable[..., Any]):
            self._tools[name] = Tool(name, desc, params or {}, fn, side_effect)
            return fn
        return deco

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": t.name, "desc": t.desc, "params": t.params, "side_effect": t.side_effect}
            for t in self._tools.values()
        ]

    def call(
        self,
        name: str,
        trace: list[TraceStep],
        step: str,
        summarize: Callable[[Any], str] | None = None,
        **kwargs: Any,
    ) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"未注册的工具 {name}")
        t0 = time.perf_counter()
        args = {k: v for k, v in kwargs.items() if v is not None}
        try:
            res = tool.fn(**kwargs)
            ms = int((time.perf_counter() - t0) * 1000)
            self.calls[name] = self.calls.get(name, 0) + 1
            trace.append(TraceStep(step=step, tool=name, ok=True, ms=ms, summary=summarize(res) if summarize else "", args=args))
            return res
        except Exception as exc:  # noqa: BLE001 —— 失败要进 trace 并向上抛
            ms = int((time.perf_counter() - t0) * 1000)
            trace.append(TraceStep(step=step, tool=name, ok=False, ms=ms, summary=f"{type(exc).__name__}: {exc}"[:200], args=args))
            raise


TOOLS = ToolRegistry()
TOOLS.register("summary", "本体概念层：类 / 对象属性 / 数据属性 / 状态枚举", {"": ""})(ontology.summary)
TOOLS.register("overview", "示例数据概览：物料、组成边、状态与层级分布", {"sample": "int"})(ontology.data_overview)
TOOLS.register("metrics", "两种可供应量口径、瓶颈物料、需求覆盖与 PO 覆盖", {})(ontology.metrics)
TOOLS.register("entity", "单个物料 / 需求单详情", {"code": "str"})(ontology.entity)
TOOLS.register("structure", "组成结构统计：直属上下级、全展开层数、所属产品", {"code": "str"})(ontology.structure)
TOOLS.register("subgraph", "BOM 子图（节点与边）", {"code": "str", "depth": "int", "max_nodes": "int"})(ontology.subgraph)
TOOLS.register("materials", "物料检索（编码 / 名称 / 类型 / 层级 / 状态）", {"q": "str", "type": "str", "level": "int", "status": "str", "limit": "int", "offset": "int"})(ontology.materials)
TOOLS.register("cq", "CQ 回归查询结果", {"only": "str"})(ontology.cq_results)


# ---------------------------------------------------------------- 小工具
def _fmt(n: Any) -> str:
    if n is None:
        return "—"
    try:
        v = int(n)
    except (TypeError, ValueError):
        return str(n)
    return f"{v:,}" if abs(v) >= 10000 else str(v)


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
    return "\n".join(out)


def _extract_code(text: str) -> str | None:
    m = CODE_RE.search(text or "")
    return m.group(0) if m else None


def _extract_qty(text: str) -> int | None:
    m = QTY_RE.search(text or "")
    return int(m.group(1)) if m else None


def _extract_due(text: str) -> str | None:
    m = DATE_RE.search(text or "")
    if m:
        raw = m.group(1)
        parts = raw.split("-")
        try:
            return date(int(parts[0]), int(parts[1]), int(parts[2])).isoformat()
        except ValueError:
            return None
    m = CN_DATE_RE.search(text or "")
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return None
    return None


def _type_label(t: str) -> str:
    return TYPE_LABEL.get(t, t)


def _evidence(*ids: str) -> list[dict[str, Any]]:
    index = {q["id"]: q["title"] for q in ontology.cq_queries()}
    return [{"kind": "CQ", "id": i, "title": index.get(i, "")} for i in ids if i in index]


# ---------------------------------------------------------------- 路由
ROUTES: list[tuple[str, tuple[str, ...]]] = [
    ("help", ("帮助", "怎么用", "你能做", "能问什么", "示例", "help")),
    ("concept", ("本体", "概念层", "有哪些类", "术语", "schema", "类图", "属性")),
    ("no_po", ("待申请采购", "未采购", "没采购", "采购申请", "没有下po", "没下po", "未下po", "未下采购", "没下采购")),
    ("kitting", ("齐套", "排产", "下达生产", "能不能生产")),
    ("delivery", ("交付", "交期", "缺料", "缺哪些", "缺口", "来得及", "赶得上", "能不能交", "按期")),
    ("supply_theory", ("理论", "还能生产", "可生产", "瓶颈", "最多能生产")),
    ("supply_current", ("可供应", "可供", "现货", "能发", "可发", "库存能", "有多少套", "最多供")),
    ("material_type", ("自制", "外购", "类型", "标签")),
    ("structure", ("上级", "下级", "组成", "结构", "bom", "用在", "被哪些", "哪些产品", "展开", "反查")),
    ("status", ("状态", "什么情况", "进度")),
]

INTENT_LABEL = {
    "help": "能力说明",
    "concept": "概念层",
    "supply_current": "当前可供应量",
    "supply_theory": "理论可生产量",
    "delivery": "交付判定",
    "no_po": "未下 PO 物料",
    "status": "物料状态",
    "material_type": "制造方式标签",
    "structure": "组成结构",
    "kitting": "齐套与排产",
    "overview": "物料详情",
    "clarify": "需要补充信息",
    "refused": "未受理（超出边界）",
    "error": "未完成",
}


def _route(question: str) -> str:
    low = question.lower()
    if re.search(r"(没|未)(有)?(下|发)[^。]{0,6}(po|采购)", low):
        return "no_po"
    for intent, words in ROUTES:
        if any(w in low for w in words):
            return intent
    if CODE_RE.search(question):
        return "overview"
    return "help"


# ---------------------------------------------------------------- 会话（持久记忆）
def session(sid: str) -> dict[str, Any] | None:
    """会话概览：工作记忆槽位 + 滚动摘要 + 逐轮问题（已脱敏）。"""
    st = memory.get(sid)
    if st is None:
        return None
    out = st.public()
    out["history"] = memory.history(sid, 50)
    return out


def reset_session(sid: str) -> bool:
    return memory.reset(sid)


# ---------------------------------------------------------------- 上下文
@dataclass
class Ctx:
    question: str
    intent: str
    trace: list[TraceStep]
    session: memory.SessionState
    code: str | None = None
    product: str | None = None
    qty: int | None = None
    due: str | None = None


def _resolve_product(ctx: Ctx) -> tuple[str, str]:
    """把任意物料编码映射到产品；无编码时用会话记忆或默认产品。"""
    code = ctx.code
    if code and code.startswith("PR"):
        return code, ""
    if code:
        ent = TOOLS.call("entity", ctx.trace, "解析产品归属", code=code,
                         summarize=lambda r: f"{r['code']} · {r['name']} · {_type_label(r['type'])}")
        ancestors = sorted(
            (a for a in ent.get("ancestors", []) if str(a.get("code", "")).startswith("PR")),
            key=lambda a: a.get("level") or 99,
        )
        if ancestors:
            return ancestors[0]["code"], f"{code} 属于产品 {ancestors[0]['code']}，以下按该产品口径统计。"
        for u in ent.get("usages", []):
            if u.get("product"):
                return u["product"], f"{code} 被产品 {u['product']} 使用，以下按该产品口径统计。"
        raise KeyError(f"{code} 没有可归属的产品")
    session_product = ctx.session.last_product
    if ctx.product:
        return ctx.product, ""
    if session_product:
        return session_product, f"沿用上一轮的产品 {session_product}。"
    return DEFAULT_PRODUCT, f"未指定产品，按默认 {DEFAULT_PRODUCT} 计算。"


def _clarify(message: str, ctx: Ctx, followups: list[str] | None = None) -> dict[str, Any]:
    return {
        "answer": message,
        "data": {"needs": ["code"]},
        "evidence": [],
        "followups": followups or ["MT000569 现在是什么状态？", "PR000005 现在最多可供多少套？", "哪些外购物料还没下采购 PO？"],
    }


# ---------------------------------------------------------------- 处理器
def _h_help(ctx: Ctx) -> dict[str, Any]:
    ctx.trace.append(TraceStep(step="列出可回答的问题", tool="plan", ok=True, summary="8 条 CQ 对应 8 类问题"))
    answer = (
        "我是本体的问答助手，只回答有本体事实支撑的问题，每个结论都标出处（CQ 编号）。可以问：\n\n"
        "1. **当前可供应量**：PR000005 现在最多可供多少套？（CQ-02）\n"
        "2. **理论可生产量**：PR000005 理论上还能生产多少套、瓶颈是谁？（CQ-03）\n"
        "3. **交付判定**：PR000005 要 50 套、2027-02-05 交付，缺哪些料、缺口多少？（CQ-01）\n"
        "4. **未下 PO**：哪些外购物料还没下采购 PO？（CQ-04）\n"
        "5. **物料状态**：MT000569 现在是什么状态？（CQ-05）\n"
        "6. **制造方式**：MT000569 是自制件还是外购物料？（CQ-06）\n"
        "7. **组成结构**：MT000569 被哪些产品使用 / PR000005 由哪些物料组成？（CQ-07）\n"
        "8. **齐套与排产**：PR000005 的 50 套需求齐套了吗，能不能下达正式排产？（CQ-08）"
    )
    return {
        "answer": answer,
        "data": {"capabilities": [{"intent": k, "label": v} for k, v in INTENT_LABEL.items() if k not in ("clarify", "error")]},
        "evidence": [],
        "followups": ["PR000005 现在最多可供多少套？", "PR000005 理论上还能生产多少套？", "哪些外购物料还没下采购 PO？"],
    }


def _h_concept(ctx: Ctx) -> dict[str, Any]:
    s = TOOLS.call("summary", ctx.trace, "读取概念层",
                   summarize=lambda r: f"{r['counts']['classes']} 类 / {r['counts']['objectProperties']} 对象属性 / {r['counts']['dataProperties']} 数据属性")
    c = s["counts"]
    rows = [[x["label"], x["name"], "、".join(x["serves"]) or "—"] for x in s["classes"]]
    answer = (
        f"本体是**只承载语义、不建模流程**的最小概念层：{c['classes']} 个类、{c['objectProperties']} 个对象属性、"
        f"{c['dataProperties']} 个数据属性、{c['statuses']} 个状态值。\n\n"
        + _table(["类", "标识", "服务的 CQ"], rows)
        + "\n\n有意不建的类：采购申请单 / 采购订单 / 生产订单 / 排期计划（单据与流程产物）、客户、供应商、"
        "组合组件（可由「自制件 ∧ 非产品 ∧ 有下级」导出）。"
    )
    return {
        "answer": answer,
        "data": {"counts": c, "classes": s["classes"], "statuses": s["statuses"]},
        "evidence": [],
        "followups": ["这个本体有哪些对象属性？", "状态有哪 7 个值？", "PR000005 现在最多可供多少套？"],
    }


def _bottleneck_line(row: dict[str, Any], limit: int = 5) -> str:
    items = row.get("bottleneck") or []
    if not items:
        return "无（没有外购物料用量）"
    shown = items[:limit]
    text = "、".join(
        f"{b['code']} {b['name']}（库存 {_fmt(b['stock'])} {b['unit']}，单套 {b['unitUsage']}）" for b in shown
    )
    more = row.get("bottleneckCount", len(items)) - len(shown)
    return text + (f" 等 {row.get('bottleneckCount')} 项并列" if more > 0 else "")


def _h_supply(ctx: Ctx, theory: bool) -> dict[str, Any]:
    product, note = _resolve_product(ctx)
    m = TOOLS.call("metrics", ctx.trace, "读取供量口径与瓶颈",
                   summarize=lambda r: f"{len(r['supply'])} 个产品 / 成品合计 {r['totals']['finishedStock']} 套")
    row = next((s for s in m["supply"] if s["code"] == product), None)
    if row is None:
        raise KeyError(f"产品 {product} 不在供量口径中")
    ctx.trace.append(TraceStep(step="核对瓶颈物料", tool="metrics", ok=True, summary=_bottleneck_line(row, 3)))
    demand_line = ""
    if row["demands"]:
        d = row["demands"][0]
        demand_line = (
            f"\n- 需求单 {d['no']}：{_fmt(d['qty'])} 套 / {d['due']}；需生产 {_fmt(d['needToProduce'])} 套，"
            f"{d['verdict']}（缺口物料 {d['shortMaterials']} 项）"
        )
    head = f"**{row['code']} {row['name']}**\n\n" + (note + "\n\n" if note else "")
    if theory:
        body = (
            f"- **理论可生产量：{_fmt(row['theoretical'])} 套** = 成品可用库存 {_fmt(row['finished'])} + 按物料库存可生产 {_fmt(row['producible'])}\n"
            f"- 按物料库存可生产数：{_fmt(row['producible'])} 套（{row['usages']} 项外购物料逐层取瓶颈）\n"
            f"- 瓶颈物料：{_bottleneck_line(row)}"
        )
    else:
        body = (
            f"- **当前可供应量（成品可用库存）：{_fmt(row['finished'])} {row['unit']}** —— 口径 A，不含在制、不含在途\n"
            f"- 理论可生产量：{_fmt(row['theoretical'])} 套 = 成品 {_fmt(row['finished'])} + 按物料库存可生产 {_fmt(row['producible'])}\n"
            f"- 瓶颈物料：{_bottleneck_line(row)}"
        )
    answer = head + body + demand_line
    return {
        "answer": answer,
        "data": {"supply": row, "basis": m["basis"], "totals": m["totals"]},
        "evidence": _evidence("CQ-02", "CQ-03"),
        "followups": [
            f"{row['code']} 的 50 套需求齐套了吗？",
            f"{row['code']} 要 50 套、2027-02-05 交付，缺哪些料？",
            "哪些外购物料还没下采购 PO？",
        ],
    }


def _h_delivery(ctx: Ctx) -> dict[str, Any]:
    product, note = _resolve_product(ctx)
    ent = TOOLS.call("entity", ctx.trace, "读取产品与物料用量", code=product,
                     summarize=lambda r: f"{r['code']} · {len(r['usages'])} 项外购物料")
    forecast = ent["forecasts"][0] if ent.get("forecasts") else None
    qty = ctx.qty or (forecast["qty"] if forecast else 50)
    due = ctx.due or (forecast["due"] if forecast else None)
    finished = (ent.get("stock") or {}).get("qty", 0)
    need = max(0, qty - finished)
    usages = [u for u in ent.get("usages", []) if u.get("unitUsage")]

    producible = min((u["stock"] // u["unitUsage"] for u in usages), default=0)
    gaps: list[dict[str, Any]] = []
    for u in usages:
        required = need * u["unitUsage"]
        gap = max(0, required - u["stock"])
        if gap > 0:
            gaps.append({
                "material": u["material"],
                "materialName": u["materialName"],
                "unitUsage": u["unitUsage"],
                "unit": u["unit"],
                "required": required,
                "stock": u["stock"],
                "gap": gap,
                "transit": u.get("transit", 0),
                "transitEta": u.get("transitEta"),
                "procurementLeadDays": u.get("procurementLeadDays"),
            })
    gaps.sort(key=lambda r: (-r["gap"], r["material"]))
    ctx.trace.append(TraceStep(step="按需求展开物料缺口", tool="entity", ok=True,
                              summary=f"需生产 {need} 套 · 缺口 {len(gaps)} 项"))

    bn_count = sum(1 for u in usages if u["stock"] // u["unitUsage"] == producible)
    bn_rows = [u for u in usages if u["stock"] // u["unitUsage"] == producible][:5]
    bn_line = _bottleneck_line({
        "bottleneck": [
            {"code": u["material"], "name": u["materialName"], "stock": u["stock"], "unit": u["unit"], "unitUsage": u["unitUsage"]}
            for u in bn_rows
        ],
        "bottleneckCount": bn_count,
    }, 3)

    lead = ent.get("productionLeadDays") or 0
    no_eta = [g for g in gaps if not g["transitEta"]]
    earliest = None
    if gaps and not no_eta:
        arrival = max(g["transitEta"] for g in gaps)
        try:
            earliest = (date.fromisoformat(arrival) + timedelta(days=lead)).isoformat()
        except ValueError:
            earliest = None
    elif gaps and no_eta:
        earliest = None

    lines = [f"**{product} {ent['name']} · {_fmt(qty)} 套" + (f" / {due}" if due else "") + "**", ""]
    if note:
        lines += [note, ""]
    lines += [
        f"- 成品可用库存：{_fmt(finished)} 套 → 需生产 **{_fmt(need)} 套**" if need else
        f"- 成品可用库存：{_fmt(finished)} 套，已覆盖需求，无需生产",
        f"- 按物料库存可生产：{_fmt(producible)} 套（瓶颈：{bn_line}）",
    ]
    if gaps:
        lines += [
            f"- 物料缺口：**{len(gaps)} 项**（合计缺口 {_fmt(sum(g['gap'] for g in gaps))}；在途不抵扣，齐套只认已入库）",
            "",
            _table(
                ["编码", "名称", "单套用量", "需求", "库存", "缺口", "在途", "预计到货"],
                [[g["material"], g["materialName"], g["unitUsage"], _fmt(g["required"]), _fmt(g["stock"]),
                  _fmt(g["gap"]), _fmt(g["transit"]), g["transitEta"] or "—"] for g in gaps[:10]],
            ),
        ]
        if len(gaps) > 10:
            lines.append(f"\n（仅列缺口最大的 10 项，共 {len(gaps)} 项）")
    else:
        lines.append(f"- 物料缺口：0 项 —— 全部 {len(usages)} 项外购物料按需生产量核对均无缺口")

    lines.append("")
    if not need:
        lines.append("**结论：成品库存已满足需求，无需新增生产。**")
    elif not gaps:
        lines.append("**结论：齐套，可下达正式排产** —— 需求物料全部按需入库，在途不参与抵扣（CQ-08）。")
    elif no_eta:
        lines.append(f"**结论：未齐套，且 {len(no_eta)} 项缺口物料尚未下 PO、无预计到货日，暂无法估算最早可交付日。**")
    elif due and earliest:
        cmp = "早于" if earliest <= due else "晚于"
        lines.append(
            f"**结论：未齐套。** 按缺口物料的在途预计到货日（最晚 {max(g['transitEta'] for g in gaps)}）"
            f"加自制提前期 {lead} 天推算，最早约 **{earliest}** 可交付，{cmp}要求交期 {due}。"
        )
    elif earliest:
        lines.append(f"**结论：未齐套。** 按现有事实推算最早约 **{earliest}** 可交付。")

    answer = "\n".join(lines)
    return {
        "answer": answer,
        "data": {
            "product": product,
            "qty": qty,
            "due": due,
            "forecast": forecast,
            "finished": finished,
            "need": need,
            "producible": producible,
            "shortCount": len(gaps),
            "totalGap": sum(g["gap"] for g in gaps),
            "gaps": gaps[:50],
            "earliest": earliest,
            "lead": lead,
        },
        "evidence": _evidence("CQ-01", "CQ-08"),
        "followups": [
            f"{product} 理论上还能生产多少套？",
            f"{product} 的 50 套需求齐套了吗？",
            "哪些外购物料还没下采购 PO？",
        ],
    }


def _h_no_po(ctx: Ctx) -> dict[str, Any]:
    cq = TOOLS.call("cq", ctx.trace, "执行 CQ-04 回归", only="CQ-04",
                    summarize=lambda r: f"{r['items'][0]['hit']} 行 / 期望 {r['items'][0]['expected']}")
    item = cq["items"][0]
    mats = TOOLS.call("materials", ctx.trace, "统计未下 PO 物料的层级",
                      type="外购物料", status="依赖物料待申请采购", limit=500,
                      summarize=lambda r: f"{r['total']} 个物料")
    all_p = TOOLS.call("materials", ctx.trace, "读取外购物料总数",
                       type="外购物料", limit=1, summarize=lambda r: f"{r['total']} 个外购物料")
    rows = item["rows"]
    by_level: dict[str, int] = {}
    for r in mats["rows"]:
        by_level[str(r["level"])] = by_level.get(str(r["level"]), 0) + 1
    forecasts = sorted({f for r in rows for f in (r[4].split(",") if len(r) > 4 and r[4] else [])})
    share = f"{item['hit'] / all_p['total'] * 100:.0f}%" if all_p["total"] else "—"
    answer = (
        f"共有 **{_fmt(item['hit'])} 个外购物料尚未下采购 PO**（CQ-04），占外购物料 {_fmt(all_p['total'])} 个的 {share}。\n\n"
        f"- 层级分布：" + "、".join(f"L{k} {v} 个" for k, v in sorted(by_level.items())) + "\n"
        f"- 涉及需求单：" + ("、".join(forecasts) if forecasts else "无") + "\n"
        f"- 状态：依赖物料待申请采购（7 值枚举之一）\n\n"
        + _table(
            ["编码", "名称", "层级", "所属产品", "需求单"],
            [[r[0], r[1], r[2], (r[3] or "—").replace(",", "、"), (r[4] or "—").replace(",", "、")] for r in rows[:12]],
        )
        + (f"\n\n（仅列 12 行，共 {item['hit']} 个）" if item["hit"] > 12 else "")
    )
    return {
        "answer": answer,
        "data": {"total": item["hit"], "byLevel": by_level, "forecasts": forecasts, "rows": rows[:100]},
        "evidence": _evidence("CQ-04"),
        "followups": ["这些未下 PO 的物料里，哪些影响 PR000005 的交付？", "PR000005 的 50 套需求齐套了吗？", "MT000569 现在是什么状态？"],
    }


def _h_status(ctx: Ctx) -> dict[str, Any]:
    code = ctx.code or ctx.session.last_code
    if not code:
        return _clarify(f"请给我一个物料编码（如 {DEFAULT_MATERIAL}），我按 CQ-05 查它当前的 7 值状态。", ctx)
    ent = TOOLS.call("entity", ctx.trace, "读取物料状态与库存", code=code,
                     summarize=lambda r: f"{r['code']} · {(r.get('status') or {}).get('label', '无状态')}")
    st = ent.get("status") or {}
    stock = ent.get("stock") or {}
    lines = [
        f"**{ent['code']} {ent['name']}**",
        "",
        f"- 制造方式：{_type_label(ent['type'])}（层级 L{ent['level']}，单位 {ent['unit']}）",
        f"- 当前状态：**{st.get('label', '—')}**（CQ-05，7 值枚举之一）",
        f"- 库存：{_fmt(stock.get('qty'))} {ent['unit']}（{'成品库存' if stock.get('kind') == 'FinishedStock' else '物料库存'}）",
    ]
    if ent.get("poIssued") is not None:
        lines.append(f"- 采购：{'已下 PO' if ent['poIssued'] else '未下 PO'}；采购提前期 {ent.get('procurementLeadDays') or '—'} 天")
        if ent.get("transit"):
            lines.append(f"- 在途：{_fmt(ent['transit'])} {ent['unit']}，预计到货 {ent.get('transitEta') or '—'}（仅参考，不参与齐套）")
    else:
        lines.append(f"- 自制提前期：{ent.get('productionLeadDays') or '—'} 天；在制 {_fmt(ent.get('wip'))}")
    if ent.get("parents"):
        lines.append("- 上级物料：" + "、".join(f"{p['code']}（L{p['level']}）" for p in ent["parents"]))
    if ent.get("children"):
        lines.append(f"- 下级物料：{len(ent['children'])} 个（直属，L2 起）")
    if ent.get("usages") and ent["type"] != "Product":
        lines.append("- 被产品使用：" + "、".join(f"{u['product']}（单套 {u['unitUsage']}）" for u in ent["usages"]))
    return {
        "answer": "\n".join(lines),
        "data": ent,
        "evidence": _evidence("CQ-05"),
        "followups": [f"{ent['code']} 是自制件还是外购物料？", f"{ent['code']} 被哪些产品使用？", "哪些外购物料还没下采购 PO？"],
    }


def _h_type(ctx: Ctx) -> dict[str, Any]:
    code = ctx.code or ctx.session.last_code
    if not code:
        return _clarify(f"请给我一个物料编码（如 {DEFAULT_MATERIAL}），我判断它属于自制件还是外购物料。", ctx)
    ent = TOOLS.call("entity", ctx.trace, "读取制造方式标签", code=code,
                     summarize=lambda r: f"{r['code']} · {_type_label(r['type'])}")
    if ent["type"] == "Product":
        answer = (
            f"{ent['code']} **{ent['name']}** 是**产品**，同时属于**自制件**（InHouseItem）：它是组成结构的根，"
            f"有 {len(ent['children'])} 个直属下级，并挂成品库存 {_fmt((ent.get('stock') or {}).get('qty'))} {ent['unit']}。"
        )
    elif ent["type"] == "InHouseItem":
        answer = (
            f"{ent['code']} **{ent['name']}** 是**自制件**（InHouseItem）：自己生产，带 {len(ent['children'])} 个下级物料，"
            "属于「自制件」标签。"
        )
    else:
        answer = (
            f"{ent['code']} **{ent['name']}** 是**外购物料**（PurchasedItem）：采购获得，是组成结构的叶子、不带下级。"
        )
    answer += (
        "\n\n依据 CQ-06：自制件 / 外购物料两个标签**互斥且穷尽**，不会命中同一物料；"
        "外协 = 委外，视同外购，统一归采购。"
    )
    if ent["code"] == DEFAULT_MATERIAL:
        cq = TOOLS.call("cq", ctx.trace, "核对 CQ-06", only="CQ-06")
        ctx.trace.append(TraceStep(step="核对 CQ-06 回归", tool="cq", ok=cq["items"][0]["ok"],
                                   summary=f"{cq['items'][0]['hit']}/{cq['items'][0]['expected']} 行"))
    return {
        "answer": answer,
        "data": {"code": ent["code"], "type": ent["type"], "children": len(ent["children"]), "stock": ent.get("stock")},
        "evidence": _evidence("CQ-06"),
        "followups": [f"{ent['code']} 现在是什么状态？", f"{ent['code']} 被哪些产品使用？", "这个本体有哪些类？"],
    }


def _h_structure(ctx: Ctx) -> dict[str, Any]:
    code = ctx.code or ctx.session.last_code
    if not code:
        return _clarify(f"请给我一个物料编码（如 {DEFAULT_MATERIAL}），我展开它的组成结构。", ctx)
    st = TOOLS.call("structure", ctx.trace, "展开组成结构", code=code,
                    summarize=lambda r: f"{r['code']} · 下级 {r['descendants']} 个 / 上级 {r['ancestors']} 个")
    if st["type"] == "Product":
        level_line = "、".join(f"L{x['level']} {x['count']} 个" for x in st["levels"]) or "—"
        lines = [
            f"**{st['code']} {st['name']}（产品）的组成结构**",
            "",
            f"- 全展开下级物料：**{_fmt(st['descendants'])} 个**（{level_line}）",
            f"- 直属下级：{len(st['children'])} 个（L2）",
            "",
            _table(["编码", "名称", "层级", "制造方式"],
                   [[c["code"], c["name"], c["level"], _type_label(c["type"])] for c in st["children"][:15]]),
        ]
        if len(st["children"]) > 15:
            lines.append(f"\n（直属下级仅列前 15 个，共 {len(st['children'])} 个）")
        lines.append("\n说明：展开关系用 `hasChildMaterial`（结构事实）；反查用 `hasParentMaterial`，"
                     "不得用 `dependsOn` 做产品反查（CQ-07）。")
        followups = ["PR000005 理论上还能生产多少套？", "PR000005 的 50 套需求齐套了吗？", "MT000569 被哪些产品使用？"]
    else:
        chain = " → ".join(f"{p['code']}(L{p['level']})" for p in st["parents"]) if st["parents"] else "无（结构根）"
        products = "、".join(f"{p['code']} {p['name']}" for p in st["products"]) or "—"
        used = "、".join(f"{u['product']}（单套 {u['unitUsage']}）" for u in st["usedIn"])
        lines = [
            f"**{st['code']} {st['name']}（{_type_label(st['type'])}）的组成位置**",
            "",
            f"- 上级链：{chain}",
            f"- 所属产品：{products}",
            f"- 被产品使用：{used or '—'}",
            f"- 下级物料：{st['descendants']} 个" + ("（叶子，不带下级）" if st["type"] == "PurchasedItem" else ""),
            "",
            "口径：被哪些产品使用按结构路径反查（CQ-07），不是按采购依赖（`dependsOn`）。",
        ]
        followups = [f"{st['code']} 现在是什么状态？", f"{st['code']} 是自制件还是外购物料？", "哪些外购物料还没下采购 PO？"]
    return {
        "answer": "\n".join(lines),
        "data": st,
        "evidence": _evidence("CQ-07"),
        "followups": followups,
    }


def _h_kitting(ctx: Ctx) -> dict[str, Any]:
    product, note = _resolve_product(ctx)
    ent = TOOLS.call("entity", ctx.trace, "读取需求与物料库存", code=product,
                     summarize=lambda r: f"{r['code']} · {len(r['forecasts'])} 条需求 · {len(r['usages'])} 项物料")
    forecast = ent["forecasts"][0] if ent.get("forecasts") else None
    qty = ctx.qty or (forecast["qty"] if forecast else 50)
    finished = (ent.get("stock") or {}).get("qty", 0)
    need = max(0, qty - finished)
    usages = [u for u in ent.get("usages", []) if u.get("unitUsage")]
    producible = min((u["stock"] // u["unitUsage"] for u in usages), default=0)
    short = [u for u in usages if need * u["unitUsage"] > u["stock"]]
    verdict = "齐套：可下达正式排产" if producible >= need else "未齐套：不能下达正式排产"
    ctx.trace.append(TraceStep(step="按 CQ-08 判定齐套", tool="entity", ok=True,
                              summary=f"需生产 {need} 套 · 可生产 {producible} 套 · 缺口 {len(short)} 项"))
    lines = [
        f"**{product} {ent['name']} · {_fmt(qty)} 套" + (f" / {forecast['due']}" if forecast else "") + "**",
        "",
    ]
    if note:
        lines += [note, ""]
    lines += [
        f"- 成品可用库存：{_fmt(finished)} 套 → 需生产 {_fmt(need)} 套" if need else
        f"- 成品可用库存：{_fmt(finished)} 套，已覆盖需求",
        f"- 按物料库存可生产：{_fmt(producible)} 套（{len(usages)} 项外购物料逐层取瓶颈）",
        f"- 缺口物料：{len(short)} 项" + ("（明细见交付判定）" if short else "（全部按需入库）"),
        "",
        f"**结论：{verdict}**",
        "",
        "规则：需求物料**全部入库**是正式排产的前置条件；**在途不抵扣**（业务方 2026-12-05）。",
    ]
    return {
        "answer": "\n".join(lines),
        "data": {
            "product": product, "qty": qty, "due": forecast["due"] if forecast else None,
            "finished": finished, "need": need, "producible": producible,
            "shortCount": len(short), "verdict": verdict, "forecast": forecast,
        },
        "evidence": _evidence("CQ-08"),
        "followups": [
            f"{product} 要 50 套、2027-02-05 交付，缺哪些料？",
            f"{product} 理论上还能生产多少套？",
            "哪些外购物料还没下采购 PO？",
        ],
    }


def _h_overview(ctx: Ctx) -> dict[str, Any]:
    code = ctx.code or ctx.session.last_code or DEFAULT_MATERIAL
    ent = TOOLS.call("entity", ctx.trace, "读取物料详情", code=code,
                     summarize=lambda r: f"{r['code']} · {_type_label(r['type'])} · 层级 L{r['level']}")
    st = ent.get("status") or {}
    stock = ent.get("stock") or {}
    lines = [
        f"**{ent['code']} {ent['name']}**",
        "",
        f"- 制造方式：{_type_label(ent['type'])}（层级 L{ent['level']}，单位 {ent['unit']}）",
        f"- 状态：{st.get('label', '—')}",
        f"- 库存：{_fmt(stock.get('qty'))} {ent['unit']}（{'成品库存' if stock.get('kind') == 'FinishedStock' else '物料库存'}）",
    ]
    if ent.get("parents"):
        lines.append("- 上级：" + "、".join(f"{p['code']}（L{p['level']}）" for p in ent["parents"]))
    if ent.get("children"):
        lines.append(f"- 直属下级：{len(ent['children'])} 个")
    if ent.get("usages"):
        if ent["type"] == "Product":
            lines.append(f"- 外购物料用量：{len(ent['usages'])} 项")
        else:
            lines.append("- 被产品使用：" + "、".join(f"{u['product']}（单套 {u['unitUsage']}）" for u in ent["usages"]))
    lines += ["", "需要更细的结论可以继续问：状态、制造方式、组成结构，或产品的可供应量 / 齐套。"]
    return {
        "answer": "\n".join(lines),
        "data": ent,
        "evidence": _evidence("CQ-05"),
        "followups": [f"{ent['code']} 现在是什么状态？", f"{ent['code']} 被哪些产品使用？", "PR000005 现在最多可供多少套？"],
    }


HANDLERS: dict[str, Callable[[Ctx], dict[str, Any]]] = {
    "help": _h_help,
    "concept": _h_concept,
    "supply_current": lambda c: _h_supply(c, theory=False),
    "supply_theory": lambda c: _h_supply(c, theory=True),
    "delivery": _h_delivery,
    "no_po": _h_no_po,
    "status": _h_status,
    "material_type": _h_type,
    "structure": _h_structure,
    "kitting": _h_kitting,
    "overview": _h_overview,
}


# ---------------------------------------------------------------- LLM 规划 / 润色
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[,\s]", "", m.group(0)) for m in NUM_RE.finditer(text or "")}


def _unknown_numbers(text: str, facts: str) -> list[str]:
    """润色稿里出现的、模板与问题中都不存在的数字 —— 视为 LLM 编造，整段回退。"""
    return sorted(_numbers(text) - _numbers(facts))


def _state_summary(st: dict[str, Any]) -> str:
    hist = "；".join(f"{h['q']}→{h['intent']}" for h in (st.get("history") or [])[-3:]) or "无"
    return f"lastCode={st.get('lastCode') or '—'}，lastProduct={st.get('lastProduct') or '—'}，最近问题：{hist}"


def _clean_plan(plan: dict[str, Any] | None, intents: list[str]) -> dict[str, Any] | None:
    """校验 LLM 规划：意图必须命中白名单、编码必须真实存在、数量/日期必须合法。"""
    if not isinstance(plan, dict):
        return None
    intent = str(plan.get("intent") or "").strip()
    if intent not in intents:
        return None
    code = plan.get("code")
    code = code.strip().upper() if isinstance(code, str) else None
    if code and (not re.fullmatch(r"(PR|MT)\d{6}", code) or not ontology.has_code(code)):
        code = None
    qty = plan.get("qty")
    if isinstance(qty, bool) or not isinstance(qty, int) or not 1 <= qty <= 100000:
        qty = None
    raw_due = plan.get("due")
    due = _extract_due(raw_due) if isinstance(raw_due, str) else None
    return {"intent": intent, "code": code, "qty": qty, "due": due, "reason": str(plan.get("reason") or "")[:120]}


# ---------------------------------------------------------------- 入口
def _state_summary(st: memory.SessionState) -> str:
    return (f"lastCode={st.last_code or '—'}，lastProduct={st.last_product or '—'}，"
            f"最近意图={st.last_intent or '—'}，轮次={st.turn_count}")


def _memory_block(st: memory.SessionState) -> dict[str, Any]:
    return {"sessionId": st.session_id, "turn": st.turn_count, "summary": st.summary, "recalled": st.recalled}


def _remember(st: memory.SessionState, q: str, answer: str, template: str, *, intent: str, intent_label: str,
              risk: str, violations: list[dict[str, Any]], evidence: list[dict[str, Any]], code: str | None,
              event: str = "ask") -> None:
    """写三层记忆：逐轮记录（脱敏）、工作记忆槽位、跨会话摘记；同时落一条审计。"""
    sid = st.session_id
    memory.add_turn(sid, "user", q, {"intent": intent, "risk": risk})
    memory.add_turn(sid, "assistant", answer, {
        "intent": intent, "intentLabel": intent_label, "question": q,
        "answer": answer, "template": template, "risk": risk,
        "violations": violations, "evidence": evidence,
    })
    memory.update_summary(st, q, intent)
    memory.save(st)
    memory.remember(sid, "query", f"{intent_label} {code or ''} {q}", {"intent": intent, "code": code})
    audit.log(event, session_id=sid,
              payload={"intent": intent, "risk": risk, "code": code, "violations": len(violations)})


def _refused(st: memory.SessionState, q: str, verdict: dict[str, Any], trace: list[TraceStep], t0: float) -> dict[str, Any]:
    """输入护栏拦截：不编答案，只说明边界与人工签发路径。"""
    answer = verdict["message"]
    trace.append(TraceStep(step="输入护栏拦截", tool="guard", ok=True,
                           summary=f"{verdict['reason']} · {verdict['risk']}"))
    _remember(st, q, answer, answer, intent="refused", intent_label=INTENT_LABEL["refused"],
              risk=verdict["risk"],
              violations=[{"type": verdict["reason"], "severity": "high", "detail": "输入被拦截"}],
              evidence=[], code=None, event="ask.blocked")
    return {
        "ok": False,
        "error": f"refused:{verdict['reason']}",
        "intent": "refused",
        "intentLabel": INTENT_LABEL["refused"],
        "question": q,
        "answer": answer,
        "answerTemplate": answer,
        "trace": [asdict(t) for t in trace],
        "evidence": [],
        "data": {"refusal": {"reason": verdict["reason"], "risk": verdict["risk"]}, "memory": _memory_block(st)},
        "followups": ["PR000005 现在最多可供多少套？", "PR000005 的 50 套需求齐套了吗？", "哪些外购物料还没下采购 PO？"],
        "guardrails": {"rewritten": False, "hits": [], "violations": [], "repairs": [], "risk": verdict["risk"],
                       "requiresReview": False, "disclaimer": DISCLAIMER, "signed": False},
        "review": {"required": False, "risk": verdict["risk"], "reasons": [verdict["reason"]]},
        "llm": {"enabled": False, "planner": "rule", "narrated": False, "model": None,
                "planNote": "", "narrateNote": ""},
        "memory": _memory_block(st),
        "sessionId": st.session_id,
        "elapsedMs": int((time.perf_counter() - t0) * 1000),
        "engine": "input guardrail + ontology tools",
    }


def ask(
    question: str,
    session_id: str | None = None,
    product: str | None = None,
    qty: int | None = None,
    due: str | None = None,
    use_llm: bool | None = None,
) -> dict[str, Any]:
    """一次问答：记忆 → 输入护栏 → 规划 → 只读工具 → 润色 → 输出护栏 → 落库与审计。

    use_llm=None 按配置；False 强制纯规则（前端"对比规则结论"用）。
    """
    if not (question or "").strip():
        raise ValueError("问题不能为空")
    q = memory.scrub(question.strip())      # 先脱敏：敏感信息不外发给 LLM，也不入库
    st = memory.load(session_id)
    sid = st.session_id
    t0 = time.perf_counter()
    trace: list[TraceStep] = []

    verdict = guardrails.check_input(q)
    if verdict["action"] != "allow":
        return _refused(st, q, verdict, trace, t0)
    trace.append(TraceStep(step="输入护栏", tool="guard", ok=True, summary="放行（无注入/越权/敏感请求）"))

    llm_on = llm.enabled() if use_llm is None else (bool(use_llm) and llm.enabled())
    intents = list(HANDLERS)

    rule_intent = _route(q)
    intent = rule_intent
    planner = "rule"
    plan_note = ""
    code = _extract_code(q)
    parsed_qty = _extract_qty(q)
    parsed_due = _extract_due(q)

    if llm_on and llm.planner_mode() == "llm":
        try:
            cleaned = _clean_plan(llm.plan(q, _state_summary(st), intents), intents)
        except Exception as exc:  # noqa: BLE001 —— 规划层任何异常都不该阻断回答
            cleaned, plan_note = None, f"LLM 规划异常（{type(exc).__name__}），沿用规则路由"
        if cleaned is None:
            plan_note = plan_note or "LLM 规划输出不合规，沿用规则路由"
        elif cleaned["intent"] == "help" and rule_intent != "help":
            plan_note = "LLM 判为能力说明，保留规则路由"
        else:
            intent = cleaned["intent"]
            planner = "llm"
            code = code or cleaned["code"]
            parsed_qty = parsed_qty or cleaned["qty"]
            parsed_due = parsed_due or cleaned["due"]
            plan_note = cleaned["reason"]

    trace.append(TraceStep(
        step="识别意图", tool="llm" if planner == "llm" else "plan", ok=True,
        summary=f"{INTENT_LABEL.get(intent, intent)}" + (f" · {code}" if code else "")
                + (f" · {plan_note}" if plan_note and planner == "llm" else ""),
        args={"intent": intent, "code": code, "qty": parsed_qty, "due": parsed_due, "planner": planner},
    ))
    if plan_note and planner == "rule" and llm_on:
        trace.append(TraceStep(step="LLM 规划回退规则", tool="llm", ok=False, summary=plan_note))

    # 长期记忆：只做"提示增加了多少相关历史"，不把历史内容塞进结论，避免污染口径
    st.recalled = [r["text"] for r in memory.recall(q, k=2, exclude_session=sid)] if len(q) >= 4 else []
    if st.recalled:
        trace.append(TraceStep(step="长期记忆召回", tool="memory", ok=True,
                               summary=f"命中 {len(st.recalled)} 条历史摘记（仅作提醒，不参与口径）"))

    ctx = Ctx(
        question=q,
        intent=intent,
        trace=trace,
        session=st,
        code=code,
        product=product,
        qty=qty or parsed_qty,
        due=due or parsed_due,
    )

    ok = True
    error = None
    try:
        handler = HANDLERS.get(intent, _h_help)
        payload = handler(ctx)
    except Exception as exc:  # noqa: BLE001 —— 失败也要返回可读说明与 trace
        ok = False
        error = f"{type(exc).__name__}: {exc}"[:300]
        payload = {
            "answer": f"这次没有算出来：{error}。可以换一种问法，或先确认物料/产品编码存在。",
            "data": {},
            "evidence": [],
            "followups": ["哪些外购物料还没下采购 PO？", "MT000569 现在是什么状态？", "PR000005 现在最多可供多少套？"],
        }

    template_raw = payload["answer"]
    narrated = False
    narrate_note = ""

    # 表格类结论不做润色：改写 Markdown 表格会把逐行数据弄丢，模板更适合逐条核对。
    if ok and llm_on and llm.narrate_enabled() and intent not in ("help",) and "|" not in template_raw:
        try:
            text = llm.narrate(q, template_raw, INTENT_LABEL.get(intent, intent))
        except Exception as exc:  # noqa: BLE001 —— 润色层异常同样不该阻断回答
            text, narrate_note = None, f"LLM 润色异常（{type(exc).__name__}），沿用模板结论"
        if not text:
            narrate_note = narrate_note or "LLM 润色失败，沿用模板结论"
        else:
            invented = _unknown_numbers(text, template_raw + "\n" + q)
            if invented:
                narrate_note = f"润色稿含模板外数字（{'/'.join(invented[:5])}），已回退模板"
            else:
                payload["answer"] = text
                narrated = True
                trace.append(TraceStep(step="LLM 润色", tool="llm", ok=True,
                                       summary=f"{llm.status().get('model') or 'llm'} · {len(text)} 字"))
        if narrate_note:
            trace.append(TraceStep(step="LLM 润色回退模板", tool="llm", ok=False, summary=narrate_note))

    report = guardrails.check_output(
        payload["answer"], intent=intent, question=q,
        allowed_numbers_source=template_raw if narrated else None,
    )
    answer = report["text"]
    template = guardrails.check_output(template_raw, intent=intent, question=q)["text"] if narrated else answer

    if report["hits"]:
        trace.append(TraceStep(step="护栏改写（去承诺措辞）", tool="guard", ok=True,
                               summary="、".join(report["hits"])))
    if report["violations"]:
        high = any(v["severity"] == "high" for v in report["violations"])
        trace.append(TraceStep(step="输出护栏告警", tool="guard", ok=not high,
                               summary="；".join(v["detail"] for v in report["violations"])[:160]))
    trace.append(TraceStep(step="完成口径核对与出处标注", tool="guard", ok=True,
                           summary=f"{len(payload['evidence'])} 条 CQ 出处 · 风险 {report['risk']}"))

    # 工作记忆槽位（供"它还能生产多少"这类省略问法）
    if code:
        st.last_code = code
    if ctx.product or (code and code.startswith("PR")):
        st.last_product = ctx.product or code
    elif ok and (payload.get("data") or {}).get("product"):
        st.last_product = payload["data"]["product"]
    if not st.last_code:
        candidate = (payload.get("data") or {}).get("code")
        if isinstance(candidate, str):
            st.last_code = candidate
    st.last_intent = intent
    st.last_qty = parsed_qty or st.last_qty
    st.last_due = parsed_due or st.last_due

    _remember(st, q, answer, template, intent=intent, intent_label=INTENT_LABEL.get(intent, intent),
              risk=report["risk"], violations=report["violations"], evidence=payload["evidence"], code=code)

    if planner == "llm":
        engine = "llm planner + " + ("llm narration + " if narrated else "") + "ontology tools"
    else:
        engine = "rule-based planner + " + ("llm narration + " if narrated else "") + "ontology tools"

    return {
        "ok": ok,
        "error": error,
        "intent": intent,
        "intentLabel": INTENT_LABEL.get(intent, intent),
        "question": q,
        "answer": answer,
        "answerTemplate": template,
        "trace": [asdict(t) for t in trace],
        "evidence": payload["evidence"],
        "data": payload["data"],
        "followups": payload.get("followups", []),
        "guardrails": {
            "rewritten": bool(report["hits"]) or bool(report["repairs"]),
            "hits": report["hits"],
            "violations": report["violations"],
            "repairs": report["repairs"],
            "risk": report["risk"],
            "requiresReview": report["requiresReview"],
            "disclaimer": DISCLAIMER,
            "signed": False,
        },
        "review": {"required": report["requiresReview"], "risk": report["risk"], "reasons": report["reasons"]},
        "llm": {
            "enabled": llm_on,
            "planner": planner,
            "narrated": narrated,
            "model": llm.status()["model"] if llm_on else None,
            "planNote": plan_note,
            "narrateNote": narrate_note,
        },
        "memory": _memory_block(st),
        "sessionId": sid,
        "elapsedMs": int((time.perf_counter() - t0) * 1000),
        "engine": engine,
    }


def tools() -> list[dict[str, Any]]:
    return TOOLS.describe()


class Agent:
    """薄包装，便于 FastAPI 侧持有单例。"""

    def ask(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return ask(*args, **kwargs)

    def tools(self) -> list[dict[str, Any]]:
        return tools()

    def session(self, sid: str) -> dict[str, Any] | None:
        return session(sid)

    def reset(self, sid: str) -> bool:
        return reset_session(sid)


_AGENT = Agent()


def get_agent() -> Agent:
    return _AGENT
