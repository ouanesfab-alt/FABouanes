@echo off
setlocal EnableExtensions
title FABOuanes - Installation Automatique
color 0B
set "FAB_SETUP_DIR=%~dp0"
set "FAB_SELF=%~f0"

echo.
echo  FABOuanes - Installation automatique en cours...
echo  (Runtimes, Python, PostgreSQL, Git, application, raccourci Bureau et lancement)
echo.

rem Detection fiable de PowerShell (Windows PowerShell 5.0/5.1 ou PowerShell 7+)
set "FAB_PS="
if exist "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" (
    set "FAB_PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
)
if not defined FAB_PS (
    where pwsh.exe >nul 2>&1
    if not errorlevel 1 set "FAB_PS=pwsh.exe"
)
if not defined FAB_PS (
    where powershell.exe >nul 2>&1
    if not errorlevel 1 set "FAB_PS=powershell.exe"
)
if not defined FAB_PS (
    echo [ERREUR] PowerShell est introuvable sur cet ordinateur.
    pause
    exit /b 1
)

"%FAB_PS%" -NoProfile -ExecutionPolicy Bypass -Command "$utf8 = New-Object System.Text.UTF8Encoding($false); $raw = [System.IO.File]::ReadAllText($env:FAB_SELF, $utf8); $parts = $raw -split '(?m)^#__PS_START__\r?$', 2; if ($parts.Count -lt 2) { throw 'Script interne introuvable.' }; $tmp = Join-Path $env:TEMP ('fabouanes_setup_' + [guid]::NewGuid().ToString('N').Substring(0,8) + '.ps1'); $utf8Bom = New-Object System.Text.UTF8Encoding($true); [System.IO.File]::WriteAllText($tmp, $parts[1], $utf8Bom); try { & $tmp; $ec = if ($null -ne $LASTEXITCODE) { [int]$LASTEXITCODE } else { 0 }; exit $ec } finally { Remove-Item $tmp -Force -ErrorAction SilentlyContinue }"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERREUR] L'installation a echoue (code %EXIT_CODE%^).
    pause
)
exit /b %EXIT_CODE%

#__PS_START__
# ==============================================================================
# FABOuanes - Installateur autonome Windows 10/11
# Compatible Windows PowerShell 5.0 / 5.1 et PowerShell 7+ (pwsh)
# ==============================================================================

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -Scope Global -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

# Activation TLS 1.2 compatible toutes versions .NET / PowerShell
try {
    $tls12 = [System.Net.SecurityProtocolType]::Tls12
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.ServicePointManager]::SecurityProtocol -bor $tls12
} catch {
    try {
        [System.Net.ServicePointManager]::SecurityProtocol = [Enum]::ToObject([System.Net.SecurityProtocolType], 3072)
    } catch {}
}

$RepoOwner   = "ouanesfab-alt"
$RepoName    = "FABouanes"
$Branch      = "main"
$RepoUrl     = "https://github.com/$RepoOwner/$RepoName.git"
$ZipUrl      = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Branch.zip"

$LocalApp    = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $env:USERPROFILE "AppData\Local" }
$InstallRoot = Join-Path $LocalApp "FABOuanes"
$AppDir      = Join-Path $InstallRoot "app"
$TempDir     = Join-Path $env:TEMP "fabouanes_setup"
$PgPort      = 5432
$PgDbName    = "fabouanes"
$PgUser      = "postgres"
$Is64BitOs   = [Environment]::Is64BitOperatingSystem

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host ">>> $Message" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Message)
    Write-Host "    [OK] $Message" -ForegroundColor Green
}

function Write-Warn {
    param([string]$Message)
    Write-Host "    [!] $Message" -ForegroundColor Yellow
}

function Invoke-Native {
    param(
        [string]$Exe,
        [string[]]$ArgList = @(),
        [switch]$Quiet
    )
    $oldEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $global:LASTEXITCODE = 0
    try {
        if ($Quiet) {
            & $Exe @ArgList *> $null
        } else {
            & $Exe @ArgList 2>&1 | ForEach-Object { [Console]::Out.WriteLine("$_") }
        }
        return [int]$global:LASTEXITCODE
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        return 1
    } finally {
        $ErrorActionPreference = $oldEAP
    }
}

function Invoke-NativeCapture {
    param(
        [string]$Exe,
        [string[]]$ArgList = @()
    )
    $oldEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $global:LASTEXITCODE = 0
    try {
        $out = & $Exe @ArgList 2>$null
        return @{ Code = [int]$LASTEXITCODE; Output = (($out -join "`n").Trim()) }
    } catch {
        return @{ Code = 1; Output = "" }
    } finally {
        $ErrorActionPreference = $oldEAP
    }
}

function Refresh-Path {
    try {
        $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
        $userPath    = [System.Environment]::GetEnvironmentVariable("Path", "User")
        $combined = @()
        if ($machinePath) { $combined += $machinePath }
        if ($userPath) { $combined += $userPath }
        if ($combined.Count -gt 0) {
            $env:Path = ($combined -join ";")
        }
    } catch {}
}

function Test-IsAdmin {
    try {
        $identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return [bool]$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

function Ensure-Directory {
    param([string]$Path)
    if ($Path -and -not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Download-FileSafe {
    param(
        [string]$Url,
        [string]$OutFile
    )
    $parent = Split-Path -Parent $OutFile
    Ensure-Directory $parent

    # 1. curl.exe natif Windows 10 (1803+) / Windows 11 : plus rapide et fiable
    $curlCmd = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curlCmd) {
        $rc = Invoke-Native -Exe $curlCmd.Source -ArgList @("-fSL", "--retry", "2", "--connect-timeout", "20", "-o", $OutFile, $Url) -Quiet
        if ($rc -eq 0 -and (Test-Path -LiteralPath $OutFile) -and ((Get-Item -LiteralPath $OutFile).Length -gt 0)) {
            return
        }
    }

    # 2. Fallback Invoke-WebRequest compatible PS 5.0 / 5.1 / 7+
    $iwrParams = @{
        Uri     = $Url
        OutFile = $OutFile
    }
    if ($PSVersionTable.PSVersion.Major -lt 6) {
        $iwrParams["UseBasicParsing"] = $true
    }
    Invoke-WebRequest @iwrParams
    if (-not (Test-Path -LiteralPath $OutFile) -or ((Get-Item -LiteralPath $OutFile).Length -eq 0)) {
        throw "Telechargement vide ou incomplet : $Url"
    }
}

function New-RandomHex {
    param([int]$Bytes = 32)
    $buf = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buf) } finally { $rng.Dispose() }
    return ([System.BitConverter]::ToString($buf)).Replace("-", "").ToLowerInvariant()
}

function New-SafePin {
    $bad = @("0000","1111","2222","3333","4444","5555","6666","7777","8888","9999","1234","4321","1230","0123","9876","7508")
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        while ($true) {
            $b = New-Object byte[] 2
            $rng.GetBytes($b)
            $val = (([int]$b[0] -shl 8) -bor [int]$b[1]) % 9000 + 1000
            $pin = "{0:D4}" -f $val
            if ($bad -notcontains $pin) { return $pin }
        }
    } finally {
        $rng.Dispose()
    }
}

function Get-EnvValue {
    param([string]$FilePath, [string]$Key)
    if (-not (Test-Path -LiteralPath $FilePath)) { return "" }
    $lines = Get-Content -LiteralPath $FilePath -ErrorAction SilentlyContinue
    foreach ($line in $lines) {
        if ($line -match ("^" + [regex]::Escape($Key) + "=(.*)$")) {
            return $Matches[1].Trim()
        }
    }
    return ""
}

function Find-Python311 {
    $candidates = @()
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "py.exe"; Args = @("-3.11") }
        $candidates += @{ Exe = "py.exe"; Args = @("-3") }
    }
    if (Get-Command python.exe -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "python.exe"; Args = @() }
    }

    $pyPaths = @(
        (Join-Path $LocalApp "Programs\Python\Python311\python.exe"),
        (Join-Path $LocalApp "Programs\Python\Python312\python.exe"),
        (Join-Path $LocalApp "Programs\Python\Python313\python.exe"),
        "C:\Python311\python.exe",
        "C:\Python312\python.exe",
        "C:\Python313\python.exe"
    )
    if ($env:ProgramFiles) {
        $pyPaths += (Join-Path $env:ProgramFiles "Python311\python.exe")
        $pyPaths += (Join-Path $env:ProgramFiles "Python312\python.exe")
        $pyPaths += (Join-Path $env:ProgramFiles "Python313\python.exe")
    }
    foreach ($p in $pyPaths) {
        if ($p -and (Test-Path -LiteralPath $p)) {
            $candidates += @{ Exe = $p; Args = @() }
        }
    }

    foreach ($c in $candidates) {
        $checkArgs = @()
        $checkArgs += $c.Args
        $checkArgs += @("-c", "import sys; print(str(sys.version_info[0])+'.'+str(sys.version_info[1]))")
        $res = Invoke-NativeCapture -Exe $c.Exe -ArgList $checkArgs
        if ($res.Code -eq 0 -and $res.Output -match '^(\d+)\.(\d+)$') {
            $maj = [int]$Matches[1]
            $min = [int]$Matches[2]
            if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 11)) {
                return $c
            }
        }
    }
    return $null
}

function Find-PgBinDir {
    $psqlCmd = Get-Command psql.exe -ErrorAction SilentlyContinue
    if ($psqlCmd) {
        return Split-Path -Parent $psqlCmd.Source
    }
    $roots = @()
    if ($env:ProgramW6432) { $roots += (Join-Path $env:ProgramW6432 "PostgreSQL") }
    if ($env:ProgramFiles) { $roots += (Join-Path $env:ProgramFiles "PostgreSQL") }
    $pf86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
    if ($pf86) { $roots += (Join-Path $pf86 "PostgreSQL") }
    $roots += "C:\Program Files\PostgreSQL"

    $seen = @{}
    foreach ($root in $roots) {
        if (-not $root -or $seen.ContainsKey($root)) { continue }
        $seen[$root] = $true
        if (Test-Path -LiteralPath $root) {
            $dirs = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
            foreach ($d in $dirs) {
                $bin = Join-Path $d.FullName "bin"
                if (Test-Path -LiteralPath (Join-Path $bin "psql.exe")) {
                    return $bin
                }
            }
        }
    }
    return $null
}

function Test-VcRedistInstalled {
    $arch = if ($Is64BitOs) { "x64" } else { "x86" }
    $keys = @(
        ("HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\" + $arch),
        ("HKLM:\SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\" + $arch)
    )
    foreach ($k in $keys) {
        if (Test-Path -LiteralPath $k) {
            $props = Get-ItemProperty -LiteralPath $k -ErrorAction SilentlyContinue
            if ($null -ne $props -and $props.Installed -eq 1 -and ([int]$props.Major -ge 14)) {
                return $true
            }
        }
    }
    return $false
}

function Test-WebView2Installed {
    $guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    $keys = @(
        ("HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\" + $guid),
        ("HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\" + $guid),
        ("HKCU:\Software\Microsoft\EdgeUpdate\Clients\" + $guid)
    )
    foreach ($k in $keys) {
        if (Test-Path -LiteralPath $k) {
            $props = Get-ItemProperty -LiteralPath $k -ErrorAction SilentlyContinue
            if ($null -ne $props -and $props.pv -and ($props.pv.ToString().Trim() -ne "") -and ($props.pv.ToString().Trim() -ne "0.0.0.0")) {
                return $true
            }
        }
    }
    return $false
}

function Ensure-WindowsRuntimes {
    Write-Step "1/9 Verification des runtimes Windows (VC++ 2015-2022 et WebView2)"
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue

    # 1. Visual C++ Redistributable 2015-2022
    if (Test-VcRedistInstalled) {
        Write-Ok "Visual C++ Redistributable 2015-2022 detecte."
    } else {
        Write-Warn "Visual C++ Redistributable absent : installation automatique..."
        $vcInstalled = $false
        $arch = if ($Is64BitOs) { "x64" } else { "x86" }
        $vcWingetId = "Microsoft.VCRedist.2015+." + $arch

        if ($winget) {
            try {
                [void](Invoke-Native -Exe $winget.Source -ArgList @(
                    "install", "-e", "--id", $vcWingetId,
                    "--silent", "--accept-package-agreements", "--accept-source-agreements"
                ))
                $vcInstalled = Test-VcRedistInstalled
                if ($vcInstalled) {
                    Write-Ok ("Visual C++ Redistributable (" + $arch + ") installe via winget.")
                }
            } catch {}
        }

        if (-not $vcInstalled) {
            try {
                Ensure-Directory $TempDir
                $vcSetup = Join-Path $TempDir ("vc_redist." + $arch + ".exe")
                $vcUrl = "https://aka.ms/vs/17/release/vc_redist." + $arch + ".exe"
                Write-Host ("    Telechargement de vc_redist." + $arch + ".exe...")
                Download-FileSafe -Url $vcUrl -OutFile $vcSetup
                if (Test-IsAdmin) {
                    $proc = Start-Process -FilePath $vcSetup -ArgumentList "/install /quiet /norestart" -Wait -PassThru
                } else {
                    $proc = Start-Process -FilePath $vcSetup -ArgumentList "/install /quiet /norestart" -Verb RunAs -Wait -PassThru
                }
                if ($proc.ExitCode -eq 0 -or $proc.ExitCode -eq 3010 -or $proc.ExitCode -eq 1638) {
                    $vcInstalled = $true
                    Write-Ok ("Visual C++ Redistributable (" + $arch + ") installe.")
                } else {
                    Write-Warn ("Installation Visual C++ code " + $proc.ExitCode + " (etape non bloquante).")
                }
            } catch {
                Write-Warn ("Installation Visual C++ ignoree : " + $_.Exception.Message)
            }
        }
    }

    # 2. Microsoft Edge WebView2 Runtime
    if (Test-WebView2Installed) {
        Write-Ok "Microsoft Edge WebView2 Runtime detecte."
    } else {
        Write-Warn "Edge WebView2 Runtime absent : installation automatique..."
        $wvInstalled = $false

        if ($winget) {
            try {
                [void](Invoke-Native -Exe $winget.Source -ArgList @(
                    "install", "-e", "--id", "Microsoft.EdgeWebView2Runtime",
                    "--silent", "--accept-package-agreements", "--accept-source-agreements"
                ))
                $wvInstalled = Test-WebView2Installed
                if ($wvInstalled) {
                    Write-Ok "Microsoft Edge WebView2 Runtime installe via winget."
                }
            } catch {}
        }

        if (-not $wvInstalled) {
            try {
                Ensure-Directory $TempDir
                $wvSetup = Join-Path $TempDir "MicrosoftEdgeWebview2Setup.exe"
                $wvUrl = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
                Write-Host "    Telechargement de Edge WebView2 Runtime..."
                Download-FileSafe -Url $wvUrl -OutFile $wvSetup
                $proc = Start-Process -FilePath $wvSetup -ArgumentList "/silent /install" -Wait -PassThru
                if ($proc.ExitCode -eq 0 -or (Test-WebView2Installed)) {
                    $wvInstalled = $true
                    Write-Ok "Microsoft Edge WebView2 Runtime installe."
                } else {
                    Write-Warn ("Installation WebView2 code " + $proc.ExitCode + " (etape non bloquante).")
                }
            } catch {
                Write-Warn ("Installation WebView2 ignoree : " + $_.Exception.Message)
            }
        }
    }
}

function Ensure-PythonInstalled {
    Write-Step "2/9 Verification de Python 3.11+"
    $py = Find-Python311
    if ($null -ne $py) {
        Write-Ok "Python detecte."
        return $py
    }

    Write-Warn "Python 3.11+ absent : installation automatique..."
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        $rc = Invoke-Native -Exe $winget.Source -ArgList @(
            "install", "-e", "--id", "Python.Python.3.11", "--scope", "user",
            "--silent", "--accept-package-agreements", "--accept-source-agreements"
        )
        Refresh-Path
        $py = Find-Python311
        if ($rc -eq 0 -and $null -ne $py) {
            Write-Ok "Python 3.11 installe via winget."
            return $py
        }
        Write-Warn "Echec winget pour Python, tentative via telechargement officiel..."
    }

    Ensure-Directory $TempDir
    $arch = if ($Is64BitOs) { "amd64" } else { "win32" }
    $pyInstaller = Join-Path $TempDir ("python-3.11.9-" + $arch + ".exe")
    $pyUrl = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-" + $arch + ".exe"
    Write-Host "    Telechargement de Python 3.11.9 ($arch)..."
    Download-FileSafe -Url $pyUrl -OutFile $pyInstaller
    $proc = Start-Process -FilePath $pyInstaller -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1" -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        throw ("Installation de Python echouee (code " + $proc.ExitCode + "). Installez Python 3.11 depuis https://www.python.org/downloads/.")
    }
    Refresh-Path
    $py = Find-Python311
    if ($null -eq $py) {
        throw "Python a ete installe mais n'est pas encore visible. Fermez et relancez FABOuanes.bat."
    }
    Write-Ok "Python 3.11 installe."
    return $py
}

function Ensure-PostgresInstalled {
    param([string]$PgPassword)
    Write-Step "3/9 Verification de PostgreSQL"
    $pgBin = Find-PgBinDir
    if ($null -ne $pgBin) {
        Write-Ok ("PostgreSQL detecte (" + $pgBin + ").")
    } else {
        Write-Warn "PostgreSQL absent : installation automatique..."
        if (-not (Test-IsAdmin)) {
            Write-Warn "Windows va demander l'autorisation administrateur (UAC) pour installer PostgreSQL."
        }
        $setupDir = if ($env:FAB_SETUP_DIR) { $env:FAB_SETUP_DIR } else { (Get-Location).Path }
        $localSetup = Get-ChildItem -LiteralPath $setupDir -Filter "postgresql-*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
        $pgInstaller = $null
        if ($localSetup) {
            $pgInstaller = $localSetup.FullName
            Write-Host ("    Utilisation de l'installateur local : " + $localSetup.Name)
        } else {
            Ensure-Directory $TempDir
            $pgInstaller = Join-Path $TempDir "postgresql-18-windows-x64.exe"
            $pgUrl = "https://get.enterprisedb.com/postgresql/postgresql-18.3-3-windows-x64.exe"
            Write-Host "    Telechargement de PostgreSQL 18 (~370 Mo)..."
            try {
                Download-FileSafe -Url $pgUrl -OutFile $pgInstaller
            } catch {
                $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
                if ($winget) {
                    Write-Warn "Telechargement direct impossible, tentative via winget..."
                    [void](Invoke-Native -Exe $winget.Source -ArgList @(
                        "install", "-e", "--id", "PostgreSQL.PostgreSQL.18",
                        "--accept-package-agreements", "--accept-source-agreements"
                    ))
                    Refresh-Path
                    $pgBin = Find-PgBinDir
                } else {
                    throw "Impossible de telecharger PostgreSQL. Installez PostgreSQL 18 depuis https://www.postgresql.org/download/windows/ puis relancez."
                }
            }
        }

        if ($null -eq $pgBin -and $pgInstaller -and (Test-Path -LiteralPath $pgInstaller)) {
            $pgArgs = "--mode unattended --unattendedmodeui none --superpassword `"$PgPassword`" --servicename `"postgresql-x64-18`" --servicepassword `"$PgPassword`" --serverport $PgPort"
            if (Test-IsAdmin) {
                $proc = Start-Process -FilePath $pgInstaller -ArgumentList $pgArgs -Wait -PassThru
            } else {
                $proc = Start-Process -FilePath $pgInstaller -ArgumentList $pgArgs -Verb RunAs -Wait -PassThru
            }
            if ($proc.ExitCode -ne 0) {
                throw ("Installation de PostgreSQL echouee (code " + $proc.ExitCode + ").")
            }
            Refresh-Path
            $pgBin = Find-PgBinDir
        }

        if ($null -eq $pgBin) {
            throw "PostgreSQL introuvable apres installation. Verifiez l'installation puis relancez FABOuanes.bat."
        }
        Write-Ok ("PostgreSQL installe (" + $pgBin + ").")
    }

    # Demarrer le service PostgreSQL Windows s'il est arrete
    $pgSvc = Get-Service -Name "postgresql*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if ($pgSvc -and $pgSvc.Status -ne "Running") {
        Write-Host ("    Demarrage du service " + $pgSvc.Name + "...")
        try {
            Start-Service -Name $pgSvc.Name -ErrorAction Stop
        } catch {
            $selfPs = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
            if (-not (Test-Path -LiteralPath $selfPs)) { $selfPs = "powershell.exe" }
            Start-Process -FilePath $selfPs -ArgumentList ("-NoProfile -Command `"Start-Service -Name '" + $pgSvc.Name + "'`"") -Verb RunAs -Wait | Out-Null
        }
        Start-Sleep -Seconds 2
    }
    return $pgBin
}

function Find-GitExe {
    $cmd = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @()
    if ($env:ProgramW6432) { $candidates += (Join-Path $env:ProgramW6432 "Git\cmd\git.exe") }
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles "Git\cmd\git.exe") }
    $pf86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
    if ($pf86) { $candidates += (Join-Path $pf86 "Git\cmd\git.exe") }
    $candidates += (Join-Path $LocalApp "Programs\Git\cmd\git.exe")
    $candidates += "C:\Git\cmd\git.exe"
    foreach ($p in $candidates) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    }
    return $null
}

function Ensure-GitInstalled {
    Write-Step "4/9 Verification de Git"
    $gitExe = Find-GitExe
    if ($gitExe) {
        Write-Ok ("Git detecte (" + $gitExe + ").")
        return $gitExe
    }

    Write-Warn "Git absent : installation automatique..."
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        $scope = if (Test-IsAdmin) { "machine" } else { "user" }
        [void](Invoke-Native -Exe $winget.Source -ArgList @(
            "install", "-e", "--id", "Git.Git", "--scope", $scope,
            "--silent", "--accept-package-agreements", "--accept-source-agreements"
        ))
        Refresh-Path
        $gitExe = Find-GitExe
        if ($gitExe) {
            Write-Ok ("Git installe via winget (" + $gitExe + ").")
            return $gitExe
        }
        Write-Warn "Echec winget pour Git, tentative via telechargement officiel..."
    }

    try {
        Ensure-Directory $TempDir
        $apiFile = Join-Path $TempDir "git_release.json"
        Download-FileSafe -Url "https://api.github.com/repos/git-for-windows/git/releases/latest" -OutFile $apiFile
        $relJson = [System.IO.File]::ReadAllText($apiFile, (New-Object System.Text.UTF8Encoding($false))) | ConvertFrom-Json
        $archTag = if ($Is64BitOs) { "64-bit.exe" } else { "32-bit.exe" }
        $asset = $relJson.assets | Where-Object { $_.name -like ("Git-*" + $archTag) } | Select-Object -First 1
        if ($asset -and $asset.browser_download_url) {
            $gitSetup = Join-Path $TempDir $asset.name
            Write-Host ("    Telechargement de " + $asset.name + "...")
            Download-FileSafe -Url $asset.browser_download_url -OutFile $gitSetup
            $gitArgs = "/VERYSILENT /NORESTART /NOCANCEL /SP- /CLOSEAPPLICATIONS /RESTARTAPPLICATIONS"
            if (Test-IsAdmin) {
                $proc = Start-Process -FilePath $gitSetup -ArgumentList $gitArgs -Wait -PassThru
            } else {
                $proc = Start-Process -FilePath $gitSetup -ArgumentList $gitArgs -Verb RunAs -Wait -PassThru
            }
            if ($proc.ExitCode -eq 0) {
                Refresh-Path
                $gitExe = Find-GitExe
                if ($gitExe) {
                    Write-Ok ("Git installe (" + $gitExe + ").")
                    return $gitExe
                }
            }
        }
    } catch {
        Write-Warn ("Installation automatique de Git ignoree : " + $_.Exception.Message)
    }

    Write-Warn "Git indisponible : repli sur le telechargement ZIP GitHub."
    return $null
}

function Download-Or-UpdateApp {
    param([string]$GitExe = "")
    Write-Step "5/9 Telechargement / mise a jour de FABOuanes"
    Ensure-Directory $InstallRoot

    $envBackup = $null
    $existingEnv = Join-Path $AppDir ".env"
    if (Test-Path -LiteralPath $existingEnv) {
        $envBackup = [System.IO.File]::ReadAllText($existingEnv, (New-Object System.Text.UTF8Encoding($false)))
    }

    $useZipFallback = $false
    if (-not $GitExe) { $GitExe = Find-GitExe }
    if ($GitExe -and (Test-Path -LiteralPath (Join-Path $AppDir ".git"))) {
        Push-Location -LiteralPath $AppDir
        try {
            $rc = Invoke-Native -Exe $GitExe -ArgList @("pull", "--ff-only")
            if ($rc -eq 0) {
                Write-Ok ("Code mis a jour via Git dans " + $AppDir)
            } else {
                Write-Warn "git pull ignore (modifications locales conservees)."
            }
        } finally {
            Pop-Location
        }
    } elseif ($GitExe -and (Test-Path -LiteralPath (Join-Path $AppDir "launcher.py"))) {
        Write-Host "    Conversion de l'installation ZIP en depot Git..."
        $converted = $false
        $remoteRef = "refs/remotes/origin/" + $Branch
        $fetchSpec = "+refs/heads/" + $Branch + ":" + $remoteRef
        Push-Location -LiteralPath $AppDir
        try {
            $rc1 = Invoke-Native -Exe $GitExe -ArgList @("init") -Quiet
            if ($rc1 -eq 0) {
                $rcRem = Invoke-Native -Exe $GitExe -ArgList @("remote", "add", "origin", $RepoUrl) -Quiet
                if ($rcRem -ne 0) {
                    [void](Invoke-Native -Exe $GitExe -ArgList @("remote", "set-url", "origin", $RepoUrl) -Quiet)
                }
                $rc2 = Invoke-Native -Exe $GitExe -ArgList @("fetch", "--depth", "1", "origin", $fetchSpec)
                if ($rc2 -eq 0) {
                    $rc3 = Invoke-Native -Exe $GitExe -ArgList @("checkout", "-B", $Branch, "-f", $remoteRef) -Quiet
                    if ($rc3 -eq 0) {
                        [void](Invoke-Native -Exe $GitExe -ArgList @("branch", ("--set-upstream-to=origin/" + $Branch), $Branch) -Quiet)
                        $converted = $true
                        Write-Ok "Installation ZIP convertie en depot Git (mises a jour rapides activees)."
                    }
                }
            }
        } finally {
            Pop-Location
        }
        if (-not $converted) {
            $partialGit = Join-Path $AppDir ".git"
            if (Test-Path -LiteralPath $partialGit) {
                Remove-Item -LiteralPath $partialGit -Recurse -Force -ErrorAction SilentlyContinue
            }
            Write-Warn "Conversion Git impossible, repli sur l'archive ZIP..."
            $useZipFallback = $true
        }
    } elseif ($GitExe -and -not (Test-Path -LiteralPath (Join-Path $AppDir "launcher.py"))) {
        if (Test-Path -LiteralPath $AppDir) { Remove-Item -LiteralPath $AppDir -Recurse -Force }
        $rc = Invoke-Native -Exe $GitExe -ArgList @("clone", "--depth", "1", "--branch", $Branch, $RepoUrl, $AppDir)
        if ($rc -ne 0) {
            throw "Echec du clonage GitHub. Verifiez votre connexion internet."
        }
        Write-Ok ("Depot clone dans " + $AppDir)
    } else {
        $useZipFallback = $true
    }

    if ($useZipFallback) {
        Ensure-Directory $TempDir
        $zipFile = Join-Path $TempDir "fabouanes.zip"
        $extractDir = Join-Path $TempDir "extract"
        if (Test-Path -LiteralPath $extractDir) { Remove-Item -LiteralPath $extractDir -Recurse -Force }
        Write-Host "    Telechargement de l'archive GitHub..."
        Download-FileSafe -Url $ZipUrl -OutFile $zipFile

        # Expand-Archive compatible PS 5.0+ (fallback .NET ZipFile si necessaire)
        try {
            Expand-Archive -LiteralPath $zipFile -DestinationPath $extractDir -Force
        } catch {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [System.IO.Compression.ZipFile]::ExtractToDirectory($zipFile, $extractDir)
        }
        $inner = Get-ChildItem -LiteralPath $extractDir -Directory | Select-Object -First 1
        if (-not $inner) {
            throw "Archive GitHub invalide."
        }
        Ensure-Directory $AppDir
        Get-ChildItem -LiteralPath $inner.FullName -Force | Where-Object { $_.Name -ne ".env" } | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $AppDir -Recurse -Force
        }
        Remove-Item -LiteralPath $extractDir -Recurse -Force -ErrorAction SilentlyContinue
        Write-Ok ("Application installee dans " + $AppDir)
    }

    if ($null -ne $envBackup -and -not (Test-Path -LiteralPath $existingEnv)) {
        [System.IO.File]::WriteAllText($existingEnv, $envBackup, (New-Object System.Text.UTF8Encoding($false)))
    }
}

function Test-PgLogin {
    param([string]$PgBin, [string]$Password)
    $psql = Join-Path $PgBin "psql.exe"
    $env:PGPASSWORD = $Password
    try {
        $rc = Invoke-Native -Exe $psql -ArgList @("-h", "127.0.0.1", "-p", "$PgPort", "-U", $PgUser, "-d", "postgres", "-tAc", "SELECT 1") -Quiet
        return ($rc -eq 0)
    } finally {
        Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    }
}

function Prompt-PgPassword {
    param([string]$PgBin)
    for ($try = 1; $try -le 3; $try++) {
        Write-Host ""
        Write-Warn "PostgreSQL existe deja sur ce PC avec un mot de passe personnalise."
        $plain = ""
        try {
            $sec = Read-Host -Prompt ("    Mot de passe PostgreSQL pour '" + $PgUser + "' (essai " + $try + "/3)") -AsSecureString
            $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
            try {
                $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
            } finally {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
        } catch {
            $plain = Read-Host -Prompt ("    Mot de passe PostgreSQL pour '" + $PgUser + "' (essai " + $try + "/3)")
        }
        if (Test-PgLogin -PgBin $PgBin -Password $plain) {
            Write-Ok "Connexion PostgreSQL validee."
            return $plain
        }
        Write-Warn "Mot de passe incorrect."
    }
    return $null
}

function Ensure-EnvAndDatabase {
    param([hashtable]$Py, [string]$PgBin, [string]$PgPassword)
    Write-Step "6/9 Configuration securisee (.env) et base PostgreSQL"

    $envFile = Join-Path $AppDir ".env"
    $isNewEnv = $false
    $adminPin = ""
    $dbPassword = $PgPassword

    if (Test-Path -LiteralPath $envFile) {
        Write-Ok "Fichier .env existant conserve."
        $existingUrl = Get-EnvValue -FilePath $envFile -Key "DATABASE_URL"
        if ($existingUrl -match '^postgres(?:ql)?://[^:]+:([^@]+)@') {
            $dbPassword = [Uri]::UnescapeDataString($Matches[1])
        }
        $adminPin = Get-EnvValue -FilePath $envFile -Key "DEFAULT_ADMIN_PASSWORD"
        if (-not (Test-PgLogin -PgBin $PgBin -Password $dbPassword)) {
            $chosen = Prompt-PgPassword -PgBin $PgBin
            if ($null -ne $chosen) {
                $dbPassword = $chosen
                $encPwd = [Uri]::EscapeDataString($dbPassword)
                $newUrl = "DATABASE_URL=postgresql://${PgUser}:${encPwd}@127.0.0.1:${PgPort}/${PgDbName}"
                $updated = @(Get-Content -LiteralPath $envFile) | ForEach-Object {
                    if ($_ -match '^DATABASE_URL=') { $newUrl } else { $_ }
                }
                [System.IO.File]::WriteAllLines($envFile, $updated, (New-Object System.Text.UTF8Encoding($false)))
                Write-Ok "Mot de passe PostgreSQL mis a jour dans .env."
            }
        }
    } else {
        if (-not (Test-PgLogin -PgBin $PgBin -Password $dbPassword)) {
            if (Test-PgLogin -PgBin $PgBin -Password "postgres") {
                $dbPassword = "postgres"
                Write-Ok "Connexion PostgreSQL existante detectee (mot de passe par defaut)."
            } else {
                $chosen = Prompt-PgPassword -PgBin $PgBin
                if ($null -ne $chosen) {
                    $dbPassword = $chosen
                } else {
                    Write-Warn ("Mot de passe PostgreSQL non valide : modifiez DATABASE_URL dans " + $envFile)
                }
            }
        }
        $isNewEnv = $true
        $secretKey = New-RandomHex -Bytes 32
        $adminPin  = New-SafePin
        $encPwd    = [Uri]::EscapeDataString($dbPassword)
        $envLines = @(
            "FASTAPI_ENV=production",
            "DATABASE_URL=postgresql://${PgUser}:${encPwd}@127.0.0.1:${PgPort}/${PgDbName}",
            "SECRET_KEY=$secretKey",
            "FAB_HOST=127.0.0.1",
            "FAB_PORT=5000",
            "FAB_HTTPS=0",
            "DEFAULT_ADMIN_USERNAME=admin",
            "DEFAULT_ADMIN_PASSWORD=$adminPin",
            "FAB_PASSWORD_MODE=pin"
        )
        [System.IO.File]::WriteAllLines($envFile, $envLines, (New-Object System.Text.UTF8Encoding($false)))
        Write-Ok "Fichier .env cree."
    }

    # Creation de la base si absente
    $psql = Join-Path $PgBin "psql.exe"
    $createdb = Join-Path $PgBin "createdb.exe"
    $env:PGPASSWORD = $dbPassword
    try {
        $check = Invoke-NativeCapture -Exe $psql -ArgList @("-h", "127.0.0.1", "-p", "$PgPort", "-U", $PgUser, "-d", "postgres", "-tAc", "SELECT 1 FROM pg_database WHERE datname='$PgDbName'")
        if ($check.Code -eq 0 -and $check.Output -ne "1") {
            [void](Invoke-Native -Exe $createdb -ArgList @("-h", "127.0.0.1", "-p", "$PgPort", "-U", $PgUser, $PgDbName) -Quiet)
            Write-Ok ("Base PostgreSQL '" + $PgDbName + "' creee.")
        } elseif ($check.Code -eq 0) {
            Write-Ok ("Base PostgreSQL '" + $PgDbName + "' prete.")
        } else {
            Write-Warn ("Connexion PostgreSQL impossible. Verifiez DATABASE_URL dans " + $envFile)
        }
    } finally {
        Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    }

    return @{ IsNew = $isNewEnv; Pin = $adminPin }
}

function Install-PythonDependencies {
    param([hashtable]$Py)
    Write-Step "7/9 Installation des dependances Python"
    Push-Location -LiteralPath $AppDir
    try {
        $pipArgs = @()
        $pipArgs += $Py.Args
        $pipArgs += @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
        [void](Invoke-Native -Exe $Py.Exe -ArgList $pipArgs -Quiet)

        $reqArgs = @()
        $reqArgs += $Py.Args
        $reqArgs += @("-m", "pip", "install", "--prefer-binary", "-r", "requirements.txt")
        $rc = Invoke-Native -Exe $Py.Exe -ArgList $reqArgs
        if ($rc -ne 0) {
            throw "Echec de l'installation des dependances Python (requirements.txt)."
        }
        Write-Ok "Dependances Python installees."
    } finally {
        Pop-Location
    }
}

function Initialize-Database {
    param([hashtable]$Py)
    Write-Step "8/9 Initialisation de la base et migrations Alembic"
    Push-Location -LiteralPath $AppDir
    try {
        $env:PYTHONIOENCODING = "utf-8"
        $bootArgs = @()
        $bootArgs += $Py.Args
        $bootArgs += @("launcher.py", "--bootstrap-only")
        $rc = Invoke-Native -Exe $Py.Exe -ArgList $bootArgs
        if ($rc -ne 0) {
            Write-Warn "Bootstrap incomplet (verifiez PostgreSQL avec DIAGNOSTIC.bat)."
        } else {
            Write-Ok "Base initialisee."
        }

        $alembicArgs = @()
        $alembicArgs += $Py.Args
        $alembicArgs += @("-m", "alembic", "upgrade", "head")
        $rc2 = Invoke-Native -Exe $Py.Exe -ArgList $alembicArgs -Quiet
        if ($rc2 -eq 0) {
            Write-Ok "Migrations Alembic a jour."
        }
    } finally {
        Pop-Location
    }
}

function New-AppShortcuts {
    Write-Step "9/9 Creation des raccourcis Bureau et Menu Demarrer"
    $targetBat = Join-Path $AppDir "LANCER.bat"
    $iconPath  = Join-Path $AppDir "static\FABOuanes.ico"
    $desktop   = [Environment]::GetFolderPath("Desktop")
    $programs  = [Environment]::GetFolderPath("Programs")

    try {
        $shell = New-Object -ComObject WScript.Shell
        foreach ($folder in @($desktop, $programs)) {
            if (-not $folder -or -not (Test-Path -LiteralPath $folder)) { continue }
            $lnkPath = Join-Path $folder "FABOuanes.lnk"
            $shortcut = $shell.CreateShortcut($lnkPath)
            $shortcut.TargetPath = $targetBat
            $shortcut.WorkingDirectory = $AppDir
            if (Test-Path -LiteralPath $iconPath) {
                $shortcut.IconLocation = $iconPath
            }
            $shortcut.WindowStyle = 7
            $shortcut.Description = "FABOuanes"
            $shortcut.Save()
        }
        Write-Ok "Raccourci 'FABOuanes' cree sur le Bureau et dans le Menu Demarrer."
    } catch {
        Write-Warn ("Creation automatique du raccourci bloquee : " + $_.Exception.Message)
    }
}

# ==============================================================================
# EXECUTION PRINCIPALE
# ==============================================================================
Write-Host ""
Write-Host "=============================================================" -ForegroundColor Cyan
Write-Host "   FABOUANES - INSTALLATION AUTOMATIQUE WINDOWS 10/11" -ForegroundColor White
Write-Host "=============================================================" -ForegroundColor Cyan
Write-Host ("   PowerShell : " + $PSVersionTable.PSVersion.ToString() + " | OS 64-bit : " + $Is64BitOs) -ForegroundColor Gray
Write-Host ("   Dossier    : " + $AppDir) -ForegroundColor Gray

$pgDefaultPwd = New-RandomHex -Bytes 12
$existingEnvPath = Join-Path $AppDir ".env"
if (Test-Path -LiteralPath $existingEnvPath) {
    $url = Get-EnvValue -FilePath $existingEnvPath -Key "DATABASE_URL"
    if ($url -match '^postgres(?:ql)?://[^:]+:([^@]+)@') {
        $pgDefaultPwd = [Uri]::UnescapeDataString($Matches[1])
    }
}

Ensure-WindowsRuntimes
$pyInfo   = Ensure-PythonInstalled
$pgBinDir = Ensure-PostgresInstalled -PgPassword $pgDefaultPwd
$gitPath  = Ensure-GitInstalled
Download-Or-UpdateApp -GitExe $gitPath
$envInfo  = Ensure-EnvAndDatabase -Py $pyInfo -PgBin $pgBinDir -PgPassword $pgDefaultPwd
Install-PythonDependencies -Py $pyInfo
Initialize-Database -Py $pyInfo
New-AppShortcuts

Write-Host ""
Write-Host "=============================================================" -ForegroundColor Green
Write-Host "   INSTALLATION TERMINEE !" -ForegroundColor Green
Write-Host "=============================================================" -ForegroundColor Green
Write-Host ("   Dossier   : " + $AppDir)
Write-Host "   Raccourci : Bureau -> 'FABOuanes'"
if ($envInfo.Pin) {
    Write-Host ""
    Write-Host "   IDENTIFIANTS INITIAUX :" -ForegroundColor Yellow
    Write-Host "   Utilisateur : admin" -ForegroundColor White
    Write-Host ("   Code PIN    : " + $envInfo.Pin) -ForegroundColor Yellow
}
Write-Host "=============================================================" -ForegroundColor Green
Write-Host ""

$launchBat = Join-Path $AppDir "LANCER.bat"
if (Test-Path -LiteralPath $launchBat) {
    Start-Process -FilePath $launchBat -WorkingDirectory $AppDir
}
exit 0
