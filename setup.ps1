# One-command setup of ntests from a fresh clone: a Python environment with the agents and the backend, the app's screens
# built, and a check of the browser and the local model. Run it again at any time: it only does what is missing.
#
#   powershell -ExecutionPolicy Bypass -File setup.ps1            # everything, asking before the model download
#   powershell -ExecutionPolicy Bypass -File setup.ps1 -Offline   # nothing downloaded: Python packages already installed and
#                                                                 # pnpm's own store only (used by the release check)
param(
    [switch]$Offline,    # download nothing: the venv sees the packages already installed, pnpm uses its store
    [switch]$NoApp,      # skip building the screens (the CLI and agents work without them)
    [switch]$NoPrompt,   # never ask; the model download is skipped and its command printed
    [switch]$Dev,        # also the tools for working on ntests: pytest and ruff
    [string]$Python = '' # a Python 3.11 to 3.13 to use; found by itself otherwise
)
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Problems = @()

function Say([string]$Text) { Write-Host "== $Text" -ForegroundColor Cyan }
function Note([string]$Text) { Write-Host "   $Text" }
function Problem([string]$Text) { Write-Host "   $Text" -ForegroundColor Yellow; $script:Problems += $Text }

function Test-Python([string]$Exe, [string[]]$Pre) {
    try {
        $v = & $Exe @Pre -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v -match '^3\.(1[1-3])$') { return $true }
    } catch { }
    return $false
}

# --- Python -------------------------------------------------------------------------------------------------------------
Say 'Python'
$Found = $null
if ($Python) {
    if (Test-Python $Python @()) { $Found = @($Python) } else { throw "$Python is not Python 3.11 to 3.13" }
} else {
    foreach ($candidate in @(@('py', '-3.11'), @('py', '-3.12'), @('py', '-3.13'), @('python'), @('python3'))) {
        $pre = @($candidate | Select-Object -Skip 1)
        if (Test-Python $candidate[0] $pre) { $Found = $candidate; break }
    }
}
if (-not $Found) { throw 'Python 3.11, 3.12 or 3.13 is needed: install it from python.org, then run this again.' }
Note "Using $($Found -join ' ')"

$Venv = Join-Path $Root '.venv'
$VenvPython = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $VenvPython)) {
    Say 'Making the environment in .venv'
    $venvArgs = @('-m', 'venv', $Venv)
    if ($Offline) { $venvArgs += '--system-site-packages' }  # offline: the packages come from the Python already installed
    $pre = @($Found | Select-Object -Skip 1)
    & $Found[0] @pre @venvArgs
    if ($LASTEXITCODE -ne 0) { throw 'Could not make the virtual environment' }
}

Say 'The agents and the backend'
$pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '-q')
if ($Offline) { $pipArgs += @('--no-index', '--no-build-isolation') }
$agents = if ($Dev) { 'agents[dev]' } else { 'agents' }
& $VenvPython @pipArgs -e (Join-Path $Root $agents)
if ($LASTEXITCODE -ne 0) { throw 'Installing the agents failed (see above)' }
& $VenvPython @pipArgs -r (Join-Path $Root 'backend\requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Installing the backend failed (see above)' }
Note 'Installed'

# --- The screens ----------------------------------------------------------------------------------------------------------
if (-not $NoApp) {
    Say 'The screens'
    $pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
    if (-not $pnpm) {
        Problem 'pnpm is missing: install Node.js, then run "corepack enable", then this again. The CLI works without the screens.'
    } else {
        Push-Location (Join-Path $Root 'apps\desktop')
        try {
            if ($Offline) { pnpm install --offline --frozen-lockfile } else { pnpm install --frozen-lockfile }
            if ($LASTEXITCODE -ne 0 -and $Offline) {
                Problem "pnpm's store lacks some packages, which -Offline may not download: run setup.ps1 without -Offline to build the screens"
            } elseif ($LASTEXITCODE -ne 0) { throw 'pnpm install failed' } else {
                pnpm build
                if ($LASTEXITCODE -ne 0) { throw 'Building the screens failed' }
                Note 'Built to apps\desktop\dist'
            }
        } finally { Pop-Location }
    }
}

# --- A browser ------------------------------------------------------------------------------------------------------------
Say 'A browser for the agents'
$Browser = & $VenvPython -c "import sys; sys.path.insert(0, r'$Root\backend'); from ntests.health import find_browser; print(find_browser() or '')"
if ($Browser) { Note "Found $Browser" } else {
    Problem 'No Chrome, Edge or Chromium found: install Google Chrome, or run: .venv\Scripts\python -m playwright install chromium'
}

# --- The local model ------------------------------------------------------------------------------------------------------
Say 'The local model'
$Script = Get-Content (Join-Path $Root 'agents\scripts\start_llm.ps1') -Raw
$Model = [Environment]::ExpandEnvironmentVariables(([regex]::Match($Script, '\$Model = "([^"]+)"').Groups[1].Value -replace '\$env:USERPROFILE', '%USERPROFILE%'))
$Server = [Environment]::ExpandEnvironmentVariables(([regex]::Match($Script, '\$Server = "([^"]+)"').Groups[1].Value -replace '\$env:USERPROFILE', '%USERPROFILE%'))
if (Test-Path $Model) { Note "Model file found: $Model" } else {
    $get = "$VenvPython -m pip install huggingface_hub; $VenvPython -c `"from huggingface_hub import hf_hub_download; hf_hub_download('openresearchtools/Qwen3.5-4B-GGUF', 'Qwen3.5-4B-Q4_K_M.gguf')`""
    $answer = 'n'
    if (-not $Offline -and -not $NoPrompt) { $answer = Read-Host '   The model file (about 2.7 GB, from Hugging Face) is missing. Download it now? [y/N]' }
    if ($answer -match '^(y|yes)$') {
        & $VenvPython -m pip install -q huggingface_hub
        & $VenvPython -c "from huggingface_hub import hf_hub_download; print(hf_hub_download('openresearchtools/Qwen3.5-4B-GGUF', 'Qwen3.5-4B-Q4_K_M.gguf'))"
        if ($LASTEXITCODE -ne 0) { Problem 'The model download failed; try again later' }
    } else {
        Problem "No model file yet. To get it: $get  (or use your own model server: set its URL in Settings)"
    }
}
if (-not (Test-Path $Server)) { Problem "No llama-server at $($Server): install llama.cpp, or pass -Server to agents\scripts\start_llm.ps1" }

# --- Ready? ---------------------------------------------------------------------------------------------------------------
Say 'Readiness'
$env:PYTHONPATH = "$Root\backend"
& $VenvPython -m ntests doctor
Write-Host ''
if ($Problems.Count) {
    Write-Host "Set up, with $($Problems.Count) thing(s) to finish:" -ForegroundColor Yellow
    $Problems | ForEach-Object { Write-Host "  - $_" }
} else {
    Write-Host 'Set up. Start the app with backend\ntests-desktop.cmd, or the CLI with backend\ntests.cmd' -ForegroundColor Green
}
