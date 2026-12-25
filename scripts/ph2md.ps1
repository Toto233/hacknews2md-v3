[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments
)

$projectRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    $python = $venvPython
} else {
    $py311 = Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"
    $python = if (Test-Path -LiteralPath $py311) { $py311 } else { "python" }
}

$env:PYTHONPATH = $projectRoot
& $python -m ph_publisher.cli @Arguments
exit $LASTEXITCODE
