"""FastAPI 服务：智能体问答 + 本体能力 + 知识图谱 + 指标驾驶舱 + 静态前端。

端点：
    GET  /healthz                     健康检查（本体三元组 / 缓存状态 / SHACL 进度 / LLM 状态）
    POST /api/ask                     智能体问答（返回 answer / answerTemplate / trace / evidence / data）
    GET  /api/session/{sid}           会话概览
    DELETE /api/session/{sid}         清空会话
    GET  /api/tools                   工具清单（含参数与是否读写）
    GET  /api/llm                     LLM 配置状态
    GET  /api/llm/probe               LLM 连通性体检（真实调用一次）
    POST /api/review                  送审：把某会话最近一条答复放进 PMC 审核队列
    GET  /api/review                  审核队列（?status=pending|approved|rejected）
    GET  /api/review/{id}             审核单详情
    POST /api/review/{id}/decide      通过 / 驳回（需署名）
    GET  /api/audit                   审计日志尾部 + 哈希链校验
    GET  /api/audit/verify            仅哈希链校验
    GET  /api/memory/stats            记忆库规模（会话 / 逐轮 / 摘记）
    GET  /api/ontology/modules        本体模块清单（product / supplychain）
    GET  /api/ontology/summary        概念层：类 / 属性 / 状态枚举（?module=）
    GET  /api/ontology/data           示例数据概览（产品本体）
    GET  /api/ontology/queries        CQ 清单与 SPARQL 原文（?module=）
    GET  /api/ontology/cq             CQ 回归结果（?only=SC-CQ-01&module=supplychain）
    GET  /api/ontology/shacl          SHACL 校验（?wait=1&module=）
    POST /api/ontology/sparql         只读 SPARQL（body.module）
    GET  /api/ontology/materials      物料检索
    GET  /api/ontology/entity/{code}  单实体详情
    GET  /api/ontology/structure/{code} 组成结构统计
    GET  /api/supplychain/overview    供应链驾驶舱
    GET  /api/supplychain/suppliers   供应商检索
    GET  /api/supplychain/offers      某物料的供货方案
    GET  /api/kg/subgraph             BOM 子图（?code=&depth=&max_nodes=）
    GET  /api/kg/products             产品清单（图谱页选择器）
    GET  /api/dashboard               驾驶舱指标
"""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, audit, llm, memory, ontology, review, supplychain

log = logging.getLogger("ontologyworkshop")
VERSION = "1.0.0"
WEB_DIR = Path(__file__).resolve().parents[1] / "web"


def _warm() -> None:
    """启动预热：加载图并跑一遍 CQ（SHACL 改由页面按需触发，避免首屏被长校验阻塞）。"""
    try:
        ontology.health()
        ontology.cq_results()
        log.info("本体预热完成")
    except Exception:  # noqa: BLE001 —— 预热失败不能影响服务启动
        log.exception("本体预热失败")


@asynccontextmanager
async def lifespan(_: FastAPI):
    threading.Thread(target=_warm, name="ontology-warmup", daemon=True).start()
    yield


app = FastAPI(
    title="OntologyWorkshop · 无人机制造业务本体",
    version=VERSION,
    description="智能体问答 / 本体能力 / 知识图谱 / 指标驾驶舱；口径 A（裁决 #13）。",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class AskBody(BaseModel):
    question: str = Field(..., min_length=1, description="自然语言问题")
    sessionId: str | None = None
    product: str | None = None
    qty: int | None = None
    due: str | None = None
    useLlm: bool | None = Field(None, description="true/false 可强制开启或关闭 LLM（默认按配置）")


class SparqlBody(BaseModel):
    query: str = Field(..., min_length=1)
    limit: int = 200
    module: str = Field("product", description="本体模块：product / supplychain")


def _module_or_404(module: str) -> str:
    if module not in ontology.MODULES:
        raise HTTPException(status_code=404, detail=f"未知本体模块：{module}")
    return module


# ---------------------------------------------------------------- 基础
@app.get("/healthz")
def healthz() -> dict[str, Any]:
    h = ontology.health()
    h.update(version=VERSION, tools=len(agent.tools()), web=WEB_DIR.is_dir(), llm=llm.status())
    return h


@app.get("/api/tools")
def tools() -> dict[str, Any]:
    s = llm.status()
    engine = "llm planner + ontology tools" if s["enabled"] and s["plannerMode"] == "llm" else "rule-based planner + ontology tools"
    return {"tools": agent.tools(), "engine": engine, "llm": s}


@app.get("/api/llm")
def llm_status() -> dict[str, Any]:
    """当前 LLM 配置（不发起网络请求）。"""
    return llm.status()


@app.get("/api/llm/probe")
def llm_probe() -> dict[str, Any]:
    """真实发一次极短请求，确认密钥与端点可用。"""
    return llm.probe()


# ---------------------------------------------------------------- 人工审核 / 审计
class ReviewBody(BaseModel):
    sessionId: str = Field(..., min_length=1, description="要送审的会话；默认取该会话最近一条答复")
    question: str | None = Field(None, description="指定要送审的答复（按问题精确匹配，防止送错）")
    note: str = ""


class DecideBody(BaseModel):
    approve: bool
    reviewer: str = Field(..., min_length=1)
    note: str = ""


@app.post("/api/review")
def review_submit(body: ReviewBody) -> dict[str, Any]:
    item = review.submit(body.sessionId, question=body.question, note=body.note)
    if item is None:
        raise HTTPException(status_code=404, detail=f"会话 {body.sessionId} 没有可送审的答复")
    return item


@app.get("/api/review")
def review_list(status: str | None = None, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    if status and status not in review.STATUSES:
        raise HTTPException(status_code=400, detail=f"status 只能是 {review.STATUSES} 之一")
    return {"items": review.items(status, limit), "stats": review.stats()}


@app.get("/api/review/{review_id}")
def review_detail(review_id: str) -> dict[str, Any]:
    item = review.get(review_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"审核单 {review_id} 不存在")
    return item


@app.post("/api/review/{review_id}/decide")
def review_decide(review_id: str, body: DecideBody) -> dict[str, Any]:
    try:
        return review.decide(review_id, approve=body.approve, reviewer=body.reviewer, note=body.note)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/audit")
def audit_tail(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    return {"items": audit.tail(limit), "verify": audit.verify()}


@app.get("/api/audit/verify")
def audit_verify() -> dict[str, Any]:
    return audit.verify()


@app.get("/api/memory/stats")
def memory_stats() -> dict[str, Any]:
    return memory.stats()


# ---------------------------------------------------------------- 智能体
@app.post("/api/ask")
def ask(body: AskBody) -> dict[str, Any]:
    try:
        return agent.ask(
            body.question,
            session_id=body.sessionId,
            product=body.product,
            qty=body.qty,
            due=body.due,
            use_llm=body.useLlm,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/session/{sid}")
def get_session(sid: str) -> dict[str, Any]:
    st = agent.session(sid)
    if st is None:
        raise HTTPException(status_code=404, detail=f"会话 {sid} 不存在")
    return st


@app.delete("/api/session/{sid}")
def delete_session(sid: str) -> dict[str, Any]:
    return {"deleted": agent.reset_session(sid), "sessionId": sid}


# ---------------------------------------------------------------- 本体
@app.get("/api/ontology/modules")
def ontology_modules() -> dict[str, Any]:
    return {"modules": ontology.modules(), "default": ontology.DEFAULT_MODULE}


@app.get("/api/ontology/summary")
def summary(module: str = "product") -> dict[str, Any]:
    return ontology.summary(_module_or_404(module))


@app.get("/api/ontology/data")
def ontology_data(sample: int = Query(12, ge=0, le=200)) -> dict[str, Any]:
    return ontology.data_overview(sample=sample)


@app.get("/api/ontology/queries")
def queries(module: str = "product") -> dict[str, Any]:
    return {"module": module, "queries": ontology.cq_queries(_module_or_404(module))}


@app.get("/api/ontology/cq")
def cq(only: str | None = None, module: str = "product") -> dict[str, Any]:
    return ontology.cq_results(only=only, module=_module_or_404(module))


@app.get("/api/ontology/shacl")
def shacl(wait: bool = False, module: str = "product") -> dict[str, Any]:
    return ontology.shacl_report(wait=wait, module=_module_or_404(module))


@app.post("/api/ontology/sparql")
def sparql(body: SparqlBody) -> dict[str, Any]:
    try:
        return ontology.sparql(body.query, limit=body.limit, module=_module_or_404(body.module))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 —— SPARQL 语法错误按 400 返回
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}") from exc


@app.get("/api/ontology/materials")
def materials(
    q: str | None = None,
    type: str | None = None,
    level: int | None = Query(None, ge=1, le=5),
    status: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return ontology.materials(q=q, type=type, level=level, status=status, limit=limit, offset=offset)


@app.get("/api/ontology/entity/{code}")
def entity(code: str) -> dict[str, Any]:
    try:
        return ontology.entity(code)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/ontology/structure/{code}")
def structure(code: str) -> dict[str, Any]:
    try:
        return ontology.structure(code)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------- 供应链本体
@app.get("/api/supplychain/overview")
def supplychain_overview() -> dict[str, Any]:
    return supplychain.overview()


@app.get("/api/supplychain/suppliers")
def supplychain_suppliers(
    q: str | None = None,
    region: str | None = None,
    risk: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return supplychain.suppliers(q=q, region=region, risk=risk, limit=limit, offset=offset)


@app.get("/api/supplychain/offers")
def supplychain_offers(material: str = "MT000569") -> dict[str, Any]:
    try:
        return supplychain.material_offers(material)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------- 知识图谱
@app.get("/api/kg/products")
def kg_products() -> dict[str, Any]:
    ov = ontology.data_overview(sample=0)
    return {"products": ov["products"], "forecasts": ov["forecasts"]}


@app.get("/api/kg/subgraph")
def kg_subgraph(
    code: str = "PR000005",
    depth: int = Query(2, ge=1, le=5),
    max_nodes: int = Query(80, ge=10, le=300),
) -> dict[str, Any]:
    try:
        return ontology.subgraph(code, depth=depth, max_nodes=max_nodes)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------- 驾驶舱
@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    return ontology.metrics()


# ---------------------------------------------------------------- 静态前端
class NoCacheStaticFiles(StaticFiles):
    """静态前端始终回源校验：命中 ETag 仍返回 304，改动后立刻生效。

    直接用 StaticFiles 时浏览器会按 last-modified/etag 做启发式缓存，
    改了 ask.js 却仍跑旧脚本，界面上表现为"改了没生效"而难以自查。
    """

    def file_response(self, *args: Any, **kwargs: Any):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


if WEB_DIR.is_dir():
    app.mount("/", NoCacheStaticFiles(directory=str(WEB_DIR), html=True), name="web")
else:  # 前端尚未构建时给出可读提示，避免 / 直接 404
    @app.get("/")
    def no_web() -> JSONResponse:
        return JSONResponse(
            {
                "service": "OntologyWorkshop",
                "version": VERSION,
                "message": f"前端目录不存在：{WEB_DIR}；API 可用，见 /healthz 与 /docs",
            }
        )
