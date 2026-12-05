"""本体服务层：加载 `ontology/` 下的 TTL，为 API 与智能体提供只读语义能力。

提供八块内容（全部只读、可缓存）：
    health()          文件与三元组状态（/healthz 用）
    summary()         概念层：类、对象属性、数据属性、状态枚举（中文 label / comment / domain / range）
    data_overview()   示例数据：物料样例、产品、需求预测、状态与层级分布
    cq_results()      逐条执行 queries.rq 回归，返回命中行数、期望值与明细（限行）
    shacl_report()    用 shapes.ttl 校验 data.ttl，返回是否合规与违规明细
    sparql(text)      只读 SPARQL（拒绝更新/SERVICE），自动补前缀
    materials(...)    物料检索（编码/名称/类型/层级/状态）
    entity(code)      单实体详情（类型、库存、状态、上下级、用量、需求）
    subgraph(code)    BOM 子图（节点 + 边），供知识图谱页可视化
    metrics()         指标驾驶舱：两种可供应量口径、瓶颈、缺口、覆盖与质量

多模块（MODULES）：
    product     产品本体（ontology/ 根目录，默认模块，口径 A 不变）
    supplychain 供应链本体（ontology/supplychain/，复用产品物料与 BOM）

口径（裁决 #13，2026-12-05，不得更改）：
    当前可供应量 = 成品可用库存
    理论可生产量 = 成品可用库存 + 按物料库存可生产数（沿组成结构逐层取瓶颈）
    在制、在途只作参考，不进两个口径，也不参与齐套（齐套只认已入库）。
"""
from __future__ import annotations

import copy
import functools
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS

OA = Namespace("https://ontologyworkshop.example.org/oa#")
OAD = Namespace("https://ontologyworkshop.example.org/oa/data#")
SC = Namespace("https://ontologyworkshop.example.org/sc#")
SCD = Namespace("https://ontologyworkshop.example.org/sc/data#")

FILES = {
    "ontology": "ontology.ttl",
    "data": "data.ttl",
    "shapes": "shapes.ttl",
    "queries": "queries.rq",
}

# 本体模块登记表：每个模块一套 ontology/data/shapes/queries，默认产品本体。
# requires 表示查询与 SHACL 推理时需要一并加载的上游模块（供应链复用产品物料与 BOM）。
MODULES: dict[str, dict[str, Any]] = {
    "product": {
        "id": "product",
        "label": "产品本体",
        "dir": "",
        "files": FILES,
        "namespace": str(OA),
        "dataNamespace": str(OAD),
        "requires": (),
        "classOrder": [
            "Material",
            "Product",
            "InHouseItem",
            "PurchasedItem",
            "Stock",
            "FinishedStock",
            "MaterialStock",
            "MaterialStatus",
            "DemandForecast",
            "MaterialUsage",
        ],
        "enums": (),
        "description": "产品—物料组成、库存、状态与需求预测（口径 A）。",
    },
    "supplychain": {
        "id": "supplychain",
        "label": "供应链本体",
        "dir": "supplychain",
        "files": {
            "ontology": "ontology.ttl",
            "data": "data.ttl",
            "shapes": "shapes.ttl",
            "queries": "queries.rq",
        },
        "namespace": str(SC),
        "dataNamespace": str(SCD),
        "requires": ("product",),
        "classOrder": [
            "Supplier",
            "Region",
            "Warehouse",
            "TransportLane",
            "SupplyOffer",
            "SupplierStatus",
            "SupplyRole",
            "TransportMode",
            "RiskLevel",
        ],
        "enums": ("SupplierStatus", "SupplyRole", "TransportMode", "RiskLevel"),
        "description": "供应商—物料—运输线路的供货网络，回答单源风险、区域集中与提前期。",
    },
}
DEFAULT_MODULE = "product"

PREFIX_BLOCK = """PREFIX oa:   <https://ontologyworkshop.example.org/oa#>
PREFIX oad:  <https://ontologyworkshop.example.org/oa/data#>
PREFIX sc:   <https://ontologyworkshop.example.org/sc#>
PREFIX scd:  <https://ontologyworkshop.example.org/sc/data#>
PREFIX rdf:  <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl:  <http://www.w3.org/2002/07/owl#>
PREFIX xsd:  <http://www.w3.org/2001/XMLSchema#>
PREFIX sh:   <http://www.w3.org/ns/shacl#>
"""

# 只读白名单：出现这些关键字即拒绝（SPARQL Update 会改数据）
FORBIDDEN = (
    "INSERT", "DELETE", "LOAD", "CLEAR", "DROP", "CREATE", "ADD", "MOVE", "COPY",
    "SERVICE", "WITH", "USING",
)
ALLOWED_START = ("PREFIX", "BASE", "SELECT", "ASK", "CONSTRUCT", "DESCRIBE")

MARKER = re.compile(
    r"^#\s*={3,}\s*((?:SC-)?CQ-\d+)\s+(.*?)\s*\|\s*期望行数:\s*(\d+|TBD)\s*={3,}\s*$",
    re.M,
)
CQ_IN_COMMENT = re.compile(r"((?:SC-)?CQ-\d+)")
CN = re.compile(r"[\u4e00-\u9fff]")

# rdflib 的 SPARQL 解析基于 pyparsing，解析器对象不是线程安全的：
# 预热线程与请求线程同时查询会抛 "Param.postParse2() missing ... argument"。
# 所有 g.query(...) 及结果的惰性遍历都必须在这把可重入锁内完成。
_QUERY_LOCK = threading.RLock()


# ---------------------------------------------------------------- 路径与加载
def _module(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    cfg = MODULES.get(module)
    if cfg is None:
        raise KeyError(f"未知本体模块：{module}（可选：{', '.join(MODULES)}）")
    return cfg


def _root() -> Path:
    return Path(__file__).resolve().parents[1]


def _base(module: str = DEFAULT_MODULE) -> Path:
    """模块目录；可用环境变量 ONTOLOGY_DIR 覆盖根目录（测试用）。"""
    cfg = _module(module)
    root = Path(os.environ["ONTOLOGY_DIR"]) if os.environ.get("ONTOLOGY_DIR") else _root() / "ontology"
    return root / cfg["dir"] if cfg["dir"] else root


def _files(module: str = DEFAULT_MODULE) -> dict[str, str]:
    return _module(module)["files"]


def _parse(g: Graph, module: str, key: str) -> None:
    g.parse(_base(module) / _files(module)[key], format="turtle")


@functools.lru_cache(maxsize=4)
def _graph(module: str = DEFAULT_MODULE) -> Graph:
    """模块本体 + 数据合并图；requires 中的上游模块一并载入（只读）。"""
    g = Graph()
    seen: set[str] = set()

    def load(key: str) -> None:
        if key in seen:
            return
        seen.add(key)
        _parse(g, key, "ontology")
        _parse(g, key, "data")
        for req in _module(key)["requires"]:
            load(req)

    load(module)
    return g


@functools.lru_cache(maxsize=4)
def _ont_graph(module: str = DEFAULT_MODULE) -> Graph:
    """模块自己的概念层（不含数据、不含上游模块，供概念层页展示）。"""
    g = Graph()
    _parse(g, module, "ontology")
    return g


@functools.lru_cache(maxsize=4)
def _validation_ont_graph(module: str = DEFAULT_MODULE) -> Graph:
    """SHACL 推理用的概念层：模块 + requires 的上游概念层。"""
    g = Graph()
    seen: set[str] = set()

    def load(key: str) -> None:
        if key in seen:
            return
        seen.add(key)
        _parse(g, key, "ontology")
        for req in _module(key)["requires"]:
            load(req)

    load(module)
    return g


@functools.lru_cache(maxsize=4)
def _data_graph(module: str = DEFAULT_MODULE) -> Graph:
    g = Graph()
    _parse(g, module, "data")
    return g


@functools.lru_cache(maxsize=4)
def _shapes_graph(module: str = DEFAULT_MODULE) -> Graph:
    g = Graph()
    _parse(g, module, "shapes")
    return g


@functools.lru_cache(maxsize=4)
def _queries(module: str = DEFAULT_MODULE) -> tuple[tuple[str, str, int | None, str], ...]:
    """解析模块的 queries.rq → ((编号, 标题, 期望行数或 None, SPARQL 文本), ...)。"""
    text = (_base(module) / _files(module)["queries"]).read_text(encoding="utf-8")
    marks = list(MARKER.finditer(text))
    out: list[tuple[str, str, int | None, str]] = []
    for i, m in enumerate(marks):
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        body = "\n".join(line for line in body.splitlines() if not line.startswith("#")).strip()
        raw = m.group(3)
        out.append((m.group(1), m.group(2).strip(), None if raw == "TBD" else int(raw), body))
    return tuple(out)


def modules() -> list[dict[str, Any]]:
    """模块清单与文件状态（供前端模块切换与健康检查）。"""
    out: list[dict[str, Any]] = []
    for key, cfg in MODULES.items():
        base = _base(key)
        files: dict[str, Any] = {}
        for name, filename in cfg["files"].items():
            p = base / filename
            files[name] = {
                "path": str(p),
                "exists": p.exists(),
                "size": p.stat().st_size if p.exists() else 0,
                "mtime": p.stat().st_mtime if p.exists() else None,
            }
        out.append({
            "id": key,
            "label": cfg["label"],
            "description": cfg["description"],
            "namespace": cfg["namespace"],
            "dataNamespace": cfg["dataNamespace"],
            "requires": list(cfg["requires"]),
            "dir": cfg["dir"] or ".",
            "ok": all(f["exists"] for f in files.values()),
            "files": files,
        })
    return out


def reset_cache() -> None:
    """数据重新生成后调用，丢弃所有缓存。"""
    for fn in (_graph, _ont_graph, _data_graph, _shapes_graph, _queries, _cq_payload, _shacl_payload):
        fn.cache_clear()
    _shacl_done.clear()
    with _shacl_lock:
        for state in _shacl_state.values():
            state.update(running=False, error=None, startedAt=None, finishedAt=None)


# ---------------------------------------------------------------- 小工具
def _local(term: Any) -> str:
    s = str(term)
    return s.split("#")[-1].split("/")[-1]


def _label(g: Graph, node: Any, default: str | None = None) -> str:
    labels = [str(o) for o in g.objects(node, RDFS.label)]
    for s in labels:
        if CN.search(s):
            return s
    if labels:
        return labels[0]
    return default if default is not None else _local(node)


def _comment(g: Graph, node: Any) -> str:
    values = [str(o) for o in g.objects(node, RDFS.comment)]
    for s in values:
        if CN.search(s):
            return s
    return values[0] if values else ""


def _num(g: Graph, node: Any, pred: Any, default: int | None = None) -> int | None:
    v = g.value(node, pred)
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _flag(g: Graph, node: Any, pred: Any) -> bool | None:
    v = g.value(node, pred)
    if v is None:
        return None
    return str(v).strip().lower() in ("true", "1")


def _stock(g: Graph, node: Any) -> dict[str, Any] | None:
    s = g.value(node, OA.hasStock)
    if s is None:
        return None
    return {
        "uri": str(s),
        "kind": _local(next(g.objects(s, RDF.type), "Stock")),
        "qty": _num(g, s, OA.stockQty, 0) or 0,
    }


def _status(g: Graph, node: Any) -> dict[str, Any] | None:
    s = g.value(node, OA.hasStatus)
    if s is None:
        return None
    return {"name": _local(s), "label": _label(g, s)}


def _type_of(g: Graph, node: Any) -> str:
    if (node, RDF.type, OA.Product) in g:
        return "Product"
    if (node, RDF.type, OA.InHouseItem) in g:
        return "InHouseItem"
    if (node, RDF.type, OA.PurchasedItem) in g:
        return "PurchasedItem"
    return "Material"


def _resolve(code: str) -> URIRef:
    """物料编码（PR000005 / MT000569）、需求单号（DF-2026-001）或完整 IRI → 个体 IRI。"""
    g = _graph()
    raw = str(code).strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        return URIRef(raw)
    direct = OAD[raw]
    if g.value(direct, OA.materialCode) is not None or (direct, RDF.type, OA.DemandForecast) in g:
        return direct
    hit = next(g.subjects(OA.materialCode, Literal(raw)), None)
    if hit is None:
        hit = next(g.subjects(OA.forecastNo, Literal(raw)), None)
    if hit is None:
        raise KeyError(f"未找到实体：{raw}")
    return hit


def has_code(code: str) -> bool:
    """编码是否存在（LLM 规划出来的编码必须过这一关，防止臆造）。"""
    try:
        _resolve(code)
        return True
    except KeyError:
        return False


def _material_rows(g: Graph) -> list[URIRef]:
    return sorted(
        {s for s in g.subjects(OA.materialCode, None) if isinstance(s, URIRef)},
        key=lambda s: str(g.value(s, OA.materialCode) or ""),
    )


# ---------------------------------------------------------------- 健康检查
def health(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    base = _base(module)
    files: dict[str, Any] = {}
    for key, name in _files(module).items():
        p = base / name
        files[key] = {
            "path": str(p),
            "exists": p.exists(),
            "size": p.stat().st_size if p.exists() else 0,
            "mtime": p.stat().st_mtime if p.exists() else None,
        }
    ok = all(f["exists"] for f in files.values())
    payload: dict[str, Any] = {
        "ok": ok,
        "module": module,
        "label": _module(module)["label"],
        "base": str(base),
        "files": files,
        "modules": modules(),
    }
    if ok:
        g = _graph(module)
        payload.update(triples=len(g), materials=len(_material_rows(g)), shacl=shacl_status(module))
    return payload


# ---------------------------------------------------------------- 概念层
def summary(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    cfg = _module(module)
    g = _ont_graph(module)
    full = _graph(module)
    order = cfg["classOrder"]

    classes: list[dict[str, Any]] = []
    for c in g.subjects(RDF.type, OWL.Class):
        if not isinstance(c, URIRef):
            continue  # 匿名等价类（unionOf / oneOf）不进入展示列表
        name = _local(c)
        parents = [o for o in g.objects(c, RDFS.subClassOf) if isinstance(o, URIRef)]
        disjoint = [o for o in g.objects(c, OWL.disjointWith) if isinstance(o, URIRef)]
        comment = _comment(g, c)
        classes.append({
            "name": name,
            "label": _label(g, c),
            "comment": comment,
            "parents": [_local(p) for p in parents],
            "parentLabels": [_label(g, p) for p in parents],
            "disjointWith": [_local(d) for d in disjoint],
            "serves": sorted(set(CQ_IN_COMMENT.findall(comment))),
            "individuals": sum(1 for _ in full.subjects(RDF.type, c)) if name in cfg["enums"] or name == "MaterialStatus" else None,
        })
    classes.sort(key=lambda x: (order.index(x["name"]) if x["name"] in order else 99, x["name"]))

    def _props(*types: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for t in types:
            for p in g.subjects(RDF.type, t):
                if not isinstance(p, URIRef) or _local(p) in seen:
                    continue
                seen.add(_local(p))
                dom = g.value(p, RDFS.domain)
                rng = g.value(p, RDFS.range)
                inv = g.value(p, OWL.inverseOf)
                dom = dom if isinstance(dom, URIRef) else None
                rng = rng if isinstance(rng, URIRef) else None
                inv = inv if isinstance(inv, URIRef) else None
                comment = _comment(g, p)
                items.append({
                    "name": _local(p),
                    "label": _label(g, p),
                    "comment": comment,
                    "domain": _local(dom) if dom is not None else None,
                    "domainLabel": _label(g, dom) if dom is not None else None,
                    "range": _local(rng) if rng is not None else None,
                    "rangeLabel": _label(g, rng) if rng is not None else None,
                    "inverseOf": _local(inv) if inv is not None else None,
                    "functional": (p, RDF.type, OWL.FunctionalProperty) in g,
                    "serves": sorted(set(CQ_IN_COMMENT.findall(comment))),
                })
        items.sort(key=lambda x: x["name"])
        return items

    statuses = []
    if (OA.MaterialStatus, RDF.type, OWL.Class) in g:
        for s in full.subjects(RDF.type, OA.MaterialStatus):
            statuses.append({"name": _local(s), "label": _label(g, s), "comment": _comment(g, s)})
        statuses.sort(key=lambda x: x["name"])

    # 其他枚举（供应链的准入状态/角色/运输方式/风险等级）按类分组返回，
    # 产品本体仍保留原有的 statuses 结构，避免既有页面与回归口径变化。
    enums = []
    for name in cfg["enums"]:
        cls = next((c for c in g.subjects(RDF.type, OWL.Class) if _local(c) == name), None)
        if cls is None:
            continue
        values = [
            {"name": _local(v), "label": _label(g, v), "comment": _comment(g, v)}
            for v in full.subjects(RDF.type, cls)
        ]
        values.sort(key=lambda x: x["name"])
        enums.append({
            "name": name,
            "label": _label(g, cls),
            "comment": _comment(g, cls),
            "values": values,
        })

    ontology_label = ""
    for o in g.subjects(RDF.type, OWL.Ontology):
        ontology_label = _label(g, o)
        break

    return {
        "module": module,
        "namespace": cfg["namespace"],
        "dataNamespace": cfg["dataNamespace"],
        "title": ontology_label,
        "counts": {
            "classes": len(classes),
            "objectProperties": len(_props(OWL.ObjectProperty)),
            "dataProperties": len(_props(OWL.DatatypeProperty)),
            "statuses": len(statuses),
            "enums": sum(len(e["values"]) for e in enums),
            "anonymousClasses": sum(1 for c in g.subjects(RDF.type, OWL.Class) if not isinstance(c, URIRef)),
            "triples": len(full),
        },
        "classes": classes,
        "objectProperties": _props(OWL.ObjectProperty),
        "dataProperties": _props(OWL.DatatypeProperty),
        "statuses": statuses,
        "enums": enums,
    }


# ---------------------------------------------------------------- 示例数据
def _forecast_rows(g: Graph) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for f in g.subjects(RDF.type, OA.DemandForecast):
        p = g.value(f, OA.forecastProduct)
        rows.append({
            "id": _local(f),
            "no": str(g.value(f, OA.forecastNo) or ""),
            "qty": _num(g, f, OA.demandQty, 0) or 0,
            "due": str(g.value(f, OA.requiredDate) or ""),
            "product": str(g.value(p, OA.materialCode) or _local(p)) if p is not None else None,
            "productName": (str(g.value(p, OA.materialName) or _label(g, p)) if p is not None else None),
        })
    rows.sort(key=lambda r: (r["due"], r["no"]))
    return rows


def data_overview(sample: int = 12) -> dict[str, Any]:
    g = _graph()
    ontology = _ont_graph()
    mats = _material_rows(g)

    by_type = {"product": 0, "inHouse": 0, "components": 0, "purchased": 0}
    by_level: dict[int, int] = {}
    by_status: dict[str, int] = {}
    purchased_no_po = 0
    transit_materials = 0
    transit_total = 0
    stock_total_material = 0
    stock_total_finished = 0

    rows: list[dict[str, Any]] = []
    for m in mats:
        t = _type_of(g, m)
        if t == "Product":
            by_type["product"] += 1
            by_type["inHouse"] += 1
        elif t == "InHouseItem":
            by_type["inHouse"] += 1
            by_type["components"] += 1
        else:
            by_type["purchased"] += 1
        level = _num(g, m, OA.materialLevel, 0) or 0
        by_level[level] = by_level.get(level, 0) + 1
        st = _status(g, m)
        if st:
            by_status[st["name"]] = by_status.get(st["name"], 0) + 1
        stock = _stock(g, m) or {"kind": "MaterialStock", "qty": 0}
        if stock["kind"] == "FinishedStock":
            stock_total_finished += stock["qty"]
        else:
            stock_total_material += stock["qty"]
        if t == "PurchasedItem":
            if _flag(g, m, OA.poIssued) is False:
                purchased_no_po += 1
            tq = _num(g, m, OA.transitQty, 0) or 0
            if tq > 0:
                transit_materials += 1
                transit_total += tq
        rows.append({
            "code": str(g.value(m, OA.materialCode) or ""),
            "name": str(g.value(m, OA.materialName) or ""),
            "type": t,
            "level": level,
            "unit": str(g.value(m, OA.unitName) or ""),
            "stock": stock["qty"],
            "stockKind": stock["kind"],
            "status": st["label"] if st else None,
        })

    products = [r for r in rows if r["type"] == "Product"]
    forecasts = _forecast_rows(g)
    for p in products:
        p["demand"] = [f for f in forecasts if f["product"] == p["code"]]

    # 7 值枚举全部展示（当前数据未出现的显示 0）
    statuses = []
    for s in ontology.subjects(RDF.type, OA.MaterialStatus):
        name = _local(s)
        statuses.append({"name": name, "label": _label(ontology, s), "count": by_status.get(name, 0)})
    statuses.sort(key=lambda x: (-x["count"], x["name"]))

    return {
        "counts": {
            "materials": len(rows),
            "products": by_type["product"],
            "inHouse": by_type["inHouse"],
            "components": by_type["components"],
            "purchased": by_type["purchased"],
            "edges": len(set(g.subject_objects(OA.hasChildMaterial))),
            "usages": sum(1 for _ in g.subjects(RDF.type, OA.MaterialUsage)),
            "forecasts": len(forecasts),
            "stocks": len(set(g.subject_objects(OA.hasStock))),
            "statuses": len(statuses),
        },
        "types": by_type,
        "levels": [{"level": k, "count": v} for k, v in sorted(by_level.items())],
        "statuses": statuses,
        "stock": {
            "finishedTotal": stock_total_finished,
            "materialTotal": stock_total_material,
            "purchasedNoPo": purchased_no_po,
            "transitMaterials": transit_materials,
            "transitTotal": transit_total,
        },
        "products": products,
        "forecasts": forecasts,
        "samples": rows[:sample],
    }


# ---------------------------------------------------------------- CQ 回归
@functools.lru_cache(maxsize=4)
def _cq_payload(limit: int = 200, module: str = DEFAULT_MODULE) -> dict[str, Any]:
    g = _graph(module)
    items: list[dict[str, Any]] = []
    passed = 0
    for cid, title, expected, qtext in _queries(module):
        error = None
        vars_: list[str] = []
        rows: list[list[str]] = []
        try:
            with _QUERY_LOCK:
                res = g.query(qtext)
                vars_ = [str(v) for v in res.vars]
                total = 0
                for row in res:
                    total += 1
                    if len(rows) < limit:
                        rows.append(["" if v is None else str(v) for v in row])
        except Exception as exc:  # noqa: BLE001 —— 查询错误原样返回给前端
            total, error = 0, f"{type(exc).__name__}: {exc}"[:300]
        ok = error is None and total >= 1 and (expected is None or total == expected)
        passed += 1 if ok else 0
        items.append({
            "id": cid,
            "title": title,
            "expected": expected,
            "hit": total,
            "ok": ok,
            "error": error,
            "columns": vars_,
            "rows": rows,
            "truncated": total > len(rows),
        })
    return {
        "module": module,
        "ok": passed == len(items),
        "summary": {"total": len(items), "passed": passed, "failed": len(items) - passed},
        "items": items,
    }


def cq_results(only: str | None = None, module: str = DEFAULT_MODULE) -> dict[str, Any]:
    payload = copy.deepcopy(_cq_payload(module=module))
    if only:
        key = only.strip().upper()
        payload["items"] = [i for i in payload["items"] if i["id"].upper() == key]
        passed = sum(1 for i in payload["items"] if i["ok"])
        payload["summary"] = {"total": len(payload["items"]), "passed": passed, "failed": len(payload["items"]) - passed}
        payload["ok"] = passed == len(payload["items"]) and bool(payload["items"])
    return payload


def cq_queries(module: str = DEFAULT_MODULE) -> list[dict[str, Any]]:
    """CQ 清单 + SPARQL 原文，供本体页展示。"""
    return [
        {"id": cid, "title": title, "expected": expected, "sparql": qtext}
        for cid, title, expected, qtext in _queries(module)
    ]


# ---------------------------------------------------------------- SHACL
def _shacl_cache_file(module: str = DEFAULT_MODULE) -> Path:
    name = "shacl-report.json" if module == DEFAULT_MODULE else f"shacl-{module}.json"
    return _root() / ".cache" / name


def _read_shacl_cache(module: str = DEFAULT_MODULE) -> dict[str, Any] | None:
    """磁盘缓存命中则返回结果（按数据 / 形状 / 本体的文件指纹校验）。"""
    try:
        path = _shacl_cache_file(module)
        if path.exists():
            blob = json.loads(path.read_text(encoding="utf-8"))
            if blob.get("key") == _shacl_cache_key(module) and isinstance(blob.get("payload"), dict):
                return blob["payload"]
    except Exception:  # noqa: BLE001 —— 缓存损坏当作未命中
        return None
    return None


@functools.lru_cache(maxsize=4)
def _shacl_payload(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    """SHACL 结果；按模块各自的数据 / 形状 / 本体指纹缓存到磁盘。"""
    disk = _read_shacl_cache(module)
    if disk is not None:
        _shacl_done.add(module)
        return disk

    try:
        from pyshacl import validate
    except ImportError as exc:  # pragma: no cover
        return {"available": False, "conforms": None, "error": f"pyshacl 未安装：{exc}", "violations": []}

    with _QUERY_LOCK:
        conforms, report_graph, report_text = validate(
            _data_graph(module),
            shacl_graph=_shapes_graph(module),
            ont_graph=_validation_ont_graph(module),
            inference="rdfs",
            abort_on_first=False,
            allow_infos=False,
        )
        query = """
        PREFIX sh: <http://www.w3.org/ns/shacl#>
        SELECT ?focus ?path ?value ?message WHERE {
            ?r a sh:ValidationResult ;
               sh:focusNode ?focus ;
               sh:resultMessage ?message .
            OPTIONAL { ?r sh:resultPath ?path }
            OPTIONAL { ?r sh:value ?value }
        } ORDER BY ?focus
        """
        violations: list[dict[str, Any]] = []
        for r in report_graph.query(query):
            focus, path, value, message = (("" if x is None else str(x)) for x in r)
            violations.append({
                "focus": focus.split("#")[-1] if "#" in focus else focus,
                "path": path.split("#")[-1] if path else None,
                "value": value or None,
                "message": message,
            })
    payload = {
        "available": True,
        "module": module,
        "conforms": bool(conforms),
        "count": len(violations),
        "violations": violations[:100],
        "truncated": len(violations) > 100,
        "shapesFile": str(Path(_module(module)["dir"]) / _files(module)["shapes"]) if _module(module)["dir"] else _files(module)["shapes"],
    }
    try:
        path = _shacl_cache_file(module)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": _shacl_cache_key(module), "payload": payload}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001 —— 缓存写不进去不影响结果
        pass
    _shacl_done.add(module)
    return payload


def _shacl_cache_key(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    key: dict[str, Any] = {}
    names = [module, *_module(module)["requires"]]
    for m in names:
        for fname in ("data", "shapes", "ontology"):
            p = _base(m) / _files(m)[fname]
            st = p.stat()
            key[f"{m}:{fname}"] = [st.st_mtime_ns, st.st_size]
    return key


_shacl_state: dict[str, dict[str, Any]] = {}
_shacl_done: set[str] = set()
_shacl_lock = threading.Lock()


def _state(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    return _shacl_state.setdefault(
        module,
        {"running": False, "error": None, "startedAt": None, "finishedAt": None},
    )


def _shacl_background(module: str) -> None:
    state = _state(module)
    try:
        _shacl_payload(module)
        state["error"] = None
    except Exception as exc:  # pragma: no cover —— 后台线程不能向外抛
        state["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        state["running"] = False
        state["finishedAt"] = time.time()


def shacl_report(wait: bool = False, module: str = DEFAULT_MODULE) -> dict[str, Any]:
    """SHACL 校验结果。

    首次计算约 30 秒（pyshacl 会按 focus node 逐个执行 SPARQL 约束）。
    wait=False 且无缓存时启动后台线程并立即返回 running=True，前端轮询；
    wait=True 同步算完（命令行、测试用）。
    """
    if module in _shacl_done:
        return copy.deepcopy(_shacl_payload(module))
    if _read_shacl_cache(module) is not None:  # 磁盘缓存命中：直接返回，不必进入"计算中"
        _shacl_payload(module)
        return copy.deepcopy(_shacl_payload(module))
    if wait:
        _shacl_payload(module)
        return copy.deepcopy(_shacl_payload(module))
    state = _state(module)
    with _shacl_lock:
        if not state["running"]:
            state.update(running=True, error=None, startedAt=time.time(), finishedAt=None)
            threading.Thread(target=_shacl_background, args=(module,), name=f"shacl-{module}", daemon=True).start()
    return {
        "available": False,
        "module": module,
        "conforms": None,
        "count": 0,
        "violations": [],
        "truncated": False,
        "running": True,
        "error": state.get("error"),
        "message": "SHACL 校验进行中（首次约 30 秒），稍后刷新即可",
    }


def shacl_status(module: str = DEFAULT_MODULE) -> dict[str, Any]:
    state = _state(module)
    started, finished = state.get("startedAt"), state.get("finishedAt")
    payload = _shacl_payload(module) if module in _shacl_done else _read_shacl_cache(module)
    return {
        "cached": payload is not None,
        "conforms": payload.get("conforms") if payload else None,
        "running": bool(state["running"]),
        "error": state.get("error"),
        "seconds": round(finished - started, 1) if started and finished else None,
    }


# ---------------------------------------------------------------- 只读 SPARQL
def _strip_literals(text: str) -> str:
    """去掉字符串字面量与注释，避免把值里的关键字误判为更新语句。"""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            out.append(" ")
        elif ch == "#":
            while i < n and text[i] != "\n":
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def sparql(text: str, limit: int = 200, module: str = DEFAULT_MODULE) -> dict[str, Any]:
    query = (text or "").strip()
    if not query:
        raise ValueError("SPARQL 不能为空")
    bare = _strip_literals(query).upper()
    first = re.sub(r"^\s*", "", bare)
    if not first.startswith(ALLOWED_START):
        raise PermissionError("只允许 SELECT / ASK / CONSTRUCT / DESCRIBE 查询")
    for kw in FORBIDDEN:
        if re.search(rf"\b{kw}\b", bare):
            raise PermissionError(f"只读端点不接受 {kw}（更新语句与 SERVICE 已禁用）")

    g = _graph(module)
    full = query if re.search(r"^\s*PREFIX", query, re.I) else PREFIX_BLOCK + query

    with _QUERY_LOCK:
        res = g.query(full)

        if res.type == "ASK":
            return {"kind": "ASK", "boolean": bool(res.askAnswer)}
        if res.type in ("CONSTRUCT", "DESCRIBE"):
            graph = Graph()
            for triple in res:
                graph.add(triple)
            return {"kind": res.type, "turtle": graph.serialize(format="turtle"), "triples": len(graph)}

        columns = [str(v) for v in res.vars]
        rows: list[list[str]] = []
        total = 0
        for row in res:
            total += 1
            if len(rows) < limit:
                rows.append(["" if v is None else str(v) for v in row])
        return {"kind": "SELECT", "columns": columns, "rows": rows, "total": total, "truncated": total > len(rows)}


# ---------------------------------------------------------------- 物料检索
TYPE_MAP = {
    "product": "Product",
    "产品": "Product",
    "inhourse": "InHouseItem",
    "自制件": "InHouseItem",
    "purchased": "PurchasedItem",
    "外购": "PurchasedItem",
    "外购物料": "PurchasedItem",
}


def materials(
    q: str | None = None,
    type: str | None = None,
    level: int | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    g = _graph()
    want_type = TYPE_MAP.get((type or "").strip().lower()) or TYPE_MAP.get((type or "").strip())
    needle = (q or "").strip().lower()
    want_status = (status or "").strip()

    matched: list[dict[str, Any]] = []
    for m in _material_rows(g):
        code = str(g.value(m, OA.materialCode) or "")
        name = str(g.value(m, OA.materialName) or "")
        if needle and needle not in code.lower() and needle not in name.lower():
            continue
        t = _type_of(g, m)
        if want_type and t != want_type:
            continue
        lv = _num(g, m, OA.materialLevel, 0) or 0
        if level is not None and lv != level:
            continue
        st = _status(g, m)
        if want_status and (not st or st["label"] != want_status):
            continue
        matched.append({
            "code": code,
            "name": name,
            "type": t,
            "level": lv,
            "unit": str(g.value(m, OA.unitName) or ""),
            "stock": (_stock(g, m) or {}).get("qty", 0),
            "status": st["label"] if st else None,
        })
    limit = max(1, min(int(limit), 500))
    rows = matched[offset: offset + limit]
    return {"total": len(matched), "offset": offset, "limit": limit, "rows": rows}


# ---------------------------------------------------------------- 实体详情
def entity(code: str) -> dict[str, Any]:
    g = _graph()
    node = _resolve(code)
    if (node, RDF.type, OA.DemandForecast) in g:
        return _forecast_entity(g, node)

    t = _type_of(g, node)
    stock = _stock(g, node)
    status = _status(g, node)

    children: list[dict[str, Any]] = []
    for c in sorted(g.objects(node, OA.hasChildMaterial), key=lambda x: str(g.value(x, OA.materialCode) or "")):
        cs = _status(g, c)
        children.append({
            "code": str(g.value(c, OA.materialCode) or ""),
            "name": str(g.value(c, OA.materialName) or ""),
            "level": _num(g, c, OA.materialLevel, 0),
            "unit": str(g.value(c, OA.unitName) or ""),
            "stock": (_stock(g, c) or {}).get("qty", 0),
            "status": cs["label"] if cs else None,
        })

    parents: list[dict[str, Any]] = []
    for p in sorted(g.objects(node, OA.hasParentMaterial), key=lambda x: str(g.value(x, OA.materialCode) or "")):
        parents.append({
            "code": str(g.value(p, OA.materialCode) or ""),
            "name": str(g.value(p, OA.materialName) or ""),
            "level": _num(g, p, OA.materialLevel, 0),
        })

    usages: list[dict[str, Any]] = []
    if t == "Product":
        for u in g.subjects(OA.usageOfProduct, node):
            m = g.value(u, OA.usageOfMaterial)
            usages.append({
                "material": str(g.value(m, OA.materialCode) or ""),
                "materialName": str(g.value(m, OA.materialName) or ""),
                "unitUsage": _num(g, u, OA.unitUsage, 0),
                "unit": str(g.value(m, OA.unitName) or ""),
                "stock": (_stock(g, m) or {}).get("qty", 0) if m is not None else 0,
                "transit": _num(g, m, OA.transitQty, 0) if m is not None else 0,
                "transitEta": (str(g.value(m, OA.transitEta) or "") or None) if m is not None else None,
                "procurementLeadDays": _num(g, m, OA.procurementLeadDays) if m is not None else None,
            })
        usages.sort(key=lambda x: -x["unitUsage"])
    else:
        for u in g.subjects(OA.usageOfMaterial, node):
            p = g.value(u, OA.usageOfProduct)
            usages.append({
                "product": str(g.value(p, OA.materialCode) or ""),
                "productName": str(g.value(p, OA.materialName) or ""),
                "unitUsage": _num(g, u, OA.unitUsage, 0),
            })
        usages.sort(key=lambda x: x["product"])

    forecasts = [f for f in _forecast_rows(g) if f["product"] == str(g.value(node, OA.materialCode) or "")]

    return {
        "code": str(g.value(node, OA.materialCode) or ""),
        "uri": str(node),
        "name": str(g.value(node, OA.materialName) or ""),
        "type": t,
        "types": [_local(x) for x in g.objects(node, RDF.type) if isinstance(x, URIRef)],
        "level": _num(g, node, OA.materialLevel, 0),
        "unit": str(g.value(node, OA.unitName) or ""),
        "status": status,
        "stock": stock,
        "wip": _num(g, node, OA.wipQty, 0),
        "transit": _num(g, node, OA.transitQty, 0),
        "transitEta": str(g.value(node, OA.transitEta) or "") or None,
        "poIssued": _flag(g, node, OA.poIssued),
        "procurementLeadDays": _num(g, node, OA.procurementLeadDays),
        "productionLeadDays": _num(g, node, OA.productionLeadDays),
        "children": children,
        "parents": parents,
        "usages": usages,
        "forecasts": forecasts,
        "ancestors": [
            {"code": str(g.value(a, OA.materialCode) or ""), "level": _num(g, a, OA.materialLevel, 0)}
            for a in sorted(set(g.transitive_objects(node, OA.hasParentMaterial)), key=lambda x: str(g.value(x, OA.materialLevel) or ""))
            if a != node
        ],
    }


def _forecast_entity(g: Graph, node: Any) -> dict[str, Any]:
    p = g.value(node, OA.forecastProduct)
    return {
        "code": str(g.value(node, OA.forecastNo) or _local(node)),
        "uri": str(node),
        "type": "DemandForecast",
        "name": str(g.value(node, OA.forecastNo) or _local(node)),
        "qty": _num(g, node, OA.demandQty, 0),
        "due": str(g.value(node, OA.requiredDate) or ""),
        "product": str(g.value(p, OA.materialCode) or "") if p is not None else None,
        "productName": (str(g.value(p, OA.materialName) or _label(g, p)) if p is not None else None),
    }


# ---------------------------------------------------------------- 结构统计
def structure(code: str) -> dict[str, Any]:
    """组成结构统计：直属上下级、全展开层数分布、所属产品（反查）。"""
    g = _graph()
    node = _resolve(code)
    if (node, RDF.type, OA.DemandForecast) in g:
        raise ValueError("需求单没有组成结构")
    descendants = set(g.transitive_objects(node, OA.hasChildMaterial)) - {node}
    ancestors = set(g.transitive_objects(node, OA.hasParentMaterial)) - {node}

    levels: dict[int, int] = {}
    for d in descendants:
        lv = _num(g, d, OA.materialLevel, 0) or 0
        levels[lv] = levels.get(lv, 0) + 1

    direct_children = []
    for c in sorted(g.objects(node, OA.hasChildMaterial), key=lambda x: str(g.value(x, OA.materialCode) or "")):
        direct_children.append({
            "code": str(g.value(c, OA.materialCode) or ""),
            "name": str(g.value(c, OA.materialName) or ""),
            "level": _num(g, c, OA.materialLevel, 0),
            "type": _type_of(g, c),
        })

    parents = []
    for p in sorted(g.objects(node, OA.hasParentMaterial), key=lambda x: str(g.value(x, OA.materialLevel) or "")):
        parents.append({
            "code": str(g.value(p, OA.materialCode) or ""),
            "name": str(g.value(p, OA.materialName) or ""),
            "level": _num(g, p, OA.materialLevel, 0),
        })

    products = sorted(
        (
            {"code": str(g.value(a, OA.materialCode) or ""), "name": str(g.value(a, OA.materialName) or "")}
            for a in ancestors
            if (a, RDF.type, OA.Product) in g
        ),
        key=lambda x: x["code"],
    )

    used_in = []
    for u in g.subjects(OA.usageOfMaterial, node):
        p = g.value(u, OA.usageOfProduct)
        used_in.append({
            "product": str(g.value(p, OA.materialCode) or ""),
            "productName": str(g.value(p, OA.materialName) or ""),
            "unitUsage": _num(g, u, OA.unitUsage, 0),
        })
    used_in.sort(key=lambda x: x["product"])

    return {
        "code": str(g.value(node, OA.materialCode) or _local(node)),
        "name": str(g.value(node, OA.materialName) or ""),
        "type": _type_of(g, node),
        "descendants": len(descendants),
        "ancestors": len(ancestors),
        "levels": [{"level": k, "count": v} for k, v in sorted(levels.items())],
        "children": direct_children,
        "parents": parents,
        "products": products,
        "usedIn": used_in,
    }


# ---------------------------------------------------------------- 子图
def subgraph(code: str, depth: int = 2, max_nodes: int = 80) -> dict[str, Any]:
    """以某物料为中心取 BOM 子图：祖先链 + 向下 depth 层，附带需求单节点。"""
    g = _graph()
    start = _resolve(code)
    focus_code = str(g.value(start, OA.materialCode) or _local(start))
    depth = max(1, min(int(depth), 5))
    max_nodes = max(10, min(int(max_nodes), 300))

    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str, str], dict[str, Any]] = {}
    truncated = False

    def add_node(n: Any, is_focus: bool = False) -> str | None:
        nonlocal truncated
        c = str(g.value(n, OA.materialCode) or _local(n))
        if c in nodes:
            if is_focus:
                nodes[c]["focus"] = True
            return c
        if len(nodes) >= max_nodes:
            truncated = True
            return None
        st = _status(g, n)
        nodes[c] = {
            "id": c,
            "label": str(g.value(n, OA.materialName) or c),
            "code": c,
            "type": _type_of(g, n),
            "level": _num(g, n, OA.materialLevel, 0),
            "stock": (_stock(g, n) or {}).get("qty", 0),
            "status": st["label"] if st else None,
            "focus": is_focus,
        }
        return c

    def add_edge(src: str | None, dst: str | None, rel: str, label: str) -> None:
        if not src or not dst or src == dst:
            return
        key = (src, dst, rel)
        edges.setdefault(key, {"source": src, "target": dst, "rel": rel, "label": label})

    add_node(start, True)

    # 祖先链：一路向上（结构只有 5 层，无需限深）
    cursor, guard = start, 0
    while guard < 10:
        parents = list(g.objects(cursor, OA.hasParentMaterial))
        if not parents:
            break
        for p in parents:
            pc = add_node(p)
            add_edge(pc, str(g.value(cursor, OA.materialCode) or _local(cursor)), "hasChildMaterial", "组成")
        cursor = parents[0]
        guard += 1

    # 向下逐层
    frontier = [start]
    for _ in range(depth):
        nxt: list[Any] = []
        for parent in frontier:
            pid = str(g.value(parent, OA.materialCode) or _local(parent))
            for child in g.objects(parent, OA.hasChildMaterial):
                cid = add_node(child)
                add_edge(pid, cid, "hasChildMaterial", "组成")
                nxt.append(child)
        if not nxt:
            break
        frontier = nxt

    # 需求单（只对产品）
    if (start, RDF.type, OA.Product) in g:
        for f in g.subjects(OA.forecastProduct, start):
            fid = str(g.value(f, OA.forecastNo) or _local(f))
            if len(nodes) >= max_nodes:
                truncated = True
                break
            nodes[fid] = {
                "id": fid,
                "label": f"{fid} · {_num(g, f, OA.demandQty, 0)} 套",
                "code": fid,
                "type": "DemandForecast",
                "level": None,
                "stock": None,
                "status": str(g.value(f, OA.requiredDate) or ""),
                "focus": False,
            }
            add_edge(fid, focus_code, "forecastProduct", "需求")

    return {
        "focus": focus_code,
        "depth": depth,
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "truncated": truncated,
        "counts": {"nodes": len(nodes), "edges": len(edges)},
        "totals": {
            "descendants": len(set(g.transitive_objects(start, OA.hasChildMaterial)) - {start}),
            "ancestors": len(set(g.transitive_objects(start, OA.hasParentMaterial)) - {start}),
        },
    }


# ---------------------------------------------------------------- 驾驶舱指标
def metrics() -> dict[str, Any]:
    g = _graph()
    overview = data_overview(sample=0)
    forecasts = overview["forecasts"]
    by_product: dict[str, list[dict[str, Any]]] = {}
    for f in forecasts:
        by_product.setdefault(f["product"] or "", []).append(f)

    supply: list[dict[str, Any]] = []
    total_finished = 0
    total_theory = 0
    for p in overview["products"]:
        pnode = _resolve(p["code"])
        finished = (_stock(g, pnode) or {}).get("qty", 0)
        usages: list[dict[str, Any]] = []
        for u in g.subjects(OA.usageOfProduct, pnode):
            m = g.value(u, OA.usageOfMaterial)
            unit = _num(g, u, OA.unitUsage, 0) or 0
            stock = (_stock(g, m) or {}).get("qty", 0)
            usages.append({
                "code": str(g.value(m, OA.materialCode) or ""),
                "name": str(g.value(m, OA.materialName) or ""),
                "unit": str(g.value(m, OA.unitName) or ""),
                "unitUsage": unit,
                "stock": stock,
                "sets": (stock // unit) if unit else 0,
            })
        producible = min((r["sets"] for r in usages), default=0)
        bottlenecks = [r for r in usages if r["sets"] == producible]
        bottlenecks.sort(key=lambda r: (r["code"]))
        theory = finished + producible
        total_finished += finished
        total_theory += theory

        demand_rows: list[dict[str, Any]] = []
        for f in sorted(by_product.get(p["code"], []), key=lambda x: x["due"]):
            need = max(0, f["qty"] - finished)
            short = 0
            for r in usages:
                if need * r["unitUsage"] > r["stock"]:
                    short += 1
            demand_rows.append({
                "no": f["no"],
                "qty": f["qty"],
                "due": f["due"],
                "needToProduce": need,
                "shortMaterials": short,
                "coverByCurrent": min(finished, f["qty"]),
                "coverByTheory": min(theory, f["qty"]),
                "verdict": "齐套：可下达正式排产" if producible >= need else "未齐套：不能下达正式排产",
            })

        supply.append({
            "code": p["code"],
            "name": p["name"],
            "unit": p["unit"],
            "finished": finished,
            "producible": producible,
            "theoretical": theory,
            "bottleneck": bottlenecks[:5],
            "bottleneckCount": len(bottlenecks),
            "usages": len(usages),
            "demands": demand_rows,
        })

    with _QUERY_LOCK:
        no_po = g.query(
            """
            PREFIX oa: <https://ontologyworkshop.example.org/oa#>
            SELECT (COUNT(?m) AS ?n) WHERE { ?m a oa:PurchasedItem ; oa:poIssued false }
            """
        )
        no_po_count = int(next(iter(no_po))[0]) if no_po else 0

    cq = _cq_payload()["summary"]
    return {
        "counts": overview["counts"],
        "supply": supply,
        "totals": {
            "finishedStock": total_finished,
            "theoretical": total_theory,
            "producible": total_theory - total_finished,
        },
        "types": overview["types"],
        "levels": overview["levels"],
        "statuses": overview["statuses"],
        "purchase": {
            "purchased": overview["types"]["purchased"],
            "noPo": no_po_count,
            "poIssued": overview["types"]["purchased"] - no_po_count,
            "transitMaterials": overview["stock"]["transitMaterials"],
            "transitTotal": overview["stock"]["transitTotal"],
        },
        "forecasts": forecasts,
        "quality": {"cq": cq, "shacl": shacl_status()},
        "basis": "口径 A：当前可供应量=成品可用库存；理论可生产量=成品库存+按物料库存可生产数（逐层取瓶颈）；在制、在途不进口径。",
    }
