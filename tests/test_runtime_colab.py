"""导出到 Colab、导回结果（server/runtime/colab.py、colab_helper.py）。

导出的笔记本在一个干净的子进程里一格一格跑（python -I -S，不许 import stockagent；google.colab 和 IPython 的
post_run_cell 用替身，见 tests/runtime_fixtures/colab_harness.py），再导回核对。**没有在真的 Colab 上跑过。**
子进程里不联网（导出的东西里没有联网的代码），也不装包。
"""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.runtime import colab as colab_mod
from stockagent.server.runtime import colab_helper as helper
from stockagent.server.runtime.colab import Colab, Job, collect_sources
from stockagent.server.runtime.gate import TOKEN_HEADER
from stockagent.server.runtime.notebooks import normalize
from stockagent.server.runtime.process import RuntimeProblem

FIX = Path(__file__).parent / "runtime_fixtures"
HARNESS = FIX / "colab_harness.py"
TOY = FIX / "colab_job"
PRICES = ("date,close\n" + "".join(f"2026-01-{d:02d},{10 + (d * 7) % 5 + d / 10:.2f}\n" for d in range(1, 29))).encode()
WEIGHTS = json.dumps([round(0.5 + (i % 7) / 10, 2) for i in range(400)]).encode()
PARAMS = {"segments": 4, "alpha": 0.3}
CSRF = {"X-Requested-With": "stockagent"}


@pytest.fixture(autouse=True)
def small_embed(monkeypatch):
    # prices.csv（几百字节）打进笔记本，big/weights.json（2 KB）另给压缩包：两种都走到
    monkeypatch.setattr(colab_mod, "EMBED_MAX", 1000)


def make_colab(tmp_path) -> Colab:
    data = tmp_path / "data"
    files = data / "runtime" / "files"
    files.mkdir(parents=True, exist_ok=True)
    return Colab(data / "runtime" / "colab", files_dir=files, settings_dir=data)


def toy_job(**over) -> Job:
    code, _ = collect_sources(["toyjob.train"], root=TOY)
    args = dict(kind="toy", title="小训练", code=code, entry="toyjob.train:main", params=dict(PARAMS),
                data={"prices.csv": PRICES, "big/weights.json": WEIGHTS}, describe=["28 天的收盘价"], meta={"who": "test"})
    args.update(over)
    return Job(**args)


def run_harness(tmp_path, notebook: Path, *, name="run", uploads=(), ipython=False, allow_changes=False, extra=None) -> dict:
    work = tmp_path / name
    (work / "cwd").mkdir(parents=True, exist_ok=True)
    cfg = {"notebook": str(notebook), "root": str(work / "root"), "cwd": str(work / "cwd"),
           "uploads": [str(u) for u in uploads], "downloads": str(work / "downloads"),
           "ipython": ipython, "allow_changes": allow_changes, "extra": extra}
    (work / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", "-S", str(HARNESS), str(work / "cfg.json")],
                          capture_output=True, text=True, timeout=120, cwd=work)
    lines = proc.stdout.strip().splitlines()
    assert lines, proc.stderr
    out = json.loads(lines[-1])
    out["stdout"], out["stderr"] = proc.stdout, proc.stderr
    return out


def exported(col: Colab, job_id: str) -> tuple[Path, Path | None]:
    nb = col.file(job_id, f"{job_id}.ipynb")
    try:
        data = col.file(job_id, f"{job_id}-data.zip")
    except Exception:  # noqa: BLE001
        data = None
    return nb, data


def edit_cell(src: Path, dst: Path, cell_id: str, old: str, new: str) -> Path:
    nb = json.loads(src.read_text(encoding="utf-8"))
    cell = next(c for c in nb["cells"] if c["id"] == cell_id)
    assert old in cell["source"]
    cell["source"] = cell["source"].replace(old, new)
    dst.write_text(json.dumps(nb, ensure_ascii=False), encoding="utf-8")
    return dst


def local_run(tmp_path, monkeypatch) -> tuple[dict, bytes]:
    """本机直接跑同一个入口（不经笔记本），给导回的结果对数用。"""
    monkeypatch.syspath_prepend(str(TOY))
    from toyjob.train import main
    data = tmp_path / "local" / "data"
    (data / "big").mkdir(parents=True)
    (data / "prices.csv").write_bytes(PRICES)
    (data / "big" / "weights.json").write_bytes(WEIGHTS)
    out = tmp_path / "local" / "out"
    out.mkdir()
    result = main(dict(PARAMS), data, out, helper.Progress(str(tmp_path / "local" / "progress")))
    return result, (out / "curve.csv").read_bytes()


# ------------------------------------------------------------ 训练任务 ----

def test_a_training_job_runs_cell_by_cell_in_a_clean_process_and_comes_back(tmp_path, monkeypatch):
    col = make_colab(tmp_path)
    seen = []
    col.on_import("toy", lambda imp: seen.append((imp.result, imp.meta, imp.files["curve.csv"].read_bytes()))
                  or {"text": "记成了一次运行"})
    exp = col.export_job(toy_job())
    job_id = exp["job_id"]
    assert job_id.startswith("toy-")
    assert [f["name"] for f in exp["files"]] == [f"{job_id}.ipynb", f"{job_id}-data.zip"]
    nb_path, data_zip = exported(col, job_id)
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert (nb["nbformat"], nb["nbformat_minor"]) == (4, 5)
    assert [c["id"] for c in nb["cells"]] == ["kanpan-readme", "kanpan-setup", "kanpan-src-1", "kanpan-src-2",
                                              "kanpan-src-3", "kanpan-params", "kanpan-data-1", "kanpan-upload",
                                              "kanpan-drive", "kanpan-run", "kanpan-pack"]
    readme = nb["cells"][0]["source"]
    assert "Upload notebook" in readme and "没有在真的 Colab 上跑过" in readme and "没有任何密钥" in readme
    # 源码一个文件一格、照原文
    src = next(c["source"] for c in nb["cells"] if c["id"] == "kanpan-src-3")
    assert "toyjob/train.py" in src and (TOY / "toyjob" / "train.py").read_text(encoding="utf-8") in src

    out = run_harness(tmp_path, nb_path, uploads=[data_zip])
    assert out["ok"], out["stderr"]
    assert "数据传好了" in out["stdout"]
    result_zip = Path(out["downloads"][0])
    assert result_zip.name == f"{job_id}-result.zip"

    info = col.import_result(result_zip.read_bytes())
    assert info["again"] is False and info["text"] == "记成了一次运行"
    want, curve = local_run(tmp_path, monkeypatch)
    assert seen == [(want, {"who": "test"}, curve)]
    record = json.loads(zipfile.ZipFile(result_zip).read("kanpan_result.json"))
    assert record["result"] == want and record["progress"] == {"computed": 4, "reused": 0, "drive": False}
    assert (col.root / job_id / "result" / "curve.csv").read_bytes() == curve
    assert col.get(job_id)["imported"]["files"] == 1
    # 同一个结果再导一次：认出来是导过的
    assert col.import_result(result_zip.read_bytes())["again"] is True
    assert len(seen) == 1


def test_a_rerun_after_a_break_picks_up_the_saved_progress(tmp_path):
    col = make_colab(tmp_path)
    job_id = col.export_job(toy_job())["job_id"]
    nb_path, data_zip = exported(col, job_id)
    root = tmp_path / "run" / "root" / f"qpan-{job_id}"
    root.mkdir(parents=True)
    (root / "crash_once").write_text("x")                       # toyjob 第一次跑到第 2 段时停下
    first = run_harness(tmp_path, nb_path, uploads=[data_zip])
    assert not first["ok"] and first["cell"] == "kanpan-run" and "模拟断开" in first["error"]
    second = run_harness(tmp_path, nb_path)                       # 从上到下重跑；数据已经在了，不再问
    assert second["ok"], second["stderr"]
    assert "数据都在，核对过了" in second["stdout"]
    record = json.loads(zipfile.ZipFile(second["downloads"][0]).read("kanpan_result.json"))
    assert record["progress"] == {"computed": 2, "reused": 2, "drive": False}
    col.on_import("toy", lambda imp: {"text": "收到"})
    assert col.import_result(Path(second["downloads"][0]).read_bytes())["again"] is False


def test_code_or_params_changed_in_colab_are_caught_twice(tmp_path):
    col = make_colab(tmp_path)
    job_id = col.export_job(toy_job())["job_id"]
    nb_path, data_zip = exported(col, job_id)
    edited = edit_cell(nb_path, tmp_path / "edited.ipynb", "kanpan-src-3", "round(sum(segments), 6)", "round(sum(segments), 2)")
    out = run_harness(tmp_path, edited, uploads=[data_zip])
    assert not out["ok"] and out["cell"] == "kanpan-run"
    assert "源码（toyjob/train.py）和导出时不一样" in out["error"] and "导不回 QPan金融终端" in out["error"]
    # 说了"只是试试"也能跑，但结果导不回来
    out = run_harness(tmp_path, edited, name="anyway", uploads=[data_zip], allow_changes=True)
    assert out["ok"], out["stderr"]
    assert "这个结果导不回 QPan金融终端" in out["stdout"]
    with pytest.raises(RuntimeProblem, match="代码和导出时不一样"):
        col.import_result(Path(out["downloads"][0]).read_bytes())
    params = edit_cell(nb_path, tmp_path / "params.ipynb", "kanpan-params", '"alpha": 0.3', '"alpha": 0.5')
    out = run_harness(tmp_path, params, name="params", uploads=[data_zip])
    assert not out["ok"] and "参数和导出时不一样" in out["error"]
    assert not (col.root / job_id / "result").exists()


def test_the_wrong_data_file_is_refused_at_upload(tmp_path):
    col = make_colab(tmp_path)
    job_id = col.export_job(toy_job())["job_id"]
    nb_path, _ = exported(col, job_id)
    other = tmp_path / f"{job_id}-data.zip"                      # 名字一样，内容不对
    with zipfile.ZipFile(other, "w") as zf:
        zf.writestr("big/weights.json", b"[1, 2, 3]")
    out = run_harness(tmp_path, nb_path, uploads=[other])
    assert not out["ok"] and out["cell"] == "kanpan-upload"
    assert "传上来的不是这次导出的数据" in out["error"]
    edited = edit_cell(nb_path, tmp_path / "data.ipynb", "kanpan-data-1", "eN", "eM")
    out = run_harness(tmp_path, edited, name="embedded")
    assert not out["ok"] and out["cell"] == "kanpan-data-1"


# ---------------------------------------------------------- 导回的把关 ----

def _genuine(tmp_path) -> tuple[Colab, str, bytes]:
    col = make_colab(tmp_path)
    job_id = col.export_job(toy_job())["job_id"]
    nb_path, data_zip = exported(col, job_id)
    out = run_harness(tmp_path, nb_path, uploads=[data_zip])
    assert out["ok"], out["stderr"]
    col.on_import("toy", lambda imp: {"text": "收到"})
    return col, job_id, Path(out["downloads"][0]).read_bytes()


def _rezip(original: bytes, *, record=None, files=None, extra=()) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(original))
    rec = json.loads(src.read("kanpan_result.json"))
    if record:
        record(rec)
    contents = {n[len("files/"):]: src.read(n) for n in src.namelist() if n.startswith("files/")}
    if files:
        files(contents)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("kanpan_result.json", json.dumps(rec))
        for name, data in contents.items():
            zf.writestr("files/" + name, data)
        for info, data in extra:
            zf.writestr(info, data)
    return buf.getvalue()


def test_import_refuses_anything_that_does_not_check_out(tmp_path):
    col, job_id, good = _genuine(tmp_path)
    cases = [
        (b"not a zip", "这不是压缩包"),
        (_rezip(good, record=lambda r: r.update(job_id="toy-20200101-abcdef")), "不是在这台电脑上的 QPan金融终端里导出的"),
        (_rezip(good, record=lambda r: r.update(data_sha="0" * 64)), "数据和导出时不一样"),
        (_rezip(good, record=lambda r: r.update(params_sha="0" * 64)), "参数和导出时不一样"),
        (_rezip(good, record=lambda r: r.update(format=99)), "格式不认识"),
        (_rezip(good, files=lambda f: f.update({"curve.csv": b"segment,value\n0,999\n"})), "和清单对不上"),
        (_rezip(good, files=lambda f: f.update({"extra.txt": b"x"})), "多了或者少了"),
    ]
    traversal = _rezip(good, record=lambda r: r["files"].update({"../evil.txt": {"sha256": helper.sha256(b"x"), "size": 1}}),
                       files=lambda f: f.update({"../evil.txt": b"x"}))
    cases.append((traversal, "结果文件的路径不行"))
    link = zipfile.ZipInfo("files/link")
    link.external_attr = (0o120777 << 16)
    cases.append((_rezip(good, extra=[(link, "/etc/passwd")]), "链接文件"))
    bomb = _rezip(good, record=lambda r: r["files"]["curve.csv"].update(size=3))
    cases.append((bomb, "比清单里写的大"))
    for blob, message in cases:
        with pytest.raises(RuntimeProblem, match=message):
            col.import_result(blob)
    assert not (col.root / job_id / "result").exists()
    assert not list((col.root / job_id).glob(".result-*"))
    assert not (tmp_path / "data" / "runtime" / "evil.txt").exists()
    assert col.import_result(good)["again"] is False              # 真的那份照样收


def test_a_kind_nobody_claims_is_refused_and_can_come_back_later(tmp_path):
    col, job_id, good = _genuine(tmp_path)
    col._handlers.clear()                                       # 像研究模块没起来
    with pytest.raises(RuntimeProblem, match="导出这个任务的模块现在没有起来.*「toy」.*压缩包留着"):
        col.import_result(good)
    assert not (col.root / job_id / "result").exists() and col.get(job_id)["imported"] is None
    got = []
    col.on_import("toy", lambda imp: got.append(imp.job_id) or {"text": "记成了一次运行"})
    first = col.import_result(good)                             # 模块好了以后同一个压缩包照样交得到
    assert first["again"] is False and first["text"] == "记成了一次运行" and got == [job_id]
    assert col.import_result(good)["again"] is True and got == [job_id]


def test_a_handler_can_refuse_and_nothing_is_kept(tmp_path):
    col, job_id, good = _genuine(tmp_path)

    def handler(imp):
        raise RuntimeProblem("偷看未来的检查没过")
    col.on_import("toy", handler)
    with pytest.raises(RuntimeProblem, match="偷看未来的检查没过"):
        col.import_result(good)
    col.on_import("toy", lambda imp: 1 / 0)
    with pytest.raises(RuntimeProblem, match="「toy」那边处理导回的结果时出错：ZeroDivisionError"):
        col.import_result(good)
    assert not (col.root / job_id / "result").exists() and col.get(job_id)["imported"] is None


# ------------------------------------------------------------ 不带密钥 ----

FAKE = {
    "ai": "sk-ant-FAKE0000secret1111aaaa",
    "webhook": "https://oapi.example.com/robot/send?access_token=FAKEtok123456789",
    "datasource": "FAKEtushareTOKEN9876543210",
    "password": "FAKE-pass-word-42",
}
ENV = {"ANTHROPIC_API_KEY": "sk-ant-ENVFAKE000111222333", "OPENAI_API_KEY": "sk-ENVFAKE333444555666",
       "TUSHARE_TOKEN": "ENVFAKEtushare000111", "DINGTALK_WEBHOOK": "https://example.com/hook?token=ENVFAKE999"}
# 助手模块的通知渠道存在 agent.db 的 notify_channels 表，密钥在 secrets 列（JSON）；用量价格也在 agent.db，不是密钥
FAKE_DB = {
    "telegram": "123456789:AAFAKEtelegramTok000111222333444",
    "discord": "https://discord.com/api/webhooks/123456789012345678/FAKEdiscordTokABC000111222",
    "feishu": "https://open.feishu.cn/open-apis/bot/v2/hook/FAKE0000-1111-2222-feishuHook",
    "feishu_sign": "FAKEfeishuSign000111",
    "pushplus": "fakepushplus000111222333444555ab",
}
DISCORD_TOKEN = "FAKEdiscordTokABC000111222"                       # webhook 网址最后那段：只抄这一段也要认得出
NOT_SECRET = "PRICE-NOT-A-SECRET-0001"                             # 别的列里像密钥的值不算


def _store_fake_agent_db(data: Path) -> None:
    con = sqlite3.connect(data / "agent.db")
    try:
        con.executescript(
            "CREATE TABLE notify_channels (id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, config TEXT NOT NULL,"
            " secrets TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL);"
            "CREATE TABLE usage_prices (model TEXT, prices TEXT);")
        rows = [("c1", "telegram", {"chat_id": "12345", "api_base": "https://api.telegram.org"}, {"bot_token": FAKE_DB["telegram"]}),
                ("c2", "discord", {}, {"webhook": FAKE_DB["discord"]}),
                ("c3", "feishu", {}, {"webhook": FAKE_DB["feishu"], "sign_secret": FAKE_DB["feishu_sign"]}),
                ("c4", "pushplus", {"api_base": "https://www.pushplus.plus"}, {"token": FAKE_DB["pushplus"]})]
        con.executemany("INSERT INTO notify_channels VALUES (?,?,?,?,?,1,0,0)",
                        [(cid, kind, kind, json.dumps(config), json.dumps(sec)) for cid, kind, config, sec in rows])
        con.execute("INSERT INTO usage_prices VALUES (?, ?)", ("claude-x", json.dumps({"input": "15", "key": NOT_SECRET})))
        con.commit()
    finally:
        con.close()


def _store_fake_secrets(data: Path, monkeypatch) -> None:
    (data / "ai_api.json").write_text(json.dumps({"provider": "claude", "format": "anthropic", "base_url": "https://api.anthropic.com",
                                                  "model": "claude-x", "api_key": FAKE["ai"]}), encoding="utf-8")
    (data / "notify").mkdir(exist_ok=True)
    (data / "notify" / "channels.json").write_text(json.dumps({"channels": [{"kind": "dingtalk", "webhook": FAKE["webhook"]}]}),
                                                  encoding="utf-8")
    (data / "sources.json").write_text(json.dumps({"tushare": {"token": FAKE["datasource"]}, "login": {"password": FAKE["password"]},
                                                   "auth": "password"}), encoding="utf-8")
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    _store_fake_agent_db(data)


def _everything(col: Colab, job_id: str) -> list[bytes]:
    blobs = []
    for f in col.get(job_id)["files"]:
        raw = col.file(job_id, f["name"]).read_bytes()
        blobs.append(raw)
        if f["name"].endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                blobs += [zf.read(n) for n in zf.namelist()]
    return blobs


def test_exports_carry_no_secrets(tmp_path, monkeypatch):
    col = make_colab(tmp_path)
    _store_fake_secrets(tmp_path / "data", monkeypatch)
    known = col.known_secrets()
    assert {FAKE["ai"], FAKE["webhook"], FAKE["datasource"], FAKE["password"]} <= known
    assert "password" not in known                                # 设置值 "password" 不当成密钥
    assert set(FAKE_DB.values()) | {DISCORD_TOKEN, "FAKEtok123456789"} <= known      # 库里的、网址里的令牌
    assert NOT_SECRET not in known and "https://api.telegram.org" not in known     # secrets 列以外的不看
    (col.files_dir / "prices.csv").write_bytes(PRICES)
    nb = normalize({"cells": [{"cell_type": "code", "source": "print(open('prices.csv').read()[:20])"}]})
    jobs = [col.export_job(toy_job())["job_id"], col.export_notebook("abcdef123456", nb, "看看", ["prices.csv"])["job_id"]]
    secrets = [v.encode() for v in list(FAKE.values()) + list(ENV.values()) + list(FAKE_DB.values())]
    for job_id in jobs:
        for blob in _everything(col, job_id):
            assert not any(s in blob for s in secrets)


def test_a_stored_secret_typed_into_the_export_is_refused(tmp_path, monkeypatch):
    col = make_colab(tmp_path)
    _store_fake_secrets(tmp_path / "data", monkeypatch)
    nb = normalize({"cells": [{"cell_type": "code", "source": f"client = make_client('{FAKE['ai']}')"}]})
    with pytest.raises(RuntimeProblem, match="存在 QPan金融终端里的密钥") as err:
        col.export_notebook("abcdef123456", nb, "带了密钥", [])
    assert FAKE["ai"] not in str(err.value)                        # 说明里不复述密钥
    for typed in (FAKE_DB["telegram"], DISCORD_TOKEN, FAKE_DB["feishu_sign"]):      # 助手存的通知渠道密钥也认得出
        cell = normalize({"cells": [{"cell_type": "code", "source": f"send('{typed}', 'hi')"}]})
        with pytest.raises(RuntimeProblem, match="存在 QPan金融终端里的密钥") as err:
            col.export_notebook("abcdef123456", cell, "带了通知渠道的密钥", [])
        assert typed not in str(err.value)
    with pytest.raises(RuntimeProblem, match="存在 QPan金融终端里的密钥"):
        col.export_job(toy_job(params={"segments": 4, "alpha": 0.3, "token": FAKE["datasource"]}))
    (col.files_dir / "conf.txt").write_text(f"hook={FAKE['webhook']}\n", encoding="utf-8")
    ok = normalize({"cells": [{"cell_type": "code", "source": "print(1)"}]})
    with pytest.raises(RuntimeProblem, match="数据文件「conf.txt」里有"):
        col.export_notebook("abcdef123456", ok, "带了密钥", ["conf.txt"])
    assert col.list() == []
    # 不是存下的密钥、只是像密钥的写法：照样导出，但提醒
    looks = normalize({"cells": [{"cell_type": "code", "source": 'api_key = "abcd1234efgh5678"\nprint(1)'}]})
    exp = col.export_notebook("abcdef123456", looks, "像密钥", [])
    assert any("像是写着一个密钥" in w for w in exp["warnings"])


# -------------------------------------------------------------- 笔记本 ----

NB_CELLS = [
    {"cell_type": "markdown", "source": "# 算个平均"},
    {"cell_type": "code", "source": "import csv\nrows = list(csv.DictReader(open('prices.csv', encoding='utf-8')))"},
    {"cell_type": "code", "source": "avg = sum(float(r['close']) for r in rows) / len(rows)\nprint(round(avg, 4))",
     "outputs": [{"output_type": "stream", "name": "stdout", "text": "旧的输出\n"}], "execution_count": 7},
    {"cell_type": "code", "source": "import os\nos.makedirs('out', exist_ok=True)\n"
                                    "open('out/avg.txt', 'w').write(str(round(avg, 4)))"},
    {"cell_type": "code", "source": "   \n"},
]


def _avg() -> str:
    rows = PRICES.decode().strip().splitlines()[1:]
    return str(round(sum(float(r.split(",")[1]) for r in rows) / len(rows), 4))


def test_a_notebook_goes_to_colab_and_its_new_files_come_back(tmp_path):
    col = make_colab(tmp_path)
    (col.files_dir / "prices.csv").write_bytes(PRICES)
    nb = normalize({"cells": NB_CELLS})
    plan = col.plan_notebook(nb)
    assert plan["code_cells"] == 3 and plan["text_cells"] == 1 and plan["uses_q"] is False
    assert [f["name"] for f in plan["files"]] == ["prices.csv"]
    exp = col.export_notebook("abcdef123456", nb, "算平均", ["prices.csv"])
    job_id = exp["job_id"]
    assert job_id.startswith("notebook-") and exp["meta"] == {"notebook": "abcdef123456", "name": "算平均"}
    nb_path, data_zip = exported(col, job_id)
    assert data_zip is None                                        # 小文件打进了笔记本
    cells = json.loads(nb_path.read_text(encoding="utf-8"))["cells"]
    assert [c["cell_type"] for c in cells][-6:] == ["markdown", "code", "code", "code", "code", "code"]
    assert all(c.get("outputs", []) == [] for c in cells)          # 旧的输出清掉了

    out = run_harness(tmp_path, nb_path, ipython=True)
    assert out["ok"], out["stderr"]
    assert _avg() in out["stdout"]
    info = col.import_result(Path(out["downloads"][0]).read_bytes())
    assert f"colab/{job_id}" in info["text"]
    back = col.files_dir / "colab" / job_id
    assert (back / "out" / "avg.txt").read_text() == _avg()
    assert not (back / "prices.csv").exists()                      # 带上去的数据没改过，不带回来


def test_notebook_cells_changed_or_added_in_colab_are_caught(tmp_path):
    col = make_colab(tmp_path)
    (col.files_dir / "prices.csv").write_bytes(PRICES)
    job_id = col.export_notebook("abcdef123456", normalize({"cells": NB_CELLS}), "算平均", ["prices.csv"])["job_id"]
    nb_path, _ = exported(col, job_id)
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    cid = next(c["id"] for c in nb["cells"] if c["source"].startswith("avg = sum"))
    edited = edit_cell(nb_path, tmp_path / "edited.ipynb", cid, "len(rows)", "(len(rows) - 1)")
    out = run_harness(tmp_path, edited, ipython=True)
    assert not out["ok"] and out["cell"] == "kanpan-pack"
    assert "还没成功跑过，或者在 Colab 上改过：第 2 格（avg = sum" in out["error"]
    out = run_harness(tmp_path, nb_path, name="extra", ipython=True, extra="print('看一眼')")
    assert not out["ok"] and "另外跑过 1 格导出里没有的代码" in out["error"]
    out = run_harness(tmp_path, nb_path, name="anyway", ipython=True, extra="print('看一眼')", allow_changes=True)
    assert out["ok"], out["stderr"]
    with pytest.raises(RuntimeProblem, match="代码和导出时不一样"):
        col.import_result(Path(out["downloads"][0]).read_bytes())
    out = run_harness(tmp_path, nb_path, name="plain", ipython=False)      # 不在 IPython 里：没法核对
    assert not out["ok"] and "不在 IPython 里" in out["stdout"]


def test_q_is_missing_on_colab_and_says_why(tmp_path):
    col = make_colab(tmp_path)
    nb = normalize({"cells": [{"cell_type": "code", "source": "bars = q.data(pool='hs300')"}]})
    assert col.plan_notebook(nb)["uses_q"] is True
    exp = col.export_notebook("abcdef123456", nb, "用 q", [])
    assert any("用到了 q" in w for w in exp["warnings"])
    out = run_harness(tmp_path, exported(col, exp["job_id"])[0], ipython=True)
    assert not out["ok"] and "q 是 QPan金融终端里的研究接口" in out["error"]


# ------------------------------------------------------------- 收源码 ----

def test_collect_sources_follows_imports_inside_the_package(tmp_path):
    code, third = collect_sources(["toyjob.train"], root=TOY)
    assert sorted(code) == ["toyjob/__init__.py", "toyjob/mathx.py", "toyjob/train.py"] and third == []
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "sub" / "__init__.py").write_text("from .. import base\n")
    (pkg / "base.py").write_text("import json\n")
    (pkg / "entry.py").write_text("import numpy as np\n\ndef f():\n    from .sub import thing\n    import pandas\n")
    (pkg / "sub" / "thing.py").write_text("from pkg.base import *\n")
    code, third = collect_sources(["pkg.entry"], root=tmp_path)
    assert sorted(code) == ["pkg/__init__.py", "pkg/base.py", "pkg/entry.py", "pkg/sub/__init__.py", "pkg/sub/thing.py"]
    assert third == ["numpy", "pandas"]
    with pytest.raises(RuntimeProblem, match="找不到模块"):
        collect_sources(["pkg.nope"], root=tmp_path)


def test_the_helper_round_trips_awkward_sources(tmp_path):
    for text in ["a = '''x'''\n", "s = 'tail'", "path = 'C:\\\\new\\\\'\n", "\n\nlead\n", "x = 1\r\ny = 2\r\n", "中文 = '好'\n"]:
        lit = colab_mod._literal(text)
        assert eval(lit)[1:] == text                                # write_source 去掉第一个换行
    with pytest.raises(ValueError):
        helper.check_relpath("../x")
    for bad in ["a/../b", "/abs", "a\\b", "CON.txt", "x:y", "trail.", " lead"]:
        with pytest.raises(ValueError):
            helper.check_relpath(bad)
    assert helper.check_relpath("big/weights.json") == "big/weights.json"


# ---------------------------------------------------------------- HTTP ----

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        tok = c.get("/api/runtime/token").json()["token"]
        c.headers.update({"Origin": "http://localhost:8000", TOKEN_HEADER: tok})
        yield c


def test_the_page_routes_export_download_and_import(client, tmp_path):
    assert client.post("/api/runtime/settings", json={"enabled": True}).json()["enabled"] is True
    nb_id = client.post("/api/runtime/notebooks", json={"name": "算平均", "notebook": {"cells": NB_CELLS}}).json()["id"]
    files_dir = tmp_path / "data" / "runtime" / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "prices.csv").write_bytes(PRICES)
    plan = client.get(f"/api/runtime/notebooks/{nb_id}/colab").json()
    assert plan["code_cells"] == 3 and plan["files"][0]["name"] == "prices.csv"
    exp = client.post(f"/api/runtime/notebooks/{nb_id}/colab", json={"files": ["prices.csv"]}).json()
    job_id = exp["job_id"]
    assert client.get("/api/runtime/colab").json()["exports"][0]["job_id"] == job_id
    resp = client.get(f"/api/runtime/colab/{job_id}/files/{job_id}.ipynb")
    assert resp.status_code == 200 and "attachment" in resp.headers["content-disposition"]
    nb_path = tmp_path / f"{job_id}.ipynb"
    nb_path.write_bytes(resp.content)
    out = run_harness(tmp_path, nb_path, ipython=True)
    assert out["ok"], out["stderr"]
    blob = Path(out["downloads"][0]).read_bytes()

    # 导回不要求运行环境开着（研究页的训练任务也走这里），门槛的其余几条照样要过
    assert client.post("/api/runtime/settings", json={"enabled": False}).json()["enabled"] is False
    bare = client.post("/api/runtime/colab/import", content=blob, headers={TOKEN_HEADER: "nope"})
    assert bare.status_code == 403
    resp = client.post("/api/runtime/colab/import", content=blob, headers={"Content-Type": "application/zip"})
    assert resp.status_code == 200, resp.text
    assert (files_dir / "colab" / job_id / "out" / "avg.txt").read_text() == _avg()
    junk = client.post("/api/runtime/colab/import", content=b"junk", headers={"Content-Type": "application/zip"})
    assert junk.status_code == 409 and "这不是压缩包" in junk.json()["error"]
    assert client.get(f"/api/runtime/colab/{job_id}/files/..%2Fexport.json").status_code == 404
    assert client.delete(f"/api/runtime/colab/{job_id}").json() == {"ok": True}
    assert client.get("/api/runtime/colab").json()["exports"] == []


def test_notify_channels_saved_by_the_assistant_block_an_export(client):
    """照助手模块自己的接口存通知渠道（存进 agent.db），导出时认得出那几样密钥：表名、列名改了这条会挂。"""
    assert client.post("/api/runtime/settings", json={"enabled": True}).json()["enabled"] is True
    channels = [("telegram", {"bot_token": FAKE_DB["telegram"], "chat_id": "12345"}),
                ("discord", {"webhook": FAKE_DB["discord"]}),
                ("feishu", {"webhook": FAKE_DB["feishu"], "sign_secret": FAKE_DB["feishu_sign"]}),
                ("pushplus", {"token": FAKE_DB["pushplus"]})]
    for kind, values in channels:
        resp = client.post("/api/agent/notify/channels", json={"kind": kind, "name": f"{kind} 测试", "values": values})
        assert resp.status_code == 200, resp.text
    for typed in (FAKE_DB["telegram"], DISCORD_TOKEN, FAKE_DB["feishu_sign"], FAKE_DB["pushplus"]):
        cells = [{"cell_type": "code", "source": f"send('{typed}', '收盘了')"}]
        nb_id = client.post("/api/runtime/notebooks", json={"name": "发通知", "notebook": {"cells": cells}}).json()["id"]
        resp = client.post(f"/api/runtime/notebooks/{nb_id}/colab", json={"files": []})
        assert resp.status_code == 409 and "存在 QPan金融终端里的密钥" in resp.json()["error"], resp.text
        assert typed not in resp.text
    assert client.get("/api/runtime/colab").json()["exports"] == []


def test_runtime_publishes_its_colab_for_modules_registered_earlier(tmp_path, monkeypatch):
    # 研究模块比运行环境先注册，拿不到 app.state.runtime；它先订阅 runtime.colab，运行环境建好以后发一次
    from stockagent.server import registry

    seen = []
    original = registry.EventBus.publish

    def spy(self, topic, payload=None):
        seen.append((topic, payload))
        return original(self, topic, payload)

    monkeypatch.setattr(registry.EventBus, "publish", spy)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    app = create_app(settings)
    got = [p for t, p in seen if t == "runtime.colab"]
    assert len(got) == 1 and got[0]["colab"] is app.state.runtime.colab
    app.state.runtime.kernels.close()
    app.state.runtime.close()


# ------------------------------------------------- 改名以前导出的 ----
# 2026-12-19 改名（看盘助手 → QPan金融终端）。在那以前导出、还在 Colab 上跑着或者跑完还没导回的笔记本，升级以后照样要导得回来。
# 素材是用 0.2.0 的代码导出的（tests/runtime_fixtures/colab_v0_2_0，怎么造的见那里的 make.py），里面的辅助代码还是旧的。

OLD_EXPORTS = FIX / "colab_v0_2_0"


def old_export(col: Colab, prefix: str) -> str:
    """把 0.2.0 导出的那份放进导出目录：像是改名以前导出的，升级以后才导回。"""
    src = next(OLD_EXPORTS.glob(f"{prefix}-*"))
    shutil.copytree(src, col.root / src.name)
    nb = (src / f"{src.name}.ipynb").read_text(encoding="utf-8")
    assert "KANPAN = Kanpan(MANIFEST)" in nb and "# [看盘助手]" in nb and "QPan" not in nb     # 真是旧代码导出的
    return src.name


def test_names_both_sides_of_a_colab_round_trip_rely_on_stay_put():
    # 旧笔记本的最后一格照这两样打包，导回的一方照这两样认：改了哪一样，改名以前导出的就导不回来了
    assert helper.RESULT_NAME == "kanpan_result.json" and helper.FORMAT == 1


def test_a_training_job_exported_before_the_rename_still_comes_back(tmp_path, monkeypatch):
    col = make_colab(tmp_path)
    seen = []
    col.on_import("toy", lambda imp: seen.append((imp.result, imp.files["curve.csv"].read_bytes()))
                  or {"text": "记成了一次运行"})
    job_id = old_export(col, "toy")
    assert col.get(job_id)["title"] == "小训练"
    nb_path, data_zip = exported(col, job_id)
    out = run_harness(tmp_path, nb_path, uploads=[data_zip])
    assert out["ok"], out["stderr"]
    info = col.import_result(Path(out["downloads"][0]).read_bytes())
    assert info["again"] is False and info["text"] == "记成了一次运行"
    assert seen == [local_run(tmp_path, monkeypatch)]


def test_a_notebook_exported_before_the_rename_still_comes_back_and_is_still_checked(tmp_path):
    col = make_colab(tmp_path)
    job_id = old_export(col, "notebook")
    nb_path, data_zip = exported(col, job_id)
    assert data_zip is None
    out = run_harness(tmp_path, nb_path, ipython=True)
    assert out["ok"], out["stderr"]
    assert _avg() in out["stdout"]
    info = col.import_result(Path(out["downloads"][0]).read_bytes())
    assert f"colab/{job_id}" in info["text"]
    assert (col.files_dir / "colab" / job_id / "out" / "avg.txt").read_text() == _avg()
    # 在 Colab 上多跑了别的代码、又硬要打包（旧笔记本里叫 KANPAN.allow_changes）：照样拦下
    out = run_harness(tmp_path, nb_path, name="anyway", ipython=True, extra="print('看一眼')", allow_changes=True)
    assert out["ok"], out["stderr"]
    with pytest.raises(RuntimeProblem, match="代码和导出时不一样"):
        col.import_result(Path(out["downloads"][0]).read_bytes())
