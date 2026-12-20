# Windows PowerShell 5.1 / PowerShell 7 local multi-user launcher.
# Reset recreates containers, never deletes persistent data.
[CmdletBinding()]
param(
    [ValidateSet("Start","Restart","Reset","Update","AddUser","Users","Stop","Status","RecoverDocker")]
    [string]$Action = "Start",
    [string]$Username,
    [string]$LegacyOwner,
    [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
Set-StrictMode -Version 2.0
$Root = $PSScriptRoot
$Compose = @("compose", "-f", "docker-compose.portainer.yml")
$env:PROXYFORGE_DATA_DIR = $Root.Replace('\','/')
$env:PROXYFORGE_BIND_IP = "127.0.0.1"
$env:PROXYFORGE_SECURE_COOKIE = "0"
$Url = "http://127.0.0.1:8501"
$Desktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"

function Invoke-Docker {
    param([string[]]$Arguments, [int]$TimeoutSeconds = 120, [switch]$Quiet,
          [string]$Executable = "docker.exe")
    # Start-Process -NoNewWindow/-RedirectStandard* can return a null
    # ExitCode on Windows PowerShell. Own the native process handle directly.
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $Executable
    # Arguments are fixed tokens or validated usernames; no shell or passwords.
    $info.Arguments = $Arguments -join ' '
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = [bool]$Quiet
    $info.RedirectStandardError = [bool]$Quiet
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        if (!$process.Start()) { throw "Could not start $Executable." }
        if ($Quiet) {
            # Drain both pipes asynchronously so neither can deadlock.
            $stdout = $process.StandardOutput.ReadToEndAsync()
            $stderr = $process.StandardError.ReadToEndAsync()
        }
        if (!$process.WaitForExit($TimeoutSeconds * 1000)) {
            try { $process.Kill() } catch {}
            throw "Docker command timed out: $Executable $($Arguments -join ' ')."
        }
        $code = $process.ExitCode
        if ($null -eq $code -or $code -ne 0) {
            $detail = ""
            if ($Quiet) {
                $detail = ($stderr.GetAwaiter().GetResult() + " " + $stdout.GetAwaiter().GetResult()).Trim()
            }
            throw "Docker exited with code $code : $Executable $($Arguments -join ' '). $detail"
        }
        if ($Quiet) {
            $null = $stdout.GetAwaiter().GetResult()
            $null = $stderr.GetAwaiter().GetResult()
        }
    } finally { $process.Dispose() }
}

function Invoke-Compose {
    param([string[]]$Arguments, [int]$TimeoutSeconds = 120)
    Invoke-Docker -Arguments ($Compose + $Arguments) -TimeoutSeconds $TimeoutSeconds
}

function Invoke-Interactive {
    param([string[]]$Arguments)
    # Real terminal needed for Python getpass; keep the password out of logs.
    & docker.exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Account or migration command failed." }
}

function Wait-Docker {
    $deadline = (Get-Date).AddSeconds(120)
    $started = $false
    $lastError = ""
    do {
        try {
            Invoke-Docker -Arguments @("info","--format","{{.ServerVersion}}") -TimeoutSeconds 15 -Quiet
            return
        } catch {
            $lastError = $_.Exception.Message
            if (!$started) {
                Write-Host "Waiting for Docker Desktop..." -ForegroundColor Cyan
                if (!(Test-Path -LiteralPath $Desktop)) { throw "Docker Desktop is not installed at $Desktop" }
                if (!(Get-Process -Name "Docker Desktop" -ErrorAction SilentlyContinue)) {
                    Start-Process -FilePath $Desktop
                }
                $started = $true
            }
            Start-Sleep -Seconds 3
        }
    } while ((Get-Date) -lt $deadline)
    throw "Docker did not become ready. Last error: $lastError Run .\proxyforge.cmd RecoverDocker if the engine is unavailable."
}

function Wait-Web {
    $deadline = (Get-Date).AddSeconds(90)
    do {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) { return }
        } catch {}
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    Invoke-Compose -Arguments @("ps","-a")
    Invoke-Compose -Arguments @("logs","--tail=30","web")
    throw "ProxyForge did not become ready at $Url. Use Status or RecoverDocker."
}

function Get-ValidUsername {
    param([string]$Name)
    if (!$Name) { $Name = Read-Host "Username" }
    if ($Name -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$') {
        throw "Use 1-40 ASCII letters, numbers, underscores or hyphens; start with a letter or number."
    }
    return $Name.ToLowerInvariant()
}

function Test-LegacyPending {
    $users = Join-Path $Root "output\users"
    if (Test-Path -LiteralPath $users) {
        foreach ($user in Get-ChildItem -LiteralPath $users -Directory) {
            if (Test-Path -LiteralPath (Join-Path $user.FullName "output\legacy-migrated.json")) { return $false }
        }
    }
    $projects = Join-Path $Root "output\projects"
    if ((Test-Path -LiteralPath $projects) -and @(Get-ChildItem -LiteralPath $projects -File -Filter "*.json").Count -gt 0) {
        return $true
    }
    $bank = Join-Path $Root "output\art_bank.json"
    if (Test-Path -LiteralPath $bank) {
        $raw = (Get-Content -LiteralPath $bank -Raw).Trim()
        return ($raw -ne "{}" -and $raw -ne "")
    }
    return $false
}

function Backup-Legacy {
    $backup = Join-Path (Split-Path -Parent $Root) ("proxyforge-before-migration-" + (Get-Date -Format "yyyyMMdd-HHmmss-fff") + ".tar")
    $folders = @(@("input","output","data") | Where-Object { Test-Path -LiteralPath $_ })
    if ($folders.Count -eq 0) { throw "No data folders found." }
    Write-Host "Creating backup: $backup" -ForegroundColor Cyan
    & tar.exe -cf $backup @folders
    if ($LASTEXITCODE -ne 0) { throw "Backup failed. Migration was not started." }
}

function Invoke-PendingMigration {
    if (!(Test-LegacyPending)) { return }
    Write-Host "An unmigrated single-user library was found." -ForegroundColor Yellow
    $owner = $LegacyOwner
    if (!$owner) { $owner = Read-Host "Account that should own the OLD collection (not a new empty user)" }
    $owner = Get-ValidUsername $owner
    # The old and new compose files use the same project/service. Stop the
    # service before touching the shared JSON bank, including during backup.
    Invoke-Compose -Arguments @("stop","web")
    Backup-Legacy
    # Separate container startup from interactive password entry. In particular,
    # a stuck Docker "Created" state must time out instead of hiding a prompt.
    $maintenance = "proxyforge-maintenance"
    Invoke-Compose -Arguments @("run","-d","--no-deps","--name",$maintenance,"web","sleep","infinity")
    try {
        Write-Host "Ensuring account $owner exists; existing passwords are unchanged." -ForegroundColor Cyan
        Invoke-Interactive -Arguments @("exec","-it",$maintenance,"python","-m","src.accounts","ensure",$owner)
        Write-Host "Migrating existing data to $owner..." -ForegroundColor Cyan
        # Do not impose a time limit on the actual disk migration.
        Invoke-Interactive -Arguments @("exec","-i",$maintenance,"python","-u","-m","src.accounts","migrate-if-needed",$owner)
    } finally {
        Invoke-Docker -Arguments @("rm","-f",$maintenance) -TimeoutSeconds 60
    }
}

function Start-Library {
    param([switch]$Recreate)
    # Cached builds pick up a newly pulled revision and are inexpensive
    # when nothing has changed. No automatic git pull on routine starts.
    Invoke-Compose -Arguments @("build","web") -TimeoutSeconds 900
    Invoke-PendingMigration
    $argsUp = @("up","-d","--remove-orphans")
    if ($Recreate) { $argsUp += "--force-recreate" }
    Invoke-Compose -Arguments ($argsUp + @("web"))
    Wait-Web
    Write-Host "ProxyForge is ready: $Url" -ForegroundColor Green
}

Push-Location -LiteralPath $Root
try {
    if ($Action -eq "RecoverDocker") {
        Write-Host "This stops Docker Desktop and ALL WSL distributions/containers, not just ProxyForge." -ForegroundColor Yellow
        if ((Read-Host "Save other work first. Type RECOVER to continue") -cne "RECOVER") { return }
        # The Docker Desktop CLI is unavailable on some older installs.
        try { Invoke-Docker -Arguments @("desktop","stop") -TimeoutSeconds 45 }
        catch { Read-Host "Quit Docker Desktop completely from the tray, then press Enter" | Out-Null }
        if (Get-Process -Name "Docker Desktop" -ErrorAction SilentlyContinue) {
            throw "Docker Desktop is still running. Quit it completely and retry."
        }
        & wsl.exe --shutdown
        if ($LASTEXITCODE -ne 0) { throw "WSL shutdown failed." }
        Start-Process -FilePath $Desktop
    }
    Wait-Docker
    switch ($Action) {
        "Stop" { Invoke-Compose -Arguments @("stop","web"); return }
        "Status" {
            Invoke-Compose -Arguments @("ps","-a")
            Invoke-Compose -Arguments @("logs","--tail=50","web")
            return
        }
        "Update" {
            $branch = & git branch --show-current
            if ($LASTEXITCODE -ne 0 -or $branch -ne "archidekt-soriano") { throw "Switch to archidekt-soriano before updating." }
            & git pull --ff-only origin archidekt-soriano
            if ($LASTEXITCODE -ne 0) { throw "Git update failed; existing data is unchanged." }
        }
        "Reset" { Invoke-Compose -Arguments @("down","--remove-orphans") }
    }
    if ($Action -eq "AddUser") {
        $name = Get-ValidUsername $Username
        Start-Library
        Invoke-Interactive -Arguments ($Compose + @("exec","web","python","-m","src.accounts","ensure",$name))
        Write-Host "Account $name is available. Sign out or open a private browser window to use it." -ForegroundColor Green
    } elseif ($Action -eq "Users") {
        Start-Library
        Invoke-Interactive -Arguments ($Compose + @("exec","-T","web","python","-m","src.accounts","list"))
        return
    } else {
        Start-Library -Recreate:($Action -eq "Restart")
    }
    if (!$NoBrowser) { Start-Process $Url }
} finally {
    Pop-Location
}
