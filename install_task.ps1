param(
    [switch]$Uninstall
)

$TaskName = 'autologin'
$Pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $Pythonw) { $Pythonw = 'C:\Python314\pythonw.exe' }
$Script = Join-Path $PSScriptRoot 'autologin.pyw'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Task '$TaskName' removed."
    exit 0
}

if (-not (Test-Path $Script)) {
    Write-Host "[X] Not found: $Script"
    exit 1
}

$action = New-ScheduledTaskAction -Execute $Pythonw -Argument ('"' + $Script + '"')
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Host "[OK] Task '$TaskName' registered."
Write-Host "     pythonw : $Pythonw"
Write-Host "     script  : $Script"
Write-Host "     trigger : At logon (no time limit)"
