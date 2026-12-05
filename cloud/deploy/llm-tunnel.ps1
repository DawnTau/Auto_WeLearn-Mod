# 把本机的 agent2api 网关（127.0.0.1:3065）反向隧道到云服务器，
# 让云上的 AI 助手能用本机的模型。
#
# 断线自动重连。关掉本机 = 云端 AI 退回规则解析（不影响刷课任务）。
#
# 用法：
#   .\cloud\deploy\llm-tunnel.ps1              # 前台跑，看得到日志
#   .\cloud\deploy\llm-tunnel.ps1 -Install     # 装成登录自启的计划任务
#   .\cloud\deploy\llm-tunnel.ps1 -Uninstall

param(
    [string]$HostName = '8.166.116.54',
    [string]$User = 'Administrator',
    [string]$KeyPath = "$env:USERPROFILE\.ssh\awl_deploy",
    [int]$RemotePort = 13065,
    [int]$LocalPort = 3065,
    [switch]$Install,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Continue'
$TaskName = 'WeLearnLlmTunnel'

if ($Uninstall) {
    schtasks /end /tn $TaskName 2>$null | Out-Null
    schtasks /delete /tn $TaskName /f 2>$null | Out-Null
    Write-Host "已删除计划任务 $TaskName" -ForegroundColor Yellow
    exit 0
}

if ($Install) {
    # 计划任务要管理员权限，普通会话会 Access denied。
    # 用「启动文件夹」里的 vbs 拉起，登录即跑，不需要提权。
    $self = $MyInvocation.MyCommand.Path
    $startup = [Environment]::GetFolderPath('Startup')
    $vbs = Join-Path $startup 'WeLearnLlmTunnel.vbs'
    $cmd = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$self`""
    # VBScript 里字符串内的引号要写两遍
    $escaped = $cmd -replace '"', '""'
    $body = 'CreateObject("WScript.Shell").Run "' + $escaped + '", 0, False' + "`r`n"
    [IO.File]::WriteAllText($vbs, $body, [Text.Encoding]::Default)

    Write-Host "已安装到启动文件夹：" -ForegroundColor Green
    Write-Host "  $vbs" -ForegroundColor DarkGray
    Write-Host "  远端端口 $RemotePort -> 本机 $LocalPort" -ForegroundColor DarkGray
    Write-Host "  下次登录自动启动；现在立即拉起一次…" -ForegroundColor DarkGray
    & wscript.exe $vbs
    exit 0
}

# 主循环：断了就重连
$sshArgs = @(
    '-i', $KeyPath,
    '-N',
    '-R', "127.0.0.1:${RemotePort}:127.0.0.1:${LocalPort}",
    '-o', 'ExitOnForwardFailure=yes',
    '-o', 'ServerAliveInterval=20',
    '-o', 'ServerAliveCountMax=3',
    '-o', 'StrictHostKeyChecking=accept-new',
    '-o', 'BatchMode=yes',
    "$User@$HostName"
)

$round = 0
while ($true) {
    $round++
    $stamp = Get-Date -Format 'HH:mm:ss'
    Write-Host "[$stamp] 第 $round 次连接 $HostName ..." -ForegroundColor Cyan
    & ssh.exe @sshArgs
    $code = $LASTEXITCODE
    $stamp = Get-Date -Format 'HH:mm:ss'
    Write-Host "[$stamp] 隧道断开 (exit=$code)，5 秒后重连" -ForegroundColor Yellow
    Start-Sleep -Seconds 5
}
