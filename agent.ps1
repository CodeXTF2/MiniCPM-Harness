# Starts the agent in this terminal.
#   .\agent.ps1                              start, with the engine from ..\llama.cpp-omni
#   .\agent.ps1 --turn                       turn mode instead of live mode
#   .\agent.ps1 --api http://127.0.0.1:8080  use a model server that is already running
#   .\agent.ps1 --help                       all options
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { Write-Host "Python is missing: $python" -ForegroundColor Red; exit 1 }
$ownEngine = -not ($env:HARNESS_API -or ($args -match '^(--api(=|$)|--fake$|--help$|-h$)'))
if ($ownEngine) {
    foreach ($p in 46300, 8066, 19095) {
        if (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue) {
            Write-Host "CPM-o-Desktop is running (port $p). Two models do not fit on the graphics card." -ForegroundColor Yellow
            Write-Host 'Stop it first, or give the address of its server with --api.' -ForegroundColor Yellow
            exit 1
        }
    }
}
$oldEncoding = [Console]::OutputEncoding
$oldUtf8 = $env:PYTHONUTF8
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$env:PYTHONUTF8 = '1'
Push-Location $root
try {
    & $python -m harness @args
    $code = $LASTEXITCODE
} finally {
    Pop-Location
    $env:PYTHONUTF8 = $oldUtf8
    [Console]::OutputEncoding = $oldEncoding
}
exit $code
