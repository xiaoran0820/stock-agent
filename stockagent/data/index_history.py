"""指数的历史成分股：哪一天名单里有谁（「当时的成分股」）。

为什么要有：别处取的成分股都是今天的名单。拿今天的名单回测过去，退市的、被调出的股票不在里面，
结果偏乐观（幸存者偏差）。这里把名单按日期存下来：一份起始名单，加上之后每一次调整（哪天、进了谁、出了谁）。

名单从哪来：Baostock（证券宝）的三个接口，沪深300、中证500、上证50，每周一一份快照，
沪深300、上证50 从 2006-01-02 起，中证500 从 2007-01-15 起（2026-12-26 连上实测；接口说明和访问规矩在
`bs_client.py` 开头）。别的指数（创业板指、科创50、中证1000）它没有。

怎么取（`build`）：每周一份、二十年一千多份，一份一份取太多，而名单一年只变几次。所以每 `STEP_WEEKS` 周
查一次；相邻两次查到的名单不一样，再把中间那几周逐周补查，找出是哪一周变的。这里有一个假设：
隔 4 周的两份名单一模一样，就当中间没变过（一只股票 4 周内调出又调回才会看漏）。

名单是别人的数据：取来的存在用户自己的数据目录里，不放进仓库、不随安装包分发（它的网站声明内容未经
书面许可不得复制、传播，没有专门讲数据能不能再分发的条款，所以按不分发处理）。

这个文件只有算法和存取，不联网；联网的在 `bs_client.py`。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from .http import DataError

STEP_WEEKS = 4                       # 粗查的间隔（周）
SCAN_FROM = date(2006, 1, 2)         # 从这个周一往后找第一份名单（Baostock 的成分股数据从 2006 年 1 月起）
MAX_EMPTY = 6                        # 有了第一份以后，连着这么多次粗查都是空的就停下（数据源出了问题）
FORMAT = 1

# 指数 → (名字, 这个指数正常该有几只)。只数用来发现取坏了的名单：比正常少一成或多一成以上就不认。
INDEXES: dict[str, tuple[str, int]] = {"sz50": ("上证50", 50), "hs300": ("沪深300", 300), "zz500": ("中证500", 500)}

Fetch = Callable[[str, str], tuple[str | None, list[tuple[str, str]]]]
"""取一份名单：(指数, 日期) -> (这份名单的更新日期, [(统一代码, 名字), …])；那天还没有数据时返回 (None, [])。"""


class HistoryError(DataError):
    """历史成分股取不到、存的文件看不懂。"""


@dataclass
class IndexHistory:
    index: str
    source: str = ""
    first: str = ""                                   # 第一份名单的日期
    checked_to: str = ""                              # 查到哪一天为止（这天以前的调整都在 changes 里）
    base: list[str] = field(default_factory=list)     # 第一份名单
    changes: list[dict] = field(default_factory=list)  # [{"date", "added": [...], "removed": [...]}]，按日期排
    names: dict[str, str] = field(default_factory=dict)
    fetched_at: str = ""
    requests: int = 0                                 # 一共向数据源查了几次
    notes: list[str] = field(default_factory=list)

    # ---- 查 ----
    def __bool__(self) -> bool:
        return bool(self.first)

    def _walk(self) -> Iterable[tuple[str, set[str]]]:
        cur = set(self.base)
        yield self.first, set(cur)
        for ch in self.changes:
            cur = (cur | set(ch["added"])) - set(ch["removed"])
            yield ch["date"], set(cur)

    def members_on(self, day) -> list[str] | None:
        """那一天的成分股（按当时生效的那份名单）。早于第一份名单返回 None：那时候是谁，这里不知道。"""
        d = _iso(day)
        if not self.first or d < self.first:
            return None
        cur: set[str] = set()
        for when, members in self._walk():
            if when > d:
                break
            cur = members
        return sorted(cur)

    def latest(self) -> list[str]:
        cur: set[str] = set()
        for _, cur in self._walk():
            pass
        return sorted(cur)

    def union(self) -> list[str]:
        """名单里出现过的全部股票。"""
        out = set(self.base)
        for ch in self.changes:
            out |= set(ch["added"])
        return sorted(out)

    def spells(self) -> dict[str, list[tuple[str, str | None]]]:
        """每只股票在名单里的几段：[(进, 出)]，出是 None 表示到现在还在。出的那天已经不在名单里。"""
        open_at: dict[str, str] = {s: self.first for s in self.base}
        out: dict[str, list[tuple[str, str | None]]] = {}
        for ch in self.changes:
            for s in ch["removed"]:
                if s in open_at:
                    out.setdefault(s, []).append((open_at.pop(s), ch["date"]))
            for s in ch["added"]:
                open_at.setdefault(s, ch["date"])
        for s, start in open_at.items():
            out.setdefault(s, []).append((start, None))
        return out

    def mask(self, dates: np.ndarray, symbols: list[str]) -> np.ndarray:
        """日期 × 股票的真假表：那天这只股票在不在名单里。早于第一份名单的日子全是假。dates 要从早到晚排好。"""
        days = np.asarray(dates).astype("datetime64[D]")
        out = np.zeros((len(days), len(symbols)), dtype=bool)
        spells = self.spells()
        for j, s in enumerate(symbols):
            for start, end in spells.get(s, ()):
                i0 = int(np.searchsorted(days, np.datetime64(start, "D"), side="left"))
                i1 = len(days) if end is None else int(np.searchsorted(days, np.datetime64(end, "D"), side="left"))
                out[i0:i1, j] = True
        return out

    def counts(self) -> dict:
        return {"first": self.first, "checked_to": self.checked_to, "changes": len(self.changes),
                "ever": len(self.union()), "now": len(self.latest())}

    def digest(self) -> str:
        """名单内容的摘要：哪天有谁一样，值就一样；多了一次调整就变。「查到哪天」不算在里面——只是往后多查了
        几周、名单没变，按它算出来的东西也不会变。"""
        text = json.dumps({"index": self.index, "first": self.first, "base": sorted(self.base), "changes": self.changes},
                          sort_keys=True, ensure_ascii=False)
        return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]

    # ---- 存取 ----
    def to_json(self) -> dict:
        return {"format": FORMAT, "index": self.index, "source": self.source, "first": self.first,
                "checked_to": self.checked_to, "base": sorted(self.base), "changes": self.changes, "names": self.names,
                "fetched_at": self.fetched_at, "requests": self.requests, "notes": self.notes}

    @classmethod
    def from_json(cls, data: dict) -> "IndexHistory":
        try:
            if int(data.get("format") or 0) != FORMAT:
                raise ValueError("格式号不对")
            changes = [{"date": _iso(c["date"]), "added": sorted(map(str, c["added"])),
                        "removed": sorted(map(str, c["removed"]))} for c in data.get("changes") or []]
            if any(a["date"] >= b["date"] for a, b in zip(changes, changes[1:])):
                raise ValueError("调整记录没按日期排")
            first, base = _iso(data["first"]), sorted(map(str, data["base"]))
            cur = set(base)
            for ch in changes:                                    # 进的不能已经在里面，出的必须在里面
                if ch["date"] <= first or set(ch["added"]) & cur or set(ch["removed"]) - cur:
                    raise ValueError(f"{ch['date']} 的调整和名单对不上")
                cur = (cur | set(ch["added"])) - set(ch["removed"])
            return cls(index=str(data["index"]), source=str(data.get("source") or ""), first=first,
                       checked_to=_iso(data["checked_to"]), base=base, changes=changes,
                       names={str(k): str(v) for k, v in (data.get("names") or {}).items()},
                       fetched_at=str(data.get("fetched_at") or ""), requests=int(data.get("requests") or 0),
                       notes=[str(n) for n in data.get("notes") or []])
        except (KeyError, TypeError, ValueError) as exc:
            raise HistoryError(f"历史成分股的文件看不懂：{exc}") from None


def path_for(root: Path, index: str) -> Path:
    if index not in INDEXES:
        raise HistoryError(f"没有这个指数的历史成分股：{index}")
    return Path(root) / f"{index}.json"


def load(root: Path, index: str) -> IndexHistory | None:
    """读存下来的历史；没存过返回 None。"""
    p = path_for(root, index)
    if not p.exists():
        return None
    try:
        return IndexHistory.from_json(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise HistoryError(f"历史成分股的文件读不了：{exc}") from None


def save(root: Path, history: IndexHistory) -> Path:
    p = path_for(root, history.index)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(history.to_json(), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return p


# ---------------------------------------------------------------- 取 ----

def _iso(day) -> str:
    if isinstance(day, datetime):
        return day.date().isoformat()
    if isinstance(day, date):
        return day.isoformat()
    return date.fromisoformat(str(day)[:10]).isoformat()


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def build(fetch: Fetch, index: str, *, old: IndexHistory | None = None, until: date | None = None,
          step_weeks: int = STEP_WEEKS, progress: Callable[[dict], None] | None = None,
          checkpoint: Callable[[IndexHistory], None] | None = None, source: str = "") -> IndexHistory:
    """取（或接着取）一个指数的历史成分股。`fetch` 一次查一天；能中断：`checkpoint` 每查完一格（4 周）就给一份
    到那天为止完整的历史，下次把它当 `old` 传进来就从那里接着查。

    只数不对的名单（比正常少一成或多一成以上）不认，直接报错——宁可停下，不拿取坏了的名单当成一次调整记下来。"""
    if index not in INDEXES:
        raise HistoryError(f"没有这个指数的历史成分股：{index}")
    name, nominal = INDEXES[index]
    until = until or date.today()
    hist = IndexHistory.from_json(old.to_json()) if old else IndexHistory(index=index)    # 不改传进来的那份
    hist.source = source or hist.source
    asked = 0

    def ask(day: date) -> tuple[str, set[str]] | None:
        nonlocal asked
        asked += 1
        hist.requests += 1
        update, rows = fetch(index, day.isoformat())
        if not rows:
            return None
        members = {code for code, _ in rows}
        if len(members) < nominal * 0.9:
            raise HistoryError(f"{name} {day.isoformat()} 的名单只有 {len(members)} 只（正常约 {nominal} 只），"
                               "像是没取全，这次不记")
        if len(members) > nominal * 1.1:
            raise HistoryError(f"{name} {day.isoformat()} 的名单有 {len(members)} 只（正常约 {nominal} 只），"
                               "像是取错了，这次不记")
        for code, label in rows:
            if label:
                hist.names[code] = label
        return _iso(update or day), members

    cur: set[str] = set(hist.latest()) if hist else set()
    seen = hist.checked_to                                 # 已经算进去的最后一份名单的日期

    def absorb(snap: tuple[str, set[str]]) -> None:
        """把一份名单算进去：比已有的新才算；和现在的名单不一样就记一次调整。"""
        nonlocal cur, seen
        when, members = snap
        if seen and when <= seen:
            return
        if not hist.first:
            hist.first, hist.base = when, sorted(members)
        else:
            added, removed = sorted(members - cur), sorted(cur - members)
            if added or removed:
                hist.changes.append({"date": when, "added": added, "removed": removed})
        cur, seen = set(members), when
        hist.checked_to = when

    def tell(day: date, total: int, done: int) -> None:
        if progress:
            progress({"index": index, "name": name, "day": day.isoformat(), "done": done, "total": total,
                      "requests": asked, "changes": len(hist.changes)})

    last = _monday(until)
    prev_day = _monday(date.fromisoformat(hist.checked_to)) if hist else None
    start = prev_day + timedelta(weeks=1) if prev_day else SCAN_FROM
    grid = []
    d = start
    while d < last:
        grid.append(d)
        d += timedelta(weeks=step_weeks)
    if start <= last:
        grid.append(last)                                  # 最后一格总是这一周
    empty = 0
    for k, day in enumerate(grid):
        snap = ask(day)
        tell(day, len(grid), k + 1)
        if snap is None:
            if hist:
                empty += 1
                if empty >= MAX_EMPTY:
                    raise HistoryError(f"{name} 连着 {empty} 次都没查到名单（查到 {day.isoformat()}），先停下")
            else:
                prev_day = day                              # 还没到有数据的年份
            continue
        empty = 0
        between = [] if prev_day is None else [prev_day + timedelta(weeks=w)
                                               for w in range(1, (day - prev_day).days // 7)]
        if not hist:                                        # 第一份：往回逐周找，看是不是更早就有
            found = [snap]
            for wk in reversed(between):
                got = ask(wk)
                if got is None:
                    break
                found.append(got)
            for got in reversed(found):
                absorb(got)
        elif snap[1] != cur:                                # 变了：把中间几周补查出来，找到是哪一周变的
            for wk in between:
                got = ask(wk)
                if got is not None:
                    absorb(got)
            absorb(snap)
        else:
            absorb(snap)                                    # 没变：只把「查到哪天」往后挪
        prev_day = day
        if checkpoint:                                      # 每查完一格就交一份：中途断了（超时、被停）只丢这一格
            hist.fetched_at = _now()
            checkpoint(hist)
    if not hist:
        raise HistoryError(f"{name} 的历史成分股一份也没查到")
    hist.fetched_at = _now()
    return hist
