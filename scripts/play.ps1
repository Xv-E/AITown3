<#
.SYNOPSIS
  Start the AITown3 server and the Bevy client together.

.DESCRIPTION
  - Starts web/server.py in its own window (close that window or press Ctrl+C there to stop it).
    If a server already answers on the port, it is reused instead.
  - Waits until /api/health answers, then builds (cargo build) and runs the Bevy client against it.
  - Neo4j settings come from .env at the project root; in a git worktree without one, the main
    checkout's .env is used.

.EXAMPLE
  .\scripts\play.ps1                  # port 8765, debug client
  .\scripts\play.ps1 -Port 8766       # another port (e.g. next to a server that is already running)
  .\scripts\play.ps1 -Release         # optimised client (slower first build, smoother game)
  .\scripts\play.ps1 -NoBuild         # skip cargo build, run the last built client
  .\scripts\play.ps1 -Lab             # the long-term-goal lab (worlds/lab_journey.json), rebuilt from scratch in its
                                      # own database (aitownlab), port 8766, own saves: your game is not touched
  .\scripts\play.ps1 -CommissionLab   # the commission lab (worlds/lab_commissions.json), same database and port as -Lab:
                                      # people to buy from, sell to and run errands for, all on one square
  .\scripts\play.ps1 -StarRoomLab     # the big puzzle map (worlds/lab_star_room.json), same database and port as -Lab
  .\scripts\play.ps1 -DetectiveLab    # a murder in a snowed-in manor (worlds/manor.json), same database and port as -Lab;
                                      # Shift+P sets the detective (an LLM) to work
  .\scripts\play.ps1 -Estate          # a big estate and Mia, a servant who does whatever you order (worlds/estate.json),
                                      # same database and port as -Lab; Shift+P sets everyone going
  .\scripts\play.ps1 -StopServer      # stop the server this script started when the client closes
#>
param(
    [int]$Port = 8765,
    [switch]$Release,
    [switch]$NoBuild,
    [switch]$StopServer,
    [switch]$Lab,
    [switch]$CommissionLab,
    [switch]$StarRoomLab,
    [switch]$DetectiveLab,
    [switch]$Estate,
    [int]$WaitSeconds = 90
)

$ErrorActionPreference = "Stop"
$labScript = if ($CommissionLab) { "commission_lab.py" } elseif ($StarRoomLab) { "star_room_lab.py" } elseif ($DetectiveLab) { "detective_lab.py" } elseif ($Estate) { "estate_lab.py" } else { "goal_lab.py" }
if ($CommissionLab -or $StarRoomLab -or $DetectiveLab -or $Estate) { $Lab = $true }
$root = Split-Path -Parent $PSScriptRoot
if ($Lab -and -not $PSBoundParameters.ContainsKey("Port")) { $Port = 8766 }
$url = "http://127.0.0.1:$Port"

function Test-Server {
    try {
        $r = Invoke-RestMethod -Uri "$url/api/health" -TimeoutSec 3
        return [bool]$r.ok
    } catch {
        return $false
    }
}

# --- .env: this checkout's, or the main checkout's when this is a worktree without one ------
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) {
    $main = (git -C $root worktree list --porcelain 2>$null | Select-Object -First 1) -replace '^worktree ', ''
    if ($main) {
        $candidate = Join-Path $main ".env"
        if (Test-Path $candidate) { $envFile = $candidate }
    }
}
if (Test-Path $envFile) {
    # Only the Neo4j settings: the server loads the rest (LLM keys...) itself from its own .env.
    foreach ($line in Get-Content $envFile) {
        if ($line -match '^\s*(NEO4J_[A-Z_]+)\s*=\s*(.*?)\s*$') {
            Set-Item -Path "env:$($Matches[1])" -Value ($Matches[2].Trim('"', "'"))
        }
    }
    Write-Host "Neo4j settings from $envFile"
} else {
    Write-Host "No .env found: the server uses its defaults (bolt://localhost:7687, neo4j/password)." -ForegroundColor Yellow
}

# --- Lab: its own database, saves and settings, put back when the script ends --------------------
$labEnv = @{
    NEO4J_DATABASE = "aitownlab"
    MEMORY_NEO4J_DATABASE = "aitownlab"
    AITOWN3_SAVE_DIR = (Join-Path $root "saves\lab")
    AITOWN3_ACTIVE_HOPS = "off"   # Ada walks further than 6 places from you: keep her going
}
$before = @{}
if ($Lab) {
    if (Test-Server) { throw "Something already runs at $url. Close that server first (or pass -Port), so the lab starts clean." }
    $StopServer = $true
    foreach ($k in $labEnv.Keys) {
        $before[$k] = [Environment]::GetEnvironmentVariable($k)
        Set-Item -Path "env:$k" -Value $labEnv[$k]
    }
}
try {
if ($Lab) {
    Write-Host "Building the lab world in database aitownlab..."
    python (Join-Path $root "scripts\$labScript") --build
    if ($LASTEXITCODE -ne 0) { throw "could not build the lab world" }
}

# --- Server ------------------------------------------------------------------------------------
$server = $null
if (Test-Server) {
    Write-Host "A server is already running at $url - using it." -ForegroundColor Cyan
} else {
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $python) { throw "python not found on PATH" }
    Write-Host "Starting the server at $url (its own window)..."
    $server = Start-Process -FilePath $python `
        -ArgumentList @("web/server.py", "--host", "127.0.0.1", "--port", "$Port") `
        -WorkingDirectory $root -PassThru
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while (-not (Test-Server)) {
        if ($server.HasExited) { throw "The server stopped while starting (exit code $($server.ExitCode)). Look at its window / output." }
        if ((Get-Date) -gt $deadline) { throw "The server did not answer at $url within $WaitSeconds s." }
        Start-Sleep -Milliseconds 500
    }
    # The first state takes a while to put together; a client that starts before it shows an empty offline map
    try { Invoke-RestMethod -Uri "$url/api/play/state" -TimeoutSec $WaitSeconds | Out-Null } catch { }
    Write-Host "Server is up." -ForegroundColor Green
}

# --- Client ------------------------------------------------------------------------------------
$client = Join-Path $root "client"
$profileDir = if ($Release) { "release" } else { "debug" }
$exe = Join-Path $client "target\$profileDir\aitown3-bevy-client.exe"
if ($Lab -and -not $CommissionLab -and -not $DetectiveLab -and -not $Estate -and -not (Test-Path $exe)) {
    # A worktree that never built the client: the main checkout's build will do
    $mainRoot = (git -C $root worktree list --porcelain | Select-Object -First 1) -replace '^worktree ', ''
    $built = Join-Path $mainRoot "client\target\$profileDir\aitown3-bevy-client.exe"
    if (Test-Path $built) { $exe = $built; $NoBuild = $true }
}
if (-not $NoBuild) {
    Write-Host "Building the client ($profileDir)..."
    Push-Location $client
    try {
        if ($Release) { cargo build --release } else { cargo build }
        if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
    } finally {
        Pop-Location
    }
}
if (-not (Test-Path $exe)) { throw "Client not built yet: $exe (run without -NoBuild)" }

Write-Host "Starting the client against $url ..."
try {
    & $exe --server $url
} finally {
    if ($StopServer -and $server -and -not $server.HasExited) {
        Write-Host "Stopping the server (pid $($server.Id))..."
        Stop-Process -Id $server.Id
    } elseif ($server -and -not $server.HasExited) {
        Write-Host "The server keeps running in its own window (pid $($server.Id)); close it there when you are done."
    }
}
} finally {
    foreach ($k in $before.Keys) { [Environment]::SetEnvironmentVariable($k, $before[$k]) }
}
