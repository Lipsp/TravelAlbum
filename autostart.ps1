$ErrorActionPreference = 'Stop'
$name = 'TravelAlbum'
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$python = (Resolve-Path "$PSScriptRoot\.venv\Scripts\pythonw.exe").Path
$script = (Resolve-Path "$PSScriptRoot\background.py").Path
$tool = (Resolve-Path "$PSScriptRoot\tools\cloudflared.exe").Path
if ((Get-AuthenticodeSignature $tool).Status -ne 'Valid') { throw 'Invalid cloudflared signature' }
$action = New-ScheduledTaskAction -Execute $python -Argument ('"' + $script + '"') -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $name -Action $action -Principal $principal -Trigger $trigger -Settings $settings -Description 'TravelAlbum HTTPS sharing via Cloudflare at sign-in' | Out-Null
Start-ScheduledTask -TaskName $name
