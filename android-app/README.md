# LocalClipScribe Android

Android 10 及以上的在线客户端。使用系统 WebView 加载网站，继续由现有后端处理任务和用户权限。仅声明联网权限，文件通过系统选择器读取，结果通过 MediaStore 保存到下载目录。网站更新会直接生效。需要保持电脑上的网站和模型服务运行。

## 安装

- 手机上安装 LocalClipScribe.apk，访问 构建时指定的自有 HTTPS 站点 。设备须能直连该 HTTPS 地址。不会忽略证书错误。
- 在本机 MuMu 中测试时，先启动本机网站，再打开模拟器，双击 start-mumu.cmd。脚本会检查 Web 服务、配置本机端口映射、安装或更新 LocalClipScribe-MuMu.apk 并打开 LCS MuMu。保持本机数据库和网站运行。模拟器重启后重新执行脚本。
- 默认连接 127.0.0.1:16384，可在 PowerShell 7 中运行 `./start-mumu.ps1 -Device 127.0.0.1:16384 -Adb '完整的 adb.exe 路径'`。仅在可信的开发模拟器上使用，模拟器内其他应用也可以访问映射后的 8788 端口。结束后可运行 `adb -s 127.0.0.1:16384 reverse --remove tcp:8788`。
- MuMu 版只通过本机回环地址 HTTP 访问开发服务，不要将测试包用于真实手机或对外发布。正式版禁用 HTTP。
- 两个版本与网站共享用户账号，登录会话各自独立。外部分享文本只填入链接框，不自动提交。手机系统 WebView 不支持桌面浏览器的标签页录音，使用授权文件导入。网页的 B 站扫码需要另一台设备扫码。后台不对外开放。

## Windows 构建

准备 JDK 17、Android SDK Platform 35 与 Build Tools 35，设置 JAVA_HOME 和 ANDROID_HOME。项目开发机也可复用 tools/v1-alpha-frontend 中的组件。PowerShell 7 下在本目录运行：

```powershell
./build.ps1 -Site https://your-host.example
./build.ps1 -Emulator
```

签名文件在 %LOCALAPPDATA%\LocalClipScribeAndroid 下，口令由当前 Windows 用户的 DPAPI 保护。不提交密钥和安装包。更换签名后无法直接覆盖原应用。
