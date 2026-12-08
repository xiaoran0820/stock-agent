"""运行环境（终端版改造里 TalyxTerminal「跑 Python」「笔记本」「软件包」「从文件安装模块」的对应物，2026-12-08 起，会话 tx-runtime）。

接口说明在 docs/tx-runtime-notes.md。各文件：
    codec.py      值怎么过进程边界（一行 JSON 的头 + 原始字节，不用 pickle）
    worker.py     工作进程本身：跑代码、收输出、中断（只用标准库起步，这个包的 __init__ 也不能 import 重东西）
    process.py    服务这边：起工作进程（源码运行 / 安装包）、收发消息、去掉环境里的凭据
    gate.py       安全开关：开关、只认本机、核对 Origin、页面的口令
    service.py    给别的模块的 Python 接口：run()、session()
    api.py        路由（/api/runtime/…），register(deps)

注意：工作进程启动时会 import 这个包，所以这里只放说明，不 import 任何东西。
"""
