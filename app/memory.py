"""会话记忆：工作记忆（槽位）+ 情景记忆（逐轮）+ 长期记忆（跨会话摘记）。

与参考实现 TCMRxAgent 的三层结构对齐，但落地在本项目零外部依赖的约束下：
用标准库 sqlite3 落盘（`.cache/memory.db`），重启不丢；写入前先脱敏（客户名/电话/金额等敏感数据不入库）。

  1) 工作记忆  session.state：lastCode / lastProduct / lastIntent / lastQty / lastDue / asked / summary
  2) 情景记忆  turn：逐轮问答（已脱敏），用于上下文拼装与复盘
  3) 长期记忆  note：跨会话的查询摘记，按关键词重合度召回（本期不引入向量）

环境变量：
  ONTOLOGY_MEMORY_DB      记忆库路径（默认 <项目根>/.cache/memory.db；测试可指到临时目录）
  ONTOLOGY_SESSION_TTL    会话有效期秒数（默认 6 小时，过期后上下文重新开始）
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_LOCK = threading.RLock()
_conn: sqlite3.Connection | None = None

PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
LANDLINE = re.compile(r"(?<!\d)0\d{2,3}-?\d{7,8}(?!\d)")
IDCARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
MONEY = re.compile(r"\d+(?:\.\d+)?\s*(?:万元|元|块|RMB|CNY)", re.I)


def scrub(text: str) -> str:
    """敏感信息脱敏：电话 / 身份证 / 邮箱 / 金额。客户与供应商名按设计卡仅口语标识，不单独存储。"""
    if not text:
        return ""
    text = PHONE.sub("[手机号]", text)
    text = LANDLINE.sub("[电话]", text)
    text = IDCARD.sub("[身份证]", text)
    text = EMAIL.sub("[邮箱]", text)
    text = MONEY.sub("[金额]", text)
    return text


def _db_path() -> Path:
    env = os.environ.get("ONTOLOGY_MEMORY_DB")
    if env:
        return Path(env)
    return ROOT / ".cache" / "memory.db"


def _ttl() -> float:
    try:
        return float(os.environ.get("ONTOLOGY_SESSION_TTL") or 6 * 3600)
    except ValueError:
        return 6 * 3600


def connect() -> sqlite3.Connection:
    global _conn
    with _LOCK:
        if _conn is None:
            path = _db_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(str(path), check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS session (
                    session_id TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    state TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS turn (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    meta TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_turn_session ON turn(session_id, id);
                CREATE TABLE IF NOT EXISTS note (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL,
                    meta TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_note_time ON note(created_at);
                """
            )
            _conn.commit()
        return _conn


def reset_all() -> None:
    """清空全部记忆（测试 / 演示重置用）。"""
    with _LOCK:
        conn = connect()
        for table in ("session", "turn", "note"):
            conn.execute(f"DELETE FROM {table}")
        conn.commit()


# ---------------------------------------------------------------- 工作记忆
@dataclass
class SessionState:
    session_id: str
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_code: str | None = None
    last_product: str | None = None
    last_intent: str = ""
    last_qty: int | None = None
    last_due: str | None = None
    asked: list[str] = field(default_factory=list)
    turn_count: int = 0
    summary: str = ""
    recalled: list[str] = field(default_factory=list)

    def to_state(self) -> dict[str, Any]:
        return {
            "lastCode": self.last_code,
            "lastProduct": self.last_product,
            "lastIntent": self.last_intent,
            "lastQty": self.last_qty,
            "lastDue": self.last_due,
            "asked": self.asked[-10:],
        }

    def public(self) -> dict[str, Any]:
        return {
            "id": self.session_id,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "lastCode": self.last_code,
            "lastProduct": self.last_product,
            "lastIntent": self.last_intent,
            "lastQty": self.last_qty,
            "lastDue": self.last_due,
            "turnCount": self.turn_count,
            "summary": self.summary,
            "recalled": self.recalled,
        }


def _row_to_state(row: sqlite3.Row) -> SessionState:
    st = json.loads(row["state"] or "{}")
    return SessionState(
        session_id=row["session_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_code=st.get("lastCode"),
        last_product=st.get("lastProduct"),
        last_intent=st.get("lastIntent") or "",
        last_qty=st.get("lastQty"),
        last_due=st.get("lastDue"),
        asked=list(st.get("asked") or []),
        turn_count=0,
        summary=row["summary"] or "",
    )


def load(session_id: str | None) -> SessionState:
    """取会话；不存在或已过期则开新会话（沿用同一个 sessionId，前端无需感知）。"""
    sid = session_id or f"s-{uuid.uuid4().hex[:10]}"
    with _LOCK:
        conn = connect()
        row = conn.execute("SELECT * FROM session WHERE session_id=?", (sid,)).fetchone()
        now = time.time()
        if row and now - float(row["updated_at"]) <= _ttl():
            st = _row_to_state(row)
            st.turn_count = _count_turns(conn, sid)
            return st
        # 过期：清掉旧的逐轮记录，保留 sessionId 但上下文重新开始
        conn.execute("DELETE FROM turn WHERE session_id=?", (sid,))
        fresh = SessionState(session_id=sid, created_at=now, updated_at=now)
        conn.execute(
            "INSERT OR REPLACE INTO session(session_id,created_at,updated_at,state,summary) VALUES (?,?,?,?,?)",
            (sid, now, now, json.dumps(fresh.to_state(), ensure_ascii=False), ""),
        )
        conn.commit()
        return fresh


def get(session_id: str) -> SessionState | None:
    """只读会话；不存在返回 None（不建新会话）。"""
    with _LOCK:
        conn = connect()
        row = conn.execute("SELECT * FROM session WHERE session_id=?", (session_id,)).fetchone()
        if not row:
            return None
        st = _row_to_state(row)
        st.turn_count = _count_turns(conn, session_id)
        return st


def save(st: SessionState) -> None:
    st.updated_at = time.time()
    with _LOCK:
        conn = connect()
        conn.execute(
            "INSERT INTO session(session_id,created_at,updated_at,state,summary) VALUES (?,?,?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at, state=excluded.state, summary=excluded.summary",
            (st.session_id, st.created_at, st.updated_at, json.dumps(st.to_state(), ensure_ascii=False), st.summary),
        )
        conn.commit()


def reset(session_id: str) -> bool:
    with _LOCK:
        conn = connect()
        n = conn.execute("SELECT count(*) FROM session WHERE session_id=?", (session_id,)).fetchone()[0]
        conn.execute("DELETE FROM session WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM turn WHERE session_id=?", (session_id,))
        conn.commit()
        return bool(n)


def forget_expired() -> int:
    """清理过期会话（服务启动/定时调用均可）。"""
    cutoff = time.time() - _ttl()
    with _LOCK:
        conn = connect()
        rows = conn.execute("SELECT session_id FROM session WHERE updated_at < ?", (cutoff,)).fetchall()
        for r in rows:
            conn.execute("DELETE FROM turn WHERE session_id=?", (r["session_id"],))
        conn.execute("DELETE FROM session WHERE updated_at < ?", (cutoff,))
        conn.commit()
        return len(rows)


# ---------------------------------------------------------------- 情景记忆
def _count_turns(conn: sqlite3.Connection, session_id: str) -> int:
    """轮次 = 用户提问条数（一对问答算一轮）。"""
    return int(conn.execute(
        "SELECT count(*) FROM turn WHERE session_id=? AND role='user'", (session_id,)
    ).fetchone()[0])


def add_turn(session_id: str, role: str, content: str, meta: dict[str, Any] | None = None) -> int:
    text = scrub(content)[:4000]
    with _LOCK:
        conn = connect()
        cur = conn.execute(
            "INSERT INTO turn(session_id,role,content,meta,created_at) VALUES (?,?,?,?,?)",
            (session_id, role, text, json.dumps(meta or {}, ensure_ascii=False, default=str), time.time()),
        )
        conn.commit()
        return int(cur.lastrowid)


def turns(session_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with _LOCK:
        rows = connect().execute(
            "SELECT id, role, content, meta, created_at FROM turn WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    out = []
    for r in reversed(rows):
        item = {"id": r["id"], "role": r["role"], "content": r["content"], "at": r["created_at"]}
        try:
            item["meta"] = json.loads(r["meta"] or "{}")
        except ValueError:
            item["meta"] = {}
        out.append(item)
    return out


def history(session_id: str, limit: int = 100) -> list[dict[str, Any]]:
    return [{"q": t["content"], **{k: v for k, v in t["meta"].items() if k in ("intent", "risk")}}
            for t in turns(session_id, limit) if t["role"] == "user"]


def last_answer(session_id: str, question: str | None = None) -> dict[str, Any] | None:
    """最近一条助手答复；给了 question 时要求精确对应（防止把别的问题送审）。"""
    with _LOCK:
        rows = connect().execute(
            "SELECT content, meta, created_at FROM turn WHERE session_id=? AND role='assistant' "
            "ORDER BY id DESC LIMIT 20",
            (session_id,),
        ).fetchall()
    for row in rows:
        try:
            meta = json.loads(row["meta"] or "{}")
        except ValueError:
            meta = {}
        if question and meta.get("question") != question:
            continue
        return {"answer": row["content"], "at": row["created_at"], **meta}
    return None


# ---------------------------------------------------------------- 长期记忆
def remember(session_id: str, kind: str, text: str, meta: dict[str, Any] | None = None) -> int:
    with _LOCK:
        conn = connect()
        cur = conn.execute(
            "INSERT INTO note(session_id,kind,text,meta,created_at) VALUES (?,?,?,?,?)",
            (session_id, kind, scrub(text)[:600], json.dumps(meta or {}, ensure_ascii=False), time.time()),
        )
        # 只保留最近 2000 条，避免无限增长
        conn.execute("DELETE FROM note WHERE id <= (SELECT max(id) - 2000 FROM note)")
        conn.commit()
        return int(cur.lastrowid)


def _grams(text: str) -> set[str]:
    """中文按 2 字滑窗、英文/编码按词切分，做轻量相似度。"""
    text = (text or "").lower()
    words = set(re.findall(r"[a-z]+\d*|\d{4,}", text))
    cjk = re.sub(r"[^\u4e00-\u9fff]", " ", text)
    for chunk in cjk.split():
        if len(chunk) == 1:
            words.add(chunk)
        else:
            words.update(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return words


def recall(query: str, k: int = 3, exclude_session: str | None = None) -> list[dict[str, Any]]:
    """按关键词重合度召回跨会话摘记；无重合则不返回。"""
    q = _grams(query)
    if not q:
        return []
    with _LOCK:
        rows = connect().execute(
            "SELECT id, session_id, kind, text, meta, created_at FROM note ORDER BY id DESC LIMIT 2000"
        ).fetchall()
    scored: list[tuple[float, sqlite3.Row]] = []
    for r in rows:
        if exclude_session and r["session_id"] == exclude_session:
            continue
        hit = q & _grams(r["text"])
        if hit:
            scored.append((len(hit) / len(q), r))
    scored.sort(key=lambda x: (-x[0], -x[1]["created_at"]))
    return [
        {"id": r["id"], "kind": r["kind"], "text": r["text"], "score": round(score, 2),
         "at": r["created_at"], "sessionId": r["session_id"]}
        for score, r in scored[:k]
    ]


def update_summary(st: SessionState, question: str, intent: str, extra: str = "") -> None:
    """滚动摘要：给下一轮/下一次会话一个可读的上下文快照。"""
    st.turn_count = (st.turn_count or 0) + 1
    parts = [f"最近意图：{intent}"]
    if st.last_product:
        parts.append(f"焦点产品：{st.last_product}")
    if st.last_code:
        parts.append(f"焦点物料：{st.last_code}")
    parts.append(f"轮次：{st.turn_count}")
    if extra:
        parts.append(extra)
    parts.append(f"本轮问题：{scrub(question)[:60]}")
    st.summary = "；".join(parts)


def stats() -> dict[str, Any]:
    with _LOCK:
        conn = connect()
        return {
            "sessions": int(conn.execute("SELECT count(*) FROM session").fetchone()[0]),
            "turns": int(conn.execute("SELECT count(*) FROM turn").fetchone()[0]),
            "notes": int(conn.execute("SELECT count(*) FROM note").fetchone()[0]),
            "db": str(_db_path()),
            "ttlSeconds": int(_ttl()),
        }
