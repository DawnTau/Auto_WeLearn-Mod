# 构建 WeLearn 控制台 APK
#
# 用法：
#   .\mobile\build-apk.ps1
#   .\mobile\build-apk.ps1 -SdkRoot C:\Android\sdk
#
# 前置：
#   - JDK（默认 E:\develop\JDK，可用 -JdkHome 覆盖）
#   - Android SDK 的 platforms;android-34 与 build-tools;34.0.0
#
# 产物：mobile\out\welearn-<时间戳>.apk
#
# 注意：aapt2 不认非 ASCII 路径，所以先把源码复制到 %TEMP% 下的 ASCII 目录再构建。

param(
    [string]$SdkRoot = 'C:\Android\sdk',
    [string]$JdkHome = 'E:\develop\JDK',
    [int]$MinSdk = 24,
    [int]$TargetSdk = 34
)

$ErrorActionPreference = 'Continue'

$SrcRoot = $PSScriptRoot
$Out = Join-Path $SrcRoot 'out'
$Stage = Join-Path $env:TEMP 'awl-apk-build'

function Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "!!  $msg" -ForegroundColor Red; exit 1 }

# ---------- 工具路径 ----------
# 自动选已安装的最高 build-tools（d8 版本越新，越能处理新版 javac 产出的 class）
$btRoot = Join-Path $SdkRoot 'build-tools'
$btVer = Get-ChildItem $btRoot -Directory -ErrorAction SilentlyContinue |
    Sort-Object { [version]($_.Name -replace '[^0-9.]','') } -Descending |
    Select-Object -First 1
if (-not $btVer) { Write-Host "!!  没有安装 build-tools" -ForegroundColor Red; exit 1 }
$bt = $btVer.FullName
$androidJar = Join-Path $SdkRoot "platforms\android-$TargetSdk\android.jar"
$aapt2 = Join-Path $bt 'aapt2.exe'
$d8 = Join-Path $bt 'd8.bat'
$zipalign = Join-Path $bt 'zipalign.exe'
$apksigner = Join-Path $bt 'apksigner.bat'
$javac = Join-Path $JdkHome 'bin\javac.exe'
$jar = Join-Path $JdkHome 'bin\jar.exe'
$keytool = Join-Path $JdkHome 'bin\keytool.exe'

foreach ($f in @($androidJar, $aapt2, $d8, $zipalign, $apksigner, $javac, $jar, $keytool)) {
    if (-not (Test-Path $f)) { Fail "缺少工具: $f`n先装 SDK：sdkmanager `"platforms;android-$TargetSdk`" `"build-tools;34.0.0`"" }
}

# ---------- 复制到 ASCII 暂存目录 ----------
Step "准备暂存目录 $Stage"
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $Stage | Out-Null
Copy-Item (Join-Path $SrcRoot 'res') $Stage -Recurse
Copy-Item (Join-Path $SrcRoot 'src') $Stage -Recurse
Copy-Item (Join-Path $SrcRoot 'AndroidManifest.xml') $Stage

$Root = $Stage
$Build = Join-Path $Root 'build'
New-Item -ItemType Directory -Force -Path $Build, (Join-Path $Build 'classes'), (Join-Path $Build 'dex'), (Join-Path $Build 'gen') | Out-Null
New-Item -ItemType Directory -Force -Path $Out | Out-Null

# ---------- 1. 编译资源 ----------
Step "aapt2 compile"
& $aapt2 compile --dir (Join-Path $Root 'res') -o (Join-Path $Build 'res.zip')
if ($LASTEXITCODE -ne 0) { Fail "资源编译失败" }

# ---------- 2. 链接资源 + 生成 R.java ----------
Step "aapt2 link"
$unsigned = Join-Path $Build 'app-unsigned.apk'
& $aapt2 link `
    -o $unsigned `
    -I $androidJar `
    --manifest (Join-Path $Root 'AndroidManifest.xml') `
    (Join-Path $Build 'res.zip') `
    --auto-add-overlay `
    --java (Join-Path $Build 'gen') `
    --min-sdk-version $MinSdk `
    --target-sdk-version $TargetSdk `
    --version-code 1 `
    --version-name 1.0
if ($LASTEXITCODE -ne 0) { Fail "资源链接失败" }

# ---------- 3. 编译 Java ----------
Step "javac"
$sources = @()
$sources += Get-ChildItem (Join-Path $Root 'src') -Recurse -Filter *.java | ForEach-Object { $_.FullName }
$sources += Get-ChildItem (Join-Path $Build 'gen') -Recurse -Filter *.java | ForEach-Object { $_.FullName }
if ($sources.Count -eq 0) { Fail "没找到 Java 源文件" }

$javacOut = & $javac --release 11 -classpath $androidJar -encoding UTF-8 -d (Join-Path $Build 'classes') @sources 2>&1
if ($javacOut) { $javacOut | Write-Host }
if ($LASTEXITCODE -ne 0) { Fail "Java 编译失败" }

# ---------- 4. d8 转 dex ----------
Step "d8"
$classFiles = Get-ChildItem (Join-Path $Build 'classes') -Recurse -Filter *.class | ForEach-Object { $_.FullName }
if ($classFiles.Count -eq 0) { Fail "没有 class 文件" }
& $d8 --lib $androidJar --min-api $MinSdk --output (Join-Path $Build 'dex') @classFiles
if ($LASTEXITCODE -ne 0) { Fail "d8 失败" }

# ---------- 5. 把 classes.dex 塞进 APK ----------
Step "打包 classes.dex"
& $jar uf $unsigned -C (Join-Path $Build 'dex') classes.dex
if ($LASTEXITCODE -ne 0) { Fail "jar 更新失败" }

# ---------- 6. 对齐 ----------
Step "zipalign"
$aligned = Join-Path $Build 'app-aligned.apk'
& $zipalign -f 4 $unsigned $aligned
if ($LASTEXITCODE -ne 0) { Fail "zipalign 失败" }

# ---------- 7. 签名 ----------
$ks = Join-Path $SrcRoot 'debug.keystore'
if (-not (Test-Path $ks)) {
    Step "生成签名证书"
    & $keytool -genkeypair -v `
        -keystore $ks `
        -alias welearn `
        -keyalg RSA -keysize 2048 -validity 10000 `
        -storepass android -keypass android `
        -dname "CN=WeLearn, OU=Personal, O=DawnTau, L=Guangzhou, ST=Guangdong, C=CN"
    if ($LASTEXITCODE -ne 0) { Fail "keytool 失败" }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$final = Join-Path $Out "welearn-$stamp.apk"
Step "apksigner 签名"
& $apksigner sign `
    --ks $ks --ks-key-alias welearn `
    --ks-pass pass:android --key-pass pass:android `
    --out $final $aligned
if ($LASTEXITCODE -ne 0) { Fail "签名失败" }

# ---------- 8. 校验 ----------
Step "校验"
$verify = (& $apksigner verify --verbose $final 2>&1 | Out-String)
($verify -split "`n" | Where-Object { $_ -match 'Verifies|scheme' }) | Select-Object -First 5 | Write-Host
if ($verify -notmatch 'Verifies') { Fail "签名校验失败" }

$size = [math]::Round((Get-Item $final).Length / 1KB, 1)
Write-Host ""
Write-Host "构建成功" -ForegroundColor Green
Write-Host "  文件: $final"
Write-Host "  大小: $size KB"
Write-Host "  包名: com.dawn.welearn"
Write-Host "  最低: Android 7.0 (API $MinSdk)"
Write-Host ""
Write-Host "安装：adb install -r `"$final`""
