"""研究模块的训练放到 Colab 上跑（方案 8.9，colab_jobs.py、colab_entry.py）。**没有在真的 Colab 上跑过。**

- 导出的笔记本在本机一个干净的进程里一格一格跑（python -I；google.colab 用替身；stockagent 只许从导出的源码 import，
  见 tests/research_fixtures/colab_run.py），导回以后记成一次运行（在哪儿跑的记 Colab），和本机直接跑的数一模一样；
- 在 Colab 上改了参数的跑不了，硬要跑的结果导回时拒收；
- 导回时本机的数据变了就拒收；截短重训的打分和整段的对不上（偷看未来）照样记下，但标明没过；结果文件不对就拒收；
- 导出的文件里没有任何密钥（QPan金融终端存的、环境变量里的）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from stockagent.server.research import colab_entry, colab_jobs, specs
from stockagent.server.research.colab_jobs import ColabJobs
from stockagent.server.research.common import ResearchError, jsonable
from stockagent.server.research.library import CHECK_POINTS
from stockagent.server.runtime import colab_helper as helper
from stockagent.server.runtime.colab import Colab, Imported
from stockagent.server.runtime.process import RuntimeProblem

from .test_research_warehouse import make_research, run_download
from .test_runtime_colab import ENV, FAKE, _everything, _store_fake_secrets, edit_cell

RUNNER = Path(__file__).parent / "research_fixtures" / "colab_run.py"
MODEL = {"features": ["-pct_change(close, 20)", "std(ret, 20)"], "train_days": 250, "retrain_every": 20, "model": "ridge"}
COLAB_ONLY = ("notes", "lookahead", "place", "colab")


@pytest.fixture
def setup(tmp_path):
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(12)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    col = Colab(tmp_path / "runtime" / "colab", files_dir=tmp_path / "runtime" / "files", settings_dir=tmp_path)
    jobs = ColabJobs(r)
    jobs.attach(col)
    return r, pool, col, jobs


def run_notebook(tmp_path, notebook: Path, *, name="run", uploads=(), allow_changes=False) -> dict:
    work = tmp_path / name
    (work / "cwd").mkdir(parents=True, exist_ok=True)
    cfg = {"notebook": str(notebook), "root": str(work / "root"), "cwd": str(work / "cwd"),
           "uploads": [str(u) for u in uploads], "downloads": str(work / "downloads"), "ipython": False,
           "allow_changes": allow_changes, "extra": None}
    (work / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", str(RUNNER), str(work / "cfg.json")], capture_output=True, text=True,
                          timeout=300, cwd=work)
    lines = proc.stdout.strip().splitlines()
    assert lines, proc.stderr
    out = json.loads(lines[-1])
    out["stdout"], out["stderr"] = proc.stdout, proc.stderr
    return out


def exported(col: Colab, exp: dict) -> tuple[Path, list[Path]]:
    job_id = exp["job_id"]
    nb = col.file(job_id, f"{job_id}.ipynb")
    return nb, [col.file(job_id, f["name"]) for f in exp["files"] if f["name"].endswith("-data.zip")]


def plain(obj):
    return json.loads(json.dumps(jsonable(obj), ensure_ascii=False, default=str))


def local_result(r, what: str, body: dict) -> dict:
    start = r.start_signal(body, "model") if what == "model" else r.start_backtest(body)
    job = r.jobs.get(start["job"]["id"])
    assert job.wait(120) and job.state == "done", job.error
    return plain(job.result)


def colab_run(r, kind: str) -> dict:
    runs = [x for x in r.runs.list(kind=kind) if x["place"] == "colab"]
    assert len(runs) == 1
    return runs[0]


def same_numbers(got: dict, want: dict) -> None:
    """Colab 训练、本机评估的结果和本机从头跑的：除了 Colab 那几项，全都一样；说明只是前面多了两条。"""
    assert {k: v for k, v in got.items() if k not in COLAB_ONLY} == {k: v for k, v in want.items() if k not in COLAB_ONLY}
    assert got["notes"][2:] == want["notes"]


# ---------------------------------------------------------------- 一整圈 ----

def test_a_model_trained_on_colab_comes_back_with_the_same_numbers(tmp_path, setup):
    r, pool, col, jobs = setup
    body = dict(MODEL, pool=pool)
    exp = jobs.export({"what": "model", "spec": body})
    job_id = exp["job_id"]
    assert exp["kind"] == "quant_model" and exp["title"].startswith("Colab 训练｜模型评估")
    assert exp["downloads"][0]["url"] == f"/api/runtime/colab/{job_id}/files/{job_id}.ipynb"
    assert any("（12 只）" in d for d in exp["describe"]) and any("不带任何密钥" in d for d in exp["describe"])
    nb, uploads = exported(col, exp)
    cells = json.loads(nb.read_text(encoding="utf-8"))["cells"]
    assert any("stockagent/server/research/colab_entry.py" in c["source"] for c in cells)

    out = run_notebook(tmp_path, nb, uploads=uploads)
    assert out["ok"], out["stderr"][-3000:]
    assert "整段数据：" in out["stdout"] and "查偷看未来" in out["stdout"]
    result_zip = Path(out["downloads"][0])
    info = col.import_result(result_zip.read_bytes())
    assert info["again"] is False and info["text"].startswith("记成了一次运行：模型评估")

    run = colab_run(r, "model")
    assert run["place_name"] == "Colab" and run["title"].endswith("（Colab）")
    got = r.runs.result(run["id"])
    assert got["lookahead"]["ok"] is True and got["colab"]["job_id"] == job_id and got["colab"]["on_colab"] is True
    assert got["notes"][0].startswith("这次的模型是在 Colab 上训练的") and got["notes"][1].startswith("偷看未来的检查过了")
    from stockagent import program
    from stockagent.server.research.runs import NO_COLAB_PROGRAM
    rec = r.runs.get(run["id"])                    # 导出笔记本时是哪个程序：记进了这次运行（2026-12-26）
    assert got["colab"]["program"]["version"] == program.info()["version"]
    assert rec["program"]["colab"] == got["colab"]["program"] and NO_COLAB_PROGRAM not in rec["program_text"]
    assert "在 Colab 上跑的代码是导出笔记本时的那一份" in rec["program_text"]
    same_numbers(got, local_result(r, "model", body))
    assert got["model"]["train_ic"] is not None and len(got["model"]["refits"]) >= 10
    assert col.import_result(result_zip.read_bytes())["again"] is True          # 同一份再导：认得，不再记一次
    assert len([x for x in r.runs.list(kind="model") if x["place"] == "colab"]) == 1
    listed = jobs.list()
    assert [x["job_id"] for x in listed] == [job_id] and listed[0]["imported"]["summary"]["run_id"] == run["id"]


def test_a_backtest_on_model_scores_and_params_changed_on_colab(tmp_path, setup):
    r, pool, col, jobs = setup
    body = {"pool": pool, "signal": dict(MODEL, kind="model"), "hold": 4, "rebalance": 10}
    exp = jobs.export({"what": "backtest", "spec": body})
    nb, uploads = exported(col, exp)

    edited = edit_cell(nb, tmp_path / "edited.ipynb", "kanpan-params", '"train_days": 250', '"train_days": 200')
    out = run_notebook(tmp_path, edited, name="edited", uploads=uploads)
    assert not out["ok"] and out["cell"] == "kanpan-run" and "参数和导出时不一样" in out["error"]
    out = run_notebook(tmp_path, edited, name="anyway", uploads=uploads, allow_changes=True)     # 硬要跑：导不回来
    assert out["ok"], out["stderr"][-3000:]
    with pytest.raises(RuntimeProblem, match="参数和导出时不一样"):
        col.import_result(Path(out["downloads"][0]).read_bytes())
    assert r.runs.list(kind="backtest") == []

    out = run_notebook(tmp_path, nb, uploads=uploads)
    assert out["ok"], out["stderr"][-3000:]
    col.import_result(Path(out["downloads"][0]).read_bytes())
    got = r.runs.result(colab_run(r, "backtest")["id"])
    want = local_result(r, "backtest", body)
    same_numbers(got, want)
    assert got["summary"]["strategy"]["sharpe"] == want["summary"]["strategy"]["sharpe"]
    assert got["tries"] == want["tries"] == 1         # 导回的那次也算试过这组参数；本机再跑同一组不多算


# ---------------------------------------------------------------- 导回时的核对（直接调处理函数） ----

class Steps:
    """本机直接跑入口函数时用的进度（不存）。"""
    computed = reused = 0

    def step(self, key, fn, *args):
        return fn(*args)


def colab_side(tmp_path, jobs, r, pool, what="model", body=None, name="side"):
    """导出一次，再在本进程里直接跑入口函数（不经笔记本），造一份"Colab 上跑完的"结果，交给处理函数前可以改。"""
    body = body or dict(MODEL, pool=pool)
    exp = jobs.export({"what": what, "spec": body})
    rec = jobs.colab.get(exp["job_id"])
    data, out = tmp_path / name / "data", tmp_path / name / "out"
    data.mkdir(parents=True)
    out.mkdir()
    panel, _ = r.sample(pool)
    (data / colab_entry.PANEL_FILE).write_bytes(colab_entry.pack_panel(panel))
    sig = specs.signal_spec(dict(body, kind="model")) if what == "model" else specs.backtest_spec(body)["signal"]
    result = colab_entry.run_model({"signal": sig, "checks": list(CHECK_POINTS)}, data, out, Steps())
    files = {p.name: p for p in out.iterdir()}
    return Imported(job_id=exp["job_id"], kind="quant_model", title=rec["title"], meta=rec["meta"], result=result,
                    files=files, info={"colab": True, "python": "3.12.0", "seconds": 61.0})


def test_scores_that_change_when_the_data_is_cut_are_recorded_as_not_passing(tmp_path, setup):
    r, pool, col, jobs = setup
    imp = colab_side(tmp_path, jobs, r, pool)
    rows = sorted(c["rows"] for c in imp.result["cuts"])[1]
    path = imp.files[f"cut-{rows}.npy"]
    arr = np.load(path)
    j = int(np.flatnonzero(np.isfinite(arr[-1]))[0])
    arr[-1, j] += 0.5                                       # 截到这天重训时，最后一天的打分变了：用到了以后的数据
    np.save(path, arr)
    out = jobs.import_model(imp)
    assert out["lookahead_ok"] is False and "没过偷看未来的检查" in out["text"]
    got = r.runs.result(out["run_id"])
    assert got["lookahead"]["ok"] is False and got["notes"][1].startswith("没过偷看未来的检查")
    assert got["colab"]["python"] == "3.12.0" and "用了 61 秒" in got["notes"][0]
    assert colab_jobs._minutes(0.193) == "不到 1 秒" and colab_jobs._minutes(150) == "2.5 分钟"


def test_data_changed_since_the_export_is_refused(tmp_path, setup, monkeypatch):
    r, pool, col, jobs = setup
    imp = colab_side(tmp_path, jobs, r, pool)
    real = r.sample

    def revised(pool_id, end=None):
        panel, notes = real(pool_id, end)
        panel.close = panel.close.copy()
        panel.close[100, 3] *= 1.01                         # 重新下载后以前的一个价格变了
        return panel, notes

    monkeypatch.setattr(r, "sample", revised)
    with pytest.raises(RuntimeProblem, match="和导出时不一样了"):
        jobs.import_model(imp)
    assert r.runs.list() == []


def test_days_added_after_the_export_do_not_matter(tmp_path, setup, monkeypatch):
    r, pool, col, jobs = setup
    real = r.sample
    t_cut = len(real(pool)[0].dates) - 40

    def at_export(pool_id, end=None):                       # 导出时数据只到 40 天以前
        panel, notes = real(pool_id, end)
        return panel.slice(0, t_cut - 1), notes

    monkeypatch.setattr(r, "sample", at_export)
    imp = colab_side(tmp_path, jobs, r, pool, name="older")
    monkeypatch.setattr(r, "sample", real)                  # 导回时多了 40 天
    out = jobs.import_model(imp)
    got = r.runs.result(out["run_id"])
    assert got["data"]["days"] == t_cut and got["lookahead"]["ok"] is True


@pytest.mark.parametrize("damage,match", [
    ("shape", "大小或类型不对"),
    ("pickle", "读不了"),
    ("early", "第一次训练以前就有打分"),
    ("cuts", "缺了截短数据重训的那几份"),
    ("lag", "等收益揭晓的天数"),
    ("meta", "导出记录不全"),
])
def test_bad_results_are_refused(tmp_path, setup, damage, match):
    r, pool, col, jobs = setup
    imp = colab_side(tmp_path, jobs, r, pool)
    score_path = imp.files[colab_entry.SCORE_FILE]
    if damage == "shape":
        np.save(score_path, np.load(score_path)[:, :5])
    elif damage == "pickle":
        np.save(score_path, np.array([{"a": 1}], dtype=object), allow_pickle=True)
    elif damage == "early":
        arr = np.load(score_path)
        arr[0, 0] = 0.1
        np.save(score_path, arr)
    elif damage == "cuts":
        imp.result["cuts"] = imp.result["cuts"][:2]
    elif damage == "lag":
        imp.result["lag"] = 1
    elif damage == "meta":
        imp.meta = {"what": "sweep"}
    with pytest.raises(RuntimeProblem, match=match):
        jobs.import_model(imp)
    assert r.runs.list() == []


def test_training_records_from_colab_keep_only_known_fields(tmp_path, setup):
    r, pool, col, jobs = setup
    imp = colab_side(tmp_path, jobs, r, pool)
    imp.result["refits"][0].update(weights=["<script>", 1e309, 0.5], train_ic="很高", extra={"x": 1}, date=20200101)
    out = jobs.import_model(imp)
    first = r.runs.result(out["run_id"])["model"]["refits"][0]
    assert "extra" not in first and first["weights"] == [None, None, 0.5] and first["train_ic"] is None
    assert first["date"] == "20200101"


# ---------------------------------------------------------------- 导出 ----

def test_what_can_go_to_colab(tmp_path, setup):
    r, pool, col, jobs = setup
    with pytest.raises(ResearchError, match="用公式或 Python 代码打分的回测在本机跑就行"):
        jobs.export({"what": "backtest", "spec": {"pool": pool, "signal": {"kind": "factor", "formula": "close"}}})
    with pytest.raises(ResearchError, match="能放到 Colab 上跑的"):
        jobs.export({"what": "sweep", "spec": {}})
    with pytest.raises(ResearchError, match="数据不够"):
        jobs.export({"what": "model", "spec": dict(MODEL, pool=pool, train_days=2000)})
    assert col.list() == []
    with pytest.raises(ResearchError, match="运行环境模块没有起来"):
        ColabJobs(r).export({"what": "model", "spec": dict(MODEL, pool=pool)})


def test_exports_carry_no_secrets(tmp_path, setup, monkeypatch):
    r, pool, col, jobs = setup
    _store_fake_secrets(tmp_path, monkeypatch)
    assert FAKE["ai"] in col.known_secrets()                 # 运行环境确实看得到这些存下的密钥
    exp = jobs.export({"what": "model", "spec": dict(MODEL, pool=pool)})
    secrets = [v.encode() for v in list(FAKE.values()) + list(ENV.values())]
    blobs = _everything(col, exp["job_id"])
    assert blobs and not any(s in b for s in secrets for b in blobs)
    assert not any(s.decode() in json.dumps(exp, ensure_ascii=False) for s in secrets)


def test_the_panel_survives_the_trip_through_npz(tmp_path, setup):
    r, pool, col, jobs = setup
    panel, _ = r.sample(pool)
    back = colab_entry.unpack_panel(colab_entry.pack_panel(panel))
    for k in colab_entry.ARRAYS + ("dates",):
        a, b = getattr(panel, k), getattr(back, k)
        assert a.dtype == b.dtype and np.array_equal(a, b, equal_nan=a.dtype.kind == "f"), k
    assert (back.pool, back.market, back.symbols, back.names, back.notes, back.version) == \
        (panel.pool, panel.market, panel.symbols, panel.names, panel.notes, panel.version)
    assert colab_entry.pack_panel(panel) == colab_entry.pack_panel(back)          # 同一个面板，同样的字节
    assert helper.sha256(colab_entry.pack_panel(panel)) == jobs.colab.get(
        jobs.export({"what": "model", "spec": dict(MODEL, pool=pool)})["job_id"])["meta"]["panel_sha256"]


# ---------------------------------------------------------------- 网页接口 ----

def test_routes_go_through_the_runtime_gate_and_handlers_are_registered(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app
    from stockagent.server.runtime.gate import TOKEN_HEADER

    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    local = "http://localhost:8000"
    app = create_app(settings)
    with TestClient(app, base_url=local, client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as client:
        assert {"quant_model", "quant_dl", "rl_tune"} <= set(app.state.runtime.colab._handlers)   # 发 runtime.colab 时登记的
        body = {"what": "model", "spec": dict(MODEL, pool="nope")}
        assert client.get("/api/research/colab").status_code == 403
        assert client.post("/api/research/colab/export", json=body).status_code == 403
        tok = client.get("/api/runtime/token").json()["token"]
        full = {"Origin": local, TOKEN_HEADER: tok}
        assert client.post("/api/research/colab/export", json=body, headers={"Origin": local}).json()["code"] == "token"
        listed = client.get("/api/research/colab", headers=full).json()         # 不要求运行环境开着
        assert listed["exports"] == [] and [w["id"] for w in listed["what"]["what"]] == ["model", "backtest", "rl_tune"]
        assert "没有在真的 Colab 上跑过" in listed["what"]["not_run_on_colab"]
        resp = client.post("/api/research/colab/export", json=body, headers=full)
        assert resp.status_code == 400 and "没有这个股票池" in resp.text      # 门槛过了：接着才是没下载这个池
        resp = client.post("/api/research/colab/export", json={"what": "rl_tune", "spec": {"round": 7}}, headers=full)
        assert resp.status_code == 400 and "没有这一次" in resp.text


# ---------------------------------------------------------------- 深度学习模板（只在 Colab 上跑） ----

DEEP_NET = {"hidden": [8], "epochs": 2, "batch": 256, "engine": "numpy", "seed": 7}


def test_a_deep_model_goes_to_colab_and_comes_back(tmp_path, setup):
    """numpy 的实现走一整圈（PyTorch 那条路这台电脑上没装、没跑过）。"""
    from stockagent.server.research import deep
    r, pool, col, jobs = setup
    body = dict(MODEL, pool=pool, model="mlp", net=DEEP_NET)
    with pytest.raises(ResearchError, match="只在 Colab 上跑"):
        r.start_signal(dict(body), "model")                          # 本机不训练深度学习
    exp = jobs.export({"what": "model", "spec": body})
    assert exp["kind"] == "quant_dl" and any(d.startswith("网络：多层感知机，隐藏层 8") for d in exp["describe"])
    nb, uploads = exported(col, exp)
    out = run_notebook(tmp_path, nb, uploads=uploads)
    assert out["ok"], out["stderr"][-3000:]
    col.import_result(Path(out["downloads"][0]).read_bytes())
    run = colab_run(r, "model")
    got = r.runs.result(run["id"])
    assert got["lookahead"]["ok"] is True and got["model"]["kind"] == "mlp"
    assert all(x["loss"] is not None for x in got["model"]["refits"] if x["trained"])

    spec = deep.signal_spec(body)                                    # 本进程里直接训练同一个规格：数一模一样
    panel, notes = r.sample(pool)
    fit = deep.run(panel, spec)
    same_numbers(got, plain(r.finish_signal(None, spec, panel, notes, fit["score"], fit["first"], fit)))
    assert any(n.startswith("深度学习模板：多层感知机") for n in got["notes"])

    assert r.library.save_request({"name": "网", "run": run["id"]})["kind"] == "result"
    with pytest.raises(ResearchError, match="只能存成「结果」"):
        r.library.save_request({"name": "网", "run": run["id"], "kind": "model"})


def test_deep_training_only_uses_the_past():
    from datetime import date

    from stockagent.server.research import deep
    from stockagent.server.research.synthetic import synthetic_panel
    panel, _ = synthetic_panel(14, date(2018, 1, 1), date(2019, 12, 31), seed=3)
    for window in ("rolling", "expanding"):
        spec = deep.signal_spec({"pool": "p", "features": ["-pct_change(close, 5)", "std(ret, 10)"], "train_days": 120,
                                 "retrain_every": 15, "horizon": 3, "window": window, "net": DEEP_NET})
        base = deep.run(panel, spec)["score"]
        cut = 380
        changed = panel.slice(0, len(panel.dates) - 1)
        rng = np.random.default_rng(9)
        for name in ("open", "high", "low", "close", "volume"):
            arr = getattr(changed, name).copy()
            arr[cut + 1:] *= rng.uniform(0.5, 1.5, arr[cut + 1:].shape)
            setattr(changed, name, arr)
        other = deep.run(changed, spec)["score"]
        assert np.isfinite(base[:cut + 1]).sum() > 1000
        assert np.array_equal(base[:cut + 1], other[:cut + 1], equal_nan=True), window
        assert not np.allclose(base[cut + 5:], other[cut + 5:], equal_nan=True)


def test_the_numpy_network_learns_and_torch_is_asked_for_by_name():
    from stockagent.server.research import deep
    rng = np.random.default_rng(0)
    xs = rng.uniform(-0.5, 0.5, (3000, 3))
    ys = xs @ np.array([0.6, -0.4, 0.2]) + 0.3 * np.maximum(xs[:, 0], 0)
    net = deep.net_spec({"hidden": [16, 8], "epochs": 40, "batch": 128, "lr": 0.01, "engine": "numpy"})
    layers, loss = deep.fit_numpy(xs, ys, net, seed=1)
    assert loss < 0.02 * float(np.var(ys))                            # 学得会：误差不到方差的 2%
    assert [w.shape for w, _ in layers] == [(3, 16), (16, 8), (8, 1)]
    again, _ = deep.fit_numpy(xs, ys, net, seed=1)
    assert all(np.array_equal(a[0], b[0]) for a, b in zip(layers, again))          # 同样的种子，同样的网络
    with pytest.raises(ResearchError, match="没有 PyTorch"):                       # 这台电脑上没装 PyTorch
        deep.fit_torch(xs, ys, dict(net, engine="torch"), seed=1)
    for bad, match in (({"hidden": []}, "隐藏层"), ({"hidden": [4, 4, 4, 4]}, "隐藏层"), ({"hidden": [True]}, "隐藏层"),
                       ({"engine": "jax"}, "算法实现"), ({"epochs": 0}, "训练轮数")):
        with pytest.raises(ResearchError, match=match):
            deep.net_spec(bad)
