# Thin PowerShell 5.1+ wrapper for VISE Installer, Diagnostics Doctor & Mod Manager CLI.
# Forwards all arguments directly to scripts/vise-manage.py using Python 3.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyScript = Join-Path $scriptDir 'vise-manage.py'

if (-not (Test-Path -LiteralPath $pyScript -PathType Leaf)) {
    [Console]::Error.WriteLine("Error: Could not find '$pyScript'.")
    exit 1
}

function Test-Python3Candidate {
    param(
        [string]$Exe,
        [string[]]$PrefixArgs
    )

    $cmd = Get-Command -Name $Exe -ErrorAction SilentlyContinue
    if ($null -eq $cmd) {
        return $false
    }

    try {
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        if ($PrefixArgs.Count -gt 0) {
            & $cmd.Source @PrefixArgs -c "import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)" *> $null
        } else {
            & $cmd.Source -c "import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)" *> $null
        }
        $ok = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = $prevPref
        return $ok
    } catch {
        return $false
    }
}

$pythonExe = $null
$pythonPrefix = @()

if (Test-Python3Candidate -Exe 'py' -PrefixArgs @('-3')) {
    $pythonExe = (Get-Command -Name 'py').Source
    $pythonPrefix = @('-3')
} elseif (Test-Python3Candidate -Exe 'python' -PrefixArgs @()) {
    $pythonExe = (Get-Command -Name 'python').Source
    $pythonPrefix = @()
} elseif (Test-Python3Candidate -Exe 'python3' -PrefixArgs @()) {
    $pythonExe = (Get-Command -Name 'python3').Source
    $pythonPrefix = @()
} else {
    [Console]::Error.WriteLine('Error: Python 3 is required to run vise-manage. Install Python 3.8+ and ensure it is on PATH.')
    exit 1
}

$forwardArgs = @()
if ($null -ne $args -and $args.Count -gt 0) {
    $forwardArgs = @($args)
}

if ($pythonPrefix.Count -gt 0) {
    & $pythonExe @pythonPrefix $pyScript @forwardArgs
} else {
    & $pythonExe $pyScript @forwardArgs
}
exit $LASTEXITCODE
