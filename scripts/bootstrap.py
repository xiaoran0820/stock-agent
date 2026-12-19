"""准备好虚拟环境，再启动 QPan金融终端或运行测试。Windows 上从源码运行就用它（命令里的 python 换成 py -3）。

    python scripts/bootstrap.py --open     启动服务，就绪后打开浏览器（参数原样交给 python -m stockagent）
    python scripts/bootstrap.py test       运行测试（其余参数交给 pytest）

做的事和 run.sh 一样：没有虚拟环境（.venv）就建一个，依赖清单变了（或从没装过）就安装，然后用虚拟环境里的
Python 运行。另外，虚拟环境坏了（建它的那个 Python 被卸载或升级了，或者是从别的系统拷过来的）会重建。

只用标准库，因为运行它的时候依赖还没装；写法也保持在老版本 Python 能读懂的范围，版本太旧时好把话说清楚。
"""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 10)
DOWNLOAD_URL = "https://www.python.org/downloads/"
PIP_INSTALL = ["-m", "pip", "install", "--disable-pip-version-check", "--quiet"]


class Failure(Exception):
    """准备环境失败；消息是给用户看的说明。"""


def say(text):
    print(text, flush=True)


def parse(argv):
    """返回 (模式, 交给下一步的参数)。模式是 run 或 test。"""
    if argv and argv[0] == "test":
        return "test", list(argv[1:])
    return "run", list(argv)


def venv_python(root, windows=(os.name == "nt")):
    venv = root / ".venv"
    if windows:
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def requirements_digest(root):
    """两份依赖清单的指纹，任何一份变了就要重新安装（和 run.sh 的做法一致）。"""
    digest = hashlib.sha256()
    for name in ("requirements.txt", "requirements-dev.txt"):
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


def check_python(version=sys.version_info):
    if tuple(version[:2]) < MIN_PYTHON:
        raise Failure("QPan金融终端需要 Python {}.{} 或更新的版本，当前用的是 {}（{}）。\n"
                      "请到 {} 下载安装新版本（推荐 3.13），装好后重新运行。".format(
                          MIN_PYTHON[0], MIN_PYTHON[1], ".".join(str(n) for n in version[:3]), sys.executable,
                          DOWNLOAD_URL))


def venv_works(python):
    """虚拟环境里的 Python 能不能运行、版本够不够。"""
    if not python.is_file():
        return False
    probe = "import sys; raise SystemExit(0 if sys.version_info >= {!r} else 1)".format(MIN_PYTHON)
    try:
        result = subprocess.run([str(python), "-c", probe], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def ensure_venv(root):
    python = venv_python(root)
    if venv_works(python):
        return python
    venv = root / ".venv"
    if venv.exists():
        say("虚拟环境（.venv）用不了了（建它的 Python 可能被卸载或升级过），重新建一个…")
        command = [sys.executable, "-m", "venv", "--clear", str(venv)]
    else:
        say("首次运行：创建虚拟环境（.venv）…")
        command = [sys.executable, "-m", "venv", str(venv)]
    if subprocess.call(command) != 0 or not venv_works(python):
        raise Failure("创建虚拟环境失败，上面是报错。如果 QPan金融终端正在另一个窗口里运行，先关掉它；"
                      "还不行就删掉项目里的 .venv 文件夹再试。")
    return python


def install_failed_message(windows=(os.name == "nt")):
    if windows:
        steps = ("在项目文件夹的地址栏里输入 cmd 并回车，在打开的窗口里依次运行：\n"
                 "        set PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple\n"
                 "        py -3 scripts\\bootstrap.py --open")
    else:
        steps = ("先运行\n"
                 "        export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple\n"
                 "    再在同一个终端里重新启动")
    return ("依赖安装失败，上面是 pip 的报错。常见原因：\n"
            "  · 网络连不上或太慢：可以换成国内的 PyPI 镜像（下面用的是清华大学的镜像）。" + steps + "\n"
            "  · 报错里提到 Microsoft Visual C++ 或 building wheel：这个版本的 Python 太新，"
            "有的依赖还没有现成的安装包。改装 Python 3.13 再试。")


def ensure_requirements(python, root, mode):
    requirements = root / ("requirements-dev.txt" if mode == "test" else "requirements.txt")
    stamp = root / ".venv" / ".bootstrap-{}".format(mode)
    want = requirements_digest(root)
    try:
        if stamp.read_text(encoding="utf-8").strip() == want:
            return
    except OSError:
        pass
    say("安装依赖（只在首次或依赖变化时进行，一般 1~2 分钟，网速慢时会更久，请不要关闭窗口）…")
    command = [str(python)] + PIP_INSTALL + ["-r", str(requirements)]
    if subprocess.call(command) != 0:
        # 太旧的 pip 可能认不出新的安装包格式：升级一次再试。平时不升级，少走一趟网络
        say("没有装成功，先把 pip 升级到最新版再试一次…")
        subprocess.call([str(python)] + PIP_INSTALL + ["--upgrade", "pip"])
        if subprocess.call(command) != 0:
            raise Failure(install_failed_message())
    stamp.write_text(want, encoding="utf-8")


def launch(command, root, replace=None):
    """在项目目录里运行 command，返回它的退出码。

    macOS / Linux 上直接把当前进程换成它，Ctrl+C 等信号原样送到服务。Windows 没有真正的"换成"，只能开子进程等它
    结束；Windows 会把 Ctrl+C 同时发给窗口里的每个程序，服务自己会收尾退出，这里要接着等，不能先走。
    """
    os.chdir(str(root))
    if replace is None:
        replace = os.name != "nt"
    if replace:
        os.execv(command[0], command)
    process = subprocess.Popen(command)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


def main(argv, root=ROOT, replace=None):
    mode, rest = parse(argv)
    try:
        check_python()
        python = ensure_venv(root)
        ensure_requirements(python, root, mode)
    except Failure as exc:
        say("\n{}".format(exc))
        return 1
    if mode == "test":
        command = [str(python), "-m", "pytest", "tests", "-q"] + rest
    else:
        command = [str(python), "-m", "stockagent"] + rest
    return launch(command, root, replace)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")      # 控制台不支持中文时用 ? 代替，而不是崩溃
        except (AttributeError, ValueError):
            pass
    try:
        code = main(sys.argv[1:])
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)
