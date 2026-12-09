"""从文件装模块（server/runtime/modules.py，docs/tx-runtime-notes.md 第 7 节），装在真实的应用上。

示例模块在 tests/runtime_fixtures/hello_echo：后端 GET /api/hello_echo/ping（次数存在模块的数据目录里）、
一个只读工具 hello_echo_ping、一页。要别的样子（接口路径不对、依赖别的模块……）就拷一份改。
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import stat
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.registry import ToolUnavailable
from stockagent.server.runtime import modules as mod
from stockagent.server.runtime.gate import TOKEN_HEADER

FIXTURE = Path(__file__).parent / "runtime_fixtures" / "hello_echo"
CSRF = {"X-Requested-With": "stockagent"}
ORIGIN = "http://localhost:8000"


@contextlib.contextmanager
def open_app(data_dir: Path, *, enable: bool = True, address: str = "127.0.0.1"):
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=data_dir, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    with TestClient(create_app(settings), base_url=ORIGIN, client=(address, 50000), headers=CSRF) as c:
        if address == "127.0.0.1":
            tok = c.get("/api/runtime/token").json()["token"]
            c.headers.update({"Origin": ORIGIN, TOKEN_HEADER: tok})
            if enable:
                assert c.post("/api/runtime/settings", json={"enabled": True}).json()["enabled"] is True
        yield c


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    with open_app(tmp_path / "data") as c:
        yield c


def data_dir(client) -> Path:
    return Path(client.app.state.settings.data_dir)


def variant(tmp_path: Path, name: str, *, manifest: dict | None = None, api: tuple[str, str] | None = None,
            drop: tuple[str, ...] = ()) -> Path:
    """拷一份示例模块改一改：manifest 里的字段覆盖、api.py 里换一段字、删掉几个文件。"""
    dest = tmp_path / "variants" / name
    shutil.copytree(FIXTURE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    if manifest:
        f = dest / mod.MANIFEST_NAME
        data = json.loads(f.read_text(encoding="utf-8"))
        data.update(manifest)
        f.write_text(json.dumps({k: v for k, v in data.items() if v is not None}, ensure_ascii=False), encoding="utf-8")
    if api:
        f = dest / "backend" / "api.py"
        text = f.read_text(encoding="utf-8")
        assert api[0] in text
        f.write_text(text.replace(api[0], api[1]), encoding="utf-8")
    for rel in drop:
        (dest / rel).unlink()
    return dest


def zip_bytes(folder: Path | None = None, *, prefix: str = "", extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if folder is not None:
            for f in sorted(folder.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    zf.write(f, prefix + f.relative_to(folder).as_posix())
        for name, data in (extra or {}).items():
            if isinstance(name, zipfile.ZipInfo):
                zf.writestr(name, data)
            else:
                zf.writestr(name, data)
    return buf.getvalue()


def install_zip(client, data: bytes, *, replace: bool = False):
    return client.post("/api/runtime/modules/install", params={"replace": replace} if replace else None, content=data,
                       headers={"Content-Type": "application/zip"})


def install_path(client, path: Path, *, replace: bool = False):
    return client.post("/api/runtime/modules/install-path", json={"path": str(path), "replace": replace})


def row(client, mid: str = "hello_echo") -> dict:
    return next(m for m in client.get("/api/runtime/modules").json()["modules"] if m["id"] == mid)


def code_root(client) -> Path:
    return data_dir(client) / "runtime" / "modules"


def leftovers(client) -> list[str]:
    root = code_root(client)
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


# ------------------------------------------------------------------ 装上 ----
def test_install_from_folder_mounts_routes_tool_and_page(client):
    resp = install_path(client, FIXTURE)
    assert resp.status_code == 200, resp.text
    m = resp.json()["module"]
    assert (m["name"], m["version"], m["enabled"], m["up"], m["error"]) == ("示例模块", "1.0.0", True, True, "")
    assert m["page"] == {"root": "web", "entry": "page.js", "css": ["page.css"], "label": "示例", "icon": "module"}
    assert m["tools"] == ["hello_echo_ping"] and m["backend"] is True

    assert client.get("/api/hello_echo/ping", params={"text": "hi"}).json() == {"echo": "hi", "count": 1, "module": "hello_echo"}
    assert client.get("/api/hello_echo/ping").json()["count"] == 2
    reg = client.app.state.modules
    assert reg.read("hello_echo_ping", {"text": "x"}, installed=True) == {"echo": "x"}       # 别的装上的模块写明了调得到
    with pytest.raises(ToolUnavailable, match="自己装的模块"):                               # 自带模块默认调不到（方案 8.10）
        reg.read("hello_echo_ping", {"text": "x"})
    assert "hello_echo" in client.get("/api/status").json()["features"]
    listed = {x["id"]: x for x in client.get("/api/modules").json()["modules"]}
    assert listed["hello_echo"]["ok"] and not listed["hello_echo"]["builtin"]
    assert json.loads((data_dir(client) / "modules" / "hello_echo" / "count.json").read_text()) == {"count": 2}
    assert client.get("/api/runtime/status").json()["modules"] == {"installed": 1, "up": 1}
    tools = {t["name"]: t for t in client.app.state.modules.tools()}
    assert tools["runtime_modules"]["effects"] == ["read"]
    assert tools["runtime_modules"]["handler"]({})["modules"][0]["up"] is True


def test_page_files_are_served_from_the_page_folder_only(client):
    m = install_path(client, FIXTURE).json()["module"]
    base = f"/api/runtime/modules/hello_echo/files/{m['stamp']}/"
    js = client.get(base + "page.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert "export default class HelloEchoPage" in js.text
    assert client.get(base + "page.css").headers["content-type"].startswith("text/css")
    for bad in ("../kanpan.module.json", "..%2Fkanpan.module.json", "../backend/api.py", "nope.js"):
        assert client.get(base + bad).status_code == 404, bad
    assert client.get("/api/runtime/modules/hello_echo/files/0123abcd/page.js").status_code == 404   # 旧地址
    # <script type=module> 带不了口令：页面文件不要口令，别的门槛照旧
    assert client.get(base + "page.js", headers={TOKEN_HEADER: ""}).status_code == 200
    evil = client.get(base + "page.js", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403 and evil.json()["code"] == "origin"


def test_install_from_zip_with_a_wrapper_folder_and_finder_junk(client):
    data = zip_bytes(FIXTURE, prefix="hello_echo-main/", extra={
        "__MACOSX/hello_echo-main/._kanpan.module.json": b"\x00\x05\x16\x07",
        "hello_echo-main/.DS_Store": b"junk",
        "hello_echo-main/backend/__pycache__/api.cpython-313.pyc": b"stale",
    })
    resp = install_zip(client, data)
    assert resp.status_code == 200, resp.text
    assert resp.json()["module"]["up"] is True
    installed = code_root(client) / "hello_echo"
    assert (installed / mod.MANIFEST_NAME).is_file() and not (installed / ".DS_Store").exists()
    assert leftovers(client) == ["hello_echo"]                     # 解压用的临时文件夹收拾掉了
    assert client.get("/api/hello_echo/ping").json()["echo"] == "你好"


def _symlink_entry() -> zipfile.ZipInfo:
    info = zipfile.ZipInfo("hello_echo/web/link.js")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info


def _locked_zip() -> bytes:
    """有一条标着"加了密码"的 ZIP（zipfile 写不出加密的，照格式把中央目录里那一条的标志位改了）。"""
    data = bytearray(zip_bytes(FIXTURE, prefix="hello_echo/", extra={"hello_echo/web/locked.js": b"x"}))
    at = 0
    while (at := data.find(b"PK\x01\x02", at)) >= 0:
        size = int.from_bytes(data[at + 28:at + 30], "little")
        if bytes(data[at + 46:at + 46 + size]) == b"hello_echo/web/locked.js":
            data[at + 8] |= 0x1
        at += 4
    return bytes(data)


def _corrupt(data: bytes) -> bytes:
    at = data.index(b"export default class")                      # 不压缩的那一条里改一个字节：CRC 对不上
    return data[:at] + b"X" + data[at + 1:]


def _stored_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for f in sorted(FIXTURE.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                zf.write(f, "hello_echo/" + f.relative_to(FIXTURE).as_posix())
    return buf.getvalue()


BAD_ZIPS = [
    ("绝对路径", lambda: zip_bytes(FIXTURE, extra={"/etc/evil.txt": b"x"}), "不收绝对路径"),
    ("..", lambda: zip_bytes(FIXTURE, extra={"web/../../evil.txt": b"x"}), "不能有 .."),
    ("反斜杠的 ..", lambda: zip_bytes(FIXTURE, extra={"web\\..\\..\\evil.txt": b"x"}), "不能有 .."),
    ("盘符", lambda: zip_bytes(FIXTURE, extra={"C:/evil.txt": b"x"}), "不收绝对路径"),
    ("Windows 存不了的名字", lambda: zip_bytes(FIXTURE, extra={"web/con.js": b"x"}), "Windows 上存不了"),
    ("符号链接", lambda: zip_bytes(FIXTURE, prefix="hello_echo/", extra={_symlink_entry(): b"/etc/passwd"}), "不收符号链接"),
    ("加了密码", _locked_zip, "加了密码"),
    ("只差大小写", lambda: zip_bytes(FIXTURE, extra={"web/PAGE.js": b"x"}), "重名"),
    ("既是文件又是文件夹", lambda: zip_bytes(FIXTURE, extra={"web/page.js/x.js": b"x"}), "既是文件又是文件夹"),
    ("不是 ZIP", lambda: b"hello, this is not a zip", "不是 ZIP"),
    ("CRC 对不上", lambda: _corrupt(_stored_zip()), "压缩包坏了"),
    ("没有清单", lambda: zip_bytes(FIXTURE / "web"), "没找到 kanpan.module.json"),
]


@pytest.mark.parametrize("why,make,expect", BAD_ZIPS, ids=[b[0] for b in BAD_ZIPS])
def test_bad_zips_are_refused_and_nothing_is_left(client, why, make, expect):
    resp = install_zip(client, make())
    assert resp.status_code == 409, resp.text
    assert expect in resp.json()["error"], resp.json()["error"]
    assert leftovers(client) == [] and client.get("/api/runtime/modules").json()["modules"] == []
    assert client.get("/api/hello_echo/ping").status_code == 404


def test_size_and_count_limits(client, monkeypatch):
    monkeypatch.setattr(mod, "MAX_FILES", 3)
    resp = install_zip(client, zip_bytes(FIXTURE))
    assert resp.status_code == 409 and "文件太多" in resp.json()["error"]
    monkeypatch.setattr(mod, "MAX_FILES", 2000)
    monkeypatch.setattr(mod, "MAX_TOTAL", 1000)                    # 示例模块解出来有好几 KB
    resp = install_zip(client, zip_bytes(FIXTURE))
    assert resp.status_code == 409 and "模块最多" in resp.json()["error"]
    resp = install_path(client, FIXTURE)                           # 文件夹也一样数
    assert resp.status_code == 409 and "模块最多" in resp.json()["error"]
    assert leftovers(client) == []


def test_folder_with_a_symlink_is_refused(client, tmp_path):
    src = variant(tmp_path, "linked")
    (src / "web" / "link.js").symlink_to(src / "web" / "page.js")
    resp = install_path(client, src)
    assert resp.status_code == 409 and "不收符号链接" in resp.json()["error"]
    assert leftovers(client) == []


MANIFEST_PROBLEMS = [
    ("格式版本", {"manifest": 2}, "清单格式的版本（manifest）要写 1，现在是 2"),
    ("id 的写法", {"id": "Hello-Echo"}, "清单里的 id 要是小写字母开头、只有小写字母、数字和下划线的 2~40 个字符（现在是「Hello-Echo」）"),
    ("自带模块的 id", {"id": "chart"}, "是软件自带的模块"),
    ("撞了已有的接口", {"id": "status"}, "撞了"),
    ("版本号", {"version": "v1"}, "version 要写成 1.2.3 这样（现在是「v1」）"),
    ("没写版本号", {"version": None}, "version 要写成 1.2.3 这样（现在没写）"),
    ("图标名", {"page": {"entry": "web/page.js", "icon": 7}}, "page.icon 要是图标名（小写字母、数字、连字符），现在是 7"),
    ("名字太长", {"name": "名" * 41}, "name 要 1~40 个字"),
    ("依赖写了自己", {"requires": ["hello_echo"]}, "写了它自己"),
    ("后端缺文件", {"backend": "web"}, "没有 __init__.py"),
    ("后端不是包名", {"backend": "back-end"}, "Python 的包名"),
    ("页面入口找不到", {"page": {"entry": "web/nope.js"}}, "页面入口「web/nope.js」在模块里找不到"),
    ("样式在页面文件夹外面", {"page": {"entry": "web/page.js", "css": ["kanpan.module.json"]}}, "要是 .css 文件"),
    ("什么也不做", {"backend": None, "page": None}, "至少要有一样"),
]


@pytest.mark.parametrize("why,change,expect", MANIFEST_PROBLEMS, ids=[m[0] for m in MANIFEST_PROBLEMS])
def test_manifest_problems_are_explained(client, tmp_path, why, change, expect):
    resp = install_path(client, variant(tmp_path, "bad", manifest=change))
    assert resp.status_code == 409, resp.text
    assert expect in resp.json()["error"], resp.json()["error"]
    assert leftovers(client) == []


def test_css_outside_the_page_folder_is_refused(client, tmp_path):
    src = variant(tmp_path, "css", manifest={"page": {"entry": "web/page.js", "css": ["other.css"]}})
    (src / "other.css").write_text("body{}", encoding="utf-8")
    resp = install_path(client, src)
    assert resp.status_code == 409 and "和入口在同一个文件夹" in resp.json()["error"]


# ------------------------------------------------------- 挂上以后的核对 ----
def test_routes_outside_its_prefix_are_taken_down(client, tmp_path):
    src = variant(tmp_path, "wild", api=('@deps.app.get("/api/hello_echo/ping")', '@deps.app.get("/api/elsewhere/ping")'))
    m = install_path(client, src).json()["module"]
    assert m["up"] is False and "接口路径要以 /api/hello_echo/ 开头" in m["error"]
    assert client.get("/api/elsewhere/ping").status_code == 404
    assert "hello_echo_ping" not in {t["name"] for t in client.app.state.modules.tools()}


def test_tool_names_must_carry_the_module_id(client, tmp_path):
    src = variant(tmp_path, "tool", api=('"name": "hello_echo_ping"', '"name": "ping"'))
    m = install_path(client, src).json()["module"]
    assert m["up"] is False and "工具名要以 hello_echo_ 开头" in m["error"]
    assert client.get("/api/hello_echo/ping").status_code == 404


def test_a_backend_that_fails_to_import_is_reported(client, tmp_path):
    src = variant(tmp_path, "broken", api=("GREETING = \"你好\"", "import kanpan_no_such_dependency\nGREETING = \"你好\""))
    m = install_path(client, src).json()["module"]
    assert m["up"] is False and "缺少依赖：kanpan_no_such_dependency" in m["error"]
    assert client.get("/api/status").status_code == 200                 # 别的照常
    # 外壳（齿轮上的点、设置页的「需要处理」）读 /api/modules，只算 present 为真、ok 为假的
    listed = {x["id"]: x for x in client.get("/api/modules").json()["modules"]}
    assert (listed["hello_echo"]["present"], listed["hello_echo"]["ok"]) == (True, False)


def test_a_backend_deleted_after_install_is_explained_in_the_list(client):
    """装好以后后端的文件被删了：重新加载时清单检查先拦下，不进注册表（/api/modules 里没有它），原因在模块列表里——
    GET /api/runtime/modules 不设门槛，开着（enabled）却没起来（up 为假）的就是要处理的。"""
    install_path(client, FIXTURE)
    (code_root(client) / "hello_echo" / "backend" / "api.py").unlink()
    m = client.post("/api/runtime/modules/hello_echo/reload").json()["module"]
    assert (m["enabled"], m["up"]) == (True, False) and "没有 api.py" in m["error"]
    assert "hello_echo" not in {x["id"] for x in client.get("/api/modules").json()["modules"]}
    plain = client.get("/api/runtime/modules", headers={"Origin": "", "X-Runtime-Token": ""})
    assert plain.status_code == 200 and plain.json()["on"] is True
    assert {x["id"]: x["error"] for x in plain.json()["modules"]}["hello_echo"] == m["error"]


# ------------------------------------------------- 启用、停用、重新加载 ----
def test_disable_enable_reload(client):
    m = install_path(client, FIXTURE).json()["module"]
    data = data_dir(client) / "modules" / "hello_echo"
    assert client.get("/api/hello_echo/ping").status_code == 200

    off = client.post("/api/runtime/modules/hello_echo/disable").json()["module"]
    assert (off["enabled"], off["up"]) == (False, False)
    assert client.get("/api/hello_echo/ping").status_code == 404
    assert (data / "closed.txt").read_text() == "closed"                # 调到了它的 close
    assert "hello_echo_ping" not in {t["name"] for t in client.app.state.modules.tools()}
    assert client.get(f"/api/runtime/modules/hello_echo/files/{m['stamp']}/page.js").status_code == 404
    again = client.post("/api/runtime/modules/hello_echo/reload")
    assert again.status_code == 409 and "启用它就是重新加载" in again.json()["error"]

    on = client.post("/api/runtime/modules/hello_echo/enable").json()["module"]
    assert on["up"] is True and client.get("/api/hello_echo/ping").json()["echo"] == "你好"

    # 在装好的文件夹里改代码，重新加载就换上新的；页面的地址也换了
    api = code_root(client) / "hello_echo" / "backend" / "api.py"
    api.write_text(api.read_text(encoding="utf-8").replace('GREETING = "你好"', 'GREETING = "改过了"'), encoding="utf-8")
    re = client.post("/api/runtime/modules/hello_echo/reload").json()["module"]
    assert re["up"] is True and re["stamp"] != on["stamp"]
    assert client.get("/api/hello_echo/ping").json()["echo"] == "改过了"
    assert client.get(f"/api/runtime/modules/hello_echo/files/{on['stamp']}/page.js").status_code == 404
    assert client.get(f"/api/runtime/modules/hello_echo/files/{re['stamp']}/page.js").status_code == 200
    assert sum(1 for r in client.app.router.routes if getattr(r, "path", "") == "/api/hello_echo/ping") == 1


def test_scheduled_jobs_and_event_handlers_stop_with_the_module(client, tmp_path):
    src = variant(tmp_path, "ticker", api=("    def close() -> None:", '''    def tick() -> None:
        hits = data / "ticks.txt"
        hits.write_text(str(int(hits.read_text()) + 1 if hits.exists() else 1))

    deps.scheduler.every(5, tick, "数一下")
    deps.events.subscribe("hello_echo.poke", lambda payload: tick())

    def close() -> None:'''))
    install_path(client, src)
    real = client.app.state.runtime.modules.deps                      # 注册表给的那一份（没包过的）
    ticks = data_dir(client) / "modules" / "hello_echo" / "ticks.txt"
    assert any(j["name"] == "hello_echo：数一下" for j in client.get("/api/modules").json()["jobs"])

    def run_jobs():                                                    # 只跑它登记的（别的模块的定时任务会去取行情）
        for job in [j for j in real.scheduler._jobs if j.name == "hello_echo：数一下"]:
            job.fn()

    run_jobs()
    real.events.publish("hello_echo.poke", {})
    assert ticks.read_text() == "2"
    client.post("/api/runtime/modules/hello_echo/reload")              # 重新加载：旧的那份不再算数，新的照常
    run_jobs()
    real.events.publish("hello_echo.poke", {})
    assert ticks.read_text() == "4"
    client.post("/api/runtime/modules/hello_echo/disable")
    run_jobs()
    real.events.publish("hello_echo.poke", {})
    assert ticks.read_text() == "4"


# ------------------------------------------------------------------ 依赖 ----
def needs_echo(tmp_path: Path) -> Path:
    """只有页面、依赖示例模块的一个模块。"""
    return variant(tmp_path, "needs_echo", manifest={"id": "needs_echo", "name": "要示例的模块", "backend": None,
                                                      "requires": ["hello_echo", "runtime"]})


def test_requires_wait_for_their_dependency_and_protect_it(client, tmp_path):
    first = install_path(client, needs_echo(tmp_path)).json()["module"]
    assert first["up"] is False and "要先启用「hello_echo」" in first["error"]
    install_path(client, FIXTURE)
    assert row(client, "needs_echo")["up"] is True                      # 装上依赖以后，等着它的跟着挂上
    assert row(client, "hello_echo")["required_by"] == [{"id": "needs_echo", "name": "要示例的模块", "up": True}]

    for call in (lambda: client.post("/api/runtime/modules/hello_echo/disable"),
                 lambda: client.delete("/api/runtime/modules/hello_echo")):
        resp = call()
        assert resp.status_code == 409 and "「要示例的模块」用到它，先停用它" in resp.json()["error"]
    assert client.get("/api/hello_echo/ping").status_code == 200

    client.post("/api/runtime/modules/needs_echo/disable")
    assert client.post("/api/runtime/modules/hello_echo/disable").status_code == 200
    resp = client.post("/api/runtime/modules/needs_echo/enable")
    assert resp.status_code == 409 and "要先启用「示例模块」" in resp.json()["error"]


def test_dependency_cycles_are_refused(client, tmp_path):
    a = variant(tmp_path, "a", manifest={"id": "mod_a", "backend": None, "requires": ["mod_b"]})
    b = variant(tmp_path, "b", manifest={"id": "mod_b", "backend": None, "requires": ["mod_a"]})
    assert install_path(client, a).status_code == 200
    resp = install_path(client, b)
    assert resp.status_code == 409 and "依赖绕成了圈：mod_b → mod_a → mod_b" in resp.json()["error"]


# ------------------------------------------------- 卸载、换版本、重启 ----
def test_uninstall_keeps_the_data(client):
    install_path(client, FIXTURE)
    client.get("/api/hello_echo/ping")
    client.get("/api/hello_echo/ping")
    gone = client.delete("/api/runtime/modules/hello_echo").json()["removed"]
    assert gone["name"] == "示例模块" and gone["data_dir"].endswith(str(Path("modules") / "hello_echo"))
    assert client.get("/api/hello_echo/ping").status_code == 404
    assert leftovers(client) == [] and client.get("/api/runtime/modules").json()["modules"] == []
    assert json.loads((data_dir(client) / "modules" / "hello_echo" / "count.json").read_text()) == {"count": 2}
    install_path(client, FIXTURE)
    assert client.get("/api/hello_echo/ping").json()["count"] == 3     # 数据还在，接着数


def test_replacing_needs_consent_and_keeps_the_data(client, tmp_path):
    install_path(client, FIXTURE)
    client.get("/api/hello_echo/ping")
    newer = variant(tmp_path, "newer", manifest={"version": "1.1.0"}, api=('GREETING = "你好"', 'GREETING = "新版"'))
    resp = install_zip(client, zip_bytes(newer, prefix="hello_echo/"))
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "exists" and body["installed"]["version"] == "1.0.0" and body["incoming"]["version"] == "1.1.0"
    assert body["error"].startswith("已经装了「示例模块」1.0.0，这一份是 1.1.0。") and leftovers(client) == ["hello_echo"]
    same = install_path(client, FIXTURE).json()                 # 同一个版本再装一次：说"也是"
    assert same["code"] == "exists" and same["error"].startswith("已经装了「示例模块」1.0.0，这一份也是 1.0.0。")
    m = install_zip(client, zip_bytes(newer, prefix="hello_echo/"), replace=True).json()["module"]
    assert (m["version"], m["up"]) == ("1.1.0", True)
    assert client.get("/api/hello_echo/ping").json() == {"echo": "新版", "count": 2, "module": "hello_echo"}
    assert leftovers(client) == ["hello_echo"]


def test_enabled_modules_come_back_after_a_restart_in_dependency_order(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    data = tmp_path / "data"
    with open_app(data) as c:
        install_path(c, needs_echo(tmp_path))
        install_path(c, FIXTURE)
        off = variant(tmp_path, "parked", manifest={"id": "parked", "backend": None})
        install_path(c, off)
        c.post("/api/runtime/modules/parked/disable")
        c.get("/api/hello_echo/ping")
    with open_app(data, enable=False) as c:                     # 开关留着（打开的），重启以后自动装回来
        ups = {m["id"]: m["up"] for m in c.get("/api/runtime/modules").json()["modules"]}
        assert ups == {"needs_echo": True, "hello_echo": True, "parked": False}
        assert c.get("/api/hello_echo/ping").json()["count"] == 2
        order = [s.id for s in c.app.state.modules.states if not s.builtin]
        assert order == ["hello_echo"]                          # 只有带后端的进注册表


def test_the_runtime_switch_takes_modules_down_and_brings_them_back(client):
    install_path(client, FIXTURE)
    client.post("/api/runtime/settings", json={"enabled": False})
    assert client.get("/api/hello_echo/ping").status_code == 404
    m = client.get("/api/runtime/modules").json()
    assert m["on"] is False and (m["modules"][0]["enabled"], m["modules"][0]["up"]) == (True, False)
    assert client.get(f"/api/runtime/modules/hello_echo/files/{m['modules'][0]['stamp']}/page.js").status_code == 403
    client.post("/api/runtime/settings", json={"enabled": True})
    assert client.get("/api/hello_echo/ping").status_code == 200


def test_module_routes_need_the_full_gate(client, tmp_path):
    resp = client.post("/api/runtime/modules/install-path", json={"path": str(FIXTURE)}, headers={TOKEN_HEADER: ""})
    assert resp.status_code == 403 and resp.json()["code"] == "token"
    resp = client.post("/api/runtime/modules/install-path", json={"path": str(FIXTURE)},
                       headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403 and resp.json()["code"] == "origin"
    # 别的设备（设了口令、登录了）：列表看得到，装不了（没在这台电脑上允许）
    remote_dir = tmp_path / "remote"
    (remote_dir / "runtime").mkdir(parents=True)
    (remote_dir / "runtime" / "settings.json").write_text(json.dumps({"enabled": True, "allow_remote": False}))
    settings = Settings(host="0.0.0.0", port=8000, app_password="pw-123456", data_dir=remote_dir, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    with TestClient(create_app(settings), base_url="http://192.168.1.2:8000", client=("192.168.1.23", 50000),
                    headers=CSRF) as remote:
        assert remote.post("/api/login", json={"password": "pw-123456"}).status_code == 200
        assert remote.get("/api/runtime/modules").status_code == 200
        resp = remote.post("/api/runtime/modules/install-path", json={"path": str(FIXTURE)},
                           headers={"Origin": "http://192.168.1.2:8000"})
        assert resp.status_code == 403 and resp.json()["code"] == "remote"
    assert client.get("/api/runtime/modules").json()["modules"] == []
    relative = client.post("/api/runtime/modules/install-path", json={"path": "tests/runtime_fixtures/hello_echo"})
    assert relative.status_code == 409 and "完整的路径" in relative.json()["error"]


# ------------------------------------------------------------ 只查路径 ----
@pytest.mark.parametrize("raw,ok", [
    ("web/page.js", "web/page.js"), ("./web//page.js", "web/page.js"), ("web\\page.js", "web/page.js"),
    ("../x", None), ("/x", None), ("\\\\server\\share\\x", None), ("C:x", None), ("web/a:b.js", None),
    ("web/aux.txt", None), ("web/x. ", None), ("web/\x01.js", None), ("", None), ("a" * 400, None),
])
def test_clean_path(raw, ok):
    if ok is None:
        with pytest.raises(mod.RuntimeProblem):
            mod.clean_path(raw)
    else:
        assert mod.clean_path(raw) == ok
