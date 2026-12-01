# Starts the agent in WSL, hidden. Register it to run at logon with:
#   powershell -ExecutionPolicy Bypass -File scripts\windows\install-startup.ps1
param(
  [string]$Distro = "Ubuntu",
  [string]$RepoPath = "~/get-my-life-together-agent"
)
Start-Process -WindowStyle Hidden -FilePath "wsl.exe" `
  -ArgumentList @("-d", $Distro, "--", "bash", "-lc", "cd $RepoPath && ./scripts/run.sh")
