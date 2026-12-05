# 服务器端自动更新脚本
#
# 每 5 分钟由计划任务 WeLearnUpdate 触发：
#   1. 查 GitHub 上 main 的最新 commit SHA
#   2. 和本地 .deployed-sha 比对，没变化就退出
#   3. 有任务在跑就跳过本轮（不打断用户）
#   4. 下载 zip 覆盖代码（保留 run.bat / .venv / 数据）
#   5. 重启服务
#
# 手动跑一次：powershell -NoProfile -ExecutionPolicy Bypass -File C:\auto-welearn\update.ps1

$ErrorActionPreference = 'Continue'

$App    = 'C:\auto-welearn'
$Marker = Join-Path $App '.deployed-sha'
$Log    = 'C:\auto-welearn-data\update.log'
$ApiUrl = 'https://api.github.com/repos/DawnTau/Auto_WeLearn-Mod/commits/main'
$ZipUrl = 'https://codeload.github.com/DawnTau/Auto_WeLearn-Mod/zip/refs/heads/main'

function Say($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    Write-Output $line
    Add-Content -Path $Log -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
}

Say '--- 检查更新 ---'

# 1) 最新 SHA
try {
    $sha = (Invoke-RestMethod $ApiUrl -Headers @{ 'User-Agent' = 'awl-updater' } -TimeoutSec 20).sha
} catch {
    Say ("查询 GitHub 失败，跳过本轮：" + $_.Exception.Message)
    exit 0
}
if (-not $sha) { Say '拿不到 SHA，跳过'; exit 0 }

$cur = ''
if (Test-Path $Marker) { $cur = (Get-Content $Marker -Raw -ErrorAction SilentlyContinue).Trim() }
if ($sha -eq $cur) { Say ("已是最新 " + $sha.Substring(0,7)); exit 0 }

Say ("发现新版本 " + $sha.Substring(0,7) + "（当前 " + $(if ($cur) { $cur.Substring(0,7) } else { '无' }) + "）")

# 2) 有任务在跑就不动
$token = ''
if (Test-Path (Join-Path $App 'run.bat')) {
    $m = Select-String -Path (Join-Path $App 'run.bat') -Pattern 'AUTOWL_TOKEN=(.+)' -ErrorAction SilentlyContinue
    if ($m) { $token = $m.Matches[0].Groups[1].Value.Trim() }
}
try {
    $accs = (Invoke-RestMethod 'http://127.0.0.1:8848/api/accounts' -Headers @{ 'x-auth-token' = $token } -TimeoutSec 10).accounts
    $busy = @($accs | Where-Object { $_.task_status -in @('running', 'stopping') })
    if ($busy.Count -gt 0) {
        Say ("有 " + $busy.Count + " 个任务在跑，本轮跳过，5 分钟后再试")
        exit 0
    }
} catch {
    Say '服务未响应（可能正在重启），继续更新'
}

# 3) 下载并解压
$tmp = Join-Path $env:TEMP ('awl-update-' + $sha.Substring(0, 7))
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$zipPath = "$tmp.zip"
Remove-Item $zipPath -Force -ErrorAction SilentlyContinue

& curl.exe -sS -L --max-time 180 -o $zipPath $ZipUrl
if (-not (Test-Path $zipPath) -or (Get-Item $zipPath).Length -lt 10000) {
    Say '下载失败或文件过小，跳过'
    exit 0
}
& tar.exe -xf $zipPath -C $tmp
$src = Get-ChildItem $tmp -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $src) { Say '解压失败，跳过'; exit 0 }

# 4) 覆盖（不删多余文件，保留 run.bat / .venv / 数据）
& robocopy $src.FullName $App /E /XD .git .venv __pycache__ .pytest_cache /XF run.bat /NFL /NDL /NJH /NJS /NP | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    Say ("robocopy 失败 rc=" + $rc + "，不重启")
    exit 1
}

$sha | Set-Content -Path $Marker -NoNewline -Encoding ASCII
Say '代码已更新，重启服务'

# 5) 重启
& schtasks /end /tn WeLearnConsole 2>&1 | Out-Null
& taskkill /f /im python.exe 2>&1 | Out-Null
Start-Sleep -Seconds 3
& schtasks /run /tn WeLearnConsole 2>&1 | Out-Null
Start-Sleep -Seconds 8

try {
    $h = Invoke-RestMethod 'http://127.0.0.1:8848/health' -TimeoutSec 10
    Say ("重启完成 health=" + ($h | ConvertTo-Json -Compress))
} catch {
    Say ("重启后健康检查失败：" + $_.Exception.Message)
}

Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
Say '--- 结束 ---'
