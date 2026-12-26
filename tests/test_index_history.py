"""指数的历史成分股（stockagent/data/index_history.py）：名单按 4 周一查、变了的区间逐周补查，
存成「起始名单 + 每次调整」。这里不联网，取数用 tests/fake_baostock.py 的替身。"""

from __future__ import annotations

import json
from datetime import date, timedelta

import numpy as np
import pytest

from stockagent.data import index_history as ih
from tests.fake_baostock import canon, codes, fetcher


def swap(members: list[str], out: int, new_from: int) -> list[str]:
    """换掉前 out 只，换进从 new_from 起的 out 只新代码。"""
    return members[out:] + codes(new_from, out)


def timeline() -> dict:
    """上证50：2006-01-02 起；2006-07-03 换 5 只；2007-01-08 换 3 只，紧接着下一周（01-15）又换 1 只；
    2007-06-11 换 2 只（其中 1 只是以前调出去的，又回来）。"""
    a = codes(0, 50)
    b = swap(a, 5, 100)
    c = swap(b, 3, 200)
    d = swap(c, 1, 300)
    e = d[2:] + [a[0], "sh.600400"]                      # a[0] 2006-07-03 调出，这次回来
    return {"sz50": [["2006-01-02", a], ["2006-07-03", b], ["2007-01-08", c], ["2007-01-15", d], ["2007-06-11", e]]}


def sets(line) -> list[tuple[str, set[str]]]:
    return [(when, {canon(c) for c in members}) for when, members in line]


def test_build_finds_the_week_of_each_change():
    tl, asked = timeline(), []
    h = ih.build(fetcher(tl, asked), "sz50", until=date(2008, 1, 9))
    want = sets(tl["sz50"])
    assert h.first == "2006-01-02" and set(h.base) == want[0][1]
    assert [c["date"] for c in h.changes] == [w for w, _ in want[1:]]
    for when, members in want:                            # 每次调整当天起就是新名单，前一天还是旧的
        assert set(h.members_on(when)) == members
    assert set(h.members_on("2007-01-14")) == want[2][1]
    assert set(h.members_on(date(2026, 1, 1))) == want[-1][1] == set(h.latest())
    assert h.checked_to == "2008-01-07"                   # 查到 until 那一周的周一
    weeks = (date(2008, 1, 7) - date(2006, 1, 2)).days // 7 + 1
    assert h.requests == len(asked) < weeks * 0.6         # 比逐周查少得多
    assert len(h.union()) == 50 + 5 + 3 + 1 + 1           # 回来的那只不重复算


def test_the_first_list_need_not_be_on_the_grid():
    """中证500 的第一份是 2007-01-15，不在从 2006-01-02 起每 4 周一格的格子上：往回逐周找到它。"""
    members = codes(0, 500)
    tl = {"zz500": [["2007-01-15", members], ["2007-07-02", swap(members, 40, 1000)]]}
    h = ih.build(fetcher(tl), "zz500", until=date(2007, 12, 31))
    assert h.first == "2007-01-15" and len(h.base) == 500
    assert [c["date"] for c in h.changes] == ["2007-07-02"]
    assert len(h.changes[0]["added"]) == len(h.changes[0]["removed"]) == 40
    assert h.members_on("2007-01-14") is None             # 第一份以前是谁，不知道


def test_interrupted_build_resumes_to_the_same_history():
    tl = timeline()
    straight = ih.build(fetcher(tl), "sz50", until=date(2008, 1, 9))
    saved: list[dict] = []
    ih.build(fetcher(tl), "sz50", until=date(2006, 12, 20), checkpoint=lambda h: saved.append(json.loads(json.dumps(h.to_json()))))
    assert saved, "中途要存过"
    part = ih.IndexHistory.from_json(saved[-1])
    asked: list[str] = []
    resumed = ih.build(fetcher(tl, asked), "sz50", old=part, until=date(2008, 1, 9))
    assert (resumed.first, resumed.base, resumed.changes, resumed.checked_to) == \
           (straight.first, straight.base, straight.changes, straight.checked_to)
    assert min(asked) > part.checked_to                   # 接着查，不从头来
    again: list[str] = []
    same = ih.build(fetcher(tl, again), "sz50", old=resumed, until=date(2008, 1, 9))
    assert again == [] and same.changes == straight.changes   # 已经查到这一周：一次都不用再查


def test_a_short_list_is_refused_not_recorded():
    tl = timeline()
    bad = {"2006-03-27": 30}                              # 这一天只取回 30 只
    with pytest.raises(ih.HistoryError, match="只有 30 只"):
        ih.build(fetcher(tl, broken=bad), "sz50", until=date(2006, 6, 1))


def test_empty_answers_after_the_first_stop_the_build():
    members = codes(0, 50)
    tl = {"sz50": [["2006-01-02", members]]}
    real = fetcher(tl)

    def fetch(index, day):
        return (None, []) if day > "2006-03-01" else real(index, day)

    with pytest.raises(ih.HistoryError, match="连着"):
        ih.build(fetch, "sz50", until=date(2007, 6, 1))


def test_nothing_at_all_is_an_error():
    with pytest.raises(ih.HistoryError, match="一份也没查到"):
        ih.build(lambda index, day: (None, []), "hs300", until=date(2006, 6, 1))
    with pytest.raises(ih.HistoryError, match="没有这个指数"):
        ih.build(lambda index, day: (None, []), "kc50")


def test_mask_agrees_with_members_on():
    tl = timeline()
    h = ih.build(fetcher(tl), "sz50", until=date(2008, 1, 9))
    symbols = h.union() + ["999999.SH"]                    # 多一只从来不在名单里的
    days = np.array([date(2005, 12, 1) + timedelta(days=11 * k) for k in range(70)], dtype="datetime64[D]")
    mask = h.mask(days, symbols)
    assert mask.shape == (70, len(symbols)) and not mask[:, -1].any()
    for i, day in enumerate(days):
        on = h.members_on(str(day))
        if on is None:
            assert not mask[i].any()                      # 第一份以前：都不算
        else:
            assert {s for s, m in zip(symbols, mask[i]) if m} == set(on)
    back = canon(timeline()["sz50"][0][1][0])              # 调出又调回的那只：两段
    assert h.spells()[back] == [("2006-01-02", "2006-07-03"), ("2007-06-11", None)]


def test_save_load_and_digest(tmp_path):
    h = ih.build(fetcher(timeline()), "sz50", until=date(2007, 3, 1), source="替身")
    ih.save(tmp_path, h)
    again = ih.load(tmp_path, "sz50")
    assert again.to_json() == h.to_json() and again.digest() == h.digest()
    assert again.names and again.source == "替身" and again.counts()["changes"] == 3
    longer = ih.build(fetcher(timeline()), "sz50", old=again, until=date(2008, 1, 9))
    assert longer.digest() != h.digest()                   # 多了一次调整，摘要就变
    assert ih.load(tmp_path, "hs300") is None              # 没存过
    (tmp_path / "hs300.json").write_text('{"format": 1, "index": "hs300"}', encoding="utf-8")
    with pytest.raises(ih.HistoryError, match="看不懂"):
        ih.load(tmp_path, "hs300")
    with pytest.raises(ih.HistoryError):
        ih.path_for(tmp_path, "../x")
