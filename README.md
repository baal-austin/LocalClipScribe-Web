# LocalClipScribe

把视频、录音和字幕整理成可以检索、校对和导出的文字资料。适合把课程做成学习笔记、从访谈中定位原话，或把会议录音整理成带时间轴的记录。

**[安装与模型配置](LOCAL_WEB.md) · [Android 客户端](android-app/README.md) · [本机工作台](http://127.0.0.1:8788/) · [本机管理中心](http://127.0.0.1:8787/)**

> 本仓库提供源代码。权重、推理程序、用户数据库、媒体和登录凭据均需自行准备。本机链接仅在你启动相应服务后可用。

## 先选部署方式

| 目标 | 需要准备 |
| --- | --- |
| 只整理已有文本、查看导入的字幕 | 安装网站与 PostgreSQL |
| 从音视频生成原始字幕 | 再配置 Whisper CPU 和 FFmpeg |
| 自动生成校正副本和笔记 | 再配置 Qwen3 本地模型 |
| 让安卓设备访问网站 | 准备自有 HTTPS 站点，或在本机 MuMu 中测试 |

## 可以做什么

| 从哪里开始 | 工作台会做什么 | 可以拿到什么 |
| --- | --- | --- |
| 视频分享链接 | 优先读取可用字幕，缺少字幕时尝试获取获准使用的音轨并转写 | 视频标题、来源链接、正文和字幕 |
| 本地音视频 | 使用已配置的识别引擎转写，保留实际时间轴 | 逐句字幕、时间定位、可选说话人编号 |
| SRT、VTT 或纯文本 | 直接导入已有文字，无须重新识别语音 | 原文、校正副本和 AI 笔记 |

- **任务管理**　支持多文件和多链接提交、排队、进度、取消、失败重试与历史查询。相同公开来源在满足复用条件时可以复用转写，必要时可选择重新识别人声。
- **阅读与导出**　原始字幕、矫正句子、矫正文章、整理与总结分开显示。支持复制、TXT、Markdown、SRT 和批量 ZIP。没有有效时间轴时不生成 SRT。
- **AI 整理**　可以自定义总结标题，在后台生成内容摘要、详细内容、核心观点、关键要点和总结。离开页面后服务继续处理。原始正文保留，可对照核实人名、数字和发言归属。
- **多人使用**　邀请注册、邮箱验证、账户额度、一次性额度码、个人任务和排行榜。管理员可管理用户、任务、存储限额、额度码与模型调度。用户移除任务不等于永久删除原始内容。

平台适配包括哔哩哔哩、抖音、小红书、微信视频号、YouTube 和 TikTok。可用性取决于网络、登录授权、地区与平台提供的媒体。仅处理有权保存和转写的内容。遇到验证或版权限制，可导入获准使用的本地文件。桌面浏览器还支持用户主动共享标签页音频。

## 在 Windows 上部署

推荐先跑通本地工作台，再接入模型。新电脑不需要先安装 CUDA 或 Docker。

### 1. 准备环境

使用普通 Windows 账户和本机 NTFS 目录。准备 Git、Python 3.11–3.14、Node.js 22.12+、npm、PostgreSQL 18、FFmpeg 和 FFprobe。将命令行工具加入 PATH。PostgreSQL 安装在非默认位置时，将环境变量 `PG_BIN` 指向包含 `initdb.exe` 和 `pg_ctl.exe` 的目录。

### 2. 首次安装

在 PowerShell 中执行以下命令。如果已下载 ZIP，请解压后直接进入项目根目录，从环境检查开始。

```powershell
git clone https://github.com/baal-austin/LocalClipScribe-Web.git
Set-Location LocalClipScribe-Web
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup-local.ps1 -CheckOnly
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup-local.ps1
```

脚本创建 Python 虚拟环境，安装依赖，构建 React 工作台和管理中心，初始化独立的 PostgreSQL 数据库并启动服务。默认数据库端口为 `55438`。已有个人数据库或虚拟环境时，请先备份并参阅[分步说明](LOCAL_WEB.md)，不要覆盖现有数据目录。

### 3. 注册并验证第一条任务

1. 打开 [工作台](http://127.0.0.1:8788/)。在资源管理器地址栏输入 `%LOCALAPPDATA%\LocalClipScribeWeb`。
2. 使用 `invite.txt` 中的邀请码注册，从本机 `mailbox.txt` 中找到对应邮箱的验证令牌，按页面提示完成验证。本机信箱不发送外部邮件。
3. 未接模型时，先用「纯文本整理」或导入字幕测试任务创建、阅读和下载。语音识别与 AI 总结需分别配置模型。
4. 接入模型后重启网站，查看[功能状态](http://127.0.0.1:8788/api/v1/features)，再上传一段短音频检查字幕和摘要。

### 4. 日常启动与停止

在项目根目录运行，停止前请等待正在处理的任务完成。启动命令占用当前窗口，其他命令可在第二个 PowerShell 窗口执行。

```powershell
# 启动本机网站
.\start-web.ps1

# 可选，启动独立管理后台
.\admin-web.cmd

# 正常停止网站。如需同时关闭本机数据库，加 -StopDatabase
.\stop-web.ps1
```

## 模型与算力

| 能力 | 模型或引擎 | 接入方式 |
| --- | --- | --- |
| CPU 转写 | Whisper large-v3-turbo | 将 ggml 权重的绝对路径写入 `whisper-model.txt`，将匹配的 whisper.cpp 程序放入 `whisper-cpu` |
| 本地 AI 整理 | Qwen3-4B Q4_K_M | 将 GGUF 文件的绝对路径写入 `qwen-model.txt`，将匹配的 llama.cpp 程序放入 `qwen-cpu` |
| 说话人标注 | Sherpa-ONNX CAM++ | 将兼容的声纹模型放到项目的 `models/speaker.onnx`，仅新转写生效 |
| GPU 推理 | Paraformer D2-A、Whisper D2-B、Qwen3 | 需要已登记的本机 GPU Worker、专用控制数据库和匹配的模型运行环境 |

前两行中的文件和目录都位于 `%LOCALAPPDATA%\LocalClipScribeWeb`。程序对模型文件和运行库组合有校验要求。请核对 [Whisper 清单](backend/app/release/windows_cpu.py)、[Qwen 清单](backend/app/release/qwen.py)及[配置说明](LOCAL_WEB.md)。说话人编号只在单条录音内有效，重叠语音和短句可能识别不准。

**新电脑部署范围**　GPU 推理需要针对目标设备单独集成。通用安装脚本不会自动部署 GPU。本公开版保留调度和推理源码，未包含私有控制库、设备登记、历史事故凭证和专机启动器。普通部署请使用 CPU。

**管理后台**　启动后打开 [管理中心](http://127.0.0.1:8787/)，使用本机个人目录中的 `admin-key.txt` 登录。在「模型与算力」中可以查看显存、切换 GPU 总开关、选择智能分流或 GPU 优先、逐模型指定运行方式。单张 GPU 同时执行一个模型任务。关掉 GPU 后，未禁用的 Whisper 和 Qwen 可使用 CPU，Paraformer 暂停。设置保存在本机 `compute.json`，切换不会强制终止正在运行的任务。

### 可选的说话人标注

安装 backend/pyproject.toml 中的依赖，将 [Sherpa-ONNX CAM++ 中英文模型](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx) 保存为仓库下的 `models/speaker.onnx`。SHA256 为 `53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b`。模型未随仓库分发。新音频识别按字幕区间在 CPU 上提取声纹，编号仅在本次录音内有效。短句、重叠语音和单条字幕中的多人对白可能漏标或错标。直接导入的字幕和历史结果不自动补标。

## 数据、备份与访问范围

- 网站使用 React、TypeScript、Vite、FastAPI 和 PostgreSQL。Android 客户端通过 WebView 访问已运行的网站，识别和摘要由服务器执行。
- 本机版只适合可信环境。请勿把管理端口、数据库、模拟信箱、密钥或用户数据目录暴露到公网。公开源码不会自动发布你的本机网站。
- 升级前先停止任务，备份数据库、私有媒体、个人配置和密钥。复制数据库目录前必须正常关闭数据库，并在独立位置验证恢复。
- 链接解析会访问对应平台。外部模型需要单独配置并确认数据外发范围。AI 结果可能有误，请以原始媒体和正文为准。
