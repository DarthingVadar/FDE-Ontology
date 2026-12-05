"""供应链本体只读服务层：把 `ontology/supplychain/` 的图整理成页面可直接消费的结构。

所有函数只读、可缓存；跨本体连接依赖 `ontology._graph("supplychain")`
（供应链本体 + 供应链数据 + 产品本体 + 产品数据）。

口径：
    单源物料 = 可接单（offerActive=true）的供应商数恰好为 1；
    供应链提前期 = 供应商报价提前期 quotedLeadDays + 该线路运输天数 transitDays；
    停用的备选不计入单源/可切换判定，也不从区域覆盖中排除（只作参考）。
"""
from __future__ import annotations

from typing import Any

from rdflib import Graph
from rdflib.namespace import RDF

from .ontology import (
    OA,
    SC,
    _flag,
    _graph,
    _label,
    _local,
    _num,
    _resolve,
)

ROLE_RANK = {"RolePrimary": 0, "RoleBackup": 1, "RoleSpot": 2}
RISK_RANK = {"RiskHigh": 0, "RiskMedium": 1, "RiskLow": 2}


def _code(g: Graph, node: Any, pred: Any) -> str:
    return str(g.value(node, pred) or "")


def _dec(g: Graph, node: Any, pred: Any, default: float = 0.0) -> float:
    v = g.value(node, pred)
    if v is None:
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _active(g: Graph, offer: Any) -> bool:
    return _flag(g, offer, SC.offerActive) is not False


def _lead(g: Graph, offer: Any) -> int:
    quoted = _num(g, offer, SC.quotedLeadDays, 0) or 0
    lane = g.value(offer, SC.usesLane)
    transit = (_num(g, lane, SC.transitDays, 0) or 0) if lane is not None else 0
    return quoted + transit


def _suppliers(g: Graph) -> list[Any]:
    return sorted(g.subjects(RDF.type, SC.Supplier), key=lambda s: _code(g, s, SC.supplierCode))


def _offers(g: Graph) -> list[Any]:
    return sorted(g.subjects(RDF.type, SC.SupplyOffer), key=lambda o: _code(g, o, SC.offerCode))


def _offers_by_material(g: Graph) -> dict[Any, list[Any]]:
    out: dict[Any, list[Any]] = {}
    for offer in _offers(g):
        material = g.value(offer, SC.suppliesMaterial)
        if material is not None:
            out.setdefault(material, []).append(offer)
    return out


def _active_by_material(g: Graph, offers_by_material: dict[Any, list[Any]]) -> dict[Any, list[Any]]:
    return {
        material: [o for o in offers if _active(g, o)]
        for material, offers in offers_by_material.items()
    }


def _product_rows(g: Graph, active_by_material: dict[Any, list[Any]]) -> list[dict[str, Any]]:
    products = sorted(g.subjects(RDF.type, OA.Product), key=lambda p: _code(g, p, OA.materialCode))
    rows: list[dict[str, Any]] = []
    for product in products:
        materials = {
            g.value(u, OA.usageOfMaterial)
            for u in g.subjects(OA.usageOfProduct, product)
            if g.value(u, OA.usageOfMaterial) is not None
        }
        offers = [o for m in materials for o in active_by_material.get(m, [])]
        supplier_nodes = {g.value(o, SC.offeredBy) for o in offers}
        region_nodes = {g.value(s, SC.locatedIn) for s in supplier_nodes if s is not None}
        single = sum(1 for m in materials if len(active_by_material.get(m, [])) == 1)
        leads = [
            _lead(g, o)
            for o in offers
            if g.value(o, SC.hasSupplyRole) == SC.RolePrimary
        ]
        rows.append({
            "code": _code(g, product, OA.materialCode),
            "name": str(g.value(product, OA.materialName) or ""),
            "materials": len(materials),
            "offers": len(offers),
            "suppliers": len(supplier_nodes),
            "regions": len(region_nodes),
            "singleSource": single,
            "maxLeadDays": max(leads, default=0),
        })
    return rows


def overview() -> dict[str, Any]:
    """供应链驾驶舱：规模、区域/风险/角色分布、产品覆盖与单源样例。"""
    from .ontology import cq_results, shacl_status  # 延迟导入，避免循环

    g = _graph("supplychain")
    suppliers = _suppliers(g)
    offers = _offers(g)
    by_material = _offers_by_material(g)
    active_by_material = _active_by_material(g, by_material)
    purchased = set(g.subjects(RDF.type, OA.PurchasedItem))

    active_offers = [o for o in offers if _active(g, o)]
    single_source = sorted(
        (m for m in by_material if len(active_by_material.get(m, [])) == 1),
        key=lambda m: _code(g, m, OA.materialCode),
    )
    multi_source = [m for m in by_material if len(active_by_material.get(m, [])) > 1]
    high_risk = [
        s for s in suppliers
        if _local(g.value(s, SC.riskLevel) or "") == "RiskHigh"
    ]

    regions = sorted(g.subjects(RDF.type, SC.Region), key=lambda r: _code(g, r, SC.regionCode))
    by_region: list[dict[str, Any]] = []
    for region in regions:
        region_suppliers = [s for s in suppliers if g.value(s, SC.locatedIn) == region]
        region_offers = [
            o for o in active_offers
            if g.value(g.value(o, SC.offeredBy), SC.locatedIn) == region
        ]
        by_region.append({
            "code": _code(g, region, SC.regionCode),
            "name": str(g.value(region, SC.regionName) or ""),
            "suppliers": len(region_suppliers),
            "offers": len(region_offers),
            "materials": len({g.value(o, SC.suppliesMaterial) for o in region_offers}),
        })

    def _group(item_type: Any, pred: Any) -> list[dict[str, Any]]:
        counts: dict[Any, int] = {}
        for x in g.subjects(RDF.type, item_type):
            value = g.value(x, pred)
            if value is not None:
                counts[value] = counts.get(value, 0) + 1
        rows = [
            {"name": _local(v), "label": _label(g, v), "count": n}
            for v, n in counts.items()
        ]
        rows.sort(key=lambda r: (-r["count"], r["name"]))
        return rows

    top_single = []
    for material in sorted(
        single_source,
        key=lambda m: (
            RISK_RANK.get(_local(g.value(g.value(active_by_material[m][0], SC.offeredBy), SC.riskLevel) or ""), 9),
            _code(g, m, OA.materialCode),
        ),
    )[:24]:
        offer = active_by_material[material][0]
        supplier = g.value(offer, SC.offeredBy)
        region = g.value(supplier, SC.locatedIn) if supplier is not None else None
        risk = g.value(supplier, SC.riskLevel) if supplier is not None else None
        top_single.append({
            "code": _code(g, material, OA.materialCode),
            "name": str(g.value(material, OA.materialName) or ""),
            "supplierCode": _code(g, supplier, SC.supplierCode) if supplier is not None else "",
            "supplierName": str(g.value(supplier, SC.supplierName) or "") if supplier is not None else "",
            "region": str(g.value(region, SC.regionName) or "") if region is not None else "",
            "risk": _label(g, risk) if risk is not None else "",
            "riskName": _local(risk) if risk is not None else "",
        })

    products = _product_rows(g, active_by_material)
    return {
        "counts": {
            "suppliers": len(suppliers),
            "regions": len(regions),
            "warehouses": sum(1 for _ in g.subjects(RDF.type, SC.Warehouse)),
            "lanes": sum(1 for _ in g.subjects(RDF.type, SC.TransportLane)),
            "offers": len(offers),
            "activeOffers": len(active_offers),
            "materialsCovered": len(by_material),
            "uncoveredMaterials": len(purchased - set(by_material)),
            "singleSourceMaterials": len(single_source),
            "multiSourceMaterials": len(multi_source),
            "highRiskSuppliers": len(high_risk),
            "products": len(products),
        },
        "byRegion": by_region,
        "byRisk": _group(SC.Supplier, SC.riskLevel),
        "byStatus": _group(SC.Supplier, SC.hasSupplierStatus),
        "byRole": _group(SC.SupplyOffer, SC.hasSupplyRole),
        "products": products,
        "topSingleSource": top_single,
        "quality": {
            "cq": cq_results(module="supplychain")["summary"],
            "shacl": shacl_status("supplychain"),
        },
        "basis": (
            "单源 = 可接单供应商数恰好 1；供应链提前期 = 报价提前期 + 运输天数；"
            "停用的备选不计入单源/可切换，但仍保留在数据中作参考。"
        ),
    }


def suppliers(
    q: str | None = None,
    region: str | None = None,
    risk: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """供应商检索：编码/名称、区域（编码或中文名）、风险等级（RiskHigh 或“高”）。"""
    g = _graph("supplychain")
    needle = (q or "").strip().lower()
    want_region = (region or "").strip()
    want_risk = (risk or "").strip()
    rows: list[dict[str, Any]] = []
    for supplier in _suppliers(g):
        code = _code(g, supplier, SC.supplierCode)
        name = str(g.value(supplier, SC.supplierName) or "")
        if needle and needle not in code.lower() and needle not in name.lower():
            continue
        region_node = g.value(supplier, SC.locatedIn)
        region_code = _code(g, region_node, SC.regionCode) if region_node is not None else ""
        region_name = str(g.value(region_node, SC.regionName) or "") if region_node is not None else ""
        if want_region and want_region not in (region_code, region_name):
            continue
        risk_node = g.value(supplier, SC.riskLevel)
        risk_name = _local(risk_node) if risk_node is not None else ""
        risk_label = _label(g, risk_node) if risk_node is not None else ""
        if want_risk and want_risk not in (risk_name, risk_label):
            continue
        status = g.value(supplier, SC.hasSupplierStatus)
        offer_list = list(g.subjects(SC.offeredBy, supplier))
        rows.append({
            "code": code,
            "name": name,
            "tier": _num(g, supplier, SC.supplierTier, 0),
            "regionCode": region_code,
            "region": region_name,
            "status": _label(g, status) if status is not None else "",
            "risk": risk_label,
            "riskName": risk_name,
            "onTimeRate": _dec(g, supplier, SC.onTimeRate),
            "defectRate": _dec(g, supplier, SC.defectRate),
            "offerCount": len(offer_list),
            "materialCount": len({g.value(o, SC.suppliesMaterial) for o in offer_list}),
        })
    limit = max(1, min(int(limit), 500))
    return {"total": len(rows), "offset": offset, "limit": limit, "rows": rows[offset: offset + limit]}


def material_offers(material_code: str) -> dict[str, Any]:
    """某外购物料的全部供货方案、份额、提前期与可切换判定。"""
    g = _graph("supplychain")
    material = _resolve(material_code)
    if (material, RDF.type, OA.PurchasedItem) not in g:
        raise KeyError(f"{material_code} 不是外购物料，供应链本体只覆盖外购物料")

    rows: list[dict[str, Any]] = []
    offers = list(g.subjects(SC.suppliesMaterial, material))
    for offer in offers:
        supplier = g.value(offer, SC.offeredBy)
        lane = g.value(offer, SC.usesLane)
        role = g.value(offer, SC.hasSupplyRole)
        region = g.value(supplier, SC.locatedIn) if supplier is not None else None
        mode = g.value(lane, SC.viaMode) if lane is not None else None
        rows.append({
            "offerCode": _code(g, offer, SC.offerCode),
            "supplierCode": _code(g, supplier, SC.supplierCode) if supplier is not None else "",
            "supplierName": str(g.value(supplier, SC.supplierName) or "") if supplier is not None else "",
            "role": _label(g, role) if role is not None else "",
            "roleName": _local(role) if role is not None else "",
            "share": _dec(g, offer, SC.allocationShare),
            "active": _active(g, offer),
            "quotedLeadDays": _num(g, offer, SC.quotedLeadDays, 0),
            "transitDays": _num(g, lane, SC.transitDays, 0) if lane is not None else 0,
            "totalLeadDays": _lead(g, offer),
            "moq": _num(g, offer, SC.minimumOrderQty, 0),
            "region": str(g.value(region, SC.regionName) or "") if region is not None else "",
            "regionCode": _code(g, region, SC.regionCode) if region is not None else "",
            "laneCode": _code(g, lane, SC.laneCode) if lane is not None else "",
            "mode": _label(g, mode) if mode is not None else "",
        })
    rows.sort(key=lambda r: (ROLE_RANK.get(r["roleName"], 9), -r["share"], r["supplierCode"]))
    active = [r for r in rows if r["active"]]
    backups = [r for r in active if r["roleName"] == "RoleBackup"]
    return {
        "material": {
            "code": _code(g, material, OA.materialCode),
            "name": str(g.value(material, OA.materialName) or ""),
            "unit": str(g.value(material, OA.unitName) or ""),
        },
        "summary": {
            "offerCount": len(rows),
            "activeCount": len(active),
            "supplierCount": len({r["supplierCode"] for r in active}),
            "singleSource": len({r["supplierCode"] for r in active}) == 1,
            "switchable": bool(backups),
            "maxLeadDays": max((r["totalLeadDays"] for r in active), default=0),
        },
        "offers": rows,
    }
