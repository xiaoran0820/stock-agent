"""关键词检索（记忆、知识库共用）：BM25 打分，不用新的依赖。

- 切词：先做 NFKC（全角的字母数字变半角）、转小写；英文和数字按连续的一串算一个词（600519.SH → 600519、sh）；
  汉字按相邻的两个字切（"贵州茅台" → 贵州、州茅、茅台），只有一个字的那串留这一个字。所以两个字以上的词都查得到，
  单独查一个汉字查不到（文档里只记了两个字的片段）。
- 没用 SQLite 的 FTS5：有的 Python 没编进去，它的 trigram 切法又查不到两个字的词（"茅台"、"估值"）。
- 记忆条数少，查的时候现算；知识库在 agent.db 里存一张倒排表（词 → 段落、次数），见 TermIndex。
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Any, Iterable

K1, B = 1.2, 0.75
MAX_QUERY_TERMS = 64
TOKEN = re.compile(r"[a-z0-9]+|[㐀-䶿一-鿿豈-﫿]+")


def terms(text: Any) -> list[str]:
    out: list[str] = []
    for m in TOKEN.finditer(unicodedata.normalize("NFKC", str(text or "")).lower()):
        piece = m.group()
        if piece[0] < "㐀":
            if len(piece) <= 40:
                out.append(piece)
        elif len(piece) == 1:
            out.append(piece)
        else:
            out.extend(piece[i:i + 2] for i in range(len(piece) - 1))
    return out


def query_terms(text: Any) -> list[str]:
    """查询里的词，去重、保持先后，最多 64 个。"""
    seen: dict[str, None] = {}
    for t in terms(text):
        seen.setdefault(t, None)
        if len(seen) >= MAX_QUERY_TERMS:
            break
    return list(seen)


def idf(n: int, df: int) -> float:
    return math.log(1 + (n - df + 0.5) / (df + 0.5))


def weight(tf: int, length: int, avgdl: float) -> float:
    return tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / (avgdl or 1)))


def rank(query: Any, texts: list[str]) -> list[tuple[int, float]]:
    """在一组文字里查：返回（下标, 分数），只要分数大于 0 的，分高的在前（同分的保持原来的先后）。"""
    q = query_terms(query)
    if not q or not texts:
        return []
    docs = [Counter(terms(t)) for t in texts]
    n = len(docs)
    lengths = [sum(d.values()) for d in docs]
    avgdl = sum(lengths) / n
    df = Counter(t for d in docs for t in q if t in d)
    scored = []
    for i, d in enumerate(docs):
        score = sum(idf(n, df[t]) * weight(d[t], lengths[i], avgdl) for t in q if t in d)
        if score > 0:
            scored.append((i, score))
    scored.sort(key=lambda x: -x[1])
    return scored


def snippet(text: str, query: Any, width: int = 160) -> str:
    """一段文字里最先出现查询词的地方，前后各取一些；找不到就给开头。"""
    text = str(text or "")
    low = text.lower()
    hits = [low.find(t) for t in query_terms(query)]
    hits = [h for h in hits if h >= 0]
    if not hits:
        return text[:width] + ("…" if len(text) > width else "")
    start = max(0, min(hits) - width // 4)
    end = min(len(text), start + width)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


# ------------------------------------------------------------------ 倒排表 ----

class TermIndex:
    """存在 agent.db 里的倒排表。段落（chunk）的编号、长度由用的一方管：add 时交来（编号, 文字），
    长度（词数）返回给它存；查的时候交来全部段落的个数和平均长度。"""

    def __init__(self, db: Any, table: str) -> None:
        self.db, self.table = db, table
        db.script(f"""
CREATE TABLE IF NOT EXISTS {table} (
    term TEXT NOT NULL, chunk_id INTEGER NOT NULL, tf INTEGER NOT NULL, PRIMARY KEY (term, chunk_id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_{table}_chunk ON {table}(chunk_id);
""")

    def add(self, chunk_id: int, text: str) -> int:
        counts = Counter(terms(text))
        if counts:
            self.db.many(f"INSERT OR REPLACE INTO {self.table}(term, chunk_id, tf) VALUES (?,?,?)",
                         [(t, chunk_id, n) for t, n in counts.items()])
        return sum(counts.values())

    def remove(self, chunk_ids: Iterable[int]) -> None:
        for cid in chunk_ids:
            self.db.run(f"DELETE FROM {self.table} WHERE chunk_id=?", (cid,))

    def search(self, query: Any, total: int, avgdl: float, lengths: dict[int, int] | None = None,
               length_of: Any = None) -> list[tuple[int, float]]:
        """返回（段落编号, 分数），分高的在前。lengths / length_of 给每个段落的词数。"""
        q = query_terms(query)
        if not q or total <= 0:
            return []
        scores: dict[int, float] = {}
        for t in q:
            rows = self.db.all(f"SELECT chunk_id, tf FROM {self.table} WHERE term=?", (t,))
            if not rows:
                continue
            w = idf(total, len(rows))
            for r in rows:
                cid = r["chunk_id"]
                length = (lengths or {}).get(cid) if lengths is not None else length_of(cid)
                scores[cid] = scores.get(cid, 0.0) + w * weight(r["tf"], int(length or 0), avgdl)
        return sorted(scores.items(), key=lambda x: (-x[1], x[0]))
