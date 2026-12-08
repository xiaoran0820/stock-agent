pip 的真实输出（tests/test_runtime_packages.py 用来核对 explain_failure 这些读输出的函数）。

2026-12-09 在 macOS、Python 3.13.5、pip 26.3 上录的，**没有联网**：装的是测试自己造的 wheel（kanpan_demo_a、
依赖 numpy<1 的 kanpan_demo_b、假的 numpy 0.1），用 `PIP_NO_INDEX=1` + `PIP_FIND_LINKS=<本地文件夹>`；
network.txt 是把 `PIP_INDEX_URL` 指到本机一个没人听的端口（127.0.0.1:9）录的。路径换成了 /tmp/kanpan-pip。
版本表里自带的 numpy 是 2.5.5。编译失败的样子没有录（要联网取构建依赖），测试里那份是照 pip 的写法手写的。
