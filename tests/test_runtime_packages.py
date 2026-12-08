"""装包（server/runtime/packages.py，docs/tx-runtime-notes.md 第 6 节）。

测试里**不真装、不联网**：建环境和 pip 都换成替身（FakePip：照 pip 的样子写 dist-info、打印输出）。读 pip 输出的函数拿
tests/runtime_fixtures/pip_output/ 里录下的真实输出核对（怎么录的见那里的 README）。真的 run_command 只拿来跑
`python -c` 这种不联网的小命令。真的 venv + pip 走过一遍（自己造的 wheel、断开索引），记在 docs/tx-runtime-notes.md 第 11 节。
"""

from __future__ import annotations

import re
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.runtime import packages as packages_mod
from stockagent.server.runtime.gate import TOKEN_HEADER
from stockagent.server.runtime.packages import (FROZEN, Packages, bundled, canonical, conflict_lines, explain_failure,
                                                installed_from_output, parse_specs, pip_env, run_command,
                                                satisfied_from_output)
from stockagent.server.runtime.process import RuntimeProblem
from stockagent.server.runtime.service import RuntimeService

OUT = Path(__file__).parent / "runtime_fixtures" / "pip_output"
CSRF = {"X-Requested-With": "stockagent"}


def sample(name: str) -> list[str]:
    return (OUT / name).read_text(encoding="utf-8").splitlines()


# ------------------------------------------------------------------ 替身 ----

class FakePip:
    """建环境：写 pyvenv.cfg、解释器（空文件）、site-packages 和 venv 自带的 pip。
    pip install：软件自带的说"已经有了"，别的写 dist-info 和一个能 import 的包；pip uninstall：删掉。不联网、不真装。"""

    def __init__(self, *, fail: list[str] | None = None, block: bool = False, version: str | None = None) -> None:
        self.calls: list[dict] = []
        self.fail = fail
        self.block = block
        self.version = version or "%d.%d.%d" % sys.version_info[:3]
        self.started = threading.Event()

    def __call__(self, cmd, env, on_line, cancel, *, cwd=None):
        cmd = [str(c) for c in cmd]
        self.calls.append({"cmd": cmd, "env": dict(env), "cwd": cwd})
        if cmd[1:3] == ["-m", "venv"]:
            env_dir = Path(cmd[3])
            pk = Packages(env_dir.parent)
            pk.site_dir().mkdir(parents=True)
            pk.env_python.parent.mkdir(parents=True, exist_ok=True)
            pk.env_python.write_text("")
            (env_dir / "pyvenv.cfg").write_text(f"home = /usr/bin\nversion = {self.version}\n")
            _dist(pk.site_dir(), "pip", "26.3")
            return 0
        site = _site_of(cmd[0])
        args = cmd[cmd.index("--") + 1:]
        self.started.set()
        if self.block:
            on_line("Collecting " + args[0])
            cancel.wait(10)
            return -15
        if self.fail is not None:
            for line in self.fail:
                on_line(line)
            return 1
        own = bundled()
        if cmd[3] == "install":
            done = []
            for spec in args:
                name = re.match(r"[A-Za-z0-9._-]+", spec).group(0)
                if canonical(name) in own:
                    on_line(f"Requirement already satisfied: {name} in /app/site-packages ({own[canonical(name)]['version']})")
                    continue
                m = re.search(r"==([A-Za-z0-9.]+)", spec)
                version = m.group(1) if m else "1.0"
                _dist(site, name, version, package=True)
                done.append(f"{name}-{version}")
            if done:
                on_line("Installing collected packages: " + ", ".join(d.rsplit("-", 1)[0] for d in done))
                on_line("Successfully installed " + " ".join(done))
            return 0
        for name in args:
            for info in site.glob("*.dist-info"):
                meta = (info / "METADATA").read_text(encoding="utf-8")
                real = re.search(r"^Name: (.+)$", meta, re.M).group(1)       # pip 报的是包自己的名字
                if canonical(real) == canonical(name):
                    version = re.search(r"^Version: (.+)$", meta, re.M).group(1)
                    for path in info.iterdir():
                        path.unlink()
                    info.rmdir()
                    pkg = site / real.replace("-", "_")
                    if pkg.is_dir():
                        for path in pkg.iterdir():
                            path.unlink()
                        pkg.rmdir()
                    on_line(f"Found existing installation: {real} {version}")
                    on_line(f"  Successfully uninstalled {real}-{version}")
        return 0


def _site_of(python: str) -> Path:
    env_dir = Path(python).parent.parent              # <runtime>/pyenv/bin/python 或 …/pyenv/Scripts/python.exe
    return Packages(env_dir.parent).site_dir()


def _dist(site: Path, name: str, version: str, *, package: bool = False) -> None:
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nSummary: 测试用的 {name}\n",
                                   encoding="utf-8")
    if package:
        pkg = site / name.replace("-", "_")
        pkg.mkdir(exist_ok=True)
        (pkg / "__init__.py").write_text(f"VALUE = 42\nNAME = {name!r}\n", encoding="utf-8")


def make(tmp_path, fake: FakePip | None = None, **kw) -> tuple[Packages, FakePip]:
    fake = fake or FakePip()
    pk = Packages(tmp_path / "runtime", runner=fake, python=sys.executable, **kw)
    return pk, fake


def finish(pk: Packages) -> dict:
    assert pk.wait(10)
    return pk.state()["job"]


# ------------------------------------------------------------------ 写法 ----

def test_only_names_with_optional_versions_are_accepted():
    assert parse_specs("polars  numpy>=1.2,<3 scikit-learn[all]==1.5") == [
        ("polars", "polars"), ("numpy", "numpy>=1.2,<3"), ("scikit-learn", "scikit-learn[all]==1.5")]
    assert parse_specs(["Pandas_TA==0.3.14b0"]) == [("pandas-ta", "Pandas_TA==0.3.14b0")]
    bad = ["-r requirements.txt", "--index-url=http://evil", "-e .", "git+https://github.com/x/y", "https://x/y.whl",
           "./local", "../x", "/abs/path", "C:\\x", "x @ https://evil/x.whl", "x;python_version<'3'", "x==1.0;os_name=='nt'",
           "x y z==", "名字", "x[", "a==1 b", "x==1.0 --pre"]
    for spec in bad:
        with pytest.raises(RuntimeProblem):
            parse_specs([spec])
    with pytest.raises(RuntimeProblem, match="写了两遍"):
        parse_specs(["Pandas", "pandas"])
    with pytest.raises(RuntimeProblem, match="写了两遍"):
        parse_specs(["ta_lib", "ta-lib"])
    with pytest.raises(RuntimeProblem, match="一次最多"):
        parse_specs([f"p{i}" for i in range(21)])
    with pytest.raises(RuntimeProblem, match="没写要装的包"):
        parse_specs(["  "])
    with pytest.raises(RuntimeProblem, match="卸载只写名字"):
        parse_specs(["polars==1.0"], names_only=True)


def test_reading_real_pip_output():
    assert installed_from_output(sample("installed.txt")) == [("kanpan_demo_a", "1.0")]
    assert satisfied_from_output(sample("satisfied.txt")) == ["numpy"]
    assert conflict_lines(sample("conflict_depends.txt")) == ["kanpan-demo-b 1.0 depends on numpy<1",
                                                              "The user requested (constraint) numpy==2.5.5"]
    why = explain_failure(sample("conflict_depends.txt"), ["kanpan_demo_b"])
    assert "「kanpan-demo-b 1.0」要 numpy<1，可软件自带的是 numpy 2.5.5" in why and "不能换版本" in why
    assert "这个包现在装不进软件" in why                 # 没写版本：pip 已经试过找得到的版本
    why = explain_failure(sample("conflict_depends.txt"), ["kanpan_demo_b==1.0"])
    assert "去掉你写的版本号" in why
    why = explain_failure(sample("conflict_user.txt"), ["numpy==1.0"])
    assert "你要的是 numpy==1.0，可软件自带的是 numpy 2.5.5" in why and "用自带的那个就行" in why
    assert explain_failure(sample("not_found.txt")).startswith("找不到「kanpan_no_such_pkg」：名字写对了吗？")
    net = explain_failure(sample("network.txt"))
    assert net.startswith("连不上下载 Python 包的服务器") and "kanpan_demo_c" in net
    # 照 pip 的写法手写的（真的要联网取构建依赖，没录）
    build = ["  error: subprocess-exited-with-error", "  × Building wheel for ta-lib (pyproject.toml) did not run successfully.",
             "ERROR: Failed building wheel for ta-lib", "Failed to build ta-lib"]
    assert explain_failure(build).startswith("「ta-lib」要在这台电脑上编译")
    plain = ["Collecting x", "ERROR: Something odd happened"]
    assert explain_failure(plain) == "pip 报错：Something odd happened"
    conflict = ["The conflict is caused by:", "    a 1.0 depends on b<2", "    c 1.0 depends on b>=2", ""]
    assert explain_failure(conflict) == "装不上，这几个包要的版本互相冲突：「a 1.0」要 b<2；「c 1.0」要 b>=2。"


def test_pip_gets_no_secrets_and_no_python_overrides(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MY_SERVICE_TOKEN", "DB_PASSWORD", "PYTHONPATH", "PIP_TARGET"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("PIP_INDEX_URL", "https://mirror.example/simple")
    env = pip_env()
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MY_SERVICE_TOKEN", "DB_PASSWORD", "PYTHONPATH", "PIP_TARGET"):
        assert name not in env
    assert env["PIP_INDEX_URL"] == "https://mirror.example/simple"           # 用户自己配的镜像照用
    assert env["PIP_USER"] == "0" and env["PYTHONUTF8"] == "1"


# ------------------------------------------------------------------ 装、卸 ----

def test_first_install_builds_the_env_and_pins_what_the_app_ships(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-FAKE")
    changed = []
    pk, fake = make(tmp_path, on_change=lambda: changed.append(1))
    assert pk.site_dirs() == [] and pk.env_state()["exists"] is False
    pk.install(["polars==1.2", "numpy"])
    job = finish(pk)
    assert job["state"] == "ok", job
    assert job["result"]["installed"] == [{"name": "polars", "version": "1.2"}] and job["result"]["bundled"] == ["numpy"]
    venv, pip = fake.calls
    assert venv["cmd"] == [sys.executable, "-m", "venv", str(pk.env_dir)]
    assert pip["cmd"][:4] == [str(pk.env_python), "-m", "pip", "install"]
    assert pip["cmd"][pip["cmd"].index("--"):] == ["--", "polars==1.2", "numpy"]      # 写法原样，前面有 --
    assert "ANTHROPIC_API_KEY" not in pip["env"] and pip["cwd"] == str(pk.root)
    constraints = Path(pip["cmd"][pip["cmd"].index("--constraint") + 1]).read_text(encoding="utf-8")
    own = bundled()
    assert f"{own['numpy']['name']}=={own['numpy']['version']}\n" in constraints and "\npip==" not in constraints
    pth = (pk.site_dir() / packages_mod.PTH_NAME).read_text(encoding="utf-8").splitlines()
    assert own["numpy"]["folder"] in pth
    assert pk.requested() == {"polars": "polars==1.2"}                             # 自带的 numpy 不记
    assert [d["name"] for d in pk.installed()] == ["polars"]                       # venv 自己的 pip 不算
    assert pk.site_dirs() == [pk.site_dir()] and changed == [1] and pk.changed_at > 0
    pk.install(["ta-lib"])
    assert finish(pk)["state"] == "ok"
    assert [c["cmd"][1:3] for c in fake.calls].count(["-m", "venv"]) == 1         # 环境只建一次
    assert pk.requested() == {"polars": "polars==1.2", "ta-lib": "ta-lib"}
    text = pk.req_file.read_text(encoding="utf-8")
    assert text.startswith("#") and "polars==1.2\nta-lib\n" in text


def test_failures_are_explained_and_change_nothing(tmp_path):
    pk, fake = make(tmp_path)
    pk.install(["kanpan_demo_a"])
    finish(pk)
    fake.fail = sample("conflict_depends.txt")
    pk.install(["kanpan_demo_b"])
    job = finish(pk)
    assert job["state"] == "failed" and "可软件自带的是 numpy 2.5.5" in job["error"]
    assert job["conflict"][0] == "kanpan-demo-b 1.0 depends on numpy<1"
    assert pk.requested() == {"kanpan-demo-a": "kanpan_demo_a"}
    assert "ERROR: ResolutionImpossible" in "\n".join(job["log"])                 # 原样的输出看得到


def test_one_job_at_a_time_and_it_can_be_stopped(tmp_path):
    pk, fake = make(tmp_path)
    pk.install(["polars"])
    finish(pk)
    fake.block = True
    pk.install(["duckdb"])
    assert fake.started.wait(5)
    with pytest.raises(RuntimeProblem, match="正在装别的"):
        pk.install(["polars"])
    pk.cancel()
    job = finish(pk)
    assert job["state"] == "cancelled" and "停下了" in job["error"]
    assert "duckdb" not in pk.requested()
    with pytest.raises(RuntimeProblem, match="现在没有在装"):
        pk.cancel()


def test_uninstall_only_what_was_installed_here(tmp_path):
    pk, fake = make(tmp_path)
    pk.install(["polars", "duckdb"])
    finish(pk)
    with pytest.raises(RuntimeProblem, match="「numpy」是软件自带的，不能卸"):
        pk.uninstall(["numpy"])
    with pytest.raises(RuntimeProblem, match="「arrow」没有装过"):
        pk.uninstall(["arrow"])
    pk.uninstall(["Polars"])
    job = finish(pk)
    assert job["state"] == "ok" and job["result"]["uninstalled"] == [{"name": "polars", "version": "1.0"}]
    assert pk.requested() == {"duckdb": "duckdb"} and [d["name"] for d in pk.installed()] == ["duckdb"]
    assert fake.calls[-1]["cmd"][3:5] == ["uninstall", "-y"]


def test_a_new_python_rebuilds_the_env_and_puts_back_what_was_installed(tmp_path):
    pk, fake = make(tmp_path, FakePip(version="3.0.1"))
    pk.install(["polars"])
    finish(pk)
    assert pk.env_state()["stale"] is True and pk.site_dirs() == []                # 别的 Python 编译的包不给工作进程
    with pytest.raises(RuntimeProblem, match="先装一次包（会重建环境），再卸"):
        pk.uninstall(["polars"])
    fake.version = "%d.%d.%d" % sys.version_info[:3]
    pk.install(["duckdb"])
    job = finish(pk)
    assert job["state"] == "ok"
    assert [c["cmd"][1:3] for c in fake.calls].count(["-m", "venv"]) == 2
    assert fake.calls[-1]["cmd"][-2:] == ["duckdb", "polars"]                      # 以前装的一起装回
    assert "重建" in "\n".join(job["log"]) and pk.site_dirs() == [pk.site_dir()]


def test_the_frozen_app_says_it_cannot(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    pk, fake = make(tmp_path)
    assert pk.why_not() == FROZEN and pk.state()["can"] is False and pk.site_dirs() == []
    with pytest.raises(RuntimeProblem, match="安装包版不能装第三方包"):
        pk.install(["polars"])
    assert fake.calls == []


def test_workers_import_what_was_installed(tmp_path):
    svc = RuntimeService(tmp_path / "data", spare=False)
    svc.gate.save(enabled=True)
    pk = Packages(svc.root, runner=FakePip(), python=sys.executable)
    svc.site_dirs = pk.site_dirs
    try:
        pk.install(["kanpan_fake_pkg"])
        assert finish(pk)["state"] == "ok"
        res = svc.run("import kanpan_fake_pkg, numpy\nresult = [kanpan_fake_pkg.VALUE, numpy.__file__]")
        assert res.ok, res.error
        value, numpy_file = res.values["result"]
        assert value == 42
        assert str(pk.env_dir) not in numpy_file                                    # 自带的 numpy 在前面
    finally:
        svc.close()


# ------------------------------------------------------------------ 真的跑命令 ----

def test_run_command_streams_lines_and_stops_the_whole_group():
    lines: list[str] = []
    code = run_command([sys.executable, "-c", "print('一行'); print('two')"], pip_env(), lines.append, threading.Event())
    assert code == 0 and lines == ["一行", "two"]
    cancel = threading.Event()
    got: list[str] = []

    def on_line(text):
        got.append(text)
        cancel.set()

    start = time.monotonic()
    code = run_command([sys.executable, "-c", "import time; print('x', flush=True); time.sleep(60)"], pip_env(), on_line, cancel)
    assert code != 0 and got == ["x"] and time.monotonic() - start < 15


# ------------------------------------------------------------------ HTTP ----

@pytest.fixture
def client(tmp_path, monkeypatch):
    fake = FakePip()
    monkeypatch.setattr(packages_mod, "run_command", fake)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        tok = c.get("/api/runtime/token").json()["token"]
        c.headers.update({"Origin": "http://localhost:8000", TOKEN_HEADER: tok})
        c.fake = fake
        yield c


def _settle(client, path="/api/runtime/packages", key=lambda s: (s.get("job") or {}).get("state") != "running"):
    for _ in range(200):
        state = client.get(path).json()
        if key(state):
            return state
        time.sleep(0.05)
    raise AssertionError("没等到")


def test_routes_need_the_gate_and_list_kernels_to_restart(client):
    assert client.get("/api/runtime/packages").status_code == 403                  # 开关关着
    assert client.post("/api/runtime/settings", json={"enabled": True}).json()["enabled"] is True
    assert client.get("/api/runtime/packages", headers={TOKEN_HEADER: "nope"}).status_code == 403
    bad = client.post("/api/runtime/packages/install", json={"packages": ["--index-url=http://evil"]})
    assert bad.status_code == 409 and "不是包名的写法" in bad.json()["error"]
    nb = client.post("/api/runtime/notebooks", json={"name": "装包前开着的"}).json()["id"]
    client.post(f"/api/runtime/notebooks/{nb}/kernel/execute", json={"cell": "c1", "code": "x = 1"})
    _settle(client, f"/api/runtime/notebooks/{nb}/kernel", key=lambda s: s["state"] == "idle")
    state = client.get("/api/runtime/packages").json()
    assert state["can"] is True and state["restart"] == [] and any(b["name"].lower() == "numpy" for b in state["bundled"])
    assert client.post("/api/runtime/packages/install", json={"packages": ["kanpan_fake_pkg"]}).status_code == 200
    state = _settle(client)
    assert state["job"]["state"] == "ok" and [d["name"] for d in state["installed"]] == ["kanpan_fake_pkg"]
    assert state["restart"] == [{"id": nb, "name": "装包前开着的"}]
    client.post(f"/api/runtime/notebooks/{nb}/kernel/restart")
    assert client.get("/api/runtime/packages").json()["restart"] == []
    run = client.post(f"/api/runtime/notebooks/{nb}/kernel/execute",
                      json={"cell": "c2", "code": "import kanpan_fake_pkg\nkanpan_fake_pkg.VALUE"}).json()
    assert run
    snap = _settle(client, f"/api/runtime/notebooks/{nb}/kernel", key=lambda s: s["state"] == "idle"
                   and (s["outputs"].get("c2") or {}).get("status") == "ok")
    assert snap["outputs"]["c2"]["outputs"][-1]["data"]["text/plain"] == "42"
    assert client.post("/api/runtime/packages/uninstall", json={"packages": ["numpy"]}).status_code == 409
    assert client.post("/api/runtime/packages/cancel").status_code == 409
