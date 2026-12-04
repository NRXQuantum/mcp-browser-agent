#Requires -Version 5.1
<#
.SYNOPSIS
  One-command installer for mcp-browser-agent on Windows.

.DESCRIPTION
  Downloads the latest source, installs Python 3.12 with winget when needed,
  creates a virtualenv, installs the package and Playwright Chromium, then
  starts the live view + MCP server (unless -NoRun is given).

.EXAMPLE
  irm https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.ps1 | iex

.EXAMPLE
  & ([scriptblock]::Create((irm https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.ps1))) -NoRun
#>
[CmdletBinding()]
param(
    [string]$Dir = "$HOME\mcp-browser-agent",
    [string]$Repo = "NRXQuantum/mcp-browser-agent",
    [string]$Branch = "main",
    [string]$Source = "",
    [switch]$NoBrowser,
    [switch]$NoRun,
    [string]$Addons = "",     # e.g. "external-access,cloudflare-tunnel"
    [switch]$Tunnel,          # one-click public Cloudflare URL (MCP)
    [switch]$TunnelLive       # also publish the authenticated live view (opt-in)
)

$ErrorActionPreference = "Stop"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

function Write-Step($m) { Write-Host "[*] $m" -ForegroundColor Cyan }
function Write-Ok($m)   { Write-Host "[ok] $m" -ForegroundColor Green }
function Write-Warn($m) { Write-Host "[!] $m" -ForegroundColor Yellow }

function Test-Python($exe) {
    if (-not $exe) { return $false }
    try {
        & $exe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

function Find-Python {
    $candidates = @()
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $candidates += $cmd.Source }
    }
    foreach ($v in @("314", "313", "312", "311", "310")) {
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe")
        $candidates += "C:\Python$v\python.exe"
    }
    foreach ($p in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
        if ((Test-Path $p) -and (Test-Python $p)) { return $p }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Step "Installing Python 3.12 with winget ..."
        & winget install --id Python.Python.3.12 -e --source winget `
            --accept-package-agreements --accept-source-agreements --silent
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                    [Environment]::GetEnvironmentVariable("Path", "User")
        $python = Find-Python
    }
}
if (-not $python) {
    throw "Python 3.10+ is required. Install it from https://www.python.org/downloads/windows/ and re-run."
}
Write-Ok "Python: $(& $python -c 'import sys; print(sys.version.split()[0])')"

# ---------------------------------------------------------------- source
$tmp = $null
if ($Source) {
    $src = (Resolve-Path $Source).Path
} elseif ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "pyproject.toml"))) {
    $src = $PSScriptRoot
} else {
    $tmp = Join-Path $env:TEMP ("mba-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tmp -Force | Out-Null
    $zip = Join-Path $tmp "src.zip"
    Write-Step "Downloading $Repo ($Branch) ..."
    Invoke-WebRequest -UseBasicParsing "https://codeload.github.com/$Repo/zip/refs/heads/$Branch" -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    $src = Get-ChildItem $tmp -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName "pyproject.toml") } |
        Select-Object -First 1 -ExpandProperty FullName
    if (-not $src) { throw "the downloaded archive contains no pyproject.toml" }
}
if (-not (Test-Path (Join-Path $src "pyproject.toml"))) {
    throw "not a mcp-browser-agent source tree: $src"
}
Write-Ok "Source: $src"

# ---------------------------------------------------------------- copy
New-Item -ItemType Directory -Path $Dir -Force | Out-Null
if ((Resolve-Path $src).Path -ne (Resolve-Path $Dir).Path) {
    Write-Step "Copying source to $Dir ..."
    & robocopy $src $Dir /E /XD ".venv" "__pycache__" ".git" ".pytest_cache" /XF "config.yaml" "*.pyc" | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copy failed (robocopy exit code $LASTEXITCODE)" }
}
if ($tmp) { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
Set-Location $Dir

$config = Join-Path $Dir "config.yaml"
if (-not (Test-Path $config)) {
    Copy-Item (Join-Path $Dir "config.example.yaml") $config
}

# ---------------------------------------------------------------- venv
$venv = Join-Path $Dir ".venv"
$vpy = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $vpy)) {
    Write-Step "Creating virtualenv ..."
    & $python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
}
# Windows PowerShell 5.1 turns native stderr into terminating errors under "Stop"; pip writes warnings there.
$ErrorActionPreference = "Continue"
& $vpy -m pip install --disable-pip-version-check --quiet --upgrade pip 2>$null
Write-Step "Installing mcp-browser-agent and its dependencies ..."
& $vpy -m pip install --disable-pip-version-check --quiet "hatchling>=1" editables 2>$null
& $vpy -m pip install --disable-pip-version-check --no-build-isolation -e $Dir
if ($LASTEXITCODE -ne 0) {
    Write-Warn "editable install failed without build isolation; retrying with build isolation ..."
    & $vpy -m pip install --disable-pip-version-check -e $Dir
    if ($LASTEXITCODE -ne 0) { throw "pip install -e . failed" }
}
$ErrorActionPreference = "Stop"

if (-not $NoBrowser) {
    Write-Step "Installing Chromium for Playwright ..."
    & $vpy -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Playwright Chromium install failed" }
}

# ---------------------------------------------------------------- launcher
$exe = Join-Path $venv "Scripts\mcp-browser-agent.exe"
$cmdPath = Join-Path $Dir "mcp-browser-agent.cmd"
$cmd = "@echo off`r`n`"$exe`" %*`r`n"
Set-Content -Path $cmdPath -Value $cmd -Encoding ASCII

Write-Ok "Installed to $Dir"
Write-Host ""
Write-Host "Start it with:" -ForegroundColor Cyan
Write-Host "  `"$cmdPath`" serve --transport streamable-http --mcp-port 8766" -ForegroundColor Blue
Write-Host ""
Write-Host "Optional add-ons: --addon external-access (token-free MCP), --tunnel (public MCP URL), --tunnel-live (public live view), --addon full-control" -ForegroundColor Gray
Write-Host ""

if (-not $NoRun) {
    Write-Step "Starting the agent (live view + MCP); Ctrl+C stops it ..."
    $extra = @()
    foreach ($a in ($Addons -split ",")) { if ($a.Trim()) { $extra += @("--addon", $a.Trim()) } }
    if ($Tunnel) { $extra += "--tunnel" }
    if ($TunnelLive) { $extra += "--tunnel-live" }
    & $exe serve --transport streamable-http --mcp-port 8766 --config $config @extra
}
