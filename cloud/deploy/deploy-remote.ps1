# 从本机把项目推到阿里云 ECS 并部署
#
# 用法：
#   .\cloud\deploy\deploy-remote.ps1 -Host 47.xx.xx.xx
#   .\cloud\deploy\deploy-remote.ps1 -Host 47.xx.xx.xx -User root -KeyPath C:\path\key.pem
#   .\cloud\deploy\deploy-remote.ps1 -Host 47.xx.xx.xx -Port 22
#
# 不带 -KeyPath 时走密码登录（ssh 会交互提示输入 root 密码）。
#
# 做的事：
#   1. 打包项目（排除 .git / 账号文件 / 备份 / 缓存）
#   2. scp 到 /root/awl.tgz
#   3. 远端解包到 /opt/auto-welearn 并执行 install-aliyun.sh
#   4. 打印访问地址和令牌

param(
    [Parameter(Mandatory = $true)][string]$Host,
    [string]$User = 'root',
    [string]$KeyPath = '',
    [int]$Port = 22,
    [switch]$KeepTarball
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Tarball = Join-Path $env:TEMP 'awl.tgz'

Write-Host "[1/4] 打包 $ProjectRoot" -ForegroundColor Cyan
if (Test-Path $Tarball) { Remove-Item $Tarball -Force }

$tarArgs = @(
    '-czf', $Tarball,
    '--exclude=.git', '--exclude=__pycache__', '--exclude=.venv', '--exclude=.pytest_cache',
    '--exclude=11-19accounts.txt', '--exclude=accounts.txt', '--exclude=accounts.csv',
    '--exclude=*.bak', '--exclude=*.bak_*', '--exclude=*.log',
    '-C', $ProjectRoot, '.'
)
& tar.exe @tarArgs
if ($LASTEXITCODE -ne 0) { throw "tar 打包失败" }

$size = [math]::Round((Get-Item $Tarball).Length / 1KB, 1)
Write-Host "       $Tarball  $size KB" -ForegroundColor DarkGray

# 打包结果自检：绝不能带账号文件
$listing = & tar.exe -tzf $Tarball
$leak = $listing | Where-Object { $_ -match 'accounts\.txt|accounts\.csv|\.bak' }
if ($leak) {
    Remove-Item $Tarball -Force
    throw "打包结果含敏感文件，已中止：`n$($leak -join "`n")"
}
Write-Host "       敏感文件检查通过（$($listing.Count) 个条目）" -ForegroundColor DarkGray

$sshOpts = @('-p', $Port, '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=15')
if ($KeyPath) {
    if (-not (Test-Path $KeyPath)) { throw "密钥不存在: $KeyPath" }
    $sshOpts += @('-i', $KeyPath)
}

Write-Host "[2/4] 上传到 ${User}@${Host}:${Port}" -ForegroundColor Cyan
& scp.exe @sshOpts $Tarball "${User}@${Host}:/root/awl.tgz"
if ($LASTEXITCODE -ne 0) { throw "scp 上传失败" }

Write-Host "[3/4] 远端解包并部署" -ForegroundColor Cyan
$remote = @'
set -e
mkdir -p /opt/auto-welearn
tar xzf /root/awl.tgz -C /opt/auto-welearn
bash /opt/auto-welearn/cloud/deploy/install-aliyun.sh
'@
& ssh.exe @sshOpts "${User}@${Host}" $remote
if ($LASTEXITCODE -ne 0) { throw "远端部署失败，检查上面的输出" }

Write-Host "[4/4] 完成" -ForegroundColor Green
if (-not $KeepTarball) { Remove-Item $Tarball -Force -ErrorAction SilentlyContinue }
Write-Host "访问 http://${Host}:8848 ，令牌见上面部署输出的『访问令牌』一行" -ForegroundColor Green
