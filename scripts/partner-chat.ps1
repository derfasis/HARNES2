param(
    [ValidateSet('Setup', 'Start', 'Stop', 'Status', 'Browser', 'Login', 'MemoryLogin')]
    [string]$Action = 'Status'
)
# The owner's chat with the partner: Hermes' own Telegram gateway plus its Hindsight memory server.
# See docs/OWNER_CHAT_V1.md. Start is safe to repeat: whatever already runs is left alone.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$gatewayHome = Join-Path $projectRoot 'data\hermes-gateway'
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$launch = Join-Path $projectRoot 'adapters\hermes\owner_gateway\launch.py'
$setup = Join-Path $projectRoot 'adapters\hermes\owner_gateway\setup.py'
$stateFile = Join-Path $gatewayHome 'gateway_state.json'
$pidFile = Join-Path $gatewayHome 'gateway.pid'
$serviceFile = Join-Path $projectRoot 'data\runtime\service.json'
$logDir = Join-Path $projectRoot 'data\logs'
$hindsight = Join-Path $projectRoot 'data\hindsight\venv\Scripts\hindsight-embed.exe'
$memoryProfile = 'harnes2'
$memoryUrl = 'http://127.0.0.1:8890/health'
$launchPattern = 'owner_gateway.launch\.py'
# The partner's own browser: a dedicated Chrome profile he drives through Hermes' browser tools.
# The owner signs in to the partner's accounts in this window himself.
$browserPort = 9222
$browserProfile = Join-Path $projectRoot 'data\partner-browser\profile'
$browserHome = 'https://yovi.biz/ru/panel'

function Test-Listening([int]$port) {
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}

function Test-Memory {
    try { return (Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri $memoryUrl).StatusCode -eq 200 } catch { return $false }
}

function Test-Service {
    if (-not (Test-Path -LiteralPath $serviceFile)) { return $false }
    try { $recorded = Get-Content -Raw -LiteralPath $serviceFile | ConvertFrom-Json } catch { return $false }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $([int]$recorded.pid)" -ErrorAction SilentlyContinue
    return [bool]($process -and $process.Name -eq 'node.exe')
}

function Start-PartnerBrowser {
    if (Test-Listening $browserPort) { return }
    $chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
    if (-not $chrome) { Write-Host "Google Chrome was not found: the partner's browser is not started."; return }
    New-Item -ItemType Directory -Force -Path $browserProfile | Out-Null
    # He gets his browser back as he left it. Started plainly, Chrome opens one page and forgets the
    # rest: the tabs of his other venues, and every sign-in kept in a session cookie, so after each
    # restart of the machine YOVI asked the owner for the 2FA code again and the Telegram tab was gone.
    # --restore-last-session brings back both the tabs and those cookies. A profile that has no
    # session yet (the first start) opens the cabinet instead.
    $arguments = @("--remote-debugging-port=$browserPort", ('--user-data-dir="' + $browserProfile + '"'), '--no-first-run', '--no-default-browser-check')
    $arguments += if (Test-Path -LiteralPath (Join-Path $browserProfile 'Default\Sessions')) { '--restore-last-session' } else { $browserHome }
    Start-Process -FilePath $chrome -ArgumentList $arguments | Out-Null
    for ($attempt = 0; $attempt -lt 40 -and -not (Test-Listening $browserPort); $attempt++) { Start-Sleep -Milliseconds 250 }
}

function Get-GatewayProcess {
    if (-not (Test-Path -LiteralPath $pidFile)) { return $null }
    try { $recorded = Get-Content -Raw -LiteralPath $pidFile | ConvertFrom-Json } catch { return $null }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $([int]$recorded.pid)" -ErrorAction SilentlyContinue
    if (-not $process -or $process.Name -notmatch '^python(w)?\.exe$' -or $process.CommandLine -notmatch $launchPattern) { return $null }
    return $process
}

function Get-GatewayState {
    if (-not (Test-Path -LiteralPath $stateFile)) { return $null }
    try { return Get-Content -Raw -LiteralPath $stateFile | ConvertFrom-Json } catch { return $null }
}

function Show-Status {
    $gateway = Get-GatewayProcess
    $state = Get-GatewayState
    $telegram = if ($gateway -and $state -and $state.platforms.telegram) { $state.platforms.telegram.state } else { 'not running' }
    Write-Host ("Partner service:      " + $(if (Test-Service) { 'running' } else { 'NOT running (the chat cannot see the notebook; start it with START-PARTNER.bat)' }))
    Write-Host ("Model proxy (8318):   " + $(if (Test-Listening 8318) { 'running' } else { 'NOT running' }))
    Write-Host ("Memory (Hindsight):   " + $(if (Test-Memory) { 'running' } else { 'NOT running' }))
    Write-Host ("Telegram chat:        " + $(if ($gateway) { "running, Telegram $telegram" } else { 'NOT running' }))
    Write-Host ("Partner's browser:    " + $(if (Test-Listening $browserPort) { 'open' } else { 'NOT open (the partner cannot browse)' }))
}

if ($Action -eq 'Status') { Show-Status; exit 0 }

if ($Action -eq 'Browser') { Start-PartnerBrowser; Show-Status; exit 0 }

if ($Action -eq 'Setup') {
    if (-not (Test-Path -LiteralPath $python)) { throw 'The Hermes environment is missing. Run: npm run setup' }
    $env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'
    & $python $setup
    exit $LASTEXITCODE
}

if ($Action -eq 'Login') {
    # The owner's ChatGPT subscription for the chat. This is Hermes' own sign-in (`hermes auth add
    # openai-codex`): the owner confirms a one-time code on OpenAI's page and Hermes keeps its own
    # session in the gateway home, apart from the Codex app's. Signing in does not change the
    # model the chat uses: that switch is a separate step, made after a real request succeeds.
    # The owner reads this window, so it speaks Russian (the file is UTF-8 with a BOM for that).
    foreach ($required in @($python, $launch, (Join-Path $gatewayHome 'config.yaml'))) {
        if (-not (Test-Path -LiteralPath $required)) { throw "Missing: $required. Run: powershell -File scripts\partner-chat.ps1 -Action Setup" }
    }
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'
    $page = 'https://auth.openai.com/codex/device'
    Write-Host 'Подключение подписки ChatGPT партнёру.' -ForegroundColor Cyan
    Write-Host 'Через несколько секунд здесь появится код и откроется страница OpenAI.'
    # Hermes prints its English instructions and the code on stdout, with colour codes. The first
    # sign-in attempts failed because the page opened over this window and the code was never seen:
    # so the code is shown large, copied to the clipboard, and only then is the page opened.
    # Hermes' warnings go to a log, not to the window. The token itself is never printed.
    $ErrorActionPreference = 'Continue'
    & $python -u $launch auth add openai-codex --type oauth 2>> (Join-Path $logDir 'chat-login.err.log') | ForEach-Object {
        $line = $_ -replace "$([char]27)\[[0-9;]*m", ''
        if ($line -match '^\s*([A-Z0-9]{4}-[A-Z0-9]{4,6})\s*$') {
            $code = $Matches[1]
            try { Set-Clipboard -Value $code } catch { }
            Write-Host ''
            Write-Host "        КОД:   $code" -ForegroundColor Yellow
            Write-Host ''
            Write-Host '1. На открывшейся странице OpenAI войди в аккаунт с подпиской ChatGPT.'
            Write-Host '2. Вставь код (он уже скопирован: Ctrl+V) и подтверди.'
            Write-Host "   Если после входа страница не спрашивает код, открой её ещё раз: $page"
            Write-Host ''
            Write-Host 'Код действует 15 минут. Это окно не закрывай: оно ждёт подтверждения.'
            Start-Process $page
        } elseif ($line -match '^Added ') {
            Write-Host ''
            Write-Host 'Подписка подключена.' -ForegroundColor Green
        } elseif ($line.Trim() -and $line -notmatch '^To continue|^\s*\d\. |^\s*https://|^Waiting for sign-in') {
            Write-Host $line -ForegroundColor DarkGray
        }
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host ''
        Write-Host 'Не получилось: код не был подтверждён. Запусти ещё раз: каждый запуск даёт новый код.' -ForegroundColor Red
        Write-Host 'Если страница OpenAI отказала, пришли инженеру её снимок.'
        exit 1
    }
    Write-Host 'Напиши инженеру «вошёл»: он переключит партнёра на подписку и проверит настоящим запросом.'
    exit 0
}

if ($Action -eq 'MemoryLogin') {
    # The owner's ChatGPT subscription for the memory server. This is Hindsight's own sign-in
    # (`hindsight-admin chatgpt login`, OpenAI's "Sign in with ChatGPT"): the browser opens, the owner
    # allows the application named Hindsight, and Hindsight keeps its own session in the owner's
    # profile (~/.hindsight/chatgpt), apart from Hermes' and the Codex app's. Nothing is printed
    # about the token. Which route the memory uses is set by `ownerChat.memory` and chat:setup.
    $admin = Join-Path $projectRoot 'data\hindsight\venv\Scripts\hindsight-admin.exe'
    if (-not (Test-Path -LiteralPath $admin)) { throw "Missing: $admin. Run: powershell -File scripts\partner-chat.ps1 -Action Setup" }
    $env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'; $env:NO_COLOR = '1'
    Write-Host 'Подключение подписки ChatGPT для памяти партнёра.' -ForegroundColor Cyan
    Write-Host ''
    Write-Host 'Сейчас откроется страница OpenAI.'
    Write-Host '1. Войди в аккаунт с подпиской ChatGPT, если попросит.'
    Write-Host '2. Разреши доступ приложению Hindsight: это и есть память партнёра.'
    Write-Host '3. Вернись в это окно: здесь появится зелёная строка.'
    Write-Host ''
    Write-Host 'Окно не закрывай: оно ждёт подтверждения до 10 минут.' -ForegroundColor Yellow
    Write-Host ''
    $ErrorActionPreference = 'Continue'
    & $admin chatgpt login
    if ($LASTEXITCODE -ne 0) {
        Write-Host ''
        Write-Host 'Не получилось. Пришли инженеру снимок этого окна и страницы OpenAI.' -ForegroundColor Red
        exit 1
    }
    Write-Host ''
    Write-Host 'Память подключена к подписке.' -ForegroundColor Green
    exit 0
}

if ($Action -eq 'Stop') {
    $gateway = Get-GatewayProcess
    if ($gateway) {
        # Hermes has no softer stop on Windows either: its own "gateway stop" terminates the process.
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($gateway.ParentProcessId)" -ErrorAction SilentlyContinue
        Stop-Process -Id $gateway.ProcessId -ErrorAction SilentlyContinue
        if ($parent -and $parent.Name -eq 'python.exe' -and $parent.CommandLine -match $launchPattern) { Stop-Process -Id $parent.ProcessId -ErrorAction SilentlyContinue }
        Write-Host 'Telegram chat stopped.'
    } else { Write-Host 'Telegram chat was not running.' }
    if (Test-Memory) {
        $env:PYTHONUTF8 = '1'; $env:NO_COLOR = '1'
        $stopper = Start-Process -FilePath $hindsight -ArgumentList @('-p', $memoryProfile, 'daemon', 'stop') -WindowStyle Hidden -PassThru
        [void]$stopper.WaitForExit(120000)
        Write-Host 'Memory server stopped. What it remembers stays on disk.'
    }
    exit 0
}

# Start
foreach ($required in @($python, $launch, $hindsight, (Join-Path $gatewayHome 'config.yaml'))) {
    if (-not (Test-Path -LiteralPath $required)) { throw "Missing: $required. Run: powershell -File scripts\partner-chat.ps1 -Action Setup" }
}
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$proxyScript = Join-Path $projectRoot 'scripts\cliproxyapi.ps1'
if (-not (Test-Listening 8318) -and (Test-Path -LiteralPath $proxyScript)) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File $proxyScript -Action Start
}
if (-not (Test-Memory)) {
    Write-Host 'Starting the memory server (the first minute is model loading)...'
    $env:PYTHONUTF8 = '1'; $env:NO_COLOR = '1'; $env:HINDSIGHT_EMBED_DAEMON_STARTUP_TIMEOUT = '600'
    # Not -Wait: that would also wait for the detached memory server the command leaves running.
    $starter = Start-Process -FilePath $hindsight -ArgumentList @('-p', $memoryProfile, 'daemon', 'start') -WindowStyle Hidden -PassThru
    [void]$starter.WaitForExit(660000)
    if (-not (Test-Memory)) { throw "The memory server did not start. See $env:USERPROFILE\.hindsight\profiles\$memoryProfile.log" }
}
Start-PartnerBrowser
if (Get-GatewayProcess) { Write-Host 'Telegram chat is already running.'; Show-Status; exit 0 }
$env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'
$started = Get-Date
$process = Start-Process -FilePath $python -ArgumentList ('"' + $launch + '"') -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logDir 'hermes-gateway.out.log') -RedirectStandardError (Join-Path $logDir 'hermes-gateway.err.log')
$ready = $false
for ($attempt = 0; $attempt -lt 120; $attempt++) {
    Start-Sleep -Milliseconds 500
    $process.Refresh()
    if ($process.HasExited) { throw "The Telegram chat failed to start. See $logDir\hermes-gateway.err.log" }
    $state = Get-GatewayState
    if ((Get-GatewayProcess) -and $state -and $state.platforms.telegram.state -eq 'connected' -and (Get-Item -LiteralPath $stateFile).LastWriteTime -ge $started) { $ready = $true; break }
}
if (-not $ready) { throw "The Telegram chat is still starting. See $logDir\hermes-gateway.err.log" }
Show-Status
