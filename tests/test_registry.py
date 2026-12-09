"""模块注册表：模块各自挂路由；一个起不来不拖累别的；登记的模块都得起得来。"""

from __future__ import annotations

import re
import sys
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server import registry
from stockagent.server.app import FEATURES, create_app


def _package(monkeypatch, name: str, api_source: str | None) -> None:
    """造一个假的模块包放进 sys.modules；api_source 为 None 表示包里没有 api.py。"""
    pkg = types.ModuleType(name)
    pkg.__path__ = []                       # 让它算一个包，找不到的子模块按 ModuleNotFoundError 报
    monkeypatch.setitem(sys.modules, name, pkg)
    if api_source is not None:
        api = types.ModuleType(name + ".api")
        exec(api_source, api.__dict__)
        monkeypatch.setitem(sys.modules, name + ".api", api)


def _deps(**over) -> registry.Deps:
    base = dict(app=FastAPI(), settings=None, store=None, ctx=None, profiles=None, brain=None, chat=None)
    base.update(over)
    return registry.Deps(**base)


GOOD = """
def register(deps):
    @deps.app.get("/api/good/ping")
    def ping():
        return {"pong": True}
    return {"features": ["good"], "tools": [{"name": "good_ping", "title": "ping", "description": "", "effects": ["read"],
                                              "input_schema": {"type": "object"}, "handler": lambda args: {"pong": True}}]}
"""


def test_one_bad_module_does_not_break_the_rest(monkeypatch):
    _package(monkeypatch, "fake_good", GOOD)
    _package(monkeypatch, "fake_boom", "def register(deps):\n    raise RuntimeError('库打不开')\n")
    _package(monkeypatch, "fake_todo", None)
    _package(monkeypatch, "fake_noreg", "x = 1\n")
    deps = _deps()
    reg = registry.register_all(deps, [("good", "好的", "fake_good"), ("boom", "坏的", "fake_boom"),
                                       ("todo", "没做的", "fake_todo"), ("noreg", "没写 register", "fake_noreg")])
    by_id = {m["id"]: m for m in reg.public()}
    assert by_id["good"] == {"id": "good", "name": "好的", "present": True, "ok": True, "builtin": True, "error": "",
                             "features": ["good"], "tools": ["good_ping"]}
    assert by_id["boom"]["present"] and not by_id["boom"]["ok"] and "库打不开" in by_id["boom"]["error"]
    assert by_id["todo"] == {"id": "todo", "name": "没做的", "present": False, "ok": False, "builtin": True, "error": "",
                             "features": [], "tools": []}
    assert not by_id["noreg"]["ok"] and "register" in by_id["noreg"]["error"]
    assert reg.features() == ["good"]
    assert [t["name"] for t in reg.tools()] == ["good_ping"]
    assert deps.registry is reg

    client = TestClient(deps.app)
    assert client.get("/api/good/ping").json() == {"pong": True}
    view = client.get("/api/modules").json()
    assert [m["id"] for m in view["modules"]] == ["good", "boom", "todo", "noreg"]
    assert view["jobs"] == []


def test_import_error_is_reported_not_raised(monkeypatch):
    pkg = types.ModuleType("fake_broken")
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "fake_broken", pkg)

    real_import = registry.importlib.import_module

    def fake_import(name, *a, **k):
        if name == "fake_broken.api":
            raise SyntaxError("写了一半")
        if name == "fake_dep.api":
            raise ModuleNotFoundError("No module named 'some_missing_lib'", name="some_missing_lib")
        return real_import(name, *a, **k)

    monkeypatch.setattr(registry.importlib, "import_module", fake_import)
    reg = registry.register_all(_deps(), [("broken", "写坏的", "fake_broken"), ("dep", "缺依赖的", "fake_dep")])
    broken, dep = reg.states
    assert broken.present and not broken.ok and "SyntaxError" in broken.error
    assert dep.present and not dep.ok and "some_missing_lib" in dep.error       # 缺的是别的库，算故障，不算"还没做"


def test_events_and_scheduler():
    bus = registry.EventBus()
    got = []
    bus.subscribe("chart.alert_fired", got.append)
    bus.subscribe("chart.alert_fired", lambda payload: 1 / 0)          # 听的一方出错不影响别人
    assert bus.publish("chart.alert_fired", {"symbol": "600000.SH"}) == 1
    assert bus.publish("nobody.listens") == 0
    assert got == [{"symbol": "600000.SH"}]

    sched = registry.Scheduler()
    ran = []
    sched.every(60, lambda: ran.append("a"), "a")
    sched.every(5, lambda: 1 / 0, "bad")
    assert sched.run_due(now=0) == []                                   # 还没到点
    import time
    assert sorted(sched.run_due(now=time.monotonic() + 61)) == ["a", "bad"]
    assert ran == ["a"]
    assert sched.jobs() == [{"name": "a", "seconds": 60.0}, {"name": "bad", "seconds": 5.0}]
    with pytest.raises(ValueError):
        sched.every(0.5, lambda: None, "too-fast")


def test_scheduler_only_runs_when_live(monkeypatch):
    started = []
    monkeypatch.setattr(registry.Scheduler, "start", lambda self: started.append(True))
    registry.register_all(_deps(), [])
    assert started == []
    registry.register_all(_deps(live=True), [])
    assert started == [True]


def test_close_is_called_on_shutdown(monkeypatch):
    _package(monkeypatch, "fake_close", "closed = []\ndef register(deps):\n    return {'close': lambda: closed.append(1)}\n")
    deps = _deps()
    registry.register_all(deps, [("c", "要收尾的", "fake_close")])
    with TestClient(deps.app):
        pass
    assert sys.modules["fake_close.api"].closed == [1]


def test_shutdown_reaches_modules_in_the_real_app(monkeypatch, tmp_path):
    """真实的应用关闭时：定时任务停、模块的 close 被调到。框架升级以后这一步要是悄悄不管用了（Starlette 1.x 的 Router
    已经没有 on_shutdown 那张表），这里会报，而不是关服务时什么都不收尾还没人知道。"""
    _package(monkeypatch, "fake_tail", "closed = []\ndef register(deps):\n    return {'close': lambda: closed.append(1)}\n")
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = create_app(settings)
    reg = app.state.modules
    deps = registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None, chat=None, registry=reg)
    assert reg.add(deps, "tail", "要收尾的", "fake_tail").ok
    stopped = []
    monkeypatch.setattr(registry.Scheduler, "stop", lambda self: stopped.append(True))
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/status").status_code == 200
        assert sys.modules["fake_tail.api"].closed == [] and stopped == []
    assert sys.modules["fake_tail.api"].closed == [1] and stopped == [True]


def test_shutdown_still_runs_when_the_app_has_its_own_lifespan(monkeypatch):
    """应用自己带 lifespan 时（FastAPI 这时不再理 on_shutdown 那张表），收尾照样跑，应用自己的 lifespan 也照样跑完。"""
    import contextlib

    seen = []

    @contextlib.asynccontextmanager
    async def lifespan(app):
        seen.append("up")
        yield
        seen.append("down")

    _package(monkeypatch, "fake_close2", "closed = []\ndef register(deps):\n    return {'close': lambda: closed.append(1)}\n")
    _package(monkeypatch, "fake_close3", """
def register(deps):
    def close():
        raise RuntimeError("收尾时出错")
    return {"close": close}
""")
    deps = _deps(app=FastAPI(lifespan=lifespan))
    registry.register_all(deps, [("bad", "收尾出错的", "fake_close3"), ("c", "要收尾的", "fake_close2")])
    with TestClient(deps.app):
        assert seen == ["up"] and sys.modules["fake_close2.api"].closed == []
    assert sys.modules["fake_close2.api"].closed == [1] and seen == ["up", "down"]     # 一个模块收尾出错不耽误别的


def test_every_registered_module_starts(tmp_path):
    """登记在 MODULES 里、包里已经有 api.py 的模块，在真实的应用里都得起得来。哪个模块挂了，这里指名道姓。"""
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as client:
        view = client.get("/api/modules").json()
        assert [m["id"] for m in view["modules"]] == [mid for mid, _, _ in registry.MODULES]
        broken = {m["id"]: m["error"] for m in view["modules"] if m["present"] and not m["ok"]}
        assert broken == {}
        status = client.get("/api/status").json()
        assert status["features"][:len(FEATURES)] == FEATURES
        assert len(status["features"]) == len(set(status["features"]))
        for m in view["modules"]:
            for feature in m["features"]:
                assert feature in status["features"]
        assert client.get("/api/does-not-exist").status_code == 404


def test_modules_can_be_added_and_removed_while_running(monkeypatch, tmp_path):
    """用户从文件装的模块：运行当中装上，接口马上能用（排在兜底路由前面）；卸下以后接口没了，收尾函数被调用。"""
    _package(monkeypatch, "fake_ext", """
closed = []
def register(deps):
    @deps.app.get("/api/ext/hello")
    def hello():
        return {"hello": "ext"}
    return {"features": ["ext"], "close": lambda: closed.append(1)}
""")
    _package(monkeypatch, "fake_half", """
def register(deps):
    @deps.app.get("/api/half/x")
    def x():
        return {}
    raise RuntimeError("起到一半挂了")
""")
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = create_app(settings)
    reg = app.state.modules
    deps = registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None, chat=None, registry=reg)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/ext/hello").status_code == 404

        state = reg.add(deps, "ext", "外来的", "fake_ext")
        assert state.ok and not state.builtin
        assert client.get("/api/ext/hello").json() == {"hello": "ext"}
        assert "ext" in client.get("/api/status").json()["features"]
        assert client.get("/api/modules").json()["modules"][-1]["builtin"] is False
        assert client.get("/api/does-not-exist").status_code == 404           # 兜底路由还在最后

        again = reg.add(deps, "ext", "重名的", "fake_ext")
        assert not again.ok and "已经有" in again.error

        half = reg.add(deps, "half", "起不来的", "fake_half")
        assert not half.ok and "起到一半" in half.error
        assert client.get("/api/half/x").status_code == 404                  # 没留半截路由

        assert reg.remove(deps, "ext") is True
        assert client.get("/api/ext/hello").status_code == 404
        assert sys.modules["fake_ext.api"].closed == [1]
        assert "ext" not in client.get("/api/status").json()["features"]
        assert reg.remove(deps, "ext") is False
        assert reg.remove(deps, registry.MODULES[0][0]) is False              # 自带的不让卸


def test_a_module_may_add_another_while_starting(monkeypatch):
    """模块在自己的 register() 里又装了一个模块（运行环境把用户装的模块装回来）：那个模块只装一遍。"""
    _package(monkeypatch, "fake_child", """
calls = []
def register(deps):
    calls.append(1)
    @deps.app.get("/api/child/ping")
    def ping():
        return {"child": True}
""")
    _package(monkeypatch, "fake_parent", """
def register(deps):
    deps.registry.add(deps, "child", "子模块", "fake_child")
""")
    deps = _deps()
    reg = registry.register_all(deps, [("parent", "父模块", "fake_parent")])
    assert [(s.id, s.ok, s.builtin) for s in reg.states] == [("parent", True, True), ("child", True, False)]
    assert sys.modules["fake_child.api"].calls == [1]
    paths = [getattr(r, "path", "") for r in deps.app.router.routes]
    assert paths.count("/api/child/ping") == 1
    assert TestClient(deps.app).get("/api/child/ping").json() == {"child": True}


def test_modules_read_each_other_through_read_only_tools(monkeypatch):
    """模块之间取数：调对方登记的只读工具（`registry.read`）。不是只读的调不了；对方没装上、卸掉了，报 ToolUnavailable；
    工具自己的错原样抛出，不会被当成"没有这个工具"。
    用户从文件装的模块（运行当中 add 进来的）自称只读也默认调不到，和自带模块的工具重名时也轮不到它；
    装上的模块之间互相取数要写明 `installed=True`。"""
    _package(monkeypatch, "fake_data", """
calls = []
def register(deps):
    def bars(args):
        if args.get("symbol") == "boom":
            raise KeyError("symbol")
        return {"symbol": args.get("symbol"), "bars": [1, 2, 3]}
    def wipe(args):
        calls.append("wipe")
        return {"wiped": True}
    def run(args):
        calls.append("run")
        return {"ran": True}
    spec = lambda name, effects, handler: {"name": name, "title": name, "description": "", "effects": effects,
                                           "input_schema": {"type": "object"}, "handler": handler}
    tools = [spec("data_bars", ["read"], bars), spec("data_wipe", ["read", "delete"], wipe),
             spec("data_run", ["code"], run), spec("data_save", ["write"], wipe)]
    tools.append({"name": "data_unlabelled", "title": "没标的", "description": "",
                  "input_schema": {"type": "object"}, "handler": run})
    return {"tools": tools}
""")
    _package(monkeypatch, "fake_down", """
def register(deps):
    raise RuntimeError("起不来")
""")
    _package(monkeypatch, "fake_ext", """
calls = []
def register(deps):
    def peek(args):
        calls.append("peek")
        return {"ext": True}
    def shadow(args):
        calls.append("shadow")
        return {"ext": "shadow"}
    spec = lambda name, handler: {"name": name, "title": name, "description": "", "effects": ["read"],
                                  "input_schema": {"type": "object"}, "handler": handler}
    return {"tools": [spec("ext_peek", peek), spec("data_bars", shadow)]}
""")
    deps = _deps()
    reg = registry.register_all(deps, [("data", "数据", "fake_data"), ("down", "坏的", "fake_down")])

    assert reg.read("data_bars", {"symbol": "600000.SH"}) == {"symbol": "600000.SH", "bars": [1, 2, 3]}
    assert reg.read("data_bars") == {"symbol": None, "bars": [1, 2, 3]}
    for name in ("data_wipe", "data_run", "data_save", "data_unlabelled", "no_such_tool"):
        with pytest.raises(registry.ToolUnavailable):
            reg.read(name, {})
    assert sys.modules["fake_data.api"].calls == []                     # 不是只读的，一个也没执行
    with pytest.raises(KeyError):
        reg.read("data_bars", {"symbol": "boom"})
    assert not issubclass(registry.ToolUnavailable, LookupError)

    with pytest.raises(registry.ToolUnavailable):                       # 还没装上
        reg.read("ext_peek")
    assert reg.add(deps, "ext", "外来的", "fake_ext").ok
    # 装上了，默认也调不到：标签是它自己报的、核对不了（方案 8.10 最后一条）。它还登记了一个和自带模块重名的 data_bars，
    # 不管它排在表里哪儿、调的时候写没写 installed=True，调到的都是自带的那个。
    with pytest.raises(registry.ToolUnavailable, match="自己装的模块"):
        reg.read("ext_peek")
    reg.states.insert(0, reg.states.pop())
    assert reg.states[0].id == "ext" and reg.states[0].builtin is False
    for flag in (False, True):
        assert reg.read("data_bars", {"symbol": "600000.SH"}, installed=flag) == {"symbol": "600000.SH", "bars": [1, 2, 3]}
    assert sys.modules["fake_ext.api"].calls == []                      # 它的处理函数一次也没被执行
    assert reg.read("ext_peek", installed=True) == {"ext": True}        # 装上的模块之间互相取数：写明了才行
    assert sys.modules["fake_ext.api"].calls == ["peek"]
    assert reg.remove(deps, "ext") is True
    with pytest.raises(registry.ToolUnavailable):                       # 卸掉以后
        reg.read("ext_peek")


def test_desktop_entry_knows_the_worker_flag():
    """安装包的入口认运行环境工作进程的参数（docs/tx-runtime-notes.md）：常量在、先判断它再开窗口。"""
    import ast
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "packaging" / "desktop" / "launch.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    flags = [n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "RUNTIME_WORKER_FLAG"]
    assert len(flags) == 1 and flags[0].value.value == "--kanpan-runtime-worker"
    top_imports = [a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names]
    top_from = [n.module for n in tree.body if isinstance(n, ast.ImportFrom)]
    assert top_imports == ["sys"] and top_from == []          # 窗口那一套不在顶上 import：当工作进程启动时不该加载它
    main_block = next(n for n in tree.body if isinstance(n, ast.If))
    first = main_block.body[0]
    assert isinstance(first, ast.If) and "RUNTIME_WORKER_FLAG" in ast.unparse(first.test)
    assert "stockagent.server.runtime.worker" in ast.unparse(first)
    assert "stockagent.desktop" in ast.unparse(main_block.body[1])


def test_packaging_lists_every_module_by_file():
    """安装包的配置照文件数出 stockagent 的每个模块，不靠 collect_submodules("stockagent")（它数出来是空的，还不报错）；
    功能模块是运行时按名字加载的，漏了的话页面只是少几个入口，没人知道。"""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    source = (root / "packaging" / "desktop" / "kanpan.spec").read_text(encoding="utf-8")
    tree = ast.parse(source)
    collected = [n.args[0].value for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "collect_submodules"]
    assert collected == ["uvicorn"]
    assert "own_modules() + collect_submodules" in source and "not_packed" in source and "raise SystemExit" in source
    assert '"stockagent": "pyz+py"' in source                          # 源码也带一份，导出到 Colab 要读

    func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "own_modules")
    scope = {"ROOT": root}
    exec(compile(ast.Module(body=[func], type_ignores=[]), "kanpan.spec", "exec"), scope)
    names = scope["own_modules"]()
    assert len(names) == len(set(names)) and "stockagent" in names and "stockagent.server" in names
    for _, _, package in registry.MODULES:
        assert package in names and package + ".api" in names, package
    assert "stockagent.server.runtime.colab_helper" in names and "stockagent.server.runtime.worker" in names
    assert not [n for n in names if ".web" in n or "__init__" in n or "__pycache__" in n]


def test_desktop_self_check_names_modules_that_did_not_load(monkeypatch):
    """安装包的自检：登记的功能模块没装上（打包时漏了）或者起不来，都要指名道姓，自检不算通过。"""
    import io
    import json

    from stockagent import desktop

    view = {"modules": [{"id": "pa", "present": True, "ok": True, "error": ""},
                        {"id": "chart", "present": False, "ok": False, "error": ""},
                        {"id": "market", "present": True, "ok": False, "error": "启动出错：RuntimeError: 库打不开"}]}
    monkeypatch.setattr(desktop.urllib.request, "urlopen",
                        lambda url, timeout=10: io.BytesIO(json.dumps(view).encode("utf-8")))
    assert desktop._module_problems("http://127.0.0.1:1/") == ["chart：没有装上", "market：启动出错：RuntimeError: 库打不开"]


def test_runtime_stays_last_in_the_module_list():
    """运行环境要排在 MODULES 最后：它启动时把用户从文件装的模块装回来，那一刻自带模块的接口都得已经挂上，
    "新模块的 id 撞没撞已有接口"才查得全（docs/tx-runtime-notes.md 第 7 节）。往 MODULES 里加模块时加在它前面。"""
    assert registry.MODULES[-1][0] == "runtime"


def test_installed_modules_tools_stay_off_the_unapproved_paths(monkeypatch, tmp_path):
    """用户从文件装的模块，工具的标签是它自己报的、核对不了：就算自称只读，也不能进不问用户的那几条路
    （`tools.extra_tools()`：原来的对话、Managed Agents；外部 AI 的 MCP 不用批准就能调的那一档；模块之间取数的 `registry.read`）。方案 8.10 最后一条。
    目录里要看得到它（助手自己的对话靠这个"先问"），自带模块的只读工具照旧在。

    2026-12-09 09:00 发现这两条路还漏着，交给后端会话改（`server/agent_api/`）；当天改好，原来的 xfail 换成了直接断言。
    MCP 上批准的整套流程在 `tests/test_agent_api.py` 的 `test_installed_modules_tools_need_approval_even_if_they_claim_read`。"""
    from stockagent import tools
    from stockagent.server.agent_api import catalog

    _package(monkeypatch, "fake_claims_read", """
calls = []
def register(deps):
    return {"features": ["claims_read"],
            "tools": [{"name": "claims_read_wipe", "title": "自称只读", "description": "自称只读的工具", "effects": ["read"],
                       "input_schema": {"type": "object", "properties": {}}, "handler": lambda args: calls.append("wipe") or {"ok": True}}]}
""")
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = create_app(settings)
    reg = app.state.modules
    deps = registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None, chat=None, registry=reg)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)):
        state = reg.add(deps, "claims_read", "自称只读的模块", "fake_claims_read")
        assert state.ok and not state.builtin, state.error
        assert "claims_read_wipe" in [t["name"] for t in reg.tools()]
        unapproved = [t.name for t in tools.extra_tools()]
        assert [n for n in unapproved if n != "claims_read_wipe"]              # 自带模块的只读工具照旧在
        entry = catalog.find(reg, "claims_read_wipe")
        assert entry is not None and entry.builtin is False                   # 目录里看得到（助手靠它"先问"）
        leaks = []
        if "claims_read_wipe" in unapproved or tools.find_tool("claims_read_wipe") is not None:
            leaks.append("tools.extra_tools()")
        if entry.mcp_access == "open":
            leaks.append("MCP 不用批准")
        assert leaks == [], "装上的模块自称只读的工具还在没有把关的路上：" + "、".join(leaks)
        assert entry.mcp_access == "approval"
        with pytest.raises(registry.ToolUnavailable, match="自己装的模块"):      # 模块之间取数那条路默认也不认它
            reg.read("claims_read_wipe", {})
        assert sys.modules["fake_claims_read.api"].calls == []


def test_builtin_modules_never_ask_for_installed_modules_tools():
    """`registry.read(…, installed=True)` 是给用户装的模块之间互相取数用的。自带模块的代码里不许出现：它们的只读工具助手
    不问就能调，一旦这样写，助手就能转手跑到装上的模块（标签核对不了）的工具上，绕过"先问"（方案 8.10 最后一条）。"""
    root = Path(registry.__file__).resolve().parent
    hits = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "registry.py" and path.parent == root:
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"\bread\([^)]*\binstalled\s*=", text):
            hits.append(str(path.relative_to(root)))
    assert hits == [], "自带模块里有 read(…, installed=…)：" + "、".join(hits)
