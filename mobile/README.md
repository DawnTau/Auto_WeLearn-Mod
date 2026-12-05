# WeLearn 手机 App

一个极简的 Android 壳：全屏 WebView 指向云端控制台 `http://8.166.116.54:8848/`。

**为什么不打包前端进去**：界面在服务器上，改样式、加功能只要重新部署网页，手机不用重装 APK。壳只负责「图标 + 全屏 + 记住令牌 + 断网兜底」。

## 产物

```
out/welearn-<时间戳>.apk     约 21 KB
```

包名 `com.dawn.welearn`，最低 Android 7.0（API 24），targetSdk 34。

## 构建

```powershell
# 首次需要工具链
#   JDK 17+（本机 E:\develop\JDK）
#   Android SDK: platforms;android-34, build-tools;34.0.0 或更高

.\mobile\build-apk.ps1
```

脚本自动挑已安装的最高 build-tools（d8 版本越新越能处理新版 javac 的 class 文件）。

构建流程：`aapt2 compile` → `aapt2 link` → `javac` → `d8` → 塞 `classes.dex` → `zipalign` → `apksigner`。

> 注意：aapt2 不认非 ASCII 路径，脚本会先把源码复制到 `%TEMP%\awl-apk-build` 再构建。

## 安装

```bash
adb install -r out/welearn-<时间戳>.apk
```

或把 APK 传到手机点击安装（需允许「安装未知来源应用」）。

## 首次启动

弹原生输入框要访问令牌（部署时打印的那串 24 位字符）。填一次，存进 SharedPreferences + WebView localStorage，之后冷启动直接进列表。

令牌校验走 URL 参数 `?token=xxx`：网页读到后存进 localStorage 并把参数从地址栏抹掉，避免明文留在历史记录里。

## 改服务器地址

`src/com/dawn/welearn/MainActivity.java` 里的 `START_URL`，改完重新构建。

## 已知限制

| 项 | 说明 |
|---|---|
| HTTP 明文 | 服务器没有 HTTPS，登录时密码在网络上是明文 |
| 调试签名 | 用 `debug.keystore`（密码 android）签的，仅供自用。上架或分发要换 release keystore |
| 无推送 | 任务跑完不会通知手机，得自己打开看 |
| 无后台保活 | 壳只是浏览器，任务在服务器上跑，关掉 App 不影响任务 |

## 目录

```
mobile/
├── AndroidManifest.xml
├── build-apk.ps1            # 构建脚本
├── debug.keystore           # 调试签名（首次构建自动生成）
├── res/
│   ├── values/strings.xml
│   └── mipmap-*/ic_launcher.png
├── src/com/dawn/welearn/
│   └── MainActivity.java    # 全部逻辑，约 200 行
└── out/                     # 构建产物
```
