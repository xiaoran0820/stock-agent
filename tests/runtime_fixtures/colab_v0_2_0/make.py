"""用改名以前（0.2.0，还叫「看盘助手」）的代码导出一个训练任务、一个笔记本，给 tests/test_runtime_colab.py 最后那几条测试当素材：
改名以前导出的笔记本，升级以后照样要导得回来。这个文件夹里的两个任务文件夹就是 2026-12-19 照下面跑出来的。

    git archive v0.2.0 | tar -x -C <一个新建的空目录>
    .venv/bin/python -I tests/runtime_fixtures/colab_v0_2_0/make.py <那个目录> <输出目录>

导出的内容和 tests/test_runtime_colab.py 里的 toy_job()、NB_CELLS 一样（EMBED_MAX 也照那里改成 1000：prices.csv 打进笔记本，
big/weights.json 另给压缩包，两种都走到）。重新造的话任务号会变（带日期和随机数），测试按前缀找，不用改。
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

old, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(old))

import stockagent  # noqa: E402
from stockagent.server.runtime import colab as colab_mod  # noqa: E402
from stockagent.server.runtime.colab import Colab, Job, collect_sources  # noqa: E402
from stockagent.server.runtime.notebooks import normalize  # noqa: E402

assert Path(stockagent.__file__).resolve().is_relative_to(old), stockagent.__file__
assert stockagent.__version__ == "0.2.0", stockagent.__version__
colab_mod.EMBED_MAX = 1000

PRICES = ("date,close\n" + "".join(f"2026-01-{d:02d},{10 + (d * 7) % 5 + d / 10:.2f}\n" for d in range(1, 29))).encode()
WEIGHTS = json.dumps([round(0.5 + (i % 7) / 10, 2) for i in range(400)]).encode()
NB_CELLS = [
    {"cell_type": "markdown", "source": "# 算个平均"},
    {"cell_type": "code", "source": "import csv\nrows = list(csv.DictReader(open('prices.csv', encoding='utf-8')))"},
    {"cell_type": "code", "source": "avg = sum(float(r['close']) for r in rows) / len(rows)\nprint(round(avg, 4))",
     "outputs": [{"output_type": "stream", "name": "stdout", "text": "旧的输出\n"}], "execution_count": 7},
    {"cell_type": "code", "source": "import os\nos.makedirs('out', exist_ok=True)\n"
                                    "open('out/avg.txt', 'w').write(str(round(avg, 4)))"},
    {"cell_type": "code", "source": "   \n"},
]

with tempfile.TemporaryDirectory() as tmp:
    data = Path(tmp) / "data"
    files = data / "runtime" / "files"
    files.mkdir(parents=True)
    col = Colab(data / "runtime" / "colab", files_dir=files, settings_dir=data)
    code, _ = collect_sources(["toyjob.train"], root=old / "tests" / "runtime_fixtures" / "colab_job")
    job = col.export_job(Job(kind="toy", title="小训练", code=code, entry="toyjob.train:main",
                             params={"segments": 4, "alpha": 0.3},
                             data={"prices.csv": PRICES, "big/weights.json": WEIGHTS},
                             describe=["28 天的收盘价"], meta={"who": "test"}))
    (files / "prices.csv").write_bytes(PRICES)
    nb = col.export_notebook("abcdef123456", normalize({"cells": NB_CELLS}), "算平均", ["prices.csv"])
    out.mkdir(parents=True, exist_ok=True)
    for exp in (job, nb):
        shutil.copytree(col.root / exp["job_id"], out / exp["job_id"])
        print(exp["job_id"], [f["name"] for f in exp["files"]])
