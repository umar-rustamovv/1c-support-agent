# Установка и обновление бота НА СЕРВЕРЕ. Запуск: двойной щелчок по server_install.bat
#
#   -Status       показать, работает ли бот
#   -Remove       убрать автозапуск и остановить бота (файлы остаются)
#   -PrepareOnly  только подготовить файлы и Python, без входа в Telegram и без автозапуска
#
# Автозапуск: задача Планировщика SupportBotWatch. Стартует вместе с Windows, вход в Windows не нужен.
# Каждые 5 минут Планировщик проверяет, жив ли бот, и поднимает его, если он упал.

param([switch]$Status, [switch]$Remove, [switch]$PrepareOnly)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$task = "SupportBotWatch"
$python = Join-Path $root ".venv\Scripts\python.exe"
$log = Join-Path $root "logs\agent.log"
Set-Location $root

function Show-Status {
    $found = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    if (-not $found) { Write-Host "Автозапуск не установлен: запустите server_install.bat" -ForegroundColor Yellow; return }
    if ($found.State -eq "Running") { Write-Host "Бот РАБОТАЕТ (только следит, никому не пишет)" -ForegroundColor Green }
    else { Write-Host "Бот сейчас НЕ работает: $($found.State). Планировщик поднимет его в течение 5 минут" -ForegroundColor Red }
    if (Test-Path $log) { Write-Host "`nПоследнее в журнале (время Ташкента):"; Get-Content $log -Tail 8 -Encoding UTF8 }
    Write-Host "`nОтчёты: $root\ЗАДАЧИ.md и $root\НАБЛЮДЕНИЯ.md"
}

function Get-Hmac([byte[]]$key, [byte[]]$data) {
    $h = New-Object Security.Cryptography.HMACSHA256 (, $key)
    try { return , $h.ComputeHash($data) } finally { $h.Dispose() }
}

function Open-Private([string]$text) {
    try { $key = [Convert]::FromBase64String($text.Trim()) } catch { return $false }
    if ($key.Length -ne 32) { return $false }
    $all = [IO.File]::ReadAllBytes("$root\private.bin")
    $body = New-Object byte[] ($all.Length - 32)
    [Array]::Copy($all, $body, $body.Length)
    $sign = [BitConverter]::ToString($all, $body.Length)
    $ascii = [Text.Encoding]::ASCII
    if ([BitConverter]::ToString((Get-Hmac (Get-Hmac $key $ascii.GetBytes("mac")) $body)) -ne $sign) { return $false }
    $aes = [Security.Cryptography.Aes]::Create()  # AES-CBC, PKCS7
    $aes.Key = Get-Hmac $key $ascii.GetBytes("enc")
    $iv = New-Object byte[] 16
    [Array]::Copy($body, $iv, 16)
    $aes.IV = $iv
    $plain = $aes.CreateDecryptor().TransformFinalBlock($body, 16, $body.Length - 16)
    $aes.Dispose()
    $zip = "$root\data\private.zip"  # папка к этому времени уже закрыта от других пользователей
    [IO.File]::WriteAllBytes($zip, $plain)
    try { Expand-Archive $zip -DestinationPath $root -Force } finally { Remove-Item $zip }
    Remove-Item "$root\private.bin"
    return $true
}

$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = (New-Object Security.Principal.WindowsPrincipal $me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -and -not $PrepareOnly) {
    $mode = if ($Status) { " -Status" } elseif ($Remove) { " -Remove" } else { "" }
    Write-Host "Нужны права администратора, открываю новое окно..."
    Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -NoExit -ExecutionPolicy Bypass -File `"$PSCommandPath`"$mode"
    return
}
if ($Status) { Show-Status; return }

if (-not (Test-Path "$root\agent\__main__.py") -or $root -eq [IO.Path]::GetPathRoot($root)) { throw "Распакуйте архив целиком, в отдельную папку" }

if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $task
    Start-Sleep -Seconds 3
    if ($Remove) { Unregister-ScheduledTask -TaskName $task -Confirm:$false }
}
if ($Remove) { Write-Host "Бот остановлен, автозапуск убран. Файлы на месте: $root"; return }

Write-Host "=== 1/5 Папка: доступ только вам и администраторам ==="
# Вход в Telegram зашифрован ключом этого компьютера: другой пользователь сервера смог бы его открыть, если бы видел файл
icacls $root /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*$($me.User.Value):(OI)(CI)F" /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw "не получилось закрыть папку $root" }
New-Item -ItemType Directory -Force "$root\data", "$root\logs" | Out-Null
if (Test-Path "$root\.env") { Remove-Item "$root\private.bin" -ErrorAction SilentlyContinue }  # обновление: настройки и память не трогаем
else {
    if (-not (Test-Path "$root\private.bin")) { throw "Нет ни .env, ни private.bin: распакуйте support-bot.zip целиком" }
    $opened = $false
    foreach ($n in 1..3) {
        $answer = Read-Host "Вставьте ключ из файла КЛЮЧ_ДЛЯ_СЕРВЕРА.txt (он на вашем компьютере) и нажмите Enter"
        if (Open-Private $answer) { $opened = $true; break }
        Write-Host "Ключ не подошёл, скопируйте строку целиком" -ForegroundColor Yellow
    }
    if (-not $opened) { throw "Ключ не подошёл три раза. Запустите server_install.bat ещё раз" }
}
if (-not (Select-String -Path "$root\.env" -Pattern "^MODE=следить\s*$" -Encoding UTF8 -Quiet)) { throw "В .env не MODE=следить. Установка остановлена, чтобы бот никому не написал" }
Write-Host "готово"

Write-Host "`n=== 2/5 Python ==="
if (-not (Test-Path $python)) {
    $base = $null
    foreach ($try in @(@("py", "-3"), @("python"), @("python3"))) {
        if (-not (Get-Command $try[0] -ErrorAction SilentlyContinue)) { continue }
        $more = @($try | Select-Object -Skip 1)
        $ErrorActionPreference = "Continue"
        $version = & $try[0] @more -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        $good = $LASTEXITCODE -eq 0
        $ErrorActionPreference = "Stop"
        if ($good -and [version]$version -ge [version]"3.11") { $base = $try; break }
    }
    if (-not $base) { throw "Нужен Python 3.11 или новее. Поставьте с https://www.python.org/downloads/windows/ и запустите server_install.bat ещё раз" }
    $more = @($base | Select-Object -Skip 1)
    & $base[0] @more -m venv "$root\.venv"
    if ($LASTEXITCODE -ne 0) { throw "не получилось создать .venv" }
}
& $python --version

Write-Host "`n=== 3/5 Библиотеки ==="
& $python -m pip install -q --disable-pip-version-check -r "$root\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "библиотеки не установились, проверьте интернет на сервере" }
Write-Host "готово"
if ($PrepareOnly) { Write-Host "`nПодготовлено. Вход и автозапуск не делал (-PrepareOnly)"; return }

Write-Host "`n=== 4/5 Вход в Telegram ==="
if (Test-Path "$root\data\session.bin") { Write-Host "вход уже есть" }
else {
    Write-Host "Введите телефон аккаунта поддержки. Код придёт в Telegram этого аккаунта. Код вводите только здесь."
    & $python -m agent login
    if (-not (Test-Path "$root\data\session.bin")) { throw "Вход не сделан. Запустите server_install.bat ещё раз" }
}

Write-Host "`n=== 5/5 Автозапуск ==="
$action = New-ScheduledTaskAction -Execute $python -Argument "-m agent run" -WorkingDirectory $root
$triggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650))
)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$who = New-ScheduledTaskPrincipal -UserId $me.Name -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName $task -Action $action -Trigger $triggers -Settings $settings -Principal $who -Force -Description "Бот Support: молча следит за чатами и запоминает задачи" | Out-Null
$from = if (Test-Path $log) { (Get-Item $log).Length } else { 0 }
Start-ScheduledTask -TaskName $task
Write-Host "Запускаю, жду до 2 минут..."
$ready = $false
foreach ($n in 1..60) {
    Start-Sleep -Seconds 2
    if (-not (Test-Path $log)) { continue }
    $stream = [IO.File]::Open($log, "Open", "Read", "ReadWrite")
    try {
        if ($stream.Length -lt $from) { $from = 0 }
        [void]$stream.Seek($from, "Begin")
        $new = (New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)).ReadToEnd()
    } finally { $stream.Dispose() }
    if ($new -match "слежу молча") { $ready = $true; break }
}
Write-Host ""
Show-Status
if ($ready) { Write-Host "`nГОТОВО: бот на сервере следит за чатами. Окно можно закрыть, с сервера можно выйти." -ForegroundColor Green }
else { Write-Host "`nБот не подтвердил запуск за 2 минуты. Пришлите текст из этого окна." -ForegroundColor Red }
