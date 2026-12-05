#!/usr/bin/env python3
"""本体自检：加载本体 + 数据，用 SHACL 校验，再逐条跑 CQ 查询。

用法（项目根目录或任意位置均可）：
    python3 scripts/check_ontology.py                          # 产品本体：SHACL + 全部 CQ
    python3 scripts/check_ontology.py --module supplychain     # 供应链本体
    python3 scripts/check_ontology.py -v                       # 附每条 CQ 的前 3 行
    python3 scripts/check_ontology.py --cq CQ-05               # 只跑某一条
    python3 scripts/check_ontology.py --data ontology/data.ttl

退出码：
    0  SHACL 合规，且每条 CQ 命中行数 >= 1 并与期望一致
    1  SHACL 违规、查询报错，或命中行数与期望不符
    2  文件缺失或 rdflib / pyshacl 未安装
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = {
    "product": ROOT / "ontology",
    "supplychain": ROOT / "ontology" / "supplychain",
}

MARKER = re.compile(
    r"^#\s*={3,}\s*((?:SC-)?CQ-\d+)\s+(.*?)\s*\|\s*期望行数:\s*(\d+|TBD)\s*={3,}\s*$",
    re.M,
)
EXPECT_ANY = {"TBD"}


# ---------------------------------------------------------------- 输出辅助
def width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def pad(s: str, n: int) -> str:
    return s + " " * max(0, n - width(s))


def row_cells(res) -> list[str]:
    return [str(v) if v is not None else "" for v in res]


# ---------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser(description="本体 + SHACL + CQ 查询自检")
    ap.add_argument("--module", choices=sorted(MODULES), default="product", help="本体模块")
    ap.add_argument("--ontology", type=Path, default=None)
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--shapes", type=Path, default=None)
    ap.add_argument("--queries", type=Path, default=None)
    ap.add_argument("--cq", help="只跑指定 CQ，如 CQ-05 / SC-CQ-03")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印每条 CQ 的前 3 行")
    args = ap.parse_args()

    base = MODULES[args.module]
    paths = {
        "ontology": args.ontology or base / "ontology.ttl",
        "data": args.data or base / "data.ttl",
        "shapes": args.shapes or base / "shapes.ttl",
        "queries": args.queries or base / "queries.rq",
    }

    try:
        import rdflib
        from pyshacl import validate
    except ImportError as exc:  # pragma: no cover
        print(f"[缺依赖] {exc}\n请先安装：pip install rdflib pyshacl", file=sys.stderr)
        return 2

    for path in paths.values():
        if not path.exists():
            print(f"[缺文件] {path}", file=sys.stderr)
            return 2

    onto = rdflib.Graph()
    onto.parse(paths["ontology"], format="turtle")
    data = rdflib.Graph()
    data.parse(paths["data"], format="turtle")
    shapes = rdflib.Graph()
    shapes.parse(paths["shapes"], format="turtle")

    # 供应链 CQ 要跨本体连接物料与 BOM：查询图额外并入产品本体 + 产品数据
    context: list[rdflib.Graph] = []
    if args.module != "product":
        for name in ("ontology.ttl", "data.ttl"):
            p = MODULES["product"] / name
            if p.exists():
                extra = rdflib.Graph()
                extra.parse(p, format="turtle")
                context.append(extra)

    union = rdflib.Graph()
    for g in (onto, data, *context):
        for triple in g:
            union.add(triple)

    validation_ont = rdflib.Graph()
    for g in (onto, *context[:1]):
        for triple in g:
            validation_ont.add(triple)

    print(f"模块   : {args.module}")
    print(f"本体   : {paths['ontology']}  ({len(onto)} 三元组)")
    print(f"数据   : {paths['data']}  ({len(data)} 三元组)")
    print(f"形状   : {paths['shapes']}  ({len(shapes)} 三元组)")

    # ---- 语义自检：产品 7 个状态值；供应链 4 组枚举
    OA = rdflib.Namespace("https://ontologyworkshop.example.org/oa#")
    SC = rdflib.Namespace("https://ontologyworkshop.example.org/sc#")
    if args.module == "product":
        materials = set(union.subjects(OA.materialCode, None))
        statuses = set(union.subjects(rdflib.RDF.type, OA.MaterialStatus))
        edges = set(union.subject_objects(OA.hasChildMaterial))
        print(f"物料   : {len(materials)} 个 | 组成边: {len(edges)} 条 | 状态值: {len(statuses)} 个")
        if len(statuses) != 7:
            print(f"[失败] 状态值应为 7 个，实际 {len(statuses)} 个", file=sys.stderr)
            return 1
    else:
        enum_specs = {
            "SupplierStatus": 3, "SupplyRole": 3, "TransportMode": 4, "RiskLevel": 3,
        }
        suppliers = set(union.subjects(rdflib.RDF.type, SC.Supplier))
        offers = set(union.subjects(rdflib.RDF.type, SC.SupplyOffer))
        print(f"供应商 : {len(suppliers)} 家 | 供货方案: {len(offers)} 条")
        for cls, expect in enum_specs.items():
            n = len(set(union.subjects(rdflib.RDF.type, SC[cls])))
            print(f"  {cls}: {n} 个（期望 {expect}）")
            if n != expect:
                print(f"[失败] {cls} 枚举数应为 {expect}，实际 {n}", file=sys.stderr)
                return 1

    # ---- SHACL
    conforms, report_graph, report_text = validate(
        data,
        shacl_graph=shapes,
        ont_graph=validation_ont,
        inference="rdfs",
        abort_on_first=False,
        allow_infos=False,
    )
    if conforms:
        print("SHACL  : 合规")
    else:
        print("SHACL  : 不合规")
        q = """
        PREFIX sh: <http://www.w3.org/ns/shacl#>
        SELECT ?focus ?path ?msg WHERE {
            ?r a sh:ValidationResult ;
               sh:focusNode ?focus ;
               sh:resultMessage ?msg .
            OPTIONAL { ?r sh:resultPath ?path }
        } ORDER BY ?focus
        """
        shown = 0
        for r in report_graph.query(q):
            shown += 1
            if shown > 20:
                print("  ...（更多违规见 pyshacl 报告）")
                break
            focus, path, msg = (str(x) if x is not None else "" for x in r)
            print(f"  - {focus}  [{path}]  {msg}")

    # ---- CQ 查询
    text = paths["queries"].read_text(encoding="utf-8")
    marks = list(MARKER.finditer(text))
    if not marks:
        print(f"[失败] {paths['queries']} 里没有找到 '# === (SC-)CQ-xx ... | 期望行数: N ===' 标记", file=sys.stderr)
        return 1

    print("")
    print(f"{pad('CQ', 11)}{pad('命中', 8)}{pad('期望', 8)}{pad('结论', 10)}问题")
    print("-" * 100)
    failed = 0
    for i, m in enumerate(marks):
        cq, title, expect_raw = m.group(1), m.group(2).strip(), m.group(3)
        if args.cq and cq.upper() != args.cq.upper():
            continue
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        body = "\n".join(line for line in body.splitlines() if not line.startswith("#")).strip()
        try:
            res = union.query(body)
            rows = list(res)
            count = len(rows)
            expect = None if expect_raw in EXPECT_ANY else int(expect_raw)
            ok = count >= 1 and (expect is None or count == expect)
            verdict = "PASS" if ok else "FAIL"
            if not ok:
                failed += 1
            print(f"{pad(cq, 11)}{pad(str(count), 8)}{pad(expect_raw, 8)}{pad(verdict, 10)}{title}")
            if args.verbose and rows:
                print(f"    变量: {' | '.join(str(v) for v in res.vars)}")
                for r in rows[:3]:
                    print("    " + " | ".join(row_cells(r)))
                if count > 3:
                    print(f"    ...（共 {count} 行）")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"{pad(cq, 11)}{pad('-', 8)}{pad(expect_raw, 8)}{pad('ERROR', 10)}{title}")
            print(f"    {type(exc).__name__}: {exc}")

    print("-" * 96)
    if failed or not conforms:
        print(f"结论：{'SHACL 不合规' if not conforms else ''}{'；' if not conforms and failed else ''}{failed} 条 CQ 未通过")
        return 1
    print("结论：SHACL 合规，全部 CQ 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
