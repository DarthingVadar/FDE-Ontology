"""LLM 适配层（OpenAI 兼容协议：默认 DeepSeek，可换任意兼容端点）。

职责边界（与参考实现 TCMRxAgent 一致，且更保守）：
  1) LLM 只做两件事——规划意图（把自然语言问题映射到已有的只读查询）、润色表述；
  2) 数字与事实一律来自本体工具结果，LLM 不得新增、改动、估算；润色结果还要过数字核对，
     出现模板里没有的数字即整段丢弃、回退模板；
  3) 未配置密钥、超时、报错、输出被截断 → 全部静默回退规则模式，服务不降级为不可用。

配置来源（优先级从高到低）：进程环境变量 > <项目根>/config.env > <项目根>/.env
  DEEPSEEK_API_KEY / LLM_API_KEY        密钥（云端服务必填；本地/内网端点可留空）
  DEEPSEEK_BASE_URL / LLM_BASE_URL      默认 https://api.deepseek.com；填本机或内网地址即视为本地模型
  DEEPSEEK_MODEL / LLM_MODEL            默认 deepseek-chat
  PLANNER_MODE=rule|llm                 默认 rule（llm 失败自动回退 rule）
  LLM_NARRATE=on|off                    默认 on（有可用端点时生效）
  LLM_ENABLED=on|off                    默认 on；off = 完全不走 LLM，纯规则模式
  LLM_TIMEOUT=<秒>                      默认 20

无密钥判定：baseUrl 指向 127.0.0.1 / localhost / ::1 / 10.x / 192.168.x / 172.16-31.x 时，
视为本地模型（vLLM / LM Studio / Ollama 等通常不校验 Authorization），照常启用。
"""
from __future__ import annotations

import functools
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

log = logging.getLogger("ontologyworkshop.llm")

ROOT = Path(__file__).resolve().parents[1]
ENV_FILES = (ROOT / ".env", ROOT / "config.env")      # 后面的文件优先级更高
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "[::1]"}
PRIVATE_RE = re.compile(r"^(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)$")


def is_local_url(base_url: str) -> bool:
    """本机 / 内网端点：无密钥也允许调用（本地模型通常不校验 Authorization）。"""
    host = (urlparse(base_url).hostname or "").lower()
    return host in LOCAL_HOSTS or bool(PRIVATE_RE.match(host))

JSON_RE = re.compile(r"\{.*\}", re.S)

_state: dict[str, Any] = {"lastError": None, "lastLatencyMs": None, "calls": 0, "lastOkAt": None}


# ---------------------------------------------------------------- 配置
def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.split(" #", 1)[0].strip().strip('"').strip("'")
        if key:
            out[key] = val
    return out


@functools.lru_cache(maxsize=1)
def _env() -> tuple[dict[str, str], dict[str, str]]:
    """返回 (合并后的键值, 每个键的来源)。"""
    merged: dict[str, str] = {}
    sources: dict[str, str] = {}
    for path in ENV_FILES:
        for k, v in _parse_env_file(path).items():
            merged[k] = v
            sources[k] = path.name
    for k, v in os.environ.items():   # 进程环境优先级最高
        if v:
            merged[k] = v
            sources[k] = "环境变量"
    return merged, sources


def _first(env: dict[str, str], *names: str) -> tuple[str, str]:
    """按顺序取第一个非空值，返回 (值, 命中的键名)。"""
    for n in names:
        v = env.get(n)
        if v:
            return v.strip(), n
    return "", ""


@functools.lru_cache(maxsize=1)
def _settings() -> dict[str, Any]:
    env, sources = _env()
    api_key, key_name = _first(env, "DEEPSEEK_API_KEY", "LLM_API_KEY")
    base_url, base_name = _first(env, "DEEPSEEK_BASE_URL", "LLM_BASE_URL")
    model, model_name = _first(env, "DEEPSEEK_MODEL", "LLM_MODEL")
    timeout_raw, _ = _first(env, "LLM_TIMEOUT")
    planner, _ = _first(env, "PLANNER_MODE")
    narrate, _ = _first(env, "LLM_NARRATE")
    enabled_raw, _ = _first(env, "LLM_ENABLED")
    try:
        timeout = float(timeout_raw or 20)
    except ValueError:
        timeout = 20.0
    resolved_base = base_url or DEFAULT_BASE_URL
    local = bool(base_url) and is_local_url(resolved_base)
    return {
        "apiKey": api_key,
        "baseUrl": resolved_base,
        "baseUrlExplicit": bool(base_url),
        "model": model or DEFAULT_MODEL,
        "timeout": timeout,
        "plannerMode": (planner or "rule").lower(),
        "narrate": (narrate or "on").lower() not in ("off", "0", "false", "no"),
        "enabledSwitch": (enabled_raw or "on").lower() not in ("off", "0", "false", "no"),
        "local": local,
        "auth": "key" if api_key else ("none" if local else "missing"),
        "keySource": sources.get(key_name) if key_name else None,
        "baseSource": sources.get(base_name) if base_name else None,
        "modelSource": sources.get(model_name) if model_name else None,
    }


def reset_cache() -> None:
    """改配置（或测试注入环境变量）后清缓存。"""
    _env.cache_clear()
    _settings.cache_clear()


def enabled() -> bool:
    """有密钥，或显式配置了本机/内网端点（本地模型无需密钥）；LLM_ENABLED=off 可整体关闭。"""
    s = _settings()
    if not s["enabledSwitch"]:
        return False
    return bool(s["apiKey"]) or s["auth"] == "none"


def planner_mode() -> str:
    return _settings()["plannerMode"] if enabled() else "rule"


def narrate_enabled() -> bool:
    return enabled() and bool(_settings()["narrate"])


def status() -> dict[str, Any]:
    s = _settings()
    on = enabled()
    return {
        "enabled": on,
        "model": s["model"] if on else None,
        "baseUrl": s["baseUrl"] if on else None,
        "auth": s["auth"],
        "local": s["local"],
        "plannerMode": s["plannerMode"] if on else "rule",
        "narrate": on and bool(s["narrate"]),
        "timeout": s["timeout"],
        "keySource": s["keySource"],
        "baseSource": s["baseSource"],
        "lastError": _state["lastError"],
        "lastLatencyMs": _state["lastLatencyMs"],
        "calls": _state["calls"],
    }


# ---------------------------------------------------------------- 调用
def _chat_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


def chat(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.3,
    max_tokens: int = 900,
    json_mode: bool = False,
) -> str | None:
    """返回正文；未配置 / 失败 / 空正文 / 被截断时返回 None，由调用方回退模板。

    json_mode 只是"请求严格 JSON"，服务端不支持时（vLLM 等只认 json_schema/text）
    会自动去掉 response_format 重试一次，最终仍靠调用方解析与校验兜底。
    """
    s = _settings()
    if not enabled():
        return None
    base_payload: dict[str, Any] = {
        "model": s["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {"Content-Type": "application/json"}
    if s["apiKey"]:
        headers["Authorization"] = f"Bearer {s['apiKey']}"
    url = _chat_url(s["baseUrl"])
    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=s["timeout"]) as client:
            payload = dict(base_payload)
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            res = client.post(url, json=payload, headers=headers)
            if json_mode and res.status_code in (400, 422) and "response_format" in res.text:
                payload.pop("response_format", None)
                res = client.post(url, json=payload, headers=headers)
        if res.status_code >= 400:
            raise RuntimeError(f"HTTP {res.status_code}: {res.text[:160]}")
        data = res.json()
        choice = (data.get("choices") or [{}])[0]
        text = ((choice.get("message") or {}).get("content") or "").strip()
        if not text:
            raise RuntimeError(f"正文为空（finish_reason={choice.get('finish_reason')}）")
        if choice.get("finish_reason") == "length":
            raise RuntimeError(f"输出被截断（max_tokens={max_tokens}）")
        _state.update(lastError=None, lastLatencyMs=int((time.perf_counter() - t0) * 1000),
                      calls=_state["calls"] + 1, lastOkAt=time.time())
        return text
    except Exception as exc:  # noqa: BLE001 —— 任何失败都回退，不抛出给业务层
        _state.update(lastError=f"{type(exc).__name__}: {exc}"[:200],
                      lastLatencyMs=int((time.perf_counter() - t0) * 1000))
        log.warning("LLM 调用失败，回退规则模式：%s", exc)
        return None


# ---------------------------------------------------------------- 规划
PLAN_PROMPT = """你是无人机制造业务本体的任务规划器。把用户问题映射成一次只读查询。

可选 intent（只能从这里选，不得自创）：
- supply_current：当前可供应量（成品可用库存）
- supply_theory：理论可生产量（成品库存 + 按物料库存可生产，逐层取瓶颈）
- delivery：交付判定（给数量与交期，算缺哪些料、缺口多少）
- kitting：齐套与排产（能不能下达正式排产）
- no_po：还没下采购 PO 的外购物料
- status：某个物料的当前状态
- material_type：自制件还是外购物料
- structure：组成结构 / 被哪些产品使用
- concept：本体概念层（类、属性、状态枚举）
- overview：单个物料详情
- help：能力说明、寒暄、与本体无关的问题

只输出 JSON，不要解释，不要代码块：
{"intent":"...","code":"PR000005 或 MT000569 或 null","qty":50 或 null,"due":"YYYY-MM-DD 或 null","reason":"一句话"}

规则：
1. 编码只能是问题里真实出现的 PR/MT 编码，不得编造或猜测；没出现就填 null。
2. 数量只填问题里明确要求的套数，没有就 null；交期只填能确定的日期，否则 null。
3. 问题含糊、缺关键信息或与本体重叠不明时，选 help。
4. 只做分类，不要回答问题本身。"""


def plan(question: str, state_summary: str, intents: list[str]) -> dict[str, Any] | None:
    """LLM 规划：返回 {intent, code, qty, due, reason}；失败或格式不对返回 None。"""
    if not question:
        return None
    user = (
        f"可选 intent 白名单：{', '.join(intents)}\n"
        f"会话状态：{state_summary or '无'}\n"
        f"用户问题：{question}"
    )
    out = chat(
        [{"role": "system", "content": PLAN_PROMPT}, {"role": "user", "content": user}],
        temperature=0,
        max_tokens=300,
        json_mode=True,
    )
    if not out:
        return None
    m = JSON_RE.search(out)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- 润色
NARRATE_PROMPT = """你是无人机制造业务本体的问答助手。把【模板结论】改写成更自然、更好读的中文答复。

硬性要求：
1. 只能使用【模板结论】和【用户问题】里已经出现的事实与数字；不得新增、改动、估算、四舍五入、换算任何数字。
   模板里没有的数量、比例、金额、日期，一个字都不能出现。
2. 不得出现“保证 / 一定 / 承诺 / 确保 / 绝对 / 肯定 / 必然”等承诺措辞；不得声称已排产、已下单、已入库。
3. 保留模板里的口径说明、CQ 编号与物料编码，不要改写成别的编号。
4. 简体中文，可用小标题与列表，控制在 400 字以内；不要追加免责声明（系统会自动追加）。
5. 模板给的结论（齐套 / 未齐套 / 缺口项数）必须原样保留，不得加重或减轻。
6. 信息不足时只说明还缺什么，不要编造。"""


def narrate(question: str, facts: str, intent_label: str) -> str | None:
    """把已校验的模板结论改写成自然语言；失败返回 None。"""
    if not facts:
        return None
    user = (
        f"问题类型：{intent_label}\n"
        f"用户问题：{question}\n\n"
        f"【模板结论】\n{facts}"
    )
    return chat(
        [{"role": "system", "content": NARRATE_PROMPT}, {"role": "user", "content": user}],
        temperature=0.2,
        max_tokens=900,
    )


# ---------------------------------------------------------------- 体检
def probe() -> dict[str, Any]:
    """真实打一次极短请求，用于确认密钥 / 端点是否可用。"""
    if not enabled():
        return {"ok": False, "error": "未配置 DEEPSEEK_API_KEY（或 LLM_API_KEY）", **status()}
    t0 = time.perf_counter()
    text = chat([{"role": "user", "content": "只回复两个字：可用"}], temperature=0, max_tokens=16)
    return {
        "ok": bool(text),
        "reply": text,
        "ms": int((time.perf_counter() - t0) * 1000),
        "error": _state["lastError"],
        **status(),
    }
