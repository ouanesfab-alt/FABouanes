@echo off
setlocal EnableExtensions
title FABOuanes - Installation Automatique
color 0B
set "FAB_SETUP_DIR=%~dp0"
set "FAB_SELF=%~f0"

echo.
echo  FABOuanes - Installation automatique en cours...
echo  (Python, PostgreSQL, application, raccourci Bureau et lancement)
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw = [System.IO.File]::ReadAllText($env:FAB_SELF); $parts = $raw -split '(?m)^#__PS_START__\r?$', 2; if ($parts.Count -lt 2) { throw 'Script interne introuvable.' }; $tmp = Join-Path $env:TEMP 'fabouanes_run_setup.ps1'; [System.IO.File]::WriteAllText($tmp, $parts[1], [System.Text.Encoding]::UTF8); try { & $tmp } finally { Remove-Item $tmp -Force -ErrorAction SilentlyContinue }"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERREUR] L'installation a echoue (code %EXIT_CODE%^).
    pause
)
exit /b %EXIT_CODE%

#__PS_START__
# ==============================================================================
# FABOuanes - Installateur autonome Windows 10/11 (sans prerequis)
#
# USAGE DIRECT (PowerShell) :
#   irm https://raw.githubusercontent.com/ouanesfab-alt/FABouanes/main/setup_windows.ps1 | iex
#
# Ce script :
#   1. Installe Python 3.11+ si absent (winget ou telechargement officiel)
#   2. Installe et demarre PostgreSQL 18 si absent
#   3. Telecharge / met a jour FABOuanes (Git ou archive ZIP GitHub)
#   4. Installe les dependances Python (requirements.txt)
#   5. Genere .env securise (SECRET_KEY + PIN admin 4 chiffres aleatoire)
#   6. Cree la base PostgreSQL et applique les migrations Alembic
#   7. Cree les raccourcis Bureau & Menu Demarrer avec l'icone FABOuanes
#   8. Affiche le code PIN initial et lance l'application
# ==============================================================================

$ErrorActionPreference = "Stop"

$RepoOwner = "ouanesfab-alt"
$RepoName  = "FABouanes"
$Branch    = "main"
$RepoUrl   = "https://github.com/$RepoOwner/$RepoName.git"
$ZipUrl    = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Branch.zip"

$InstallRoot = Join-Path $env:LOCALAPPDATA "FABOuanes"
$AppDir      = Join-Path $InstallRoot "app"
$TempDir     = Join-Path $env:TEMP "fabouanes_setup"
$PgPort      = 5432
$PgDbName    = "fabouanes"
$PgUser      = "postgres"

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

function Refresh-Path {
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath    = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path    = "$machinePath;$userPath"
}

function Test-IsAdmin {
    $identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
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
    if (-not (Test-Path $FilePath)) { return "" }
    foreach ($line in (Get-Content $FilePath -ErrorAction SilentlyContinue)) {
        if ($line -match "^$([regex]::Escape($Key))=(.*)$") {
            return $Matches[1].Trim()
        }
    }
    return ""
}

function Find-Python311 {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "py"; Args = @("-3.11") }
        $candidates += @{ Exe = "py"; Args = @("-3") }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "python"; Args = @() }
    }
    foreach ($p in @(
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "C:\Python311\python.exe",
        "C:\Python312\python.exe"
    )) {
        if (Test-Path $p) {
            $candidates += @{ Exe = $p; Args = @() }
        }
    }

    foreach ($c in $candidates) {
        try {
            $checkArgs = @()
            $checkArgs += $c.Args
            $checkArgs += @("-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')")
            $out = & $c.Exe @checkArgs 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -match '^(\d+)\.(\d+)$') {
                $maj = [int]$Matches[1]
                $min = [int]$Matches[2]
                if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 11)) {
                    return $c
                }
            }
        } catch {}
    }
    return $null
}

function Find-PgBinDir {
    $psqlCmd = Get-Command psql -ErrorAction SilentlyContinue
    if ($psqlCmd) {
        return Split-Path -Parent $psqlCmd.Source
    }
    $roots = @("C:\Program Files\PostgreSQL", "C:\Program Files (x86)\PostgreSQL")
    foreach ($root in $roots) {
        if (Test-Path $root) {
            $dirs = Get-ChildItem -Path $root -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
            foreach ($d in $dirs) {
                $bin = Join-Path $d.FullName "bin"
                if (Test-Path (Join-Path $bin "psql.exe")) {
                    return $bin
                }
            }
        }
    }
    return $null
}

function Ensure-Directory {
    param([string]$Path)
    if (-not (Test-Path $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Ensure-PythonInstalled {
    Write-Step "1/7 Verification de Python 3.11+"
    $py = Find-Python311
    if ($null -ne $py) {
        Write-Ok "Python detecte."
        return $py
    }

    Write-Warn "Python 3.11+ absent : installation automatique..."
    $hasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
    if ($hasWinget) {
        try {
            winget install -e --id Python.Python.3.11 --scope user --silent --accept-package-agreements --accept-source-agreements
            Refresh-Path
            $py = Find-Python311
            if ($null -ne $py) {
                Write-Ok "Python 3.11 installe via winget."
                return $py
            }
        } catch {
            Write-Warn "Echec winget pour Python, tentative via telechargement officiel..."
        }
    }

    Ensure-Directory $TempDir
    $pyInstaller = Join-Path $TempDir "python-3.11.9-amd64.exe"
    $pyUrl = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Write-Host "    Telechargement de Python 3.11.9..."
    Invoke-WebRequest -Uri $pyUrl -OutFile $pyInstaller -UseBasicParsing
    $proc = Start-Process -FilePath $pyInstaller -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1" -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        throw "Installation de Python echouee (code $($proc.ExitCode)). Installez Python 3.11 depuis https://www.python.org/downloads/."
    }
    Refresh-Path
    $py = Find-Python311
    if ($null -eq $py) {
        throw "Python a ete installe mais n'est pas encore accessible. Fermez et relancez ce script."
    }
    Write-Ok "Python 3.11 installe."
    return $py
}

function Ensure-PostgresInstalled {
    param([string]$PgPassword)
    Write-Step "2/7 Verification de PostgreSQL"
    $pgBin = Find-PgBinDir
    if ($null -ne $pgBin) {
        Write-Ok "PostgreSQL detecte ($pgBin)."
    } else {
        Write-Warn "PostgreSQL absent : installation automatique..."
        if (-not (Test-IsAdmin)) {
            Write-Warn "L'installation de PostgreSQL peut demander les droits administrateur (fenetre UAC)."
        }
        $localSetup = Get-ChildItem -Path ($env:FAB_SETUP_DIR) -Filter "postgresql-*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
        $pgInstaller = $null
        if ($localSetup) {
            $pgInstaller = $localSetup.FullName
            Write-Host "    Utilisation de l'installateur local : $($localSetup.Name)"
        } else {
            Ensure-Directory $TempDir
            $pgInstaller = Join-Path $TempDir "postgresql-18-windows-x64.exe"
            $pgUrl = "https://get.enterprisedb.com/postgresql/postgresql-18.3-3-windows-x64.exe"
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Write-Host "    Telechargement de PostgreSQL 18 (~370 Mo)..."
            try {
                Invoke-WebRequest -Uri $pgUrl -OutFile $pgInstaller -UseBasicParsing
            } catch {
                if (Get-Command winget -ErrorAction SilentlyContinue) {
                    Write-Warn "Telechargement direct impossible, tentative via winget..."
                    winget install -e --id PostgreSQL.PostgreSQL.18 --accept-package-agreements --accept-source-agreements
                    Refresh-Path
                    $pgBin = Find-PgBinDir
                } else {
                    throw "Impossible de telecharger PostgreSQL. Installez PostgreSQL 18 depuis https://www.postgresql.org/download/windows/ puis relancez."
                }
            }
        }

        if ($null -eq $pgBin -and $pgInstaller -and (Test-Path $pgInstaller)) {
            $pgArgs = "--mode unattended --unattendedmodeui none --superpassword `"$PgPassword`" --servicename `"postgresql-x64-18`" --servicepassword `"$PgPassword`" --serverport $PgPort"
            $proc = Start-Process -FilePath $pgInstaller -ArgumentList $pgArgs -Verb RunAs -Wait -PassThru
            if ($proc.ExitCode -ne 0) {
                throw "Installation de PostgreSQL echouee (code $($proc.ExitCode))."
            }
            Refresh-Path
            $pgBin = Find-PgBinDir
        }

        if ($null -eq $pgBin) {
            throw "PostgreSQL introuvable apres installation. Verifiez l'installation puis relancez."
        }
        Write-Ok "PostgreSQL installe ($pgBin)."
    }

    # Demarrer le service PostgreSQL Windows
    $pgSvc = Get-Service -Name "postgresql*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if ($pgSvc -and $pgSvc.Status -ne "Running") {
        Write-Host "    Demarrage du service $($pgSvc.Name)..."
        try {
            Start-Service -Name $pgSvc.Name -ErrorAction Stop
        } catch {
            Start-Process -FilePath "powershell.exe" -ArgumentList "-NoProfile -Command `"Start-Service -Name '$($pgSvc.Name)'`"" -Verb RunAs -Wait | Out-Null
        }
        Start-Sleep -Seconds 2
    }
    return $pgBin
}

function Download-Or-UpdateApp {
    Write-Step "3/7 Telechargement / mise a jour de FABOuanes"
    Ensure-Directory $InstallRoot

    $envBackup = $null
    $existingEnv = Join-Path $AppDir ".env"
    if (Test-Path $existingEnv) {
        $envBackup = Get-Content $existingEnv -Raw
    }

    $hasGit = [bool](Get-Command git -ErrorAction SilentlyContinue)
    if ($hasGit -and (Test-Path (Join-Path $AppDir ".git"))) {
        Push-Location $AppDir
        try {
            git pull --ff-only | Out-Host
            Write-Ok "Code mis a jour via Git dans $AppDir"
        } catch {
            Write-Warn "git pull ignore (modifications locales conservees)."
        } finally {
            Pop-Location
        }
    } elseif ($hasGit -and -not (Test-Path (Join-Path $AppDir "launcher.py"))) {
        if (Test-Path $AppDir) { Remove-Item -Path $AppDir -Recurse -Force }
        git clone --depth 1 --branch $Branch $RepoUrl $AppDir | Out-Host
        Write-Ok "Depot clone dans $AppDir"
    } else {
        Ensure-Directory $TempDir
        $zipFile = Join-Path $TempDir "fabouanes.zip"
        $extractDir = Join-Path $TempDir "extract"
        if (Test-Path $extractDir) { Remove-Item -Path $extractDir -Recurse -Force }
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Write-Host "    Telechargement de l'archive GitHub..."
        Invoke-WebRequest -Uri $ZipUrl -OutFile $zipFile -UseBasicParsing
        Expand-Archive -Path $zipFile -DestinationPath $extractDir -Force
        $inner = Get-ChildItem -Path $extractDir -Directory | Select-Object -First 1
        if (-not $inner) {
            throw "Archive GitHub invalide."
        }
        Ensure-Directory $AppDir
        # Copie sans ecraser .env
        Get-ChildItem -Path $inner.FullName -Force | Where-Object { $_.Name -ne ".env" } | ForEach-Object {
            Copy-Item -Path $_.FullName -Destination $AppDir -Recurse -Force
        }
        Remove-Item -Path $extractDir -Recurse -Force -ErrorAction SilentlyContinue
        Write-Ok "Application installee dans $AppDir"
    }

    if ($null -ne $envBackup -and -not (Test-Path $existingEnv)) {
        Set-Content -Path $existingEnv -Value $envBackup -Encoding UTF8 -NoNewline
    }
}

function Test-PgLogin {
    param([string]$PgBin, [string]$Password)
    $psql = Join-Path $PgBin "psql.exe"
    $env:PGPASSWORD = $Password
    $oldEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $psql -h 127.0.0.1 -p $PgPort -U $PgUser -d postgres -tAc "SELECT 1" *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $oldEAP
        Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    }
}

function Prompt-PgPassword {
    param([string]$PgBin)
    for ($try = 1; $try -le 3; $try++) {
        Write-Host ""
        Write-Warn "PostgreSQL existe deja sur ce PC avec un mot de passe personnalise."
        $sec = Read-Host -Prompt "    Mot de passe PostgreSQL pour '$PgUser' (essai $try/3)" -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
        try {
            $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
        } finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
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
    Write-Step "4/7 Configuration securisee (.env) et base PostgreSQL"

    $envFile = Join-Path $AppDir ".env"
    $isNewEnv = $false
    $adminPin = ""
    $dbPassword = $PgPassword

    if (Test-Path $envFile) {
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
                $updated = (Get-Content $envFile) | ForEach-Object {
                    if ($_ -match '^DATABASE_URL=') { $newUrl } else { $_ }
                }
                [System.IO.File]::WriteAllLines($envFile, $updated, (New-Object System.Text.UTF8Encoding($false)))
                Write-Ok "Mot de passe PostgreSQL mis a jour dans .env."
            }
        }
    } else {
        # Si PostgreSQL existait deja avec 'postgres' ou un mot de passe personnalise
        if (-not (Test-PgLogin -PgBin $PgBin -Password $dbPassword)) {
            if (Test-PgLogin -PgBin $PgBin -Password "postgres") {
                $dbPassword = "postgres"
                Write-Ok "Connexion PostgreSQL existante detectee (mot de passe par defaut)."
            } else {
                $chosen = Prompt-PgPassword -PgBin $PgBin
                if ($null -ne $chosen) {
                    $dbPassword = $chosen
                } else {
                    Write-Warn "Mot de passe PostgreSQL non valide : vous pourrez le modifier dans $envFile."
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

    # Creation de la base si absente (sans erreur NativeCommandError sur stderr)
    $psql = Join-Path $PgBin "psql.exe"
    $createdb = Join-Path $PgBin "createdb.exe"
    $env:PGPASSWORD = $dbPassword
    $oldEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $exists = & $psql -h 127.0.0.1 -p $PgPort -U $PgUser -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$PgDbName'" 2>$null
        if ($LASTEXITCODE -eq 0 -and ($exists -join "").Trim() -ne "1") {
            & $createdb -h 127.0.0.1 -p $PgPort -U $PgUser $PgDbName 2>$null
            Write-Ok "Base PostgreSQL '$PgDbName' creee."
        } elseif ($LASTEXITCODE -eq 0) {
            Write-Ok "Base PostgreSQL '$PgDbName' prete."
        } else {
            Write-Warn "Connexion PostgreSQL impossible. Verifiez DATABASE_URL dans $envFile."
        }
    } catch {
        Write-Warn "Verification de la base PostgreSQL ignoree : $($_.Exception.Message)"
    } finally {
        $ErrorActionPreference = $oldEAP
        Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    }

    return @{ IsNew = $isNewEnv; Pin = $adminPin }
}

function Install-PythonDependencies {
    param([hashtable]$Py)
    Write-Step "5/7 Installation des dependances Python"
    Push-Location $AppDir
    try {
        $pipArgs = @()
        $pipArgs += $Py.Args
        $pipArgs += @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
        & $Py.Exe @pipArgs | Out-Null

        $reqArgs = @()
        $reqArgs += $Py.Args
        $reqArgs += @("-m", "pip", "install", "--prefer-binary", "-r", "requirements.txt")
        & $Py.Exe @reqArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Echec de l'installation des dependances Python (requirements.txt)."
        }
        Write-Ok "Dependances Python installees."
    } finally {
        Pop-Location
    }
}

function Initialize-Database {
    param([hashtable]$Py)
    Write-Step "6/7 Initialisation de la base et migrations Alembic"
    Push-Location $AppDir
    try {
        $env:PYTHONIOENCODING = "utf-8"
        $bootArgs = @()
        $bootArgs += $Py.Args
        $bootArgs += @("launcher.py", "--bootstrap-only")
        & $Py.Exe @bootArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "Bootstrap incomplet (verifiez PostgreSQL avec DIAGNOSTIC.bat)."
        } else {
            Write-Ok "Base initialisee."
        }

        $alembicArgs = @()
        $alembicArgs += $Py.Args
        $alembicArgs += @("-m", "alembic", "upgrade", "head")
        & $Py.Exe @alembicArgs | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Ok "Migrations Alembic a jour."
        }
    } finally {
        Pop-Location
    }
}

function New-AppShortcuts {
    Write-Step "7/7 Creation des raccourcis Bureau et Menu Demarrer"
    $targetBat = Join-Path $AppDir "LANCER.bat"
    $iconPath  = Join-Path $AppDir "static\FABOuanes.ico"
    $desktop   = [Environment]::GetFolderPath("Desktop")
    $programs  = [Environment]::GetFolderPath("Programs")

    $shell = New-Object -ComObject WScript.Shell
    foreach ($folder in @($desktop, $programs)) {
        if (-not (Test-Path $folder)) { continue }
        $lnkPath = Join-Path $folder "FABOuanes.lnk"
        $shortcut = $shell.CreateShortcut($lnkPath)
        $shortcut.TargetPath = $targetBat
        $shortcut.WorkingDirectory = $AppDir
        if (Test-Path $iconPath) {
            $shortcut.IconLocation = $iconPath
        }
        $shortcut.WindowStyle = 7
        $shortcut.Description = "FABOuanes"
        $shortcut.Save()
    }
    Write-Ok "Raccourci 'FABOuanes' cree sur le Bureau et dans le Menu Demarrer."
}

# ==============================================================================
# EXECUTION PRINCIPALE
# ==============================================================================
Write-Host ""
Write-Host "=============================================================" -ForegroundColor Cyan
Write-Host "   FABOUANES - INSTALLATION AUTOMATIQUE WINDOWS 10/11" -ForegroundColor White
Write-Host "=============================================================" -ForegroundColor Cyan
Write-Host "   Dossier d'installation : $AppDir" -ForegroundColor Gray

# Si .env existe deja, reutiliser son mot de passe PG par defaut
$pgDefaultPwd = "postgres"
$existingEnvPath = Join-Path $AppDir ".env"
if (Test-Path $existingEnvPath) {
    $url = Get-EnvValue -FilePath $existingEnvPath -Key "DATABASE_URL"
    if ($url -match '^postgres(?:ql)?://[^:]+:([^@]+)@') {
        $pgDefaultPwd = [Uri]::UnescapeDataString($Matches[1])
    }
} else {
    $pgDefaultPwd = New-RandomHex -Bytes 12
}

$pyInfo   = Ensure-PythonInstalled
$pgBinDir = Ensure-PostgresInstalled -PgPassword $pgDefaultPwd
Download-Or-UpdateApp
$envInfo  = Ensure-EnvAndDatabase -Py $pyInfo -PgBin $pgBinDir -PgPassword $pgDefaultPwd
Install-PythonDependencies -Py $pyInfo
Initialize-Database -Py $pyInfo
New-AppShortcuts

Write-Host ""
Write-Host "=============================================================" -ForegroundColor Green
Write-Host "   INSTALLATION TERMINEE !" -ForegroundColor Green
Write-Host "=============================================================" -ForegroundColor Green
Write-Host "   Dossier   : $AppDir"
Write-Host "   Raccourci : Bureau -> 'FABOuanes'"
if ($envInfo.Pin) {
    Write-Host ""
    Write-Host "   IDENTIFIANTS INITIAUX :" -ForegroundColor Yellow
    Write-Host "   Utilisateur : admin" -ForegroundColor White
    Write-Host "   Code PIN    : $($envInfo.Pin)" -ForegroundColor Yellow
}
Write-Host "=============================================================" -ForegroundColor Green
Write-Host ""

$launchBat = Join-Path $AppDir "LANCER.bat"
if (Test-Path $launchBat) {
    Start-Process -FilePath $launchBat -WorkingDirectory $AppDir
}
