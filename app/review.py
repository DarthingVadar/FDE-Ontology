"""人工审核（PMC 签发）：把涉及对外判断的答复送进队列，由人审批后才算"可对外"。

设计依据《Agent-Design-Card》：
  · 对外答复内容须经 PMC 签发；智能体给出的"可交/不可交"只是内部判断依据
  · 提交与审批都要落审计（哈希链），审核人、意见、时间可追溯
  · 审核对象是"服务端记录的答复"，不接受前端临时拼装的内容（防伪造审核件）

存储：`.cache/review.json`（原子写），环境变量 ONTOLOGY_REVIEW_FILE 可覆盖（测试用）。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import audit
from .memory import last_answer, scrub

ROOT = Path(__file__).resolve().parents[1]
_LOCK = threading.RLock()
STATUSES = ("pending", "approved", "rejected")
MAX_ITEMS = 500


def _path() -> Path:
    env = os.environ.get("ONTOLOGY_REVIEW_FILE")
    return Path(env) if env else ROOT / ".cache" / "review.json"


def _load() -> list[dict[str, Any]]:
    path = _path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _save(items: list[dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-MAX_ITEMS:], ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _next_id(items: list[dict[str, Any]]) -> str:
    day = time.strftime("%Y%m%d")
    seq = sum(1 for it in items if str(it.get("id", "")).startswith(f"R-{day}-")) + 1
    return f"R-{day}-{seq:04d}"


def submit(session_id: str, *, question: str | None = None, note: str = "",
           submitted_by: str = "agent") -> dict[str, Any] | None:
    """把某会话最近一条答复送审；会话、答复不存在或问题对不上返回 None。"""
    last = last_answer(session_id, question)
    if not last:
        return None
    with _LOCK:
        items = _load()
        item = {
            "id": _next_id(items),
            "status": "pending",
            "createdAt": time.time(),
            "decidedAt": None,
            "sessionId": session_id,
            "question": scrub(str(last.get("question") or ""))[:500],
            "answer": scrub(str(last.get("answer") or ""))[:4000],
            "answerTemplate": scrub(str(last.get("template") or ""))[:4000],
            "intent": last.get("intent") or "",
            "intentLabel": last.get("intentLabel") or "",
            "risk": last.get("risk") or "L1",
            "violations": last.get("violations") or [],
            "evidence": last.get("evidence") or [],
            "note": scrub(note)[:300],
            "submittedBy": submitted_by,
            "reviewer": None,
            "reviewNote": "",
        }
        items.append(item)
        _save(items)
    audit.log("review.submit", actor=submitted_by, session_id=session_id,
              payload={"id": item["id"], "intent": item["intent"], "risk": item["risk"]})
    return item


def items(status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    rows = _load()
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows = sorted(rows, key=lambda r: r.get("createdAt") or 0, reverse=True)
    return rows[:limit]


def get(review_id: str) -> dict[str, Any] | None:
    return next((it for it in _load() if it.get("id") == review_id), None)


def decide(review_id: str, *, approve: bool, reviewer: str, note: str = "") -> dict[str, Any]:
    """通过/驳回。返回更新后的记录；不存在抛 KeyError，重复审批抛 ValueError。"""
    with _LOCK:
        rows = _load()
        item = next((it for it in rows if it.get("id") == review_id), None)
        if item is None:
            raise KeyError(f"审核单 {review_id} 不存在")
        if item.get("status") != "pending":
            raise ValueError(f"审核单 {review_id} 已是 {item.get('status')}，不能重复审批")
        item["status"] = "approved" if approve else "rejected"
        item["reviewer"] = scrub(reviewer)[:60] or "未署名"
        item["reviewNote"] = scrub(note)[:300]
        item["decidedAt"] = time.time()
        _save(rows)
    audit.log("review.approve" if approve else "review.reject", actor=item["reviewer"],
              session_id=item.get("sessionId") or "",
              payload={"id": review_id, "risk": item.get("risk"), "note": item["reviewNote"]})
    return item


def stats() -> dict[str, Any]:
    rows = _load()
    return {
        "total": len(rows),
        "pending": sum(1 for r in rows if r.get("status") == "pending"),
        "approved": sum(1 for r in rows if r.get("status") == "approved"),
        "rejected": sum(1 for r in rows if r.get("status") == "rejected"),
        "file": str(_path()),
    }


def reset_all() -> None:
    with _LOCK:
        path = _path()
        if path.exists():
            path.unlink()
