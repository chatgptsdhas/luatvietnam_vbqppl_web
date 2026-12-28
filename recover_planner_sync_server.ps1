[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateRange(1,65535)][int]$Port = 8765,
    [ValidatePattern('^HAS_Planner_[A-Za-z0-9_]+$')][string]$TaskName = 'HAS_Planner_Sync_Server',
    [string]$PythonExe = $env:PYTHON_EXE
)

$ErrorActionPreference = 'Stop'
if (-not $PythonExe) { $PythonExe = (Get-Command python.exe -CommandType Application).Source }
$PythonExe = (Resolve-Path -LiteralPath $PythonExe).Path
$entry = Join-Path $PSScriptRoot 'planner_sync_server.py'
$client = Join-Path $PSScriptRoot 'planner_recovery_client.py'
$entryPattern = '(?:^|\s)"?' + [regex]::Escape($entry) + '"?(?=\s|$)'

function Read-Listener {
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop |
        Select-Object LocalAddress,OwningProcess)
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1') {
        throw 'PORT_OWNER_UNVERIFIED'
    }
    $listeners[0]
}

function Read-Control([string]$Operation) {
    $document = & $PythonExe -B $client $Operation $Port
    if ($LASTEXITCODE -ne 0) { throw 'RECOVERY_CLIENT_FAILED' }
    $document | ConvertFrom-Json
}

if (-not $PSCmdlet.ShouldProcess("127.0.0.1:$Port / $TaskName", 'Controlled Planner Sync Server recovery')) { return }
$preflight = Read-Control 'preflight'
if ($preflight.status -ne 'READY') { throw $preflight.status }
$lock = [Threading.Mutex]::new($false, "Global\HAS_Planner_Recovery_$Port")
$ownsLock = $false
$pausedByScript = $false
$handoverStarted = $false
$receipt = $null
$old = $null
$result = [ordered]@{ at = [DateTimeOffset]::Now.ToString('o'); port = $Port; task = $TaskName; status = 'PREPARING' }
try {
    try { $ownsLock = $lock.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $ownsLock = $true }
    if (-not $ownsLock) { throw 'RECOVERY_ALREADY_RUNNING' }
    $receipt = Join-Path $PSScriptRoot ('logs\recovery\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    New-Item -ItemType Directory -Path $receipt -Force | Out-Null
    $task = Get-ScheduledTask -TaskPath '\' -TaskName $TaskName
    $result.taskWasEnabled = [bool]$task.Settings.Enabled
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $listeners = @(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $Port)
    if ($listeners.Count) {
        $listener = Read-Listener
        $old = Get-Process -Id $listener.OwningProcess
        $oldStart = $old.StartTime
        $descriptor = Get-CimInstance Win32_Process -Filter "ProcessId = $($old.Id)"
        $owner = Invoke-CimMethod -InputObject $descriptor -MethodName GetOwnerSid
        if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne $identity -or
            $descriptor.Name -notmatch '^pythonw?\.exe$' -or $descriptor.CommandLine -notmatch $entryPattern) {
            throw 'PORT_OWNER_UNVERIFIED'
        }
        $null = $old.Handle
        $result.oldPid = $old.Id
    } elseif ([string]$task.State -in @('Running', 'Queued')) {
        throw 'STARTUP_TASK_ALREADY_ACTIVE'
    }
    if ($result.taskWasEnabled) {
        Disable-ScheduledTask -TaskPath '\' -TaskName $TaskName | Out-Null
        $pausedByScript = $true
    }
    if ((Get-ScheduledTask -TaskPath '\' -TaskName $TaskName).Settings.Enabled) { throw 'TASK_NOT_PAUSED' }
    $outage = [Diagnostics.Stopwatch]::StartNew()
    if ($old) {
        $leaseAge = [Diagnostics.Stopwatch]::StartNew()
        $drain = Read-Control 'drain'
        if ($drain.status -ne 'DRAINING') { throw $drain.status }
        if ($drain.pid -ne $old.Id -or (Read-Listener).OwningProcess -ne $old.Id -or
            (Get-Process -Id $old.Id).StartTime -ne $oldStart -or $leaseAge.Elapsed.TotalSeconds -ge 40) {
            throw 'DRAIN_OWNER_OR_LEASE_CHANGED'
        }
        $handoverStarted = $true
        $outage.Restart()
        $old.Kill()
        if (-not $old.WaitForExit(10000)) { throw 'OLD_SERVER_DID_NOT_EXIT' }
    } else {
        $handoverStarted = $true
    }
    if (Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $Port) { throw 'PORT_STILL_IN_USE' }
    $envMonitor = $env:PLANNER_GRAPH_MONITOR_ENABLED
    $envEncoding = $env:PYTHONIOENCODING
    $envAccount = $env:PLANNER_RUN_AS_EMAIL
    try {
        $env:PLANNER_GRAPH_MONITOR_ENABLED = 'true'
        $env:PYTHONIOENCODING = 'utf-8'
        $env:PLANNER_RUN_AS_EMAIL = 'legal@has.edu.vn'
        Write-Host 'Sign in with legal@has.edu.vn in Graph Explorer and complete MFA if prompted. The server verifies Graph automatically.'
        $new = Start-Process -FilePath $PythonExe -NoNewWindow -PassThru -WorkingDirectory $PSScriptRoot `
            -ArgumentList @('-B','-u',('"' + $entry + '"'),'--host','127.0.0.1','--port',"$Port",'--graph-startup','interactive') `
            -RedirectStandardOutput (Join-Path $receipt 'server.log') -RedirectStandardError (Join-Path $receipt 'server-error.log')
    } finally {
        $env:PLANNER_GRAPH_MONITOR_ENABLED = $envMonitor
        $env:PYTHONIOENCODING = $envEncoding
        $env:PLANNER_RUN_AS_EMAIL = $envAccount
    }
    $result.newPid = $new.Id
    $startup = [Diagnostics.Stopwatch]::StartNew()
    do {
        if ($new.HasExited) {
            $last = Select-String -LiteralPath (Join-Path $receipt 'server.log') -Pattern '"event": "GRAPH_STARTUP_PROBE"' |
                Select-Object -Last 1
            if ($last) { $result.graphStatus = ($last.Line | ConvertFrom-Json).status }
            throw 'NEW_SERVER_EXITED'
        }
        $listening = @(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $Port)
        if ($listening.Count) { break }
        Start-Sleep -Milliseconds 500
    } while ($startup.Elapsed.TotalSeconds -lt 650)
    if (-not $listening.Count) { throw 'STARTUP_TIMEOUT' }
    if ((Read-Listener).OwningProcess -ne $new.Id) { throw 'NEW_LISTENER_UNVERIFIED' }
    $verified = Read-Control 'verify'
    $result.graphStatus = $verified.status
    if ($verified.status -ne 'HEALTHY' -or (Read-Listener).OwningProcess -ne $new.Id -or $new.HasExited) {
        throw 'NEW_GRAPH_UNVERIFIED'
    }
    $result.outageSeconds = [math]::Round($outage.Elapsed.TotalSeconds, 2)
    $result.startupTaskRearmed = $false
    try {
        Enable-ScheduledTask -TaskPath '\' -TaskName $TaskName | Out-Null
        $result.startupTaskRearmed = [bool](Get-ScheduledTask -TaskPath '\' -TaskName $TaskName).Settings.Enabled
    } catch {
        throw 'STARTUP_TASK_REARM_FAILED'
    }
    if (-not $result.startupTaskRearmed) { throw 'STARTUP_TASK_REARM_FAILED' }
    $result.status = 'RECOVERED'
} catch {
    $result.status = 'FAILED'
    $message = $_.Exception.Message
    $result.reason = if ($message -cmatch '^[A-Z_]+$') { $message } else { 'WINDOWS_OPERATION_FAILED' }
    if ($handoverStarted) {
        Write-Warning 'Keep the startup task disabled and follow the rollback runbook. Check the recorded PID and Graph status.'
    }
} finally {
    if ($pausedByScript -and -not $handoverStarted) {
        try { Enable-ScheduledTask -TaskPath '\' -TaskName $TaskName | Out-Null }
        catch { $result.taskRestore = 'FAILED' }
    }
    if ($ownsLock) { $lock.ReleaseMutex() }
    if ($old) { $old.Dispose() }
    $lock.Dispose()
    if ($receipt) { $result | ConvertTo-Json | Set-Content -Encoding UTF8 (Join-Path $receipt 'result.json') }
}
$result | ConvertTo-Json
if ($result.status -ne 'RECOVERED') { exit 1 }
