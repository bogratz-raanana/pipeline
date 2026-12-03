# Run this on the OLD PC to move the whole setup to the new one (docs/GO_LIVE.md section 10).
#
#   powershell -ExecutionPolicy Bypass -File tools\move_out.ps1
#
# It asks before each step, and:
#   1. updates the project (git pull, uv sync) so this PC has the sealed-pack code;
#   2. stops the service and turns its task off (two PCs must never read the same mailbox and phone);
#   3. writes ONE file, transfer\shiur-move-<date>.pack, sealed with a passphrase you choose, holding
#      config.toml, catalog, style guide, assets, the database (if you say so) and the keys and sign-ins.
# Nothing is sent anywhere. Move the file to the new PC yourself (cloud drive, email to yourself, USB);
# never send the passphrase with it. On the new PC: uv run shiur unpack-setup <file>

$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
Set-Location $project
$task = "ShiurPipeline"

function Ask([string]$question, [bool]$default) {
    $hint = if ($default) { "[Y/n]" } else { "[y/N]" }
    $answer = Read-Host "$question $hint"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $default }
    return $answer.Trim().ToLower().StartsWith("y")
}

Write-Host ""
Write-Host "=== Moving the shiur pipeline to another PC ===" -ForegroundColor Cyan
Write-Host "Project folder: $project"
Write-Host ""

# 1. Update the code ------------------------------------------------------------------
if (Ask "1. Update the project from GitHub (git pull + uv sync)?" $true) {
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { Write-Host "git pull failed; fix it (or answer n) and run again." -ForegroundColor Red; exit 1 }
    uv sync
    if ($LASTEXITCODE -ne 0) { Write-Host "uv sync failed." -ForegroundColor Red; exit 1 }
}
$help = (uv run shiur pack-setup --help) -join "`n"
if ($help -notmatch "with-secrets") {
    Write-Host "This copy of the project cannot seal keys yet: run step 1 (git pull)." -ForegroundColor Red
    exit 1
}

# 2. Stop the service -----------------------------------------------------------------
Write-Host ""
$found = $true
try { $null = Get-ScheduledTask -TaskName $task -ErrorAction Stop } catch { $found = $false }
if ($found) {
    Write-Host "The scheduled task '$task' exists on this PC (state: $((Get-ScheduledTask -TaskName $task).State))."
    if (Ask "2. Stop the service now and turn its task OFF, so it does not come back at the next logon?" $true) {
        schtasks /End /TN $task | Out-Null
        schtasks /Change /TN $task /DISABLE | Out-Null
        Write-Host "   Stopped and disabled. To bring it back on THIS PC later: schtasks /Change /TN $task /ENABLE" -ForegroundColor Green
    } else {
        Write-Host "   Left running. Do NOT start the new PC's service while this one runs." -ForegroundColor Yellow
    }
} else {
    Write-Host "2. No scheduled task '$task' here. If you started 'shiur service' by hand, close that window now."
}

# 3. Write the sealed pack -------------------------------------------------------------
Write-Host ""
$withState = Ask "3. Take the lesson history too (database: lessons, learned titles, review-page secret)?" $true
New-Item -ItemType Directory -Force (Join-Path $project "transfer") | Out-Null
$out = Join-Path $project ("transfer\shiur-move-" + (Get-Date -Format "yyyy-MM-dd-HHmm") + ".pack")
$packArgs = @("run", "shiur", "pack-setup", $out, "--with-secrets")
if ($withState) { $packArgs += "--with-state" }
Write-Host ""
& uv @packArgs
if ($LASTEXITCODE -ne 0) { Write-Host "Packing failed (see above). Nothing was sent anywhere." -ForegroundColor Red; exit 1 }

Write-Host ""
Write-Host "=== Done ===" -ForegroundColor Cyan
Write-Host "File: $out"
Write-Host "Move it to the new PC (Google Drive, iCloud, email to yourself or USB) into the project folder there,"
Write-Host "then on the new PC run:  uv run shiur unpack-setup transfer\<file name>"
Write-Host "Keep the passphrase in your head or password manager; never in the same message as the file."
Start-Process explorer.exe "/select,`"$out`""
