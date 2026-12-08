"""研究模块导出的 Colab 笔记本在一个干净的进程里一格一格跑（tests/test_research_colab.py 用）。

用法：python -I colab_run.py <配置.json>，配置和 tests/runtime_fixtures/colab_harness.py 一样（google.colab 用它的替身，
照 colabtools 的源码写的）。和它不一样的两处：
- 研究模块的训练要 numpy、pandas（Colab 上自带），所以用 python -I（不读 PYTHON* 环境变量、不把脚本所在的目录和
  当前目录放进 sys.path、不用用户自己的 site-packages），不加 -S；
- 导出的源码本身就是 stockagent 包，所以不是一概不许 import stockagent，而是**只许从导出的源码**（KANPAN_ROOT 下面）
  import：仓库里的、装进环境的，一律 ImportError。这样跑通就说明笔记本自带了要用的一切。
"""

import importlib.machinery
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "runtime_fixtures"))
import colab_harness as base  # noqa: E402


class _OnlyExported(object):
    def find_spec(self, name, path=None, target=None):
        if name != "stockagent" and not name.startswith("stockagent."):
            return None
        root = os.path.realpath(os.environ["KANPAN_ROOT"])
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        origin = os.path.realpath(spec.origin) if spec is not None and spec.origin else ""
        if not origin.startswith(root + os.sep):
            raise ImportError("测试里 stockagent 只能从导出的源码 import：%s" % (origin or name))
        return spec


base._NoStockagent = _OnlyExported

if __name__ == "__main__":
    base.main()
