@echo off
title atmos-mixer setup
rem Installs the atmos-mixer helper for the current Windows user. No administrator rights needed.
rem It works together with the setup page of the plugin: keep that page open.
rem You can read everything it does below.
set "SETUP_FILE=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:SETUP_FILE); . ([scriptblock]::Create($t.Substring($t.IndexOf('#BEGIN' + ' SETUP#'))))"
if errorlevel 1 pause
exit /b

#BEGIN SETUP#
$ErrorActionPreference = 'Stop'
$key = '__KEY__'                        # one-time key: only the plugin page that made this file knows it
$extension = '__EXTENSION_ID__'
$hostName = 'com.atmos_mixer.helper'
$app = Join-Path $env:LOCALAPPDATA 'atmos-mixer'
$registry = if ($env:ATMOS_MIXER_REGISTRY) { $env:ATMOS_MIXER_REGISTRY } else { 'Software\Google\Chrome\NativeMessagingHosts' }
$uvUrl = 'https://github.com/astral-sh/uv/releases/download/0.11.7/uv-x86_64-pc-windows-msvc.zip'
$uvHash = 'fe0c7815acf4fc45f8a5eff58ed3cf7ae2e15c3cf1dceadbd10c816ec1690cc1'
$log = Join-Path $env:TEMP 'atmos-mixer-setup.log'
$state = @{ step = 'check'; detail = ''; error = ''; done = $false; seen = $false }
$received = $null; $token = ''

# --- The page asks for the progress here, and sends the program files. Only open during setup.
$listener = New-Object Net.HttpListener
$listener.Prefixes.Add('http://localhost:8766/')
try { $listener.Start() } catch { Write-Host "`n  Another setup is already running. Close its window first." -ForegroundColor Yellow; exit 1 }
$pending = $listener.GetContextAsync()

function Step-Server {
    while ($script:pending.IsCompleted) {
        $context = $script:pending.Result
        $script:pending = $listener.GetContextAsync()
        $request, $response = $context.Request, $context.Response
        try {
            $body = '{}'
            if ($request.Headers['X-Setup-Key'] -cne $key) { $response.StatusCode = 403 }
            elseif ($request.HttpMethod -eq 'POST' -and $request.Url.AbsolutePath -eq '/files' -and $request.ContentLength64 -lt 50MB) {
                $memory = New-Object IO.MemoryStream
                $request.InputStream.CopyTo($memory)
                $script:received = $memory.ToArray()
                $script:token = [string]$request.Headers['X-Helper-Token']
            }
            elseif ($request.Url.AbsolutePath -eq '/status') {
                $body = $state | ConvertTo-Json -Compress
                if ($state.done -or $state.error) { $state.seen = $true }
            }
            else { $response.StatusCode = 404 }
            $bytes = [Text.Encoding]::UTF8.GetBytes($body)
            $response.ContentType = 'application/json'
            $response.OutputStream.Write($bytes, 0, $bytes.Length)
            $response.Close()
        } catch { }                     # the page was closed or reloaded
    }
}

function Wait-Until([scriptblock]$ready, [int]$seconds, [string]$problem) {
    $end = (Get-Date).AddSeconds($seconds)
    while (-not (& $ready)) {
        if ((Get-Date) -gt $end) { throw $problem }
        Step-Server
        Start-Sleep -Milliseconds 100
    }
}

function Set-Step($name, $text) {
    $state.step = $name; $state.detail = ''
    Write-Host "  $text"
}

function Invoke-Program($file, $arguments, $problem) {
    $drive = New-Object IO.DriveInfo ($app.Substring(0, 1))
    $before = $drive.AvailableFreeSpace
    $process = Start-Process $file -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
    $null = $process.Handle             # needed to read the exit code later
    $tick = 0
    while (-not $process.HasExited) {
        Step-Server
        Start-Sleep -Milliseconds 100
        if (++$tick % 10 -eq 0) {
            $used = ($before - $drive.AvailableFreeSpace) / 1GB
            $state.detail = if ($used -gt 0.05) { '{0:N1} GB written so far' -f $used } else { '' }
        }
    }
    Get-Content "$log.out", "$log.err" -ErrorAction SilentlyContinue | Add-Content $log
    if ($process.ExitCode) {
        $lines = @(Get-Content "$log.err" -ErrorAction SilentlyContinue | Where-Object { $_.Trim() })
        $why = @($lines -match 'because|error') + @($lines | Select-Object -Last 1) | Select-Object -First 1
        throw "$problem $("$why" -replace '^\W+')"
    }
}

function Get-Text($path) { if (Test-Path $path) { [IO.File]::ReadAllText($path) } else { '' } }
function Set-Text($path, $text) { [IO.File]::WriteAllText($path, $text) }       # UTF-8 without a BOM

try {
    Write-Host "`n  Setting up atmos-mixer. Progress is shown in the plugin page.`n"
    Set-Content $log "Setup started $(Get-Date)"

    Set-Step 'check' 'Checking this PC'
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { throw 'No NVIDIA graphics card was found. The AI needs one.' }
    if (Test-Path "$app\removing") { Wait-Until { -not (Test-Path $app) } 90 'The old version is still being removed. Try again in a minute.' }
    $fresh = -not (Test-Path "$app\helper\.venv")
    if ($fresh -and (New-Object IO.DriveInfo ($app.Substring(0, 1))).AvailableFreeSpace -lt 12GB) { throw 'At least 12 GB of free disk space is needed during setup.' }

    Set-Step 'files' 'Receiving the program from the plugin'
    Wait-Until { $null -ne $script:received } 120 'The plugin page did not answer. Keep it open, then run setup again.'
    New-Item "$app\download" -ItemType Directory -Force | Out-Null
    [IO.File]::WriteAllBytes("$app\download\files.zip", $received)
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='atmos-out.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains("$app\") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 500
    $oldRequirements = if (Test-Path "$app\installed.json") { Get-Text "$app\helper\requirements.txt" } else { '' }
    if (Test-Path "$app\helper\atmos_helper") { Remove-Item "$app\helper\atmos_helper" -Recurse -Force }
    Expand-Archive "$app\download\files.zip" $app -Force
    Set-Text "$app\helper\token.txt" $token

    if ($fresh -or $oldRequirements -cne (Get-Text "$app\helper\requirements.txt")) {
        Set-Step 'tools' 'Downloading the installer tool (uv)'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $download = (New-Object Net.WebClient).DownloadFileTaskAsync($uvUrl, "$app\download\uv.zip")
        Wait-Until { $download.IsCompleted } 600 'The download took too long. Check your internet connection.'
        if ($download.IsFaulted) { throw "The download failed. $($download.Exception.InnerException.Message)" }
        if ((Get-FileHash "$app\download\uv.zip" -Algorithm SHA256).Hash -ne $uvHash) { throw 'The downloaded tool is damaged. Try again.' }
        Expand-Archive "$app\download\uv.zip" "$app\download\uv" -Force

        # Every package has a fixed version, and both sources (PyPI and PyTorch) are official, so uv may look in both.
        Set-Step 'packages' 'Downloading Python and the AI software. This is the largest part'
        $uv = "$app\download\uv\uv.exe"
        $env:UV_PYTHON_INSTALL_DIR = "$app\python"
        $env:UV_NO_CONFIG = '1'
        if (-not (Test-Path "$env:LOCALAPPDATA\uv\cache")) { $env:UV_CACHE_DIR = "$app\download\cache" }   # otherwise reuse earlier downloads
        Invoke-Program $uv "venv --clear --managed-python --python 3.12 `"$app\helper\.venv`"" 'Python could not be installed.'
        Invoke-Program $uv "pip install --index-strategy unsafe-best-match --python `"$app\helper\.venv\Scripts\python.exe`" -r `"$app\helper\requirements.txt`"" 'The AI software could not be installed.'
    }

    Set-Step 'model' 'Downloading the AI model and testing the graphics card'
    $env:HF_HOME = "$app\models"
    $env:HF_HUB_DISABLE_TELEMETRY = '1'
    Invoke-Program "$app\helper\.venv\Scripts\python.exe" "`"$app\helper\main.py`" --prepare" 'The AI test failed.'

    Set-Step 'connect' 'Connecting the plugin'
    Set-Text "$app\helper\native-host.cmd" ("@echo off`r`nset `"HF_HOME=%~dp0..\models`"`r`nset `"HF_HUB_OFFLINE=1`"`r`n" +
        "`"%~dp0.venv\Scripts\python.exe`" -u `"%~dp0native_host.py`"`r`n")
    Set-Text "$app\helper\native-host.json" ([ordered]@{ name = $hostName; description = 'Starts the atmos-mixer helper'
        path = "$app\helper\native-host.cmd"; type = 'stdio'; allowed_origins = @("chrome-extension://$extension/") } | ConvertTo-Json)
    $entry = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("$registry\$hostName")
    $entry.SetValue('', "$app\helper\native-host.json")
    $entry.Close()
    Set-Text "$app\installed.json" ([ordered]@{ registry = "$registry\$hostName" } | ConvertTo-Json)
    Remove-Item "$app\download" -Recurse -Force -ErrorAction SilentlyContinue

    $state.done = $true
    Write-Host "`n  Done. You can go back to the plugin." -ForegroundColor Green
} catch {
    $state.error = $_.Exception.Message
    Add-Content $log $_.Exception.ToString()
    Write-Host "`n  $($state.error)`n  Details: $log" -ForegroundColor Yellow
}
$end = (Get-Date).AddSeconds(8)
while (-not $state.seen -and (Get-Date) -lt $end) { Step-Server; Start-Sleep -Milliseconds 100 }
$listener.Close()
exit [int][bool]$state.error
