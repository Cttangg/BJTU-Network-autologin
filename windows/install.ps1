$ErrorActionPreference = 'Stop'
$SourceDir = Split-Path -Parent $PSScriptRoot
$RuntimeFiles = @('autologin_v4.py', 'bjtu_windows.py', 'bjtu-intermediate.pem')
$AppDir = Join-Path $env:LOCALAPPDATA 'BJTU-Autologin'
$Script = Join-Path $AppDir 'autologin_v4.py'
$CredFile = Join-Path $AppDir 'credentials.json'
$TaskName = 'BJTU-Autologin'
$Ssid = 'web.wlan.bjtu'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host '[X] 请以管理员身份运行 install.bat'
    exit 1
}
foreach ($leaf in $RuntimeFiles) {
    $source = Join-Path $SourceDir $leaf
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        Write-Host "[X] 找不到 $source"
        exit 1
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

$Pythonw = Find-Pythonw
if (-not $Pythonw) {
    Write-Host '[X] 未找到 Python 3.7 或更高版本（pythonw.exe）。'
    Write-Host '    请先安装 Python 3.7+（https://www.python.org/downloads/，勾选 Add Python to PATH）'
    Write-Host '    或执行: winget install -e --id Python.Python.3.12 --scope user'
    Write-Host '    安装完成后重新运行 install.bat。'
    exit 1
}
Write-Host "[OK] pythonw: $Pythonw"

# Limit permissions only inside the runtime directory.
if (-not (Test-Path -LiteralPath $AppDir)) {
    New-Item -ItemType Directory -Path $AppDir | Out-Null
}
function Protect-BjtuPath([string]$Location) {
    $item = Get-Item -LiteralPath $Location -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected link in runtime directory' }
    $acl = Get-Acl -LiteralPath $Location
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($entry in @($acl.Access)) { $acl.RemoveAccessRuleSpecific($entry) }
    $flags = if ($item.PSIsContainer) { 'ContainerInherit,ObjectInherit' } else { 'None' }
    foreach ($sid in @($identity.User, [Security.Principal.SecurityIdentifier]::new('S-1-5-18'),
                        [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid, 'FullControl', $flags, 'None', 'Allow'))
    }
    Set-Acl -LiteralPath $Location -AclObject $acl
}
Protect-BjtuPath $AppDir
foreach ($leaf in ($RuntimeFiles + @('credentials.json','autologin.log','autologin.log.old'))) {
    $dest = Join-Path $AppDir $leaf
    if (Test-Path -LiteralPath $dest) { Protect-BjtuPath $dest }
}
if ($SourceDir -ne $AppDir) {
    foreach ($leaf in $RuntimeFiles) {
        Copy-Item -LiteralPath (Join-Path $SourceDir $leaf) -Destination $AppDir -Force
    }
    $previous = Join-Path $SourceDir 'credentials.json'
    if ((Test-Path -LiteralPath $previous) -and !(Test-Path -LiteralPath $CredFile)) {
        Copy-Item -LiteralPath $previous -Destination $CredFile
    }
}

# 1. 凭据
if (-not (Test-Path -LiteralPath $CredFile)) {
    $account = Read-Host '请输入学号/工号'
    if (-not $account) { Write-Host '[X] 学号不能为空'; exit 1 }
    $secure = Read-Host '请输入密码' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    if (-not $password) { Write-Host '[X] 密码不能为空'; exit 1 }
    $json = @{ user_account = $account; user_password = $password } | ConvertTo-Json
    [System.IO.File]::WriteAllText($CredFile, $json + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "[OK] 凭据已写入 $CredFile"
} else {
    Write-Host '[OK] 检测到已有 credentials.json，保持不变'
}

Protect-BjtuPath $CredFile

# 2. WiFi 配置：添加开放的 web.wlan.bjtu profile（由脚本按需连接）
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
$profilePath = Join-Path $env:TEMP 'bjtu-web.wlan.bjtu.xml'
try {
    [System.IO.File]::WriteAllText($profilePath, $profileXml, (New-Object System.Text.UTF8Encoding($false)))
    $null = & netsh wlan add profile filename="$profilePath" user=all 2>&1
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

# 3. 开机/登录自启：计划任务（失败则回退启动文件夹快捷方式）
$userId = $identity.Name
$registered = $false
try {
    $action = New-ScheduledTaskAction -Execute $Pythonw -Argument ('"' + $Script + '"') -WorkingDirectory $AppDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $taskPrincipal -Settings $settings -Force -ErrorAction Stop | Out-Null
    $registered = $true
    Write-Host "[OK] 已注册计划任务 $TaskName（登录时启动，自动重启）"
} catch {
    Write-Host "[!] 计划任务注册失败: $($_.Exception.Message)"
    try {
        $startup = [Environment]::GetFolderPath('Startup')
        $lnk = Join-Path $startup 'BJTU-Autologin.lnk'
        $ws = New-Object -ComObject WScript.Shell
        $shortcut = $ws.CreateShortcut($lnk)
        $shortcut.TargetPath = $Pythonw
        $shortcut.Arguments = '"' + $Script + '"'
        $shortcut.WorkingDirectory = $AppDir
        $shortcut.WindowStyle = 7
        $shortcut.Description = 'BJTU campus network auto login V4'
        $shortcut.Save()
        Write-Host "[OK] 已创建启动文件夹快捷方式 $lnk"
    } catch {
        Write-Host "[X] 无法创建启动快捷方式: $($_.Exception.Message)"
        exit 1
    }
}

# 4. 停止旧的 V4 实例并立即启动
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*autologin_v4.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 800
if ($registered) {
    Start-ScheduledTask -TaskName $TaskName
} else {
    Start-Process -FilePath $Pythonw -ArgumentList ('"' + $Script + '"') -WorkingDirectory $AppDir -WindowStyle Hidden
}

Write-Host ''
Write-Host '[OK] 安装完成并已启动'
Write-Host "     脚本 : $Script"
Write-Host "     日志 : $(Join-Path $AppDir 'autologin.log')"
Write-Host "     任务 : $TaskName"
Write-Host '     卸载 : 运行 uninstall.bat'
