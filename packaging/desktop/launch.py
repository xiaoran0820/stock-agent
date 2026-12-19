"""电脑版安装包的入口（PyInstaller 从这里开始打包）：用原生窗口打开 QPan金融终端，见 stockagent/desktop.py。

同一个程序还有第二种启动方式：第一个参数是 RUNTIME_WORKER_FLAG 时不开窗口，当"运行环境"的工作进程用
（跑用户的 Python：笔记本、Python 指标和策略，见 stockagent/server/runtime/ 和 docs/tx-runtime-notes.md）。
安装包里没有单独的 Python 解释器，要起工作进程只能再启动一次自己，所以入口要在开窗口之前认这个参数。
运行环境靠 sys.modules["__main__"].RUNTIME_WORKER_FLAG 判断入口接没接上：没接上就不起进程（免得再开出一个窗口），
页面如实说"这个安装包还不能跑 Python"。这个常量的名字和值改了，那边要跟着改。
"""

import sys

RUNTIME_WORKER_FLAG = "--kanpan-runtime-worker"

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == RUNTIME_WORKER_FLAG:
        from stockagent.server.runtime.worker import main as worker_main

        sys.exit(worker_main(sys.argv[2:]))
    from stockagent.desktop import main

    main()
