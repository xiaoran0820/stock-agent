"""Baostock 的替身：测试里给工作进程（`stockagent/data/bs_worker.py`）用的假 `baostock` 包，不联网。

`install(目录, 剧本)` 在目录里放一个叫 `baostock` 的包和一份 `scenario.json`，返回那个目录——把它传给
`bs_client.Session(python_path=[...])`，工作进程 import 到的就是这个假的。剧本的键都可省：

    login      登录返回的错误码（默认 "0"）
    login_msg  登录返回的话
    timeline   {"hs300": [["2006-01-02", ["sh.600000", …]], …]}：每次调整以后的整份名单，按日期排
    hang_on    查这一天时卡住不回（测超时）
    error_on   查这一天时回错误码 10004010
    exit_on    查这一天时进程直接退出（os._exit，不是崩溃）
    env_to     把工作进程看到的环境变量名写到这个文件里（核对凭据没带进去）

`timeline` 也给不起子进程的测试用：`fetcher(timeline)` 返回一个和 `bs_client.Session.members` 同样签名的函数。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

PACKAGE = r'''
import json, os, sys, time
from pathlib import Path

__version__ = "fake"
_S = json.loads((Path(__file__).parent / "scenario.json").read_text(encoding="utf-8"))


class _Result:
    def __init__(self, code="0", msg="success", rows=()):
        self.error_code, self.error_msg = code, msg
        self.fields = ["updateDate", "code", "code_name"]
        self._rows, self._i = list(rows), 0

    def next(self):
        return self._i < len(self._rows)

    def get_row_data(self):
        self._i += 1
        return self._rows[self._i - 1]


def login(user_id="anonymous", password="123456"):
    if _S.get("env_to"):
        Path(_S["env_to"]).write_text("\n".join(sorted(os.environ)), encoding="utf-8")
    code = str(_S.get("login", "0"))
    print("login success!" if code == "0" else "login failed!")          # 真的客户端也这样往标准输出打印
    return _Result(code, _S.get("login_msg", "success" if code == "0" else "黑名单用户，请与管理员联系"))


def logout(user_id="anonymous"):
    print("logout success!")
    return _Result()


def _monday(text):
    import datetime
    d = datetime.date.fromisoformat(text)
    return d - datetime.timedelta(days=d.weekday())


def _query(index, date=""):
    import datetime
    if date and date == _S.get("hang_on"):
        time.sleep(3600)
    if date and date == _S.get("exit_on"):
        os._exit(7)
    if date and date == _S.get("error_on"):
        return _Result("10004010", "日期格式不正确")
    line = _S.get("timeline", {}).get(index) or []
    week = _monday(date) if date else _monday(datetime.date.today().isoformat())
    if not line or week.isoformat() < line[0][0]:
        return _Result()
    members = [m for when, m in line if when <= week.isoformat()][-1]
    return _Result(rows=[[week.isoformat(), code, "名字" + code[-4:]] for code in members])


def query_hs300_stocks(date=""):
    return _query("hs300", date)


def query_zz500_stocks(date=""):
    return _query("zz500", date)


def query_sz50_stocks(date=""):
    return _query("sz50", date)
'''


def install(root: Path, scenario: dict | None = None) -> str:
    pkg = Path(root) / "baostock"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(PACKAGE, encoding="utf-8")
    (pkg / "scenario.json").write_text(json.dumps(scenario or {}, ensure_ascii=False), encoding="utf-8")
    return str(root)


def codes(start: int, n: int, market: str = "sh") -> list[str]:
    """n 个连着的代码（Baostock 的写法）。"""
    return [f"{market}.{600000 + start + i:06d}" for i in range(n)]


def canon(code: str) -> str:
    market, number = code.split(".")
    return f"{number}.{market.upper()}"


def fetcher(timeline: dict, log: list | None = None, broken: dict | None = None):
    """不起子进程的取数函数：`(指数, 日期) -> (更新日期, [(统一代码, 名字)])`。`log` 收下每次查的日期；
    `broken` 是 {日期: 只给前几只}，模拟取残了的名单。"""
    def fetch(index: str, day: str):
        if log is not None:
            log.append(day)
        d = date.fromisoformat(day)
        week = (d - timedelta(days=d.weekday())).isoformat()
        line = timeline.get(index) or []
        if not line or week < line[0][0]:
            return None, []
        members = [m for when, m in line if when <= week][-1]
        if broken and day in broken:
            members = members[:broken[day]]
        return week, [(canon(c), "名字" + c[-4:]) for c in members]
    return fetch
