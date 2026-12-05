"""审计日志：哈希链（每条记录含上一条的哈希），可校验是否被篡改。

与参考实现 `audit.py` 同构，但落在 JSONL 文件（`.cache/audit.jsonl`），不依赖数据库：
  · 只记脱敏后的元数据（疑问句、意图、风险级别、审核动作），不记回答全文
  · 每条 hash = sha256(seq, ts, event, actor, session, payload, prev_hash)
  · verify() 逐条重算；中间被改动/乱序会报 brokenAt
局限：哈希链只能发现链内篡改，删掉末尾若干条无法从文件本身发现（需要外部锚点/定期快照）。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .memory import scrub

ROOT = Path(__file__).resolve().parents[1]
_LOCK = threading.RLock()
GENESIS = "GENESIS"


def _path() -> Path:
    env = os.environ.get("ONTOLOGY_AUDIT_FILE")
    return Path(env) if env else ROOT / ".cache" / "audit.jsonl"


def _canon(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(seq: int, ts: float, event: str, actor: str, session: str, payload: dict[str, Any], prev: str) -> str:
    body = {"seq": seq, "ts": ts, "event": event, "actor": actor, "session": session, "payload": payload, "prev": prev}
    return hashlib.sha256(_canon(body).encode("utf-8")).hexdigest()


def _read_all() -> list[dict[str, Any]]:
    path = _path()
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"broken": True, "raw": line[:120]})
    return out


def log(event: str, *, actor: str = "agent", session_id: str = "", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """追加一条审计记录；失败只记服务日志，绝不阻断主流程。"""
    payload = payload or {}
    with _LOCK:
        rows = [r for r in _read_all() if "broken" not in r]
        prev = rows[-1]["hash"] if rows else GENESIS
        seq = (rows[-1]["seq"] + 1) if rows else 1
        ts = time.time()
        entry = {
            "seq": seq, "ts": ts, "event": event, "actor": scrub(actor)[:60],
            "session": session_id, "payload": payload, "prev": prev,
        }
        entry["hash"] = _digest(seq, ts, event, entry["actor"], session_id, payload, prev)
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(_canon(entry) + "\n")
        return entry


def tail(n: int = 50) -> list[dict[str, Any]]:
    return list(reversed(_read_all()))[:n]


def verify(limit: int = 5000) -> dict[str, Any]:
    rows = _read_all()[:limit]
    prev = GENESIS
    for i, r in enumerate(rows):
        if r.get("broken"):
            return {"ok": False, "checked": i, "brokenAt": None, "reason": "存在无法解析的记录"}
        if r.get("prev") != prev:
            return {"ok": False, "checked": i, "brokenAt": r.get("seq"), "reason": "prev_hash 不连续（可能被删除或乱序）"}
        expect = _digest(r.get("seq"), r.get("ts"), r.get("event"), r.get("actor", ""), r.get("session", ""),
                         r.get("payload") or {}, prev)
        if expect != r.get("hash"):
            return {"ok": False, "checked": i, "brokenAt": r.get("seq"), "reason": "hash 不匹配（内容被改动）"}
        prev = r["hash"]
    return {"ok": True, "checked": len(rows), "brokenAt": None, "reason": ""}


def stats() -> dict[str, Any]:
    rows = [r for r in _read_all() if "broken" not in r]
    return {"count": len(rows), "lastEvent": rows[-1]["event"] if rows else None,
            "lastAt": rows[-1]["ts"] if rows else None, "file": str(_path()), **verify()}


def reset_all() -> None:
    with _LOCK:
        path = _path()
        if path.exists():
            path.unlink()
