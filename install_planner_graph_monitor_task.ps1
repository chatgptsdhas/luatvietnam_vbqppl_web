[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,
    [switch]$RecoveryShortcutOnly,
    [string]$ShortcutDirectory = [Environment]::GetFolderPath([Environment+SpecialFolder]::DesktopDirectory)
)

$ErrorActionPreference = 'Stop'
$taskName = 'HAS_Planner_Graph_Monitor'
$runner = Join-Path $PSScriptRoot 'run_planner_graph_monitor.ps1'
$python = (Get-Item -LiteralPath $PythonExe -ErrorAction Stop).FullName
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name

$recovery = Join-Path $PSScriptRoot 'recover_planner_sync_server.ps1'
$powershell = (Get-Command powershell.exe -ErrorAction Stop).Source
function Install-RecoveryShortcut {
    if (-not $ShortcutDirectory -or -not (Test-Path -LiteralPath $ShortcutDirectory -PathType Container)) {
        throw 'The operating user desktop is unavailable.'
    }
    $path = Join-Path $ShortcutDirectory 'Khoi phuc Microsoft Graph.lnk'
    if ($PSCmdlet.ShouldProcess($path, 'Create Microsoft Graph recovery shortcut')) {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($path)
        $shortcut.TargetPath = $powershell
        $shortcut.Arguments = '-NoProfile -NoExit -File "{0}" -PythonExe "{1}"' -f $recovery, $python
        $shortcut.WorkingDirectory = $PSScriptRoot
        $shortcut.Description = 'Open the controlled Microsoft Graph recovery console.'
        $shortcut.Save()
    }
}

if ($RecoveryShortcutOnly) { Install-RecoveryShortcut; return }

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    throw 'The Planner Graph monitor task already exists. Inspect it before updating.'
}
if (-not (Get-Module -ListAvailable BurntToast)) {
    throw 'BurntToast is required. Use the existing Windows notification module installation.'
}

$arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -PythonExe "{1}"' -f $runner, $python
$action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $PSScriptRoot
$triggers = @(
    (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 30)),
    (New-ScheduledTaskTrigger -AtLogOn -User $user)
)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Disable -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 3)

if ($PSCmdlet.ShouldProcess($taskName, 'Register disabled Planner Graph monitor task')) {
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Principal $principal `
        -Settings $settings -Description 'Read-only Planner Graph session monitor, every 30 minutes.'
}
Install-RecoveryShortcut
