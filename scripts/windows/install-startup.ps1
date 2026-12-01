# Registers a Task Scheduler entry that starts the agent whenever you log in to Windows.
# Keeping a wsl.exe process attached is what keeps WSL (and the agent) alive.
param(
  [string]$Distro = "Ubuntu",
  [string]$RepoPath = "~/get-my-life-together-agent"
)
$script = Join-Path $PSScriptRoot "start-lifeagent.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`" -Distro $Distro -RepoPath $RepoPath"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "LifeAgent" -Action $action -Trigger $trigger -Settings $settings -Force
Write-Host "Registered. It will start at next logon. Start it now with: Start-ScheduledTask LifeAgent"
