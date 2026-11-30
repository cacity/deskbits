# DeskBits

十个面向 Windows 的实用工具，按需独立使用。

[下载 Windows 运行包](https://github.com/cacity/deskbits/releases/latest) · [构建说明](docs/BUILD.md) · [第三方组件](THIRD_PARTY_NOTICES.md)

| 目录 | 工具 | 使用方式 |
|---|---|---|
| 01-vlc-video | VLC视频服务 | 选文件夹，启动服务，将M3U地址交给VLC |
| 02-flip-clock | 翻页时钟 | 离线时钟；Obsidian日程和外部热点源可选 |
| 03-lan-share | 局域网共享 | 文件上传下载、随机链接、可选访问密码 |
| 04-clipboard | 剪贴板历史 | 文字、图片、富文本、Markdown历史与恢复 |
| 05-pdf-translation | PDF转换与翻译 | PDF转Markdown、批量翻译和历史；初次安装解析环境 |
| 06-live-caption | 实时字幕翻译 | 系统声音英译中；含CPU运行环境与公开模型 |
| 07-taskbar-monitor | 任务栏监控与天气 | CPU/GPU/内存/天气与城市、样式设置 |
| 08-print-queue | 打印任务管理 | 查看任务，多选取消和刷新 |
| 09-disklens | 磁盘透镜 | 占用树图、大文件定位、快照 |
| 10-secure-link | 双电脑认证通信 | 命令行配对、HTTPS认证与文件传输 |

## 文件布局

- `source/`：按工具存放的源码，不含模型、虚拟环境、个人数据和EXE。
- `packages/windows-x64/`：按工具存放的运行包，每个工具有说明文件。
- `archives/`：源码ZIP、各工具ZIP和运行包合集ZIP，适合本地备份或发布附件。
- `scripts/`：构建及验证辅助脚本。
- `docs/`：构建、功能与依赖说明。

Windows 10/11 x64。时钟和磁盘透镜需要系统.NET Framework 4.8。字幕包含公开模型，体积明显较大；PDF解析模型按需安装。天气、在线翻译等网络功能依赖对应服务；本地功能不要求登录合集账号。

运行数据隔离于原有工具：主要写入 `%LOCALAPPDATA%/DeskBits`，不会带入原剪贴板历史、密钥或日程。时钟的日程与热点默认关闭，用户自行设置来源；热点显示不等于程序自带独立采集器。磁盘透镜的快照仍由用户在运行目录保存。

源码使用MIT许可；第三方依赖、模型和系统组件保留各自许可，见 `THIRD_PARTY_NOTICES.md`。PDF等可选后端依赖的授权不被本项目MIT许可覆盖。源码通过本仓库提供，Windows 运行包见 Releases。
