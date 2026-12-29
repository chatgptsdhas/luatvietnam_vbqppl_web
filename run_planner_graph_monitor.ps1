[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$PythonExe = $env:PYTHON_EXE,
    [string]$StateFile
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $PythonExe = (Get-Command python.exe -ErrorAction Stop).Source
}

$probeArgs = @('-B', (Join-Path $PSScriptRoot 'planner_graph_monitor.py'))
if ($CheckOnly) { $probeArgs += '--check-only' }
if ($StateFile) { $probeArgs += @('--state-file', $StateFile) }

$json = (& $PythonExe @probeArgs) -join "`n"
if ($LASTEXITCODE -ne 0) { throw 'Planner Graph monitor check failed.' }
$result = $json | ConvertFrom-Json
$heartbeat = [string]$result.heartbeat
if ($heartbeat) {
    Write-Output ('Planner Graph heartbeat: {0}' -f $heartbeat)
}
if ($result.action -eq 'notify' -and -not $CheckOnly) {
    # Same local Windows delivery module as HAS_VBQPPL_Notification.
    Import-Module BurntToast -ErrorAction Stop
    New-BurntToastNotification -Text @([string]$result.title, [string]$result.body) -ErrorAction Stop
}
Write-Output ('Planner Graph monitor: {0} / {1}' -f $result.action, $result.status)

if ($heartbeat -and $heartbeat -notin @('ACKNOWLEDGED','DUPLICATE_ACKNOWLEDGED','DISABLED','DEFERRED_BUSY')) {
    throw 'Planner Graph heartbeat delivery was not verified.'
}
