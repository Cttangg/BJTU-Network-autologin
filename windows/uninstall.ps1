$ErrorActionPreference = 'SilentlyContinue'
$TaskName = 'BJTU-Autologin'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host '[X] 请以管理员身份运行 uninstall.bat'
    exit 1
}

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*autologin_v4.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

$startup = [Environment]::GetFolderPath('Startup')
$lnk = Join-Path $startup 'BJTU-Autologin.lnk'
if (Test-Path -LiteralPath $lnk) {
    Remove-Item -LiteralPath $lnk -Force -ErrorAction SilentlyContinue
}

Write-Host '[OK] 已停止 V4 进程并移除计划任务/启动快捷方式'
Write-Host '     （保留 credentials.json 与 WiFi 配置；如需彻底清理请手动删除）'
