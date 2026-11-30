# 构建说明

源码位于 `source/`，Windows运行包位于 `packages/windows-x64/`。各工具可以单独复制完整文件夹使用。

- 03、04、05、07来自同一轻工具箱代码基线，保留各自完整源码和独立入口；`run.py`只启动当前工具，不自动启动其他工具或读取旧工具箱数据。
- 01视频服务、08打印管理：Python 3.12、PyInstaller，按各自入口构建。
- 02时钟、09磁盘透镜：Windows .NET Framework 4.8；运行各工具的 `build.ps1`。磁盘透镜支持 `-Checks`，时钟支持 `--self-test 输出.txt`。
- 10认证通信：安装其requirements.txt后，`pyinstaller --onefile --console --name secure-link secure_link.py`。必须使用控制台构建，便于配对和服务管理。
- 06实时字幕：独立Python 3.12环境安装requirements.txt及PyInstaller，再运行 `scripts/caption.spec`；模型可用 `download_models.py` 下载，放到运行包的 `models/`。不要复制本机虚拟环境。
- 05 PDF：前端已打包。初次使用仍需Python 3.12与MinerU解析环境，运行运行包中的 `安装解析环境.cmd`。安装脚本创建独立venv并下载官方模型；此项不是包含全部解析模型的离线包。

默认PDF API端口18876，避免与旧轻工具箱冲突。API密钥由用户自己配置 `DEEPSEEK_API_KEY`，不从其他项目或密钥库借用。Magpie为可选接口，需要用户自行安装和登录；也可在界面选择Google翻译。

`scripts/build-windows.ps1`提供轻工具及C#项目的构建入口。完整构建前请先安装所需依赖；当前包只在这台Windows电脑核验，尚未进行干净虚拟机验收。
