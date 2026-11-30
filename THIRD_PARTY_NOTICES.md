# 第三方组件说明

本项目MIT许可只覆盖本项目自有源码，不改变第三方组件、模型和系统组件的许可。运行包应保留本目录及各组件原许可证。

| 组件 | 用途与许可说明 |
|---|---|
| Python、Tk/Tcl、PyInstaller、Pillow、pywin32、psutil、python-multipart | 轻量桌面工具及打包。许可证副本见各运行包的third-party-licenses。PyInstaller bootloader例外按其原许可适用。 |
| Qt/PySide6、shiboken6 | 实时字幕界面，按Qt/PySide相应许可使用；运行包保留动态库及许可文件。 |
| NumPy、SciPy、PyAV/FFmpeg、ONNX Runtime、CTranslate2、SentencePiece、faster-whisper、PyAudioWPatch | 语音识别、翻译、音频采集；随包保留各发行版许可证。 |
| Systran/faster-whisper-small.en | 公共Whisper模型转换，模型卡标MIT；上游OpenAI Whisper许可随模型保留。 |
| gaudi/opus-mt-en-zh-ctranslate2 | 公共英中翻译模型转换，模型卡标Apache-2.0，追溯Helsinki-NLP原模型；模型卡及Apache许可随包保留。 |
| cryptography | 双机认证证书工具，保留发行版许可证。 |
| VLC | 视频服务仅通过HTTP/M3U与用户另行安装的VLC交互，不包含VLC播放器或libVLC。 |
| MinerU 2.6.5、PDF-Extract-Kit、PyMuPDF及其依赖 | PDF后端由用户另行安装，不包含在源码MIT授权或当前前端EXE内；具体许可以对应版本为准（包括PyMuPDF的AGPL/商业许可选项）。下载及再分发时须核对其要求。 |
| Windows/.NET Framework 4.8、NVIDIA驱动 | 用户系统依赖，不随包重新分发。 |
| Open-Meteo / GeoNames | 天气和城市在线数据来源，程序与文档保留来源说明。 |

公开模型来源：
- https://huggingface.co/Systran/faster-whisper-small.en
- https://huggingface.co/gaudi/opus-mt-en-zh-ctranslate2
- https://github.com/openai/whisper

此文件不是对所有第三方版本完成法律审查的声明。发布者改变依赖、二进制或分发方式时应重新核对。
