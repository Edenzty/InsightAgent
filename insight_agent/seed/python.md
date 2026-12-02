# Python 工程运行手册

## 相对导入错误
attempted relative import with no known parent package 常见于直接运行包内模块。应从项目根目录以 python -m 包名 启动，确保解释器能够识别包结构。

## 虚拟环境
使用项目自己的 .venv 解释器安装和运行依赖。检查 python -m pip 对应的解释器，不要混用全局 Python 与另一个项目的 site-packages。

## VS Code 调试
在调试配置使用 module 而不是指向包内文件的 program；cwd 指向项目根目录，python 指向本项目虚拟环境。断点应设置在实际使用的代码路径中。
