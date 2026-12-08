"""运行环境的笔记本：.ipynb 文件（server/runtime/notebooks.py）和内核（kernels.py），装在真实的应用上。

内核起的是真的工作进程（测试里断网）。事件用长轮询取，测试照页面的取法：拿快照里的 epoch 和 seq，再一直往后取。
"""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.runtime import notebooks as nb_mod
from stockagent.server.runtime.gate import TOKEN_HEADER
from stockagent.server.runtime.notebooks import Conflict, Notebooks, NotFound

CSRF = {"X-Requested-With": "stockagent"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        tok = c.get("/api/runtime/token").json()["token"]
        c.headers.update({"Origin": "http://localhost:8000", TOKEN_HEADER: tok})
        assert c.post("/api/runtime/settings", json={"enabled": True}).json()["enabled"] is True
        yield c


class Feed:
    """照页面的取法跟着一个笔记本的内核事件。"""

    def __init__(self, client, nb_id):
        self.client, self.nb_id = client, nb_id
        snap = client.get(f"/api/runtime/notebooks/{nb_id}/kernel").json()
        self.epoch, self.seq = snap["epoch"], snap["seq"]
        self.events: list[dict] = []

    def pull(self, wait: float = 5.0) -> list[dict]:
        resp = self.client.get(f"/api/runtime/notebooks/{self.nb_id}/kernel/events",
                               params={"after": self.seq, "wait": wait, "epoch": self.epoch}).json()
        assert not resp.get("reset"), resp
        self.seq = resp["seq"]
        self.events.extend(resp["events"])
        return resp["events"]

    def until(self, pred, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.events:
                if pred(e):
                    return e
            self.pull(wait=2.0)
        raise AssertionError(f"等不到事件；收到的：{self.events[-10:]}")

    def done(self, run: int, timeout: float = 30.0) -> dict:
        return self.until(lambda e: e["type"] == "done" and e["run"] == run, timeout)

    def outputs(self, run: int) -> list[dict]:
        return [e["output"] for e in self.events if e["type"] == "output" and e["run"] == run]


def make_notebook(client, name="试一试") -> str:
    resp = client.post("/api/runtime/notebooks", json={"name": name})
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def run_cell(client, nb_id, cell, code) -> int:
    resp = client.post(f"/api/runtime/notebooks/{nb_id}/kernel/execute", json={"cell": cell, "code": code})
    assert resp.status_code == 200, resp.text
    return resp.json()["run"]


# ------------------------------------------------------------ 文件 ----
def test_notebooks_are_plain_ipynb_files(tmp_path):
    store = Notebooks(tmp_path)
    nb_id, nb, version = store.create("我的研究")
    path = tmp_path / "notebooks" / f"{nb_id}.ipynb"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["nbformat"] == 4 and raw["nbformat_minor"] == 5
    assert raw["metadata"]["kanpan"]["name"] == "我的研究" and raw["metadata"]["kernelspec"]["name"] == "python3"
    cell = raw["cells"][0]
    assert cell["cell_type"] == "code" and cell["outputs"] == [] and cell["execution_count"] is None
    assert nb_mod.CELL_ID_RE.match(cell["id"])
    assert store.list()[0] == {"id": nb_id, "name": "我的研究", "cells": 1, "size": path.stat().st_size,
                               "updated": path.stat().st_mtime}


def test_saving_checks_the_version_and_drops_huge_outputs(tmp_path):
    store = Notebooks(tmp_path)
    nb_id, nb, version = store.create("a")
    nb["cells"][0]["source"] = ["x = 1\n", "x"]                  # Jupyter 存成一行一项的写法也认
    nb["cells"][0]["outputs"] = [
        {"output_type": "stream", "name": "stdout", "text": "小的\n"},
        {"output_type": "display_data", "data": {"image/png": "A" * (nb_mod.MAX_OUTPUT + 10)}, "metadata": {}},
    ]
    nb["cells"].append({"cell_type": "markdown", "source": "# 标题", "id": "bad id!"})
    saved, v2 = store.save(nb_id, nb, version)
    assert saved["cells"][0]["source"] == "x = 1\nx"
    outs = saved["cells"][0]["outputs"]
    assert outs[0]["text"] == "小的\n" and nb_mod.TOO_BIG in outs[1]["text"]
    assert nb_mod.CELL_ID_RE.match(saved["cells"][1]["id"])            # 不合规的 id 换掉
    with pytest.raises(Conflict, match="别处改过"):
        store.save(nb_id, nb, version)                                  # 拿旧版本号存
    assert store.read(nb_id)[1] == v2
    store.rename(nb_id, "  新 名字  ")
    assert store.read(nb_id)[0]["metadata"]["kanpan"]["name"] == "新 名字"
    store.delete(nb_id)
    with pytest.raises(NotFound):
        store.read(nb_id)
    with pytest.raises(NotFound):
        store.read("../../etc/passwd")


# nbformat 4.5 的规范（nbformat/v4/nbformat.v4.5.schema.json）里每种输出允许的字段，多一个 Jupyter 打开时就报格式不对
NB_OUTPUT_KEYS = {
    "stream": {"output_type", "name", "text"},
    "display_data": {"output_type", "data", "metadata"},
    "execute_result": {"output_type", "execution_count", "data", "metadata"},
    "error": {"output_type", "ename", "evalue", "traceback"},
}


def test_saved_outputs_keep_only_the_fields_nbformat_allows(tmp_path):
    store = Notebooks(tmp_path)
    nb_id, nb, version = store.create("a")
    nb["cells"][0]["outputs"] = [
        {"output_type": "stream", "name": "stdout", "text": "1\n", "extra": 1},
        {"output_type": "error", "ename": "ValueError", "evalue": "坏了", "traceback": ["第 1 行"], "line": 3, "text": "整段"},
        {"output_type": "execute_result", "execution_count": 2, "data": {"text/plain": ["1", "2"]}, "metadata": {}, "x": 0},
        {"output_type": "display_data", "data": {"application/vnd.kanpan.table+json": {"shape": [1, 1]}}},
    ]
    store.save(nb_id, nb, version)
    raw = json.loads((tmp_path / "notebooks" / f"{nb_id}.ipynb").read_text(encoding="utf-8"))
    outs = raw["cells"][0]["outputs"]
    for out in outs:
        assert set(out) == NB_OUTPUT_KEYS[out["output_type"]], out
    assert outs[1]["traceback"] == ["第 1 行"] and outs[2]["data"]["text/plain"] == "12"
    assert outs[3]["metadata"] == {} and outs[3]["data"]["application/vnd.kanpan.table+json"] == {"shape": [1, 1]}


def test_importing_a_jupyter_notebook_and_downloading_it_back(client):
    jupyter = {"nbformat": 4, "nbformat_minor": 4, "metadata": {"kernelspec": {"name": "python3"}},
               "cells": [{"cell_type": "code", "source": ["print(1)"], "metadata": {}, "outputs": [],
                          "execution_count": None}]}
    nb_id = client.post("/api/runtime/notebooks", json={"name": "从 Jupyter 来的", "notebook": jupyter}).json()["id"]
    resp = client.get(f"/api/runtime/notebooks/{nb_id}/file")
    assert resp.status_code == 200 and "attachment" in resp.headers["content-disposition"]
    back = json.loads(resp.content)
    assert back["nbformat_minor"] == 5 and back["cells"][0]["source"] == "print(1)" and back["cells"][0]["id"]
    listed = client.get("/api/runtime/notebooks").json()["notebooks"]
    assert [n["name"] for n in listed] == ["从 Jupyter 来的"]


def test_saving_over_http_and_conflicts(client):
    nb_id = make_notebook(client)
    got = client.get(f"/api/runtime/notebooks/{nb_id}").json()
    nb, version = got["notebook"], got["version"]
    assert got["kernel"]["state"] == "none"
    nb["cells"][0]["source"] = "a = 1"
    resp = client.put(f"/api/runtime/notebooks/{nb_id}", json={"notebook": nb, "version": version})
    assert resp.status_code == 200
    resp = client.put(f"/api/runtime/notebooks/{nb_id}", json={"notebook": nb, "version": version})
    assert resp.status_code == 409 and resp.json()["code"] == "conflict"
    resp = client.put(f"/api/runtime/notebooks/{nb_id}", json={"notebook": nb})
    assert resp.status_code == 409                                      # 页面存的时候必须带版本号
    assert client.get("/api/runtime/notebooks/zzzzzzzzzzzz").status_code == 404


def test_notebook_routes_need_the_full_gate(client):
    nb_id = make_notebook(client)
    bare = {"Origin": "http://localhost:8000", TOKEN_HEADER: ""}
    assert client.get(f"/api/runtime/notebooks/{nb_id}", headers=bare).json()["code"] == "token"
    resp = client.post(f"/api/runtime/notebooks/{nb_id}/kernel/execute", json={"cell": "a", "code": "1"},
                       headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403 and resp.json()["code"] == "origin"


# ------------------------------------------------------------ 内核 ----
def test_cells_run_in_order_and_keep_variables(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    r1 = run_cell(client, nb_id, "c1", "import time\nx = 21\nprint('第一格')\ntime.sleep(0.3)")
    r2 = run_cell(client, nb_id, "c2", "x * 2")
    done2 = feed.done(r2)
    assert done2["status"] == "ok" and done2["count"] == 2
    kinds = [(e["type"], e.get("run")) for e in feed.events if e["type"] in ("queued", "started", "done")]
    order = [k for k in kinds if k[0] != "queued"]
    assert order == [("started", r1), ("done", r1), ("started", r2), ("done", r2)]
    assert kinds.index(("queued", r1)) < kinds.index(("started", r1))
    assert kinds.index(("queued", r2)) < kinds.index(("started", r2))
    assert feed.outputs(r1) == [{"output_type": "stream", "name": "stdout", "text": "第一格\n"}]
    result = feed.outputs(r2)[0]
    assert result["output_type"] == "execute_result" and result["data"]["text/plain"] == "42"
    variables = [e for e in feed.events if e["type"] == "variables"][-1]["variables"]
    assert {"name": "x", "type": "int", "shape": None, "size": None, "repr": "21"} in variables
    states = [e["state"] for e in feed.events if e["type"] == "state"]
    assert states[:3] == ["starting", "idle", "busy"] and states[-1] == "idle"
    snap = client.get(f"/api/runtime/notebooks/{nb_id}/kernel").json()
    assert snap["outputs"]["c2"]["status"] == "ok" and snap["outputs"]["c2"]["count"] == 2
    # q（量化模块的 qapi.py）载不进来时内核照样能用，原因写在状态里；载进来了就是 None
    assert snap["q_problem"] is None or snap["q_problem"].startswith("q ")
    table = client.get(f"/api/runtime/notebooks/{nb_id}/kernel/variables/x").json()
    assert table == {"name": "x", "table": None}


def test_an_error_stops_the_cells_queued_behind_it(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    r1 = run_cell(client, nb_id, "c1", "y = 1\n\n1 / 0")
    r2 = run_cell(client, nb_id, "c2", "print('不该跑')")
    done1, done2 = feed.done(r1), feed.done(r2)
    assert done1["status"] == "error" and done2["status"] == "cancelled" and "出错" in done2["reason"]
    err = feed.outputs(r1)[-1]
    assert err["output_type"] == "error" and err["ename"] == "ZeroDivisionError" and err["line"] == 3
    assert feed.outputs(r2) == []


def test_interrupt_restart_and_stop(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    feed.done(run_cell(client, nb_id, "c0", "keep = 'still here'"))
    r1 = run_cell(client, nb_id, "c1", "import time\ntime.sleep(60)")
    r2 = run_cell(client, nb_id, "c2", "print('排着')")
    feed.until(lambda e: e["type"] == "started" and e["run"] == r1)
    time.sleep(0.2)
    assert client.post(f"/api/runtime/notebooks/{nb_id}/kernel/interrupt").status_code == 200
    assert feed.done(r1, timeout=10)["status"] == "interrupted"
    assert feed.done(r2)["status"] == "cancelled"
    r3 = run_cell(client, nb_id, "c3", "keep")
    assert feed.done(r3)["status"] == "ok"
    assert feed.outputs(r3)[0]["data"]["text/plain"] == "'still here'"           # 中断不丢变量

    snap = client.post(f"/api/runtime/notebooks/{nb_id}/kernel/restart").json()
    assert snap["state"] == "idle" and snap["variables"] == []
    r4 = run_cell(client, nb_id, "c4", "keep")
    assert feed.done(r4)["status"] == "error" and feed.outputs(r4)[-1]["ename"] == "NameError"

    assert client.post(f"/api/runtime/notebooks/{nb_id}/kernel/stop").status_code == 200
    assert client.get(f"/api/runtime/notebooks/{nb_id}/kernel").json()["state"] == "none"


def test_restart_stops_code_that_ignores_interrupts(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    r1 = run_cell(client, nb_id, "c1",
                  "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\nwhile True:\n    time.sleep(0.01)")
    feed.until(lambda e: e["type"] == "started" and e["run"] == r1)
    time.sleep(0.3)
    client.post(f"/api/runtime/notebooks/{nb_id}/kernel/interrupt")
    time.sleep(0.5)
    assert not any(e["type"] == "done" for e in feed.pull(wait=0))                # 不理中断：还在跑
    assert client.post(f"/api/runtime/notebooks/{nb_id}/kernel/restart").json()["state"] == "idle"
    done = feed.done(r1, timeout=10)
    assert done["status"] == "interrupted" and "重启" in feed.outputs(r1)[-1]["evalue"]


def test_a_crashed_kernel_says_so_and_starts_over(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    r1 = run_cell(client, nb_id, "c1", "import os\nz = 1\nos._exit(5)")
    assert feed.done(r1)["status"] == "error"
    dead = feed.until(lambda e: e["type"] == "state" and e["state"] == "dead")
    assert "退出码 5" in dead["message"]
    r2 = run_cell(client, nb_id, "c2", "'z' in dir()")
    assert feed.done(r2)["status"] == "ok" and feed.outputs(r2)[0]["data"]["text/plain"] == "False"


def test_input_is_answered_from_the_page(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    r1 = run_cell(client, nb_id, "c1", "code = input('股票代码？')\nprint('收到', code)")
    ask = feed.until(lambda e: e["type"] == "input_request")
    assert ask["cell"] == "c1" and ask["prompt"] == "股票代码？" and ask["password"] is False
    assert client.get(f"/api/runtime/notebooks/{nb_id}/kernel").json()["input"]["prompt"] == "股票代码？"
    resp = client.post(f"/api/runtime/notebooks/{nb_id}/kernel/input", json={"cell": "c1", "value": "600519"})
    assert resp.status_code == 200
    assert feed.done(r1)["status"] == "ok"
    assert "".join(o["text"] for o in feed.outputs(r1)) == "股票代码？600519\n收到 600519\n"
    resp = client.post(f"/api/runtime/notebooks/{nb_id}/kernel/input", json={"cell": "c1", "value": "x"})
    assert resp.status_code == 409 and "没有在等输入" in resp.json()["error"]


def test_pip_and_ipython_commands_get_a_clear_message(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    r1 = run_cell(client, nb_id, "c1", "%pip install requests")
    feed.done(r1)
    assert "装包" in feed.outputs(r1)[-1]["evalue"]
    r2 = run_cell(client, nb_id, "c2", "!ls")
    feed.done(r2)
    assert "不支持 IPython" in feed.outputs(r2)[-1]["evalue"]


def test_tables_and_charts_come_out_as_json(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    code = ("import pandas as pd\ndf = pd.DataFrame({'收盘': [10.0, 10.5, None]}, "
            "index=pd.date_range('2026-12-01', periods=3, name='日期'))\ndisplay(df)\nchart(df['收盘'], kind='bar')")
    r1 = run_cell(client, nb_id, "c1", code)
    assert feed.done(r1)["status"] == "ok"
    table, plot = feed.outputs(r1)
    t = table["data"]["application/vnd.kanpan.table+json"]
    assert t["shape"] == [3, 1] and [c["name"] for c in t["columns"]] == ["日期", "收盘"]
    assert t["columns"][1] == {"name": "收盘", "type": "float", "missing": 1}
    assert t["rows"][0][0].startswith("2026-12-01") and t["rows"][2][1] is None
    spec = plot["data"]["application/vnd.kanpan.chart+json"]
    assert spec["kind"] == "bar" and spec["x"] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert "text/html" not in table["data"]                                      # 不出 HTML 输出
    preview = client.get(f"/api/runtime/notebooks/{nb_id}/kernel/variables/df").json()["table"]
    assert preview["shape"] == [3, 1]
    # 从中间切出来的一段：行号不是从 0 开始，原来的行号当成一列放进来，不丢
    r2 = run_cell(client, nb_id, "c2", "pd.DataFrame({'v': range(10)}).iloc[5:7]")
    assert feed.done(r2)["status"] == "ok"
    t2 = feed.outputs(r2)[0]["data"]["application/vnd.kanpan.table+json"]
    assert [c["name"] for c in t2["columns"]] == ["index", "v"] and t2["rows"] == [[5, 5], [6, 6]]
    # 存进文件的输出和页面看到的一样（表格、图是 JSON 对象，规范允许 application/…+json 存成对象）


def test_missed_events_give_a_snapshot(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    feed.done(run_cell(client, nb_id, "c1", "print('hi')"))
    resp = client.get(f"/api/runtime/notebooks/{nb_id}/kernel/events",
                      params={"after": 0, "epoch": "someoldone"}).json()                # 服务重启过
    assert resp["reset"] is True and resp["snapshot"]["outputs"]["c1"]["outputs"][0]["text"] == "hi\n"


def test_long_poll_returns_when_something_happens(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    later = threading.Timer(0.5, lambda: run_cell(client, nb_id, "c1", "1"))
    later.start()
    started = time.monotonic()
    events = feed.pull(wait=10)
    took = time.monotonic() - started
    later.join(10)          # 事件可能在那个请求返回之前就到了：等它走完再收拾，不然收拾时它还在发请求，偶尔报线程异常
    assert events and took < 5


def test_switching_off_stops_kernels_and_deleting_drops_them(client):
    nb_id = make_notebook(client)
    feed = Feed(client, nb_id)
    feed.done(run_cell(client, nb_id, "c1", "a = 1"))
    rt = client.app.state.runtime
    proc = rt.kernels.get(nb_id).session.proc
    assert proc.alive
    client.post("/api/runtime/settings", json={"enabled": False})
    deadline = time.monotonic() + 5
    while proc.alive and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not proc.alive
    assert client.get(f"/api/runtime/notebooks/{nb_id}/kernel").json()["code"] == "off"
    client.post("/api/runtime/settings", json={"enabled": True})
    feed.done(run_cell(client, nb_id, "c1", "b = 2"))
    proc = rt.kernels.get(nb_id).session.proc
    assert client.delete(f"/api/runtime/notebooks/{nb_id}").json() == {"ok": True}
    deadline = time.monotonic() + 5
    while proc.alive and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not proc.alive and rt.kernels.get(nb_id, create=False) is None
    assert client.get(f"/api/runtime/notebooks/{nb_id}").status_code == 404


# ------------------------------------------------------------ 给助手的工具 ----
def test_assistant_tools_for_notebooks(client):
    tools = {t["name"]: t for t in client.app.state.modules.tools() if t["name"].startswith("runtime_")}
    assert set(tools) == {"runtime_run_python", "runtime_notebooks", "runtime_notebook_read",
                          "runtime_notebook_edit", "runtime_notebook_run", "runtime_packages", "runtime_modules"}
    assert tools["runtime_notebooks"]["effects"] == ["read"] and tools["runtime_packages"]["effects"] == ["read"]
    assert tools["runtime_modules"]["effects"] == ["read"] and tools["runtime_modules"]["handler"]({})["modules"] == []
    pkgs = tools["runtime_packages"]["handler"]({})                    # 只读：看得到自带的包，装不了
    assert any(b.lower().startswith("numpy==") for b in pkgs["bundled"]) and pkgs["installed"] == []
    assert set(tools["runtime_notebook_run"]["effects"]) == {"code", "write", "delete", "external"}
    nb_id = make_notebook(client, "助手用的")
    assert tools["runtime_notebooks"]["handler"]({})["notebooks"][0]["name"] == "助手用的"
    first = tools["runtime_notebook_read"]["handler"]({"notebook": nb_id})["cells"][0]["id"]
    edit = tools["runtime_notebook_edit"]["handler"]({"notebook": nb_id, "cell": first, "source": "n = 5\nprint(n * 'ab')"})
    assert edit["cell"] == first
    code_for = tools["runtime_notebook_run"]["code_for"]                # 批准卡片要看要跑的源码
    assert code_for({"notebook": nb_id, "cell": first}) == "n = 5\nprint(n * 'ab')"
    assert code_for({"notebook": nb_id, "cell": "nope"}) == "" and code_for({"notebook": "nope"}) == ""
    added = tools["runtime_notebook_edit"]["handler"]({"notebook": nb_id, "after": first, "source": "n + 1"})["cell"]
    out = tools["runtime_notebook_run"]["handler"]({"notebook": nb_id, "cell": first})
    assert out["status"] == "ok" and out["outputs"] == ["ababababab\n"]
    out = tools["runtime_notebook_run"]["handler"]({"notebook": nb_id, "cell": added})
    assert out["outputs"] == ["6"] and out["execution_count"] == 2
    cells = tools["runtime_notebook_read"]["handler"]({"notebook": nb_id})["cells"]
    assert [c["source"] for c in cells] == ["n = 5\nprint(n * 'ab')", "n + 1"]
    assert "没有这一格" in tools["runtime_notebook_run"]["handler"]({"notebook": nb_id, "cell": "nope"})["error"]
    # 给用户看过（批准卡片上）以后这一格又被改了：助手把看过的那份放在 _shown_code 里传回来，对不上就不跑
    shown = code_for({"notebook": nb_id, "cell": added})
    tools["runtime_notebook_edit"]["handler"]({"notebook": nb_id, "cell": added, "source": "n * 100"})
    out = tools["runtime_notebook_run"]["handler"]({"notebook": nb_id, "cell": added, "_shown_code": shown})
    assert "改过了" in out["error"] and "outputs" not in out
    out = tools["runtime_notebook_run"]["handler"]({"notebook": nb_id, "cell": added, "_shown_code": "n * 100"})
    assert out["outputs"] == ["500"]
    client.post("/api/runtime/settings", json={"enabled": False})
    assert "没有打开" in tools["runtime_notebooks"]["handler"]({})["error"]
