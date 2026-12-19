param(
    [ValidateSet('install','start','stop','restart','enable','disable','uninstall')]
    [string]$Action = 'install'
)
$ErrorActionPreference = 'Stop'
$AppDir = Split-Path -Parent $PSScriptRoot
$TaskName = 'BJTU-Autologin'
$Script = Join-Path $AppDir 'autologin_v4.py'
$Manager = Join-Path $AppDir 'bjtu.py'
$TaskArgs = '-I -B "' + $Script + '"'
$userId = [Security.Principal.WindowsIdentity]::GetCurrent().Name

function Get-BjtuTask {
    $existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
    if ($existing -and (@($existing.Actions).Count -ne 1 -or
        $existing.Actions[0].Arguments -ne $TaskArgs -or
        $existing.Actions[0].WorkingDirectory -ne $AppDir -or
        $existing.Principal.RunLevel -ne 'Limited')) {
        throw '已存在其他目录或版本的 BJTU 任务，请先使用原安装目录管理该任务。'
    }
    return $existing
}

function Stop-BjtuTask {
    if ((Get-BjtuTask).State -eq 'Running') {
        Stop-ScheduledTask -TaskName $TaskName -TaskPath '\'
        for ($i=0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 200
            if ((Get-BjtuTask).State -ne 'Running') { return }
        }
        throw '后台未正常停止'
    }
}

function Add-BjtuWirelessProfile {
    $Ssid = (Get-Content -Raw -LiteralPath (Join-Path $AppDir 'config.json') -Encoding UTF8 | ConvertFrom-Json).ssid
    if ($Ssid -ne 'web.wlan.bjtu') { return }
    $null = & netsh.exe wlan show profile "name=$Ssid" 2>&1
    if ($LASTEXITCODE -eq 0) { return }
$profileXml = @'
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>web.wlan.bjtu</name>
    <SSIDConfig>
        <SSID>
            <name>web.wlan.bjtu</name>
        </SSID>
    </SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>manual</connectionMode>
    <MSM>
        <security>
            <authEncryption>
                <authentication>open</authentication>
                <encryption>none</encryption>
                <useOneX>false</useOneX>
            </authEncryption>
        </security>
    </MSM>
</WLANProfile>
'@
$profilePath = [IO.Path]::GetTempFileName()
try {
    [System.IO.File]::WriteAllText($profilePath, $profileXml, (New-Object System.Text.UTF8Encoding($false)))
    $null = & netsh wlan add profile filename="$profilePath" user=current 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[OK] 已添加 WiFi 配置 $Ssid（开放网络，由脚本按需连接）"
    } else {
        Write-Host "[!] 添加 WiFi 配置返回 $LASTEXITCODE（可能已存在或本机无无线网卡）"
    }
} catch {
    Write-Host '[!] 无法添加 WiFi 配置（本机可能没有无线网卡），继续'
} finally {
    Remove-Item -LiteralPath $profilePath -ErrorAction SilentlyContinue
}

}

function Find-Pythonw {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:BJTU_PYTHONW) { $candidates.Add($env:BJTU_PYTHONW) }
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $candidates.Add($cmd.Source) }
    try {
        $exe = & py -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) {
            $exePath = ([string]($exe | Select-Object -First 1)).Trim()
            if ($exePath) {
                $candidates.Add((Join-Path (Split-Path -Parent $exePath) 'pythonw.exe'))
            }
        }
    } catch { }
    foreach ($root in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore', 'HKLM:\Software\WOW6432Node\Python\PythonCore')) {
        if (Test-Path $root) {
            Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
                $installPath = Join-Path $_.PSPath 'InstallPath'
                if (Test-Path $installPath) {
                    $props = Get-ItemProperty $installPath -ErrorAction SilentlyContinue
                    if ($props.WindowedExecutablePath) { $candidates.Add([string]$props.WindowedExecutablePath) }
                    if ($props.ExecutablePath) {
                        $candidates.Add((Join-Path (Split-Path -Parent ([string]$props.ExecutablePath)) 'pythonw.exe'))
                    }
                }
            }
        }
    }
    $patterns = @('C:\Python3*\pythonw.exe',
                  (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\pythonw.exe'),
                  (Join-Path $env:ProgramFiles 'Python3*\pythonw.exe'))
    foreach ($pattern in $patterns) {
        Get-ChildItem $pattern -ErrorAction SilentlyContinue | ForEach-Object { $candidates.Add($_.FullName) }
    }
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        if (-not (Test-Path -LiteralPath $candidate)) { continue }
        $py = Join-Path (Split-Path -Parent $candidate) 'python.exe'
        if (-not (Test-Path -LiteralPath $py)) { continue }
        try {
            $ver = & $py -c "import sys; print(sys.version_info[0] * 100 + sys.version_info[1])" 2>$null
            if ($LASTEXITCODE -eq 0 -and [int]($ver | Select-Object -First 1) -ge 307) {
                return $candidate
            }
        } catch { }
    }
    return $null
}


$task = Get-BjtuTask
if ($Action -eq 'install') {
    $Pythonw = Find-Pythonw
    if (!$Pythonw) { throw '请先安装 Python 3.7 或更高版本' }
    $Python = Join-Path (Split-Path -Parent $Pythonw) 'python.exe'
    foreach ($file in 'bjtu.py','autologin_v4.py','bjtu_config.py','bjtu_runtime.py','bjtu_windows.py','bjtu_tui.py','bjtu_terminal.py','bjtu-intermediate.pem') {
        if (!(Test-Path -LiteralPath (Join-Path $AppDir $file) -PathType Leaf)) { throw "缺少 $file" }
    }
    & $Python -I -B $Manager init
    if ($LASTEXITCODE -ne 0) { throw '初始化失败' }
    try { Add-BjtuWirelessProfile } catch { Write-Warning '无线配置不可用，请按需手动连接。' }
    if ($task) { Stop-BjtuTask }
    $job = New-ScheduledTaskAction -Execute $Pythonw -Argument $TaskArgs -WorkingDirectory $AppDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
    if ($task) { $trigger.Enabled = $task.Triggers[0].Enabled }
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $job -Trigger $trigger -Principal $taskPrincipal -Settings $settings -Force -ErrorAction Stop | Out-Null
    Start-ScheduledTask -TaskName $TaskName -TaskPath '\'
    Start-Sleep -Seconds 2
    if ((Get-BjtuTask).State -ne 'Running') { throw '后台未运行，请查看 logs 目录并检查其他实例。' }
    Write-Host "[OK] 已在当前目录启动 $AppDir"
    Write-Host "运行 bjtu.bat 打开管理界面"
    exit 0
}
if (!$task) {
    if ($Action -eq 'uninstall') { exit 0 }
    throw '当前目录尚未安装，请先运行 install.bat'
}
if ($Action -in 'stop','restart','uninstall') { Stop-BjtuTask }
if ($Action -in 'start','restart') { Start-ScheduledTask -TaskName $TaskName -TaskPath '\' }
if ($Action -in 'enable','disable') {
    $trigger = $task.Triggers[0]
    $trigger.Enabled = ($Action -eq 'enable')
    Set-ScheduledTask -TaskName $TaskName -TaskPath '\' -Trigger $trigger | Out-Null
}
if ($Action -eq 'uninstall') {
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
    Write-Host '[OK] 已移除当前目录的登录任务。'
}
