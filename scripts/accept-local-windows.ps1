# Run from a clean, disposable Git checkout of the reviewed draft.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-fA-F]{40}$')]
    [string] $ExpectedCommit,
    [ValidateNotNullOrEmpty()]
    [string] $Python = 'python.exe',
    [ValidateNotNullOrEmpty()]
    [string] $Model = 'qwen3.5:9b'
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ActualCommit = & git -C $Root rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $ActualCommit -ne $ExpectedCommit) {
    throw 'This checkout does not match the reviewed commit.'
}
$LocalEdits = & git -C $Root status --porcelain --untracked-files=no
if ($LASTEXITCODE -ne 0 -or $LocalEdits) {
    throw 'Use a clean, separate checkout of the reviewed draft.'
}

# Resolve an installed interpreter; do not install packages or change settings.
$Python = (Get-Command -Name $Python -CommandType Application -ErrorAction Stop).Source
Push-Location $Root
try {
    $ProbeCode = 'import asyncio; asyncio.run(asyncio.sleep(0)); print(''asyncio passed'')'
    $Probe = Start-Process -FilePath $Python -ArgumentList "-B -u -c `"$ProbeCode`"" -NoNewWindow -PassThru
    try {
        if (-not $Probe.WaitForExit(10000)) {
            $Probe.Kill()
            throw 'Plain Python asyncio did not start in 10 seconds. No AARAN run was started.'
        }
        if ($Probe.ExitCode -ne 0) { throw 'Plain Python asyncio did not start successfully.' }
    } finally { $Probe.Dispose() }

    & $Python -B -c "import sys, importlib.metadata as m; import ollama, httpx; print('Python', sys.version.split()[0], 'Ollama client', m.version('ollama'))"
    if ($LASTEXITCODE -ne 0) { throw 'The selected Python needs the Ollama client and its dependencies.' }
    & $Python -B -m aaran.development_cli preflight --ollama-model $Model
    if ($LASTEXITCODE -ne 0) { throw 'Local Ollama preflight did not pass. No inference was started.' }

    $Run = Join-Path ([IO.Path]::GetTempPath()) ('aaran-live-' + [guid]::NewGuid().ToString('N'))
    Write-Host "Acceptance run directory: $Run"
    Write-Host 'Review each prompt. Only approve the staged two-file fixture.'
    & $Python -B -m aaran.development_cli run 'Change staged message.txt to ready and status.txt to checked. Keep a final newline in both files.' --fixture-profile paired --ollama-model $Model --run-dir $Run
    if ($LASTEXITCODE -ne 0) { throw 'The real Ollama run did not produce a verified proposal.' }

    # Each CLI invocation is a new process and does not call the model.
    $RawHistory = & $Python -B -m aaran.development_cli history $Run
    if ($LASTEXITCODE -ne 0) { throw 'The saved plan history could not be reopened.' }
    $Plans = @(($RawHistory | Out-String | ConvertFrom-Json) | Where-Object { $_.plan_id })
    if ($Plans.Count -lt 1) { throw 'No saved development plans were found.' }
    $Ready = @()
    foreach ($Plan in $Plans) {
        $Raw = & $Python -B -m aaran.development_cli inspect $Run $Plan.plan_id --json
        if ($LASTEXITCODE -ne 0) { throw 'A saved plan could not be inspected.' }
        $Result = $Raw | Out-String | ConvertFrom-Json
        if ($Result.ready_for_human_approval -eq $true -and $Result.verification -eq 'passed') {
            $Ready += $Result
        }
    }
    if ($Ready.Count -ne 1) { throw 'Exactly one verified two-file proposal must reopen.' }

    $Message = [BitConverter]::ToString([IO.File]::ReadAllBytes((Join-Path $Run 'project/message.txt')))
    $Status = [BitConverter]::ToString([IO.File]::ReadAllBytes((Join-Path $Run 'project/status.txt')))
    if ($Message -ne '6F-72-69-67-69-6E-61-6C-0A' -or $Status -ne '70-65-6E-64-69-6E-67-0A') {
        throw 'The original fixture bytes changed.'
    }
    Write-Host "PASS: real local $Model, two-file proposal $($Ready[0].plan_id), restarted verification, unchanged fixture bytes."
    Write-Host "Reviewed checkout commit: $ActualCommit"
} finally {
    Pop-Location
}
