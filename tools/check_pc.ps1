<#
  check_pc.ps1 - inventory of the PC that will run the shiur pipeline (Phase 0).

  What it does:
    - Reads hardware, Windows, power, Python, FFmpeg and Apple-driver facts.
      (OneDrive is deliberately not checked: it is deferred to the last, optional phase.)
    - Runs 2-second FFmpeg test encodes into nothing (-f null), so no video file is written.
    - Opens plain TCP connections to three hosts to check they are reachable. Nothing is sent.
  What it does NOT do:
    - Install, change, delete or configure anything. No registry or setting is written.
    - Read your files, emails, passwords or accounts. Your Windows user name is masked as <user>.
    - Report disk free space per drive (needed to set the disk-space thresholds).
  Output: printed on screen and saved as pc-report.txt next to this script.

  How to run (on the office PC, with the iPhone plugged in, unlocked and trusted if possible):
    powershell -ExecutionPolicy Bypass -File .\check_pc.ps1
  (-ExecutionPolicy Bypass applies to this one run only and changes no setting.)
  Then paste the contents of pc-report.txt back into the chat.
#>

$ErrorActionPreference = 'Continue'
$script:lines = New-Object System.Collections.Generic.List[string]
$script:flags = [ordered]@{}

function Say([string]$t) {
    if ($env:USERNAME) { $t = $t -replace [regex]::Escape($env:USERNAME), '<user>' }
    $script:lines.Add($t)
    Write-Host $t
}
function Section([string]$t) { Say ''; Say ('=== ' + $t + ' ===') }
function Safe([string]$name, [scriptblock]$b) {
    try { & $b } catch { Say ('  (could not check ' + $name + ': ' + $_.Exception.Message + ')') }
}
function Flag([string]$k, $v) { $script:flags[$k] = $v }

Say ('shiur pipeline - PC inventory, ' + (Get-Date -Format 'yyyy-MM-dd HH:mm'))

# ---------------------------------------------------------------- System
Section 'System'
Safe 'system' {
    $os = Get-CimInstance Win32_OperatingSystem
    $cs = Get-CimInstance Win32_ComputerSystem
    Say ('Windows: ' + $os.Caption + ', version ' + $os.Version + ', build ' + $os.BuildNumber + ', ' + $os.OSArchitecture)
    Say ('Machine: ' + $cs.Manufacturer + ' ' + $cs.Model)
    $type = switch ($cs.PCSystemType) { 1 {'Desktop'} 2 {'Laptop / mobile'} 3 {'Workstation'} 4 {'Enterprise server'} default {'Unspecified'} }
    Say ('Type: ' + $type)
    $bat = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue
    if ($bat) { Say 'Battery: present (laptop or UPS)' } else { Say 'Battery: none' }
    Flag 'Laptop' ([bool]$bat -or $cs.PCSystemType -eq 2)
    Say ('Time zone: ' + (Get-TimeZone).Id)
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    Say ('Running as administrator: ' + $isAdmin)
    Say ('PowerShell: ' + $PSVersionTable.PSVersion)
}

# ---------------------------------------------------------------- CPU / RAM
Section 'CPU and memory'
Safe 'cpu' {
    $cpus = @(Get-CimInstance Win32_Processor)
    foreach ($c in $cpus) {
        Say ('CPU: ' + $c.Name.Trim())
        Say ('  cores: ' + $c.NumberOfCores + ', threads: ' + $c.NumberOfLogicalProcessors + ', max clock: ' + $c.MaxClockSpeed + ' MHz')
    }
    $threads = ($cpus | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
    Flag 'CPU threads' $threads
    $ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
    Say ('RAM: ' + $ram + ' GB')
    Flag 'RAM GB' $ram
}

# ---------------------------------------------------------------- GPU
Section 'Graphics'
Safe 'gpu' {
    $nvidia = $false
    foreach ($g in @(Get-CimInstance Win32_VideoController)) {
        Say ('GPU: ' + $g.Name + ' (driver ' + $g.DriverVersion + ')')
        if ($g.Name -match 'NVIDIA') { $nvidia = $true }
    }
    Say ('NVIDIA GPU present: ' + $nvidia)
    Flag 'NVIDIA GPU' $nvidia
}

# ---------------------------------------------------------------- Disks
Section 'Disks'
Safe 'physical disks' {
    foreach ($d in @(Get-PhysicalDisk -ErrorAction SilentlyContinue)) {
        Say ('Disk: ' + $d.FriendlyName + ', ' + $d.MediaType + ', ' + [math]::Round($d.Size / 1GB) + ' GB, health ' + $d.HealthStatus)
    }
}
Safe 'volumes' {
    foreach ($v in @(Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' })) {
        Say ('Drive ' + $v.DriveLetter + ': ' + [math]::Round($v.SizeRemaining / 1GB) + ' GB free of ' + [math]::Round($v.Size / 1GB) + ' GB (' + $v.FileSystem + ')')
    }
}

# ---------------------------------------------------------------- Power
Section 'Power and sleep'
Safe 'power' {
    $scheme = (powercfg /getactivescheme) -join ' '
    Say ('Active plan: ' + $scheme)
    $avail = (powercfg /a) | Out-String
    $modern = $avail -match 'S0 Low Power Idle'
    Say ('Modern Standby (S0 low power idle) available: ' + $modern)
    Flag 'Modern Standby' $modern
    Say 'powercfg /a output:'
    foreach ($l in ($avail -split "`r?`n")) { if ($l.Trim()) { Say ('  ' + $l.TrimEnd()) } }
}

# ---------------------------------------------------------------- Python
Section 'Python and uv'
Safe 'python' {
    $py = Get-Command python -ErrorAction SilentlyContinue
    if ($py) {
        Say ('python: ' + $py.Source)
        $v = (& python --version 2>$null | Out-String).Trim()
        if ($v) { Say ('  ' + $v) } else { Say '  (python command exists but did not run - possibly the Microsoft Store stub)' }
    } else { Say 'python: not found on PATH' }
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        Say 'py launcher: installed; interpreters:'
        foreach ($l in @(& py -0p 2>$null)) { if ("$l".Trim()) { Say ('  ' + "$l".Trim()) } }
    } else { Say 'py launcher: not found' }
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) { Say ('uv: ' + (& uv --version 2>$null | Out-String).Trim()) } else { Say 'uv: not installed' }
}

# ---------------------------------------------------------------- FFmpeg
Section 'FFmpeg'
$ffm = Get-Command ffmpeg -ErrorAction SilentlyContinue
$ffp = Get-Command ffprobe -ErrorAction SilentlyContinue
Flag 'FFmpeg installed' ([bool]$ffm)
if (-not $ffm) {
    Say 'ffmpeg: not found on PATH (it will be installed in setup)'
} else {
    $ff = $ffm.Source
    Safe 'ffmpeg' {
        Say ('ffmpeg: ' + $ff)
        Say ('ffprobe: ' + $(if ($ffp) { $ffp.Source } else { 'not found' }))
        $ver = @(& $ff -hide_banner -version 2>$null)
        Say ('  ' + $ver[0])
        $cfg = ($ver | Where-Object { $_ -like 'configuration:*' }) -join ' '
        foreach ($lib in 'libx264', 'libzimg', 'libvpl', 'libmfx', 'nvenc', 'amf', 'libopus', 'libfdk_aac') {
            Say ('  built with ' + $lib + ': ' + ($cfg -match [regex]::Escape($lib)))
        }

        $filt = (& $ff -hide_banner -filters 2>$null | Out-String)
        Say 'Filters needed by the pipeline:'
        foreach ($n in 'overlay', 'afftdn', 'loudnorm', 'silencedetect', 'highpass', 'zscale', 'tonemap', 'arnndn', 'concat') {
            Say ('  ' + $n + ': ' + ($filt -match ('\s' + $n + '\s')))
        }

        $enc = (& $ff -hide_banner -encoders 2>$null | Out-String)
        Say 'H.264 encoders listed, with a 2-second 1080p test encode (writes nothing; time is a crude speed hint only):'
        foreach ($e in 'libx264', 'h264_qsv', 'h264_amf', 'h264_nvenc', 'h264_mf') {
            if ($enc -match ('\s' + $e + '\s')) {
                $sw = [Diagnostics.Stopwatch]::StartNew()
                & $ff -hide_banner -loglevel error -f lavfi -i 'testsrc2=size=1920x1080:rate=30' -t 2 -c:v $e -pix_fmt yuv420p -f null - 2>$null | Out-Null
                $code = $LASTEXITCODE
                $sw.Stop()
                $res = if ($code -eq 0) { 'works' } else { 'listed but FAILED to start (exit ' + $code + ')' }
                Say ('  ' + $e + ': ' + $res + ' in ' + [math]::Round($sw.Elapsed.TotalSeconds, 1) + ' s')
                Flag ('Encoder ' + $e) $res
            } else {
                Say ('  ' + $e + ': not available')
            }
        }
    }
}

# ---------------------------------------------------------------- Apple / iPhone
Section 'Apple driver and iPhone'
Safe 'apple' {
    $dev = Get-AppxPackage -Name 'AppleInc.AppleDevices' -ErrorAction SilentlyContinue
    Say ('Apple Devices app (Microsoft Store): ' + $(if ($dev) { 'installed, version ' + $dev.Version } else { 'not installed' }))
    $itunes = @(Get-AppxPackage -Name '*iTunes*' -ErrorAction SilentlyContinue)
    Say ('iTunes (Store version): ' + $(if ($itunes.Count) { 'installed, version ' + $itunes[0].Version } else { 'not installed' }))
    $svc = Get-Service 'Apple Mobile Device Service' -ErrorAction SilentlyContinue
    Say ('Apple Mobile Device Service: ' + $(if ($svc) { $svc.Status.ToString() + ' (start type ' + $svc.StartType + ')' } else { 'not installed' }))
    Flag 'Apple Mobile Device Service' ([bool]$svc)

    Say 'Apple USB drivers installed:'
    $drv = @(Get-CimInstance Win32_PnPSignedDriver -ErrorAction SilentlyContinue | Where-Object { $_.Manufacturer -match 'Apple' -or $_.DeviceName -match 'Apple' })
    if ($drv.Count) { foreach ($d in $drv) { Say ('  ' + $d.DeviceName + ', version ' + $d.DriverVersion) } } else { Say '  none found' }

    Say 'Apple devices currently connected:'
    $pnp = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -match 'iPhone|Apple' })
    if ($pnp.Count) {
        foreach ($p in $pnp) {
            $svcName = (Get-PnpDeviceProperty -InstanceId $p.InstanceId -KeyName 'DEVPKEY_Device_Service' -ErrorAction SilentlyContinue).Data
            Say ('  ' + $p.FriendlyName + ' [' + $p.Status + '] driver service: ' + $svcName)
            if ($svcName -match 'libusb|WinUSB|libusbK') { Say '    WARNING: a generic USB driver (not Apple''s) is bound to this device; this can block access.' }
        }
        Flag 'iPhone connected now' $true
    } else {
        Say '  none (plug in the iPhone, unlock it, tap Trust, then run this script again if you want this section filled in)'
        Flag 'iPhone connected now' $false
    }
}

# ---------------------------------------------------------------- Network
Section 'Network reachability (TCP port 443 only, nothing sent)'
foreach ($h in 'www.googleapis.com', 'api.anthropic.com', 'huggingface.co') {
    Safe $h {
        $r = Test-NetConnection -ComputerName $h -Port 443 -WarningAction SilentlyContinue -InformationLevel Quiet
        Say ('  ' + $h + ': ' + $(if ($r) { 'reachable' } else { 'NOT reachable' }))
    }
}

# ---------------------------------------------------------------- Policy
Section 'Script execution policy'
Safe 'policy' {
    foreach ($p in @(Get-ExecutionPolicy -List)) { Say ('  ' + $p.Scope + ': ' + $p.ExecutionPolicy) }
}

# ---------------------------------------------------------------- Summary
Section 'Summary'
foreach ($k in $script:flags.Keys) { Say ('  ' + $k + ': ' + $script:flags[$k]) }

$base = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$out = Join-Path $base 'pc-report.txt'
try {
    $script:lines | Out-File -FilePath $out -Encoding utf8
    Write-Host ''
    Write-Host ('Saved to: ' + $out)
    Write-Host 'Paste the contents of that file back into the chat.'
} catch {
    Write-Host ('Could not save the report file: ' + $_.Exception.Message)
    Write-Host 'Copy the text above instead.'
}
