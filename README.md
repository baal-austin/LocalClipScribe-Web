# LocalClipScribe · 把视频和录音整理成文字

你可以用它给课程视频做字幕，把访谈录音变成逐句文字，或请本机 AI 整理笔记。安装后，用浏览器打开工作台就能操作。

**第一次用，建议先完成第 1～6 步。** 你会在自己的电脑上打开网站、注册账号、导入一份示例字幕，再把它下载成记事本能打开的文字。这个过程不需要显卡、付费 API、GitHub 账号或编程经验。

| 你想做什么 | 从这里开始 |
| --- | --- |
| 从没装过，想跟着做一遍 | [第 1 步，下载和解压](#download) |
| 别人已经给了你一个可用的网站地址 | 直接打开对方给的网址，请站点管理员提供注册方式。不要在自己电脑上找对方的邀请码文件 |
| 已经装好，今天想重新打开 | [第 7 步，启动、停止和备份](#daily) |
| 上传 MP4、MP3，让电脑听声音写字幕 | [第 8 步，安装 Whisper](#whisper) |
| 校正文字、提取观点、生成摘要 | [第 9 步，安装 Qwen3](#qwen) |
| 粘贴视频链接、批量下载、兑换额度 | [第 10 步，日常用法](#use) |
| 管理用户、额度、模型，或连接安卓设备 | [第 11 步，管理和安卓](#admin) |
| 遇到红字、网站打不开 | [按现象查找解决办法](#help) |

> **下载前先看**　这里提供的是 Windows 本机版源码，需要安装运行环境。下载 ZIP 后没有一个能直接双击安装全部功能的 EXE。语音转文字和 AI 总结需要另外下载两个不同的模型。公开版没有专机 GPU 控制器，请使用 CPU 路径。网页中的 GPU 开关不能单独开通显卡推理。

**完成第 6 步后，你会看到这样的页面。** 图中两句话来自仓库附带的示例字幕，时间轴也来自该文件。

![示例任务的结果页，上方是两条带时间的字幕，下方是正文和下载按钮](docs/guide/result.png)

<a id="download"></a>
## 第 1 步　下载软件，找到正确的文件夹

下面按常见的 Windows 10 / 11、Intel 或 AMD 64 位电脑讲解。全程用自己的普通 Windows 账户操作。安装基础软件时，Windows 可能会弹出权限确认框，请先核对发布者。

1. 点击 **[下载 LocalClipScribe-Web 压缩包](https://github.com/baal-austin/LocalClipScribe-Web/archive/refs/heads/main.zip)**。也可以在仓库首页点绿色的 **Code**，再点 **Download ZIP**。
2. 按 `Ctrl + J` 看浏览器的下载列表。找到 `LocalClipScribe-Web-main.zip`，点文件夹图标，打开它所在的位置。
3. 右键点击 ZIP，选 **全部解压缩** 或 **全部提取**。解压到自己有写入权限的普通文件夹，例如「文档」。等进度条结束。
4. 打开解压出来的文件夹。有时外面还套着一层同名文件夹，继续点进去，直到你在**同一个窗口**看到下面这些项目。
5. 保留这个文件夹。以后启动、停止和管理网站都要回到这里。建议右键文件夹，选择「固定到快速访问」。

~~~text
LocalClipScribe-Web-main
├─ backend          网站后台程序
├─ frontend         你在浏览器里看到的页面
├─ docs             教程图片和示例字幕
├─ android-app      安卓客户端源码，第一次安装先不用管
├─ setup-local.ps1  首次安装
├─ start-web.ps1    日常启动
├─ stop-web.ps1     正常停止
└─ admin-web.cmd    管理中心
~~~

**看不到 .ps1 或 .cmd？** 在资源管理器点「查看 → 显示 → 文件扩展名」。Windows 10 可在「查看」栏直接勾选「文件扩展名」。如果窗口上方仍显示「全部解压缩」，你可能还在压缩包里面。

<a id="tools"></a>
## 第 2 步　安装四个基础工具

它们分别负责运行后台、生成网页、保存任务和读取音视频。已经装过的工具，可先用[第 3 步](#check)的命令检查，只补缺少的部分。

### 2.1 Python，运行网站后台

1. 打开 [Python 官方 Windows 下载页](https://www.python.org/downloads/windows/)。推荐选择 **Python 3.13.x** 的常规 64 位安装包，项目支持 3.11 至 3.14。
2. 在对应版本下点 **Windows installer (64-bit)**。不要选嵌入式压缩包、ARM64 或预览版本。
3. 打开安装程序。如果看到 **Add python.exe to PATH**，先勾选，再点 **Install Now**。这一步是让电脑能够找到 `python` 命令。
4. 看到安装成功后关闭窗口。

### 2.2 Node.js，生成网页

1. 打开 [Node.js 官方下载页](https://nodejs.org/en/download)。选 **LTS** 长期支持版本，版本号要在 **22.12.0 或以上**。
2. 选 **Windows → x64 → Windows Installer (.msi)**，下载安装包。
3. 双击安装。保留默认的 npm 和 PATH 选项，按提示完成安装。如果询问是否额外安装原生模块编译工具，第一次可以不勾选。

### 2.3 PostgreSQL 18，保存账号和任务

1. 打开 [PostgreSQL 官方 Windows 下载页](https://www.postgresql.org/download/windows/)，点 **Download the installer**，会进入 EDB 安装器页面。
2. 找到 **18.x** 那一行，下载 **Windows x86-64** 版本。
3. 安装时建议保留默认目录 `C:\Program Files\PostgreSQL\18`。保留 **PostgreSQL Server** 和 **Command Line Tools**。本教程不需要打开 pgAdmin。
4. 安装器要求给 `postgres` 设置密码时，自行设置并妥善记录。这个密码与稍后的网站登录密码、邀请码和管理密钥都不同。
5. 安装器的端口若默认是 `5432`，且没有冲突，保持默认。**不要在安装器里填 55438**。项目会另外初始化一个使用 `55438` 的本机数据库。
6. 完成后可以取消勾选 Stack Builder。打开资源管理器，进入 `C:\Program Files\PostgreSQL\18\bin`，确认能看见 `initdb.exe` 和 `pg_ctl.exe`。

如果你已安装其他版本的 PostgreSQL，请保留原来的数据和服务。若 18 安装在其他位置，见[自定义数据库路径](#pgpath)。

### 2.4 FFmpeg，读取音频和视频

1. 从 [FFmpeg 官网的 Windows 下载入口](https://ffmpeg.org/download.html) 进入 [gyan.dev 的 Windows 构建页](https://www.gyan.dev/ffmpeg/builds/)。按 `Ctrl + F` 搜索 `ffmpeg-release-essentials.zip`，点击下载 ZIP。
2. 右键 ZIP，选择「全部解压缩」。打开里面的 `bin` 文件夹，确认同时有 `ffmpeg.exe` 和 `ffprobe.exe`。
3. 把这个解压后的工具文件夹放在一个长期保留的位置。**放好以后**再进入 `bin`，按 `Alt + D` 选中地址栏，按 `Ctrl + C` 复制整个路径。它可能长得像 `D:\Tools\ffmpeg-版本号-essentials_build\bin`，请用你电脑上的实际路径。
4. 按 Windows 键，搜索「编辑账户的环境变量」。在上半部分的**用户变量**里选择 `Path`，点「编辑 → 新建」，粘贴刚才的文件夹路径。如果没有 Path，点「新建」，变量名填 `Path`，变量值填刚才复制的路径。
5. 逐层点「确定」。**不要删掉原有的条目**。关闭之前打开的命令行窗口，下一步重新开一个。

<a id="check"></a>
## 第 3 步　检查电脑是否准备好了

### 怎么打开 PowerShell

1. 回到第 1 步里能看到 `setup-local.ps1` 的文件夹。
2. 点击资源管理器顶部显示文件夹路径的**地址栏**，不是右侧的搜索框。
3. 输入 `powershell`，按回车。会出现一个命令窗口。
4. 下面的命令每次复制一行，粘贴到窗口里，按回车。只复制代码，不需要输入前面的 `PS C:\...>`。

~~~powershell
Test-Path .\setup-local.ps1
~~~

看到 **True** 就对了。看到 **False** 请先回第 1 步找对文件夹。

~~~powershell
python --version
node --version
npm.cmd --version
ffmpeg -version
ffprobe -version
~~~

前面三条应显示版本号。最后两条会输出很多行，第一行分别有 `ffmpeg version` 和 `ffprobe version` 就可以了。某条显示「无法识别」时，先修复对应工具。

然后运行项目自带的检查，**这条命令只检查环境**。请只在你确认下载自本仓库的目录中运行这些脚本。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup-local.ps1 -CheckOnly
~~~

看到 **Prerequisites located.** 表示通过。这里的 `Bypass` 仅用于本次 PowerShell 进程，无须永久修改系统执行策略。

<a id="install"></a>
## 第 4 步　首次安装并打开网站

在刚才的窗口中执行下面这一行。**只在全新安装时运行一次**。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup-local.ps1
~~~

这一步需要联网。脚本会安装程序依赖、生成网页、初始化本机数据库并启动网站。窗口滚动很多行是正常的。看到本机网址后，等到服务启动完成，**不要关闭窗口**。

打开 Edge 或 Chrome，把下面的地址粘贴到浏览器顶部地址栏，按回车。

**[http://127.0.0.1:8788/](http://127.0.0.1:8788/)**

看到 LocalClipScribe 登录页，就说明网站已经打开。`127.0.0.1` 指的是当前这台电脑。在手机上输入这个地址，手机会找它自己，无法直接访问你的电脑。

> **分清两个文件夹。** 第 1 步解压的文件夹存放程序。另一个文件夹 `%LOCALAPPDATA%\LocalClipScribeWeb` 保存账号数据库、邀请码、媒体和本机设置。**不要把第二个文件夹发给别人，也不要为了重装而删除它。**

<a id="account"></a>
## 第 5 步　注册、验证邮箱、登录

本机版把验证消息写到电脑里的一个文本文件。**不用打开邮箱网站等待邮件。**

### 5.1 找到邀请码

1. 按 `Win + R`，粘贴下面这一行，按回车。这里的 `Win` 是键盘上带 Windows 徽标的键。
2. 在打开的文件夹里双击 `invite.txt`，用记事本打开。
3. 按 `Ctrl + A` 全选，再按 `Ctrl + C` 复制。保留资源管理器窗口，等会还要回来。

~~~text
%LOCALAPPDATA%\LocalClipScribeWeb
~~~

### 5.2 填写注册表

1. 回到网站登录页，点下方的 **注册账户**。
2. 输入你自己的邮箱地址，将刚才复制的内容粘贴到「邀请码」。
3. 设置**至少 12 个字符**的独立密码，记好密码，点 **受邀注册**。

![受邀注册页，依次输入邮箱地址、邀请码和密码](docs/guide/register.png)

### 5.3 复制一次性令牌

1. 回到刚才放有 `invite.txt` 的文件夹。打开 `mailbox.txt`。如果之前已打开过，请关闭后再打开，读取最新内容。
2. 找到**你刚才注册的邮箱**对应的最新验证记录。一行中有邮箱、用途和令牌，**只复制行尾最后一整串字符**，不要复制邮箱、空格或整行。
3. 回到浏览器，把内容粘贴进「一次性令牌」，点 **验证邮箱**。页面所示有效期为 30 分钟。过期后填入邮箱，点「重新发送」，再复制最新令牌。
4. 看到验证成功后，用注册时的邮箱和密码登录。看到「工作台」和「新建任务」，就可以开始了。

![验证邮箱页，截图中的邮箱只是示例，实际请填写自己的邮箱](docs/guide/verify.png)

<a id="first"></a>
## 第 6 步　做两个小练习，不用下载模型

### 练习 A，把两句话保存成第一条任务

1. 进入「工作台」，点击 **纯文本整理**。
2. 「任务标题」填 `我的第一条任务`。在正文框粘贴下面两句话。
3. 点击 **创建文本任务**。进入任务详情后，找到「原始正文」核对文字。

~~~text
今天第一次使用 LocalClipScribe。
我想把课程录音整理成可以搜索的笔记。
~~~

![纯文本整理页，示例标题和两行正文已填写](docs/guide/text.png)

「纯文本整理」适合你已经有文字的情况。它不会从一段网址中下载视频，也不会给两句话凭空添加播放时间。没安装 AI 时，看到「仅保存原文」是正常的。

### 练习 B，导入有时间轴的字幕并下载

1. 在工作台点 **音视频上传**，再点中间的文件选择区域。
2. 找到第 1 步解压的文件夹，依次打开 `docs → guide`，选择 **example.srt**。也可以[单独下载这份示例字幕](https://raw.githubusercontent.com/baal-austin/LocalClipScribe-Web/main/docs/guide/example.srt)。如果打开后直接看到文字，按 `Ctrl + S` 保存，确认文件名没有多出 `.txt`。
3. 页面显示 `example.srt` 后点 **导入字幕**。这是很小的文本文件，界面可能显示 `0.00 MB`。

![导入字幕，确认选中 example.srt 后点击右下角的导入字幕](docs/guide/import.png)

4. 完成后应看到两条字幕，时间分别为 **0～3 秒**和 **3～6 秒**。这是文件自带的时间轴。
5. 点击 **SRT** 下载带时间的字幕；点击 **TXT** 下载纯文字；点击 **Markdown** 下载适合笔记软件的文稿。
6. 在浏览器按 `Ctrl + J`，打开刚刚下载的 TXT。能看到「我想把课程录音整理成可以搜索的笔记」就完成了。

以后在 **全部任务** 里可以找回这两条记录。任务按创建顺序排列，新任务在下面。如果你只需要管理现成的文字和字幕，接下来学会启动与停止即可，安装模型的部分可以跳过。

<a id="daily"></a>
## 第 7 步　学会关站、重新启动和备份

**日常使用只需要下面两条命令，别每天重装。** 如果你准备接入模型，先按 7.1 停止网站，放好文件后再按 7.2 启动。

### 7.1 今天用完了，怎样安全关闭

1. 到「全部任务」看看有没有还在排队、转写或生成摘要的任务。等它们完成，或只取消你确实不想做的任务。
2. 如果打开了管理员窗口，请先退出管理页面，再在运行管理后台的命令窗口里按 `Ctrl + C`。
3. 保留运行网站的窗口。回第 1 步的程序文件夹，像第 3 步一样在地址栏输入 `powershell`，打开**第二个窗口**。
4. 复制下面这条命令，按回车。看到 `Web listener stopped.` 表示网站已停止。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\stop-web.ps1
~~~

只关浏览器并不会停止网站。网站和电脑继续运行时，已提交到后台的摘要可以继续处理。关机或让电脑休眠会影响任务执行。

### 7.2 明天怎么重新打开

1. 回到能看见 `start-web.ps1` 的文件夹，在地址栏输入 `powershell`，按回车。
2. 在新开的窗口执行下面一行，保留窗口。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start-web.ps1
~~~

3. 打开 [工作台](http://127.0.0.1:8788/)，必要时按 `Ctrl + F5` 刷新。
4. 点击「全部任务」。如果能看到上次做的练习，说明你打开了同一套数据。

### 7.3 升级或换电脑前怎么备份

1. 按 7.1 结束任务并退出管理员后台。将停止命令换成下方这条，把项目自己的数据库一起正常关闭。
2. **如果出现红色报错或数据库没有停下来，先不要复制数据库文件。** 不要强制结束 PostgreSQL，也不要删除锁文件。
3. 按 `Win + R` 输入 `%LOCALAPPDATA%`，打开后**复制**整个 `LocalClipScribeWeb` 文件夹到自己保管的备份盘，文件夹名称可加上日期。里面含有私密数据，请勿上传到公开仓库。
4. 另外备份你自己放在其他目录的模型、原始媒体和程序版本。保留原件，等在独立环境确认备份能恢复再处理旧电脑。换电脑时不要直接覆盖已有同名文件夹。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\stop-web.ps1 -StopDatabase
~~~

<a id="whisper"></a>
## 第 8 步　可选：让电脑听懂音视频，生成字幕

**只有要把声音变成文字时才需要安装 Whisper。** 已经有字幕或正文、只想做 AI 总结，可以直接去[第 9 步](#qwen)。

模型安装需要两种文件。一种是负责运行的程序，一种是保存模型知识的大文件。只下载其中一种，页面仍会显示「转写暂停」。

### 8.1 下载两份文件

| 需要下载 | 点击这里 | 下载后怎么处理 |
| --- | --- | --- |
| Windows x64 CPU 程序 | [whisper-bin-x64.zip · b5454](https://github.com/ggml-org/whisper.cpp/releases/download/b5454/whisper-bin-x64.zip) · [发布页](https://github.com/ggml-org/whisper.cpp/releases/tag/b5454) | 右键「全部解压缩」 |
| 多语言识别模型 | [ggml-large-v3-turbo.bin](https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin?download=true) · [文件页](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-large-v3-turbo.bin) | 等下载完成，保持原名，不用解压或双击 |

请选择表里的版本。程序会核对文件内容，换成别的构建、量化版或同名文件都可能无法启动。

### 8.2 把文件放到正确的位置

1. 按第 7 步停止网站。再按 `Win + R` 输入 `%LOCALAPPDATA%\LocalClipScribeWeb`，按回车。
2. 在这里右键空白处 → 新建 → 文件夹，分别建立 `whisper-cpu` 和 `weights`。如果已经有这些文件夹，先查看里面的文件，不要直接覆盖。
3. 打开刚解压的程序包。进入能看到 `whisper-cli.exe` 的文件夹。按住 `Ctrl`，依次点选下方列出的 **6 个文件**，按 `Ctrl + C`，再到 `whisper-cpu` 里面按 `Ctrl + V`。
4. 把下载好的 `ggml-large-v3-turbo.bin` 放进 `weights`。这个大文件不要放进 `whisper-cpu`。

~~~text
LocalClipScribeWeb
├─ whisper-cpu
│  ├─ whisper-cli.exe
│  ├─ whisper.dll
│  ├─ ggml.dll
│  ├─ ggml-base.dll
│  ├─ ggml-cpu-alderlake.dll
│  └─ ggml-cpu-x64.dll
└─ weights
   └─ ggml-large-v3-turbo.bin
~~~

**最容易出错的地方**　打开 `whisper-cpu` 就要直接看见这 6 个文件。不要再套一层 `Release`，不要把整个 ZIP、其他 DLL 或说明文件一起复制进去。

### 8.3 告诉网站模型在哪里

按 `Win + R` 输入 `powershell`，回车。复制下面**整段**并执行。它会检查刚放好的模型，校验通过后写一个只含路径的 `whisper-model.txt`，不会覆盖已有配置。

~~~powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'LocalClipScribeWeb'
$model = Join-Path $homeDir 'weights\ggml-large-v3-turbo.bin'
$config = Join-Path $homeDir 'whisper-model.txt'
if (Test-Path -LiteralPath $config) {
    Write-Host 'Config already exists'
} elseif (-not (Test-Path -LiteralPath $model -PathType Leaf)) {
    Write-Host 'File not found'
} elseif ((Get-FileHash -LiteralPath $model -Algorithm SHA256).Hash -ne '1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69') {
    Write-Host 'Wrong model file'
} else {
    Set-Content -LiteralPath $config -Value $model -Encoding UTF8
    Write-Host 'Whisper OK'
}
~~~

- `Whisper OK`：路径文件已写好。继续下一步。
- `File not found`：检查大文件是否放在 `weights` 里，文件名末尾是否多了 `(1)`。
- `Wrong model file`：模型内容与项目要求不一致。核对下载来源、文件名和下载是否完整，不要跳过校验。
- `Config already exists`：用记事本打开旧的 `whisper-model.txt`，确认里面只有一行模型的完整路径，不带引号。已正常使用的旧配置不需要修改。

### 8.4 试一段自己的录音

1. 按第 7.2 步启动网站。打开 [功能状态页](http://127.0.0.1:8788/api/v1/features)，按 `Ctrl + F` 找到 `asr_engines`。其中 `"whisper":true` 表示服务已识别 Whisper。`paraformer` 为 `false` 在公开版是正常的。
2. 回到工作台，点 **音视频上传**，选择一份你有权处理的短录音，例如一段 10～30 秒、声音清晰的 MP3 或 WAV。
3. 选择 **Whisper CPU**，点 **上传并转写**。等待上传结束，再看任务从排队进入转写。
4. 完成后打开「原始字幕」，对照录音核对第一句话和时间。能看到有时间的文字，才代表这次真实语音转写成功。

<details>
<summary>可选：如何标注「说话人 1、说话人 2」</summary>

1. 从 [Sherpa-ONNX 发布页下载 CAM++ 声纹模型](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx)。
2. 回到**程序文件夹**，即有 `setup-local.ps1` 的地方，新建 `models` 文件夹。注意，这次不是个人数据文件夹。
3. 把下载好的文件放进去，重命名为 `speaker.onnx`。检查扩展名，避免出现 `speaker.onnx.onnx`。
4. 重启网站，提交一段新的多人录音。直接导入的字幕和已经完成的历史任务不会自动重新标注。
5. 编号只在本次录音里有效，不代表真实姓名。语音重叠、短句、多人共用一条字幕时可能分错，涉及人物观点请核对原音。

</details>

<a id="qwen"></a>
## 第 9 步　可选：让 AI 校正文字、整理笔记

**Whisper 管听声音，Qwen3 管读文字。** 如果只需要总结已有正文或字幕，可以跳过第 8 步。下面用本地 Qwen3-4B，不要求填写付费 API 密钥。

### 9.1 下载程序和模型

| 需要下载 | 点击这里 | 下载后怎么处理 |
| --- | --- | --- |
| Windows x64 CPU 程序 | [llama-b12604-bin-win-cpu-x64.zip](https://github.com/ggml-org/llama.cpp/releases/download/b12604/llama-b12604-bin-win-cpu-x64.zip) · [发布页](https://github.com/ggml-org/llama.cpp/releases/tag/b12604) | 右键「全部解压缩」 |
| Qwen3-4B 模型 | [Qwen3-4B-Q4_K_M.gguf](https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf?download=true) · [文件页](https://huggingface.co/Qwen/Qwen3-4B-GGUF/blob/main/Qwen3-4B-Q4_K_M.gguf) | 保持原名，不用解压 |

两个模型文件都比较大。下载中断时请先在浏览器的下载列表里检查状态。不要把下载失败的网页或还带着 `.crdownload` 后缀的临时文件改成模型名。

### 9.2 放好 10 个运行文件

1. 按第 7.1 步停止网站。按 `Win + R`，输入 `%LOCALAPPDATA%\LocalClipScribeWeb`，按回车。
2. 新建 `qwen-cpu` 和 `weights` 文件夹。如果第 8 步已经建过 `weights`，就继续用同一个。
3. 在解压好的 llama 程序包中找到 `llama-completion.exe` 所在位置。只复制下方列出的 **10 个文件** 到 `qwen-cpu`。
4. 把 `Qwen3-4B-Q4_K_M.gguf` 放进 `weights`。两个运行包有同名 DLL，**请保持各自独立，不能混用**。

~~~text
LocalClipScribeWeb
├─ qwen-cpu
│  ├─ llama-completion.exe
│  ├─ llama-completion-impl.dll
│  ├─ llama-common.dll
│  ├─ llama.dll
│  ├─ ggml.dll
│  ├─ ggml-base.dll
│  ├─ ggml-cpu-alderlake.dll
│  ├─ ggml-cpu-x64.dll
│  ├─ libomp.dll
│  └─ mtmd.dll
└─ weights
   └─ Qwen3-4B-Q4_K_M.gguf
~~~

### 9.3 生成模型路径文件

和第 8 步一样，打开 PowerShell，复制下面整段运行。校验大文件时可能需要等待一会儿。

~~~powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'LocalClipScribeWeb'
$model = Join-Path $homeDir 'weights\Qwen3-4B-Q4_K_M.gguf'
$config = Join-Path $homeDir 'qwen-model.txt'
if (Test-Path -LiteralPath $config) {
    Write-Host 'Config already exists'
} elseif (-not (Test-Path -LiteralPath $model -PathType Leaf)) {
    Write-Host 'File not found'
} elseif ((Get-FileHash -LiteralPath $model -Algorithm SHA256).Hash -ne '7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5') {
    Write-Host 'Wrong model file'
} else {
    Set-Content -LiteralPath $config -Value $model -Encoding UTF8
    Write-Host 'Qwen OK'
}
~~~

看到 `Qwen OK` 后，按第 7.2 步启动网站。其他提示的含义见第 8.3 步，这次要检查的是 `qwen-model.txt` 和 `.gguf` 文件。打开[功能状态页](http://127.0.0.1:8788/api/v1/features)，找到 `"summary":"local"`，表示本地摘要服务已就绪。

### 9.4 生成第一份总结

**手动生成。** 打开「全部任务」→ 第 6 步的「我的第一条任务」→「整理与总结」。核对界面显示的是本地模型，勾选「我同意在本机处理当前版本的正文」，点 **生成摘要**。第一次建议用短文，方便对照原文。

**以后自动生成。** 新建任务时展开 **AI 整理设置**，可填「产品周会纪要」等自定义标题。勾选「任务完成后由后台自动调用本地 Qwen 整理正文」，然后提交任务。自动整理会占用一次摘要额度。

| 结果标签 | 什么时候用 |
| --- | --- |
| 原始字幕 | 按时间定位视频里的原话，导出 SRT |
| 矫正句子 | 逐句核对标点、错字和断句 |
| 矫正文章 | 连续阅读整理后的段落 |
| 整理与总结 | 查看内容摘要、详细内容、核心观点、关键要点和总结 |

CPU 生成长文可能需要较长时间。提交成功后可以返回「全部任务」查看状态，不需要反复点生成。保留网站和电脑运行。原文仍可阅读和下载。**AI 可能误判人物、时间、数字和观点，请回看原文或听原音。**

<a id="use"></a>
## 第 10 步　视频链接、批量导出和额度

<details open>
<summary><b>我复制了一条视频分享文案，应该粘贴到哪里？</b></summary>

1. 在视频平台点「分享 → 复制链接」。回到工作台选择 **视频链接**，把网址或含网址的整段分享文案粘贴进去。不要贴到「纯文本整理」。
2. 初次试用先放一条链接。需要一次提交多条时，每行放一个，最多 5 个。也可以改用「音视频上传」一次选择最多 5 份本地音视频。
3. 如果想使用平台字幕，保持「重新识别人声」未勾选。想重新听声音生成字幕时勾选该项，会跳过平台字幕和缓存，并使用转写额度。
4. 点击 **开始转写**。优先尝试可用字幕，没有字幕时尝试获取获准使用的音轨。处理音轨需要已配置的语音模型。
5. 如果提交失败，请先确认原网站能正常播放且你有权使用该内容。平台登录、地区、验证、版权或文件限制都可能影响获取结果。可改为导入你有权保存的文件。

平台适配包括哔哩哔哩、抖音、小红书、微信视频号、YouTube 和 TikTok，不保证每条链接都能下载。链接解析会访问对应平台。

- **哔哩哔哩**：如果页面提示需要授权，按页面指引发起扫码。只扫描自己刚发起的二维码，并在 App 内核对登录请求。登录不保证获得下载权限。
- **微信视频号**：本机需安装 Chrome。在程序文件夹双击 `login-yuanbao.cmd`，输入已激活的网站账号邮箱，确认账号无误后按提示输入 `YES`，在独立浏览器窗口登录元宝。需要时仅提交你同意发送给相关平台的链接。
- **标签页录音**：若桌面浏览器显示此入口，点录制，选择正确的视频标签页并勾选共享音频，按正常速度播放。播完点「停止并导入」，再提交转写。仅录制你有权录制的内容。

符合条件的公开链接可能复用已有转写。登录用户可以通过「转写排行」查看公开标题、链接和统计次数。私人上传不进入公开排行。

</details>

<details>
<summary><b>怎样把多条任务的字幕和总结一起下载？</b></summary>

1. 进入「全部任务」，勾选已经完成的任务，最多选 20 条。新任务排在列表下方。
2. 在批量下载区域选择所需格式。例如同时勾选「原始字幕」和「整理与总结」。
3. 点击 **批量下载 ZIP**，按 `Ctrl + J` 找到压缩包，右键「全部解压缩」。
4. 如果下载失败，先检查每条任务是否都有所选结果。例如只有文字的任务没有 SRT，还没有生成总结的任务也不能下载总结。可分组下载。

从个人列表移除任务后，剩余任务会重新编号。移除不会自动永久销毁内容，管理员仍能查看保留的记录。

</details>

<details>
<summary><b>额度不足怎么办？</b></summary>

打开 **我的账户 → 兑换额度码**，粘贴管理员提供的完整额度码，点击 **立即兑换**。额度码只能使用一次，增加的是当天可用额度。**邀请码用于注册，额度码用于加额**，两者不能互换。

</details>

<a id="admin"></a>
## 第 11 步　管理用户、查看模型状态和使用安卓客户端

### 打开本机管理中心

1. 先保证普通网站已经在运行。回到程序文件夹，双击 **admin-web.cmd**，保留新弹出的窗口。
2. 用浏览器打开 **[http://127.0.0.1:8787/](http://127.0.0.1:8787/)**。注意末尾是 **8787**，普通工作台是 **8788**。
3. 按 `Win + R`，输入 `%LOCALAPPDATA%\LocalClipScribeWeb`，回车。打开 `admin-key.txt`，复制里面的整串字符。
4. 回到管理页面，把它粘贴到「管理密钥」，点 **登录管理中心**。管理密钥能访问其他用户的任务和内容，请勿发给其他用户或放进截图。
5. 完成操作后点「退出」，再到管理后台的命令窗口按 `Ctrl + C`。普通工作台可以继续运行。

| 想做的事 | 在哪里操作 |
| --- | --- |
| 调整某位用户每天能转写多久 | 用户管理 → 搜索邮箱 → 调整额度 → 填分钟数、摘要次数和存储上限 → 保存额度 |
| 发一张当天可用的额度码 | 额度码 → 填分钟数和次数 → 生成额度码 → 立即复制完整明文给指定用户，列表里的指纹不能兑换 |
| 查看异常任务 | 任务管理 → 找到对应用户和任务 → 查看内容或取消任务。永久删除内容不可撤销 |
| 查看显存和切换调度 | 模型与算力 → 修改开关和单个模型的模式 → 保存设置。新设置用于后续任务 |

**公开版第一次安装建议**：关闭「允许使用 GPU」，将 Whisper 和 Qwen3 设为「自动」或「仅 CPU」。如果只装了其中一个模型，另一个可以禁用。没有单独部署已授权的 GPU 服务时，选择「仅 GPU」可能导致任务无法提交。

### 安卓和 MuMu

[安卓客户端安装与构建说明](android-app/README.md) 中提供源码构建方式。客户端需要连接正在运行的网站，手机本身不负责运行这些大模型。MuMu 使用本机端口映射；真实手机需要自己的安全 HTTPS 入口。**不要把 8787 管理中心、数据库或本机信箱直接开放到公网。**

<a id="help"></a>
## 遇到问题，按屏幕上的提示找答案

| 你看见的情况 | 建议按这个顺序检查 |
| --- | --- |
| `False` 或「找不到 setup-local.ps1」 | 确认已解压，进入同时有 `backend` 和 `frontend` 的那一层，重新从地址栏打开 PowerShell |
| 输入 `python` 跳到 Microsoft Store | 检查 Python 安装时是否添加到 PATH，重新打开 PowerShell，直到 `python --version` 能显示受支持的版本 |
| 找不到 `npm.cmd` 或提示 Node 版本太低 | 安装 Node.js 22.12 或更高的 LTS 版，关闭旧窗口再试。优先用 `npm.cmd` |
| 找不到 `ffprobe.exe` | 检查用户 Path 里添加的是同时包含两个 EXE 的 `bin` 路径，重新打开窗口测试 `ffprobe -version` |
| `Existing database detected` | 已存在网站数据库，停止重复安装，按第 7.2 步启动。换了源码目录时保留原目录和数据，先做好备份 |
| `Use a fresh clone` | 当前程序目录里已有 Python 运行环境。若曾安装成功请日常启动。若首次安装中途失败，且还没有数据库，可将 ZIP 解压到新的空目录重试 |
| `Backend installation failed` 或 `npm ci failed` | 查看报错前几行，检查网络能否访问 Python 和 npm 软件源、版本是否正确。不要删除数据库或关闭证书校验 |
| 浏览器显示「拒绝连接」 | 确认启动窗口仍在运行，没有报错退出。浏览器访问 `http://127.0.0.1:8788/`，不要改成 https。管理后台要单独启动 |
| 忘记密码或没收到验证邮件 | 本机版在 `mailbox.txt` 里查看最新令牌。登录页可点「忘记密码？」或「验证邮箱」重新申请，不要把令牌交给别人 |
| 纯文本能用，但转写暂停 | 网站已启动，语音引擎未就绪。检查 6 个程序文件、模型路径、FFmpeg 和管理后台设置，再重启网站 |
| AI 整理入口不见了 | 核对 `qwen-cpu` 是否正好 10 个文件、`qwen-model.txt` 路径是否正确、Qwen 是否被禁用。重启后检查 `summary` |
| 任务完成却没有 SRT | 纯文本不含时间轴。导入有时间的字幕，或用语音模型重新转写原始媒体 |
| 视频链接验证失败 | 打开原平台检查登录与权限。若平台不提供可用音轨，可改用获准保存的本地文件 |

<a id="pgpath"></a>
### PostgreSQL 18 装在其他盘怎么办？

找到实际包含 `pg_ctl.exe` 的文件夹，复制它的完整路径。下面用 `D:\PostgreSQL\18\bin` 举例。将路径改成你的实际位置，**在准备启动网站的同一个 PowerShell 窗口**执行。

~~~powershell
$env:PG_BIN = 'D:\PostgreSQL\18\bin'
Test-Path "$env:PG_BIN\pg_ctl.exe"
Test-Path "$env:PG_BIN\initdb.exe"
~~~

两次都显示 `True` 后，在这个窗口继续运行第 3 步或第 7 步的命令。这种设置只在当前窗口有效。要长期使用，可以像第 2.4 步那样新增用户变量，变量名填 `PG_BIN`，变量值填实际的 `bin` 目录，保存并重新打开窗口。

---

### 还需要帮助？

可以到 [GitHub Issues](https://github.com/baal-austin/LocalClipScribe-Web/issues) 提问。写清楚 Windows 版本、卡在第几步、执行了哪条命令，以及最后几行报错。发截图前遮住邮箱、个人目录、邀请码、令牌、密码、管理密钥和私人媒体内容。

熟悉开发工具的用户可直接查看 [Windows 分步安装与平台说明](LOCAL_WEB.md)、[Whisper 校验代码](backend/app/release/windows_cpu.py)、[Qwen 校验代码](backend/app/release/qwen.py) 和 [Android 构建说明](android-app/README.md)。网站使用 React、TypeScript、Vite、FastAPI 和 PostgreSQL。
