"""电脑版安装包的入口（PyInstaller 从这里开始打包）：用原生窗口打开看盘助手，见 stockagent/desktop.py。"""

from stockagent.desktop import main

if __name__ == "__main__":
    main()
