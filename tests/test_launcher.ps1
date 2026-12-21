# Windows PowerShell smoke tests with a fake Docker CLI; no actual containers.
$ErrorActionPreference = "Stop"
$root = Join-Path ([IO.Path]::GetTempPath()) ("proxyforge-test-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $root | Out-Null
Copy-Item (Join-Path $PSScriptRoot "..\proxyforge.ps1") $root
$launcher = Join-Path $root "proxyforge.ps1"
$global:LauncherCalls = New-Object System.Collections.Generic.List[string]

$global:LauncherUseRealProcess = $false
function New-Object {
    param([string]$TypeName)
    if ($TypeName -ne "System.Diagnostics.Process" -or $global:LauncherUseRealProcess) {
        return Microsoft.PowerShell.Utility\New-Object -TypeName $TypeName
    }
    $task = [pscustomobject]@{}
    $task | Add-Member ScriptMethod GetAwaiter { return $this }
    $task | Add-Member ScriptMethod GetResult { return "" }
    $stream = [pscustomobject]@{ Task = $task }
    $stream | Add-Member ScriptMethod ReadToEndAsync { return $this.Task }
    $p = [pscustomobject]@{ ExitCode = 0; StartInfo = $null; StandardOutput = $stream; StandardError = $stream }
    $p | Add-Member ScriptMethod Start {
        $global:LauncherCalls.Add("$($this.StartInfo.FileName) $($this.StartInfo.Arguments)")
        return $true
    }
    $p | Add-Member ScriptMethod WaitForExit { param($timeout) return $true }
    $p | Add-Member ScriptMethod Dispose {}
    $p | Add-Member ScriptMethod Kill {}
    return $p
}
function Start-Process {
    param([string]$FilePath)
    $global:LauncherCalls.Add("$FilePath")
}
function Invoke-WebRequest {
    param($Uri, [switch]$UseBasicParsing, $TimeoutSec)
    return [pscustomobject]@{ StatusCode = 200 }
}
function docker.exe {
    $global:LauncherCalls.Add("interactive docker $($args -join ' ')")
    $global:LASTEXITCODE = 0
}
function tar.exe {
    $global:LauncherCalls.Add("backup $($args -join ' ')")
    $global:LASTEXITCODE = 0
}
function Assert-Call {
    param([string]$Pattern)
    if (!($global:LauncherCalls -match $Pattern)) { throw "Expected command: $Pattern" }
}
function Assert-NoCall {
    param([string]$Pattern)
    if ($global:LauncherCalls -match $Pattern) { throw "Unexpected command: $Pattern" }
}
try {
    $tokens = $null
    $errors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($launcher, [ref]$tokens, [ref]$errors) | Out-Null
    if ($errors.Count -gt 0) { throw ($errors | Out-String) }
    & $launcher Start -NoBrowser
    Assert-Call 'compose -f docker-compose.portainer.yml up -d --remove-orphans web'
    Assert-NoCall 'migrate-if-needed|interactive docker|backup '
    if ($env:PROXYFORGE_DATA_DIR -ne $root.Replace('\','/')) { throw "Incorrect data directory" }
    if ($env:PROXYFORGE_BIND_IP -ne "127.0.0.1" -or $env:PROXYFORGE_SECURE_COOKIE -ne "0") { throw "Unsafe local configuration" }

    $global:LauncherCalls.Clear()
    & $launcher AddUser -Username BOB -NoBrowser
    Assert-Call 'interactive docker compose -f docker-compose.portainer.yml exec web python -m src.accounts ensure bob'
    Assert-NoCall 'migrate-if-needed|backup '

    New-Item -ItemType Directory -Path (Join-Path $root "output\projects") -Force | Out-Null
    Set-Content -Path (Join-Path $root "output\projects\legacy.json") -Value '{}'
    $global:LauncherCalls.Clear()
    & $launcher Start -LegacyOwner alice -NoBrowser
    Assert-Call 'backup '
    Assert-Call 'interactive docker exec -it proxyforge-maintenance python -m src.accounts ensure alice'
    Assert-Call 'interactive docker exec -i proxyforge-maintenance python -u -m src.accounts migrate-if-needed alice'
    Assert-Call 'rm -f proxyforge-maintenance'

    New-Item -ItemType Directory -Path (Join-Path $root "output\users\alice\output") -Force | Out-Null
    Set-Content -Path (Join-Path $root "output\users\alice\output\legacy-migrated.json") -Value '{}'
    $global:LauncherCalls.Clear()
    & $launcher AddUser -Username bob -NoBrowser
    Assert-NoCall 'migrate-if-needed|backup '
    Assert-Call 'ensure bob'

    $global:LauncherCalls.Clear()
    & $launcher Reset -NoBrowser
    Assert-Call 'down --remove-orphans'
    Assert-NoCall 'down.*(--volumes| -v)|wsl|system prune|migrate-if-needed'
    Assert-Call 'up -d --remove-orphans web'

    $global:LauncherCalls.Clear()
    . $launcher Restart -NoBrowser
    Assert-Call 'up -d --remove-orphans --force-recreate web'
    Assert-NoCall 'down|migrate-if-needed'
    # Exercise the real native process implementation on Windows, not
    # just the mocked Docker process, including quick successful exits.
    $global:LauncherUseRealProcess = $true
    Invoke-Docker -Executable "cmd.exe" -Arguments @("/c","exit","0") -TimeoutSeconds 10 -Quiet
    $failure = $null
    try {
        Invoke-Docker -Executable "cmd.exe" -Arguments @("/c",'"echo launcher-probe-error 1>&2 & exit /b 7"') -TimeoutSeconds 10 -Quiet
    } catch { $failure = $_.Exception.Message }
    if ($failure -notmatch 'code 7' -or $failure -notmatch 'launcher-probe-error') {
        throw "Native process exit/error capture failed: $failure"
    }
    Write-Host "Launcher smoke tests passed."
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
    Remove-Variable LauncherCalls,LauncherUseRealProcess -Scope Global -ErrorAction SilentlyContinue
}
