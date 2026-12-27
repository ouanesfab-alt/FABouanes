"""Lanceur desktop FABOuanes."""
import os
import sys
os.environ.setdefault("FAB_DESKTOP", "1")
def detect_and_apply_adaptive_hardware_profile():
    if "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS" in os.environ or "--disable-gpu" in sys.argv:
        return

    cpu_count = os.cpu_count() or 4
    total_ram_gb = 8.0
    if sys.platform == "win32":
        try:
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ('dwLength', ctypes.c_ulong),
                    ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong),
                    ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong),
                    ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong),
                    ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            total_ram_gb = round(stat.ullTotalPhys / (1024 ** 3), 1)
        except Exception:
            pass

    has_dedicated_gpu = False
    if sys.platform == "win32":
        try:
            import subprocess
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            gpu_kwargs = {
                "text": True,
                "stdin": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "timeout": 5,
                "creationflags": creation_flags,
            }
            startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
            if startupinfo_cls is not None:
                si = startupinfo_cls()
                si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
                si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
                gpu_kwargs["startupinfo"] = si
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-WindowStyle",
                    "Hidden",
                    "-Command",
                    "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
                ],
                **gpu_kwargs,
            )
            out_lower = out.lower()
            if any(brand in out_lower for brand in ("nvidia", "geforce", "rtx", "gtx", "radeon", "arc")):
                has_dedicated_gpu = True
        except Exception:
            pass

    if has_dedicated_gpu or total_ram_gb >= 16.0 or cpu_count >= 8:
        raster_threads = min(8, max(4, cpu_count))
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            f"--enable-gpu-rasterization --enable-zero-copy --ignore-gpu-blocklist "
            f"--enable-features=CanvasOopRasterization,UseSkiaRenderer,GpuRasterizationAndCompositing "
            f"--num-raster-threads={raster_threads}"
        )
        os.environ.setdefault("FAB_PG_POOL_SIZE", "20")
        os.environ.setdefault("FAB_UVICORN_CONCURRENCY", "500")
        os.environ.setdefault("FAB_PG_WORK_MEM", "128MB")
    else:
        raster_threads = min(4, max(2, cpu_count // 2))
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            f"--enable-gpu-rasterization --enable-zero-copy "
            f"--enable-features=CanvasOopRasterization,UseSkiaRenderer "
            f"--num-raster-threads={raster_threads}"
        )
        os.environ.setdefault("FAB_PG_POOL_SIZE", "10")
        os.environ.setdefault("FAB_UVICORN_CONCURRENCY", "250")
        os.environ.setdefault("FAB_PG_WORK_MEM", "32MB")

detect_and_apply_adaptive_hardware_profile()

# Ecoute sur toutes les interfaces (LAN + localhost) par defaut
# Peut etre remplace par FAB_HOST=127.0.0.1 dans .env pour revenir en mode local uniquement
if not os.environ.get("FAB_HOST", "").strip():
    os.environ["FAB_HOST"] = "0.0.0.0"

import json
import shutil
import subprocess
import time
import socket
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

def optimize_windows_system():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        # 1. Elevate process priority to HIGH_PRIORITY_CLASS (0x00000080) for max hardware response speed
        try:
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.kernel32.SetPriorityClass(handle, 0x00000080)
        except Exception:
            pass

        # 2. Enable 1ms High-Precision System Timer Resolution (sub-millisecond event loop ticks)
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass

        # 3. Per-monitor DPI V2 Awareness for Windows 10 / 11 4K displays
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

        # 4. AppUserModelID for Taskbar icon & notification grouping
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FABOuanes.ERP.EnterpriseDesktop.v1")
        except Exception:
            pass

        # 5. Disable Windows error dialog boxes for background workers
        try:
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)
        except Exception:
            pass
    except Exception:
        pass

optimize_windows_system()

APP_NAME = "FABOuanes"
SERVER_MODE_ARGS = {"--server", "--server-only", "--network-server"}
LAUNCH_ARGS = {arg.strip().lower() for arg in sys.argv[1:] if arg.strip()}
try:
    from app.version import VERSION_LABEL as APP_VERSION
except Exception:
    APP_VERSION = "v1.0.0"


if getattr(sys, 'frozen', False):
    BASE_DIR = Path(sys._MEIPASS)
else:
    BASE_DIR = Path(__file__).parent

STATIC_DIR = BASE_DIR / "static"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local" if os.name == "nt" else Path.home())) / APP_NAME
WEBVIEW_STORAGE_DIR = DATA_DIR / "webview"
BACKUP_DIR = DATA_DIR / "backups"
LOCAL_BACKUP_DIR = BACKUP_DIR / "local"
LOG_DIR = DATA_DIR / "logs"

# When launched via pythonw.exe (no console window), sys.stdout / sys.stderr can be None.
if sys.stdout is None or sys.stderr is None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        _gui_log = open(LOG_DIR / "desktop_app.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = _gui_log
        if sys.stderr is None:
            sys.stderr = _gui_log
    except Exception:
        _devnull = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = _devnull
        if sys.stderr is None:
            sys.stderr = _devnull
STATE_FILE = DATA_DIR / "desktop_install_state.json"
DESKTOP_ICON_PATH = STATIC_DIR / "FABOuanes.ico"
FALLBACK_ICON_PATH = STATIC_DIR / "FABOuanes.ico"
SPLASH_LOGO_PATH = STATIC_DIR / "icon-192.png"
os.chdir(BASE_DIR)

try:
    from dotenv import load_dotenv

    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        example_file = BASE_DIR / ".env.example"
        if example_file.exists():
            shutil.copy(example_file, env_file)
        else:
            env_file.write_text(
                "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/fabouanes\n"
                "FAB_HOST=0.0.0.0\n"
                "FAB_PORT=5000\n",
                encoding="utf-8",
            )

    load_dotenv(BASE_DIR / ".env")
    load_dotenv(DATA_DIR / ".env", override=False)
except Exception:
    pass
os.environ["FAB_BASE_DIR"] = str(BASE_DIR)
os.environ["FAB_DATA_DIR"] = str(DATA_DIR)
def ensure_desktop_paths() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WEBVIEW_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    for folder_name in ("imports", "notes", "pdf_reader", "reports_generated"):
        (DATA_DIR / folder_name).mkdir(parents=True, exist_ok=True)


def clear_webview_http_cache(force: bool = False) -> None:
    """Supprime le cache HTTP de WebView2 uniquement lors d'un changement de version
    ou si `--clear-cache` est demandé (démarrages suivants instantanés).
    """
    state = read_install_state()
    if not force and state.get("last_webview_version") == APP_VERSION:
        return
    cache_dirs = [
        WEBVIEW_STORAGE_DIR / "EBWebView" / "Default" / "Cache",
        WEBVIEW_STORAGE_DIR / "EBWebView" / "Default" / "Code Cache",
    ]
    for cache_dir in cache_dirs:
        if cache_dir.exists():
            try:
                shutil.rmtree(cache_dir, ignore_errors=True)
            except Exception:
                pass
    try:
        state["last_webview_version"] = APP_VERSION
        write_install_state(state)
    except Exception:
        pass


def write_bootstrap_log(message: str) -> None:
    ensure_desktop_paths()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with (LOG_DIR / "desktop_setup.log").open("a", encoding="utf-8") as handle:
        handle.write(f"[{stamp}] {message}\n")


def read_install_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_install_state(payload: dict) -> None:
    ensure_desktop_paths()
    STATE_FILE.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def _find_pg_bin_dir() -> Path | None:
    """Locate the PostgreSQL bin directory on Windows."""
    pg_base = Path(os.environ.get("PG_HOME", "")) / "bin"
    if pg_base.exists():
        return pg_base
    for root in [Path(r"C:\Program Files\PostgreSQL"), Path(r"C:\Program Files (x86)\PostgreSQL")]:
        if not root.exists():
            continue
        versions = sorted(root.iterdir(), key=lambda p: p.name, reverse=True)
        for ver_dir in versions:
            candidate = ver_dir / "bin"
            if candidate.exists() and (candidate / "pg_isready.exe").exists():
                return candidate
    # Check PATH
    pg_isready = shutil.which("pg_isready")
    if pg_isready:
        return Path(pg_isready).parent
    return None


def _sub_kwargs(kwargs: dict) -> dict:
    """Ensure subprocess execution on Windows hides any console window completely."""
    if os.name == "nt":
        creation_flags = kwargs.get("creationflags", 0)
        kwargs["creationflags"] = creation_flags | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs.setdefault("stdin", subprocess.DEVNULL)
        startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
        if startupinfo_cls is not None and "startupinfo" not in kwargs:
            startupinfo = startupinfo_cls()
            startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
            startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
            kwargs["startupinfo"] = startupinfo
    return kwargs


def _pg_is_ready(pg_bin: Path, host: str = "127.0.0.1", port: int = 5432) -> bool:
    """Check if PostgreSQL is accepting connections."""
    import subprocess
    try:
        result = subprocess.run(
            [str(pg_bin / "pg_isready"), "-h", host, "-p", str(port)],
            **_sub_kwargs({"capture_output": True, "timeout": 5})
        )
        return result.returncode == 0
    except Exception:
        return False


def manage_termux_wake_lock(acquire: bool = True) -> None:
    """Acquires or releases Termux wake-lock to prevent Android CPU sleep during server execution."""
    _is_termux = "com.termux" in os.environ.get("PREFIX", "") or os.path.exists("/data/data/com.termux")
    if not _is_termux:
        return
    import subprocess
    cmd = "termux-wake-lock" if acquire else "termux-wake-unlock"
    if shutil.which(cmd):
        try:
            subprocess.run([cmd], capture_output=True, check=False)
            if acquire:
                print("  [⚡] Termux Wake-Lock actif (serveur protégé du sommeil Android).", flush=True)
        except Exception:
            pass


def ensure_windows_firewall_rule(port: int = 5000) -> None:
    """Verifies and adds an inbound Windows Firewall rule for the server port if missing."""
    if os.name != "nt":
        return
    import subprocess
    try:
        rule_name = f"FABOuanes_Port_{port}"
        chk = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule_name}"],
            **_sub_kwargs({"capture_output": True, "text": True, "timeout": 5})
        )
        if chk.returncode != 0 or "No rules match" in chk.stdout:
            subprocess.run(
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 f"name={rule_name}", "dir=in", "action=allow", "protocol=TCP", f"localport={port}"],
                **_sub_kwargs({"capture_output": True, "timeout": 10})
            )
            print(f"  [🛡️] Règle Pare-feu Windows configurée pour le port {port}.", flush=True)
    except Exception:
        pass


def ensure_postgres_running() -> None:
    """Auto-detect PostgreSQL, start the service if stopped, and create the DB if needed.

    Designed for desktop/zero-config deployments on Windows and Termux / Android.
    """
    import subprocess
    from urllib.parse import urlparse

    _is_termux = "com.termux" in os.environ.get("PREFIX", "") or os.path.exists("/data/data/com.termux")
    if _is_termux:
        pg_var_dir = Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr")) / "var" / "lib" / "postgresql"
        pid_file = pg_var_dir / "postmaster.pid"
        try:
            res = subprocess.run(["pg_isready", "-h", "127.0.0.1", "-p", "5432"], capture_output=True, timeout=4)
            if res.returncode != 0:
                print("  [Termux] Démarrage du service PostgreSQL...", flush=True)
                if pid_file.exists():
                    try:
                        pid_file.unlink()
                    except Exception:
                        pass
                subprocess.run(["pg_ctl", "-D", str(pg_var_dir), "start"], capture_output=True, timeout=10)
                time.sleep(2)
        except Exception:
            pass
        return

    if os.name != "nt":
        return


    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url or not db_url.lower().startswith(("postgres://", "postgresql://")):
        return

    parsed = urlparse(db_url)
    pg_host = parsed.hostname or "127.0.0.1"
    pg_port = parsed.port or 5432
    pg_user = parsed.username or "postgres"
    pg_password = parsed.password or ""
    pg_database = (parsed.path or "/fabouanes").lstrip("/")

    pg_bin = _find_pg_bin_dir()
    if not pg_bin:
        print("  [WARN] Impossible de trouver l'installation PostgreSQL.", flush=True)
        return

    # 1. Check if PostgreSQL is already running
    if _pg_is_ready(pg_bin, pg_host, pg_port):
        _ensure_database_exists(pg_bin, pg_host, pg_port, pg_user, pg_password, pg_database)
        return

    # 2. Try to start the service
    print("  PostgreSQL n'est pas demarre. Tentative de demarrage...", flush=True)

    # Detect the service name
    service_name = None
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             "Get-Service -Name 'postgresql*' | Select-Object -ExpandProperty Name"],
            **_sub_kwargs({"capture_output": True, "text": True, "timeout": 10})
        )
        for line in result.stdout.strip().splitlines():
            svc = line.strip()
            if svc:
                service_name = svc
                break
    except Exception:
        pass

    if not service_name:
        print("  [WARN] Service PostgreSQL introuvable.", flush=True)
        return

    # Try net start (works if running as admin or if service allows it)
    started = False
    try:
        result = subprocess.run(
            ["net", "start", service_name],
            **_sub_kwargs({"capture_output": True, "text": True, "timeout": 30})
        )
        if result.returncode == 0:
            started = True
    except Exception:
        pass

    if not started:
        # Elevate via PowerShell UAC prompt, stripping -w to prevent Error 1053 timeout
        try:
            cmd_args = (
                f"/c sc config \"{service_name}\" binPath= \"\\\"{pg_bin}\\pg_ctl.exe\\\" runservice -N \\\"{service_name}\\\" -D \\\"{pg_bin.parent}\\data\\\"\" "
                f"& net start \"{service_name}\""
            )
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    f"Start-Process cmd.exe -ArgumentList '{cmd_args}' -WindowStyle Hidden -Verb RunAs -Wait",
                ],
                **_sub_kwargs({"capture_output": True, "timeout": 30})
            )
            if _pg_is_ready(pg_bin, pg_host, pg_port):
                started = True
        except Exception:
            pass

    if not started:
        print(
            f"  [WARN] Impossible de demarrer PostgreSQL automatiquement.\n"
            f"         Lancez manuellement en tant qu'administrateur :\n"
            f"           net start {service_name}\n"
            f"         Ou demarrez le service '{service_name}' dans services.msc",
            flush=True,
        )
        return

    # 3. Wait for PostgreSQL to become ready
    print("  Attente que PostgreSQL soit pret...", flush=True)
    for _ in range(30):
        if _pg_is_ready(pg_bin, pg_host, pg_port):
            break
        time.sleep(1)
    else:
        print("  [WARN] PostgreSQL demarre mais ne repond pas encore.", flush=True)
        return

    print("  PostgreSQL est pret.", flush=True)

    # 4. Create the database if it doesn't exist
    _ensure_database_exists(pg_bin, pg_host, pg_port, pg_user, pg_password, pg_database)


def _ensure_database_exists(
    pg_bin: Path, host: str, port: int, user: str, password: str, database: str
) -> None:
    """Create the application database if it does not yet exist."""
    import subprocess

    env = dict(os.environ)
    if password:
        env["PGPASSWORD"] = password

    # Check if database exists using parameterized pg8000 query (no SQL interpolation)
    try:
        import pg8000

        conn = pg8000.connect(
            user=user,
            password=password or "",
            host=host,
            port=int(port),
            database="postgres",
            timeout=10,
        )
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,))
            if cur.fetchone():
                return  # Database already exists
        finally:
            conn.close()
    except Exception:
        pass

    # Create the database
    print(f"  Creation de la base de donnees '{database}'...", flush=True)
    try:
        result = subprocess.run(
            [str(pg_bin / "createdb"), "-h", host, "-p", str(port), "-U", user, database],
            **_sub_kwargs({"capture_output": True, "text": True, "timeout": 15, "env": env})
        )
        if result.returncode == 0:
            print(f"  Base de donnees '{database}' creee avec succes.", flush=True)
        else:
            stderr = result.stderr.strip()
            if "already exists" in stderr or "existe deja" in stderr.lower():
                pass  # Already exists, ignore
            else:
                print(f"  [WARN] Erreur creation base: {stderr}", flush=True)
    except Exception as e:
        print(f"  [WARN] Erreur creation base: {e}", flush=True)



def bootstrap_desktop_install(reason: str = "desktop_startup") -> dict:
    ensure_desktop_paths()
    ensure_postgres_running()
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if not db_url:
        raise RuntimeError("DATABASE_URL est manquante. PostgreSQL est requis.")
    if not db_url.lower().startswith(("postgres://", "postgresql://")):
        raise RuntimeError("Seul PostgreSQL est supporte.")

    from app.core.database import bootstrap_and_migrate
    from app.core.runtime_paths import ensure_runtime_dirs

    ensure_runtime_dirs()
    bootstrap_and_migrate()

    from urllib.parse import urlparse

    parsed_db = urlparse(db_url)
    sanitized_db = f"{parsed_db.scheme}://{parsed_db.hostname or 'localhost'}:{parsed_db.port or 5432}{parsed_db.path}"
    summary = {
        "app_version": APP_VERSION,
        "bootstrap_reason": reason,
        "bootstrapped_at": datetime.now().isoformat(timespec="seconds"),
        "database_path": sanitized_db,
        "seeded_from_bundle": False,
        "migration_backup": "",
    }
    write_install_state(summary)
    write_bootstrap_log(f"Bootstrap termine ({reason}).")
    return summary


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        # On tente sur 127.0.0.1 car c'est toujours accessible meme en mode 0.0.0.0
        return sock.connect_ex(("127.0.0.1", port)) != 0


def port_bindable(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
        return True
    except OSError:
        return False


def get_bind_host() -> str:
    return os.environ.get("FAB_HOST", "0.0.0.0").strip() or "0.0.0.0"


def get_local_ip() -> str:
    """Discovers the best physical LAN IP address for local network/mobile access."""
    candidates = []

    # Method 1: Hostname resolution candidates
    try:
        hostname = socket.gethostname()
        _, _, ip_list = socket.gethostbyname_ex(hostname)
        for ip in ip_list:
            if not ip.startswith(("127.", "169.254.")):
                candidates.append(ip)
    except Exception:
        pass

    # Method 2: UDP probe candidate
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        probed_ip = probe.getsockname()[0]
        if probed_ip and not probed_ip.startswith(("127.", "169.254.")):
            candidates.insert(0, probed_ip)
    except OSError:
        pass
    finally:
        probe.close()

    # Prioritize: 192.168.x.x first, then 10.x.x.x, then 172.16-31.x.x
    def score_ip(ip: str) -> int:
        if ip.startswith("192.168."):
            return 100
        if ip.startswith("10."):
            return 80
        parts = ip.split(".")
        if len(parts) == 4 and parts[0] == "172" and 16 <= int(parts[1]) <= 31:
            return 60
        return 10

    if candidates:
        candidates.sort(key=score_ip, reverse=True)
        return candidates[0]

    return "127.0.0.1"


def show_system_notification(title: str, message: str, url: str | None = None) -> None:
    """Displays native OS notification on Windows and Termux (Android)."""
    def _notify():
        try:
            # 1. Termux Android Notification
            if shutil.which("termux-notification"):
                cmd = ["termux-notification", "--title", title, "--content", message]
                if url:
                    cmd.extend(["--action", f"termux-open-url {url}"])
                subprocess.run(cmd, check=False)
                return
        except Exception:
            pass

        # 2. Windows PowerShell Toast Notification
        if os.name == "nt":
            try:
                ps_script = f"""
                [void] [System.Reflection.Assembly]::LoadWithPartialName("System.Windows.Forms")
                $notification = New-Object System.Windows.Forms.NotifyIcon
                $notification.Icon = [System.Drawing.SystemIcons]::Information
                $notification.BalloonTipTitle = "{title}"
                $notification.BalloonTipText = "{message}"
                $notification.Visible = $True
                $notification.ShowBalloonTip(5000)
                """
                subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                    **_sub_kwargs({"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "check": False})
                )
            except Exception:
                pass

    threading.Thread(target=_notify, daemon=True).start()


def free_stale_port(port: int = 5000) -> bool:
    """Frees stale/zombie python processes listening on target port if occupied before launch."""
    if port_bindable("0.0.0.0", port):
        return True

    try:
        if os.name == "nt":
            output = subprocess.check_output(
                ["netstat", "-ano", "-p", "TCP"],
                text=True,
                timeout=5,
                **_sub_kwargs({}),
            )
            port_suffix = f":{port}"
            for line in output.strip().splitlines():
                if "LISTENING" not in line:
                    continue
                parts = line.strip().split()
                if len(parts) < 5 or not parts[1].endswith(port_suffix):
                    continue
                pid = parts[-1]
                if pid and pid.isdigit() and pid != "0":
                    proc_info = subprocess.check_output(
                        ["tasklist", "/fi", f"PID eq {pid}", "/fo", "CSV", "/nh"],
                        text=True,
                        timeout=5,
                        **_sub_kwargs({}),
                    )
                    if "python" in proc_info.lower():
                        subprocess.run(
                            ["taskkill", "/f", "/pid", pid],
                            **_sub_kwargs({"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "timeout": 5}),
                        )
                        time.sleep(1)
                        print(f"  [OK] Processus orphelin sur port {port} (PID {pid}) libéré.", flush=True)
                        return port_bindable("0.0.0.0", port)
        else:
            # POSIX / Termux / Linux port cleanup
            try:
                subprocess.run(f"fuser -k {port}/tcp", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.5)
            except Exception:
                pass
            return port_bindable("0.0.0.0", port)
    except Exception:
        pass
    return False


def monitor_network_changes(port: int) -> None:
    """Monitors physical network IP changes (e.g. Wi-Fi switch) and updates access banner & QR code."""
    def _monitor():
        last_ip = get_local_ip()
        while True:
            time.sleep(10)
            current_ip = get_local_ip()
            if current_ip != last_ip and current_ip != "127.0.0.1":
                last_ip = current_ip
                ssl_certfile = os.environ.get("FAB_SSL_CERT", "").strip() or None
                use_https = bool(ssl_certfile or ((BASE_DIR / "cert.pem").exists() and (BASE_DIR / "key.pem").exists()))
                proto = "https" if use_https else "http"
                new_url = f"{proto}://{current_ip}:{port}"

                print("\n" + "=" * 59, flush=True)
                print(" 📡 DECTECTION DE CHANGEMENT DE RESEAU WI-FI !", flush=True)
                print(f" Nouveau lien mobile : {new_url}", flush=True)
                print("=" * 59, flush=True)
                print_qr_code(new_url)
                show_system_notification("FABOuanes - Nouveau Wi-Fi", f"Adresse IP Wi-Fi mise à jour : {new_url}", new_url)

    threading.Thread(target=_monitor, daemon=True).start()


def find_port(start: int = 5000, host: str | None = None) -> int:
    bind_host = host or get_bind_host()
    free_stale_port(start)
    for port in range(start, start + 1000):
        if port_bindable(bind_host, port):
            return port
    raise RuntimeError(f"Aucun port disponible entre {start} et {start + 999}.")


def server_access_lines(host: str, port: int, lan_ip: str | None = None) -> list[str]:
    client_host = lan_ip or (get_local_ip() if host == "0.0.0.0" else host)
    lines = [
        f"Localhost / cette machine : http://127.0.0.1:{port}",
        f"Mobile / Réseau local     : http://{client_host}:{port}",
        f"Mode serveur / écoute     : {host}:{port}",
    ]
    if host == "0.0.0.0":
        lines.append("Note: Si le mobile ne se connecte pas, autorisez le port 5000 dans le pare-feu Windows.")
    return lines


def print_qr_code(target_url: str) -> None:
    """Print an ASCII QR code to console for quick smartphone scanning."""
    try:
        import qrcode
        import sys
        if sys.platform == "win32":
            try:
                sys.stdout.reconfigure(encoding="utf-8")
            except Exception:
                pass
        qr = qrcode.QRCode(border=1)
        qr.add_data(target_url)
        print("\n  [+] Scannez ce QR Code avec votre mobile / tablette :", flush=True)
        qr.print_ascii(invert=True)
        print("", flush=True)
    except Exception:
        pass


def print_server_access(host: str, port: int, lan_ip: str | None = None) -> None:
    client_host = lan_ip or (get_local_ip() if host == "0.0.0.0" else host)
    ssl_certfile = os.environ.get("FAB_SSL_CERT", "").strip() or None
    ssl_keyfile = os.environ.get("FAB_SSL_KEY", "").strip() or None
    if not ssl_certfile and (BASE_DIR / "cert.pem").exists() and (BASE_DIR / "key.pem").exists():
        ssl_certfile = str(BASE_DIR / "cert.pem")
        ssl_keyfile = str(BASE_DIR / "key.pem")
    use_https = bool(ssl_certfile and ssl_keyfile)
    proto = "https" if use_https else "http"
    target_url = f"{proto}://{client_host}:{port}"
    print(f"  Local  : {proto}://127.0.0.1:{port}", flush=True)
    print(f"  Mobile : {target_url}", flush=True)
    print_qr_code(target_url)


def ensure_ssl_certificates(force: bool = False) -> tuple[str | None, str | None]:
    """Generate self-signed SSL cert.pem and key.pem if HTTPS is enabled or requested."""
    cert_path = BASE_DIR / "cert.pem"
    key_path = BASE_DIR / "key.pem"

    if cert_path.exists() and key_path.exists() and not force:
        return str(cert_path), str(key_path)

    enable_https = (
        force
        or os.environ.get("FAB_HTTPS", "0").strip().lower() in ("1", "true", "yes", "on")
        or os.environ.get("FAB_ENABLE_HTTPS", "0").strip().lower() in ("1", "true", "yes", "on")
        or "--https" in sys.argv
    )
    if not enable_https and not force:
        return None, None

    try:
        from datetime import datetime, timedelta, timezone
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        import ipaddress

        print("  Génération automatique d'un certificat SSL auto-signé pour HTTPS...", flush=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        lan_ip = get_local_ip()
        san_list: list[x509.GeneralName] = [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ]
        if lan_ip and lan_ip != "127.0.0.1":
            try:
                san_list.append(x509.IPAddress(ipaddress.IPv4Address(lan_ip)))
            except Exception:
                pass

        subject = issuer = x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FABOuanes ERP"),
            x509.NameAttribute(NameOID.COMMON_NAME, "FABOuanes Local Server"),
        ])

        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(timezone.utc))
            .not_valid_after(datetime.now(timezone.utc) + timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(san_list), critical=False)
            .sign(key, hashes.SHA256())
        )

        key_path.write_bytes(key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        print("  Certificat SSL généré avec succès (cert.pem et key.pem).", flush=True)
        return str(cert_path), str(key_path)
    except Exception as e:
        print(f"  [WARN] Impossible de générer le certificat SSL : {e}", flush=True)
        return None, None


def auto_open_browser(target_url: str, delay: float = 1.0) -> None:
    """Auto-opens default browser on Windows, macOS, Linux, and Termux (Android)."""
    if os.environ.get("FAB_NO_BROWSER", "0").strip() == "1":
        return

    def _open():
        url = target_url  # capture locale pour modification sur Termux
        time.sleep(delay)
        try:
            import urllib.request
            import ssl
            ssl_ctx = ssl._create_unverified_context() if url.startswith("https://") else None
            # Active HTTP poll to wait until server is accepting connections
            for _ in range(30):
                try:
                    req_kwargs = {"timeout": 1.0}
                    if ssl_ctx:
                        req_kwargs["context"] = ssl_ctx
                    with urllib.request.urlopen(f"{url}/health", **req_kwargs) as resp:
                        if resp.status in (200, 503):
                            break
                except Exception:
                    time.sleep(0.3)
        except Exception:
            pass

        is_termux = "com.termux" in os.environ.get("PREFIX", "") or os.path.exists("/data/data/com.termux")

        if is_termux and "127.0.0.1" in url:
            lan_ip = get_local_ip()
            if lan_ip and lan_ip != "127.0.0.1":
                url = url.replace("127.0.0.1", lan_ip)

        print(f"  [+] Ouverture automatique du navigateur sur {url}...", flush=True)

        if is_termux:
            # Multi-strategy launcher for Termux Android
            termux_cmds = [
                ["termux-open-url", url],
                ["termux-open", url],
                ["am", "start", "--user", "0", "-a", "android.intent.action.VIEW", "-d", url],
                ["/system/bin/am", "start", "--user", "0", "-a", "android.intent.action.VIEW", "-d", url],
                ["am", "start", "-a", "android.intent.action.VIEW", "-d", url],
                ["xdg-open", url],
                ["/data/data/com.termux/files/usr/bin/termux-open-url", url],
                ["/data/data/com.termux/files/usr/bin/termux-open", url],
                ["/data/data/com.termux/files/usr/bin/xdg-open", url],
            ]
            for cmd_list in termux_cmds:
                executable = cmd_list[0]
                if os.path.exists(executable) or shutil.which(executable):
                    try:
                        subprocess.run(
                            cmd_list,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=3,
                            check=False
                        )
                    except Exception:
                        pass

        # Windows / Desktop standard browser fallback
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()


def run_server(host: str, port: int, *, skip_bootstrap: bool = False) -> None:
    import uvicorn

    from app.core.database import bootstrap_and_migrate, print_initial_admin_pin_if_exists
    from app.core.logging import log_server_start
    from app.core.runtime_paths import ensure_runtime_dirs

    ensure_desktop_paths()
    if not skip_bootstrap:
        ensure_postgres_running()
        ensure_runtime_dirs()
        bootstrap_and_migrate()
    server_mode = bool(LAUNCH_ARGS & SERVER_MODE_ARGS)
    print_initial_admin_pin_if_exists()
    log_server_start()

    # --- Détection SSL automatique ---
    # Sur Termux/Android: HTTPS uniquement si FAB_HTTPS=1 est EXPLICITEMENT défini.
    # Supprimer les fichiers cert.pem/key.pem parasites s'ils existent sur Termux sans FAB_HTTPS=1.
    _is_termux_env = (
        "com.termux" in os.environ.get("PREFIX", "")
        or os.path.exists("/data/data/com.termux")
    )
    _https_explicit = (
        os.environ.get("FAB_HTTPS", "0").strip().lower() in ("1", "true", "yes", "on")
        or os.environ.get("FAB_ENABLE_HTTPS", "0").strip().lower() in ("1", "true", "yes", "on")
        or bool(os.environ.get("FAB_SSL_CERT", "").strip())
        or "--https" in sys.argv
    )
    if _is_termux_env and not _https_explicit:
        # Nettoyer les fichiers SSL parasites sur Termux
        for _stale in (BASE_DIR / "cert.pem", BASE_DIR / "key.pem"):
            try:
                if _stale.exists():
                    _stale.unlink()
            except Exception:
                pass
    enable_https = _https_explicit and not (_is_termux_env and not _https_explicit)
    ssl_certfile = None
    ssl_keyfile = None
    if enable_https:
        ssl_certfile = os.environ.get("FAB_SSL_CERT", "").strip() or None
        ssl_keyfile = os.environ.get("FAB_SSL_KEY", "").strip() or None
        if not ssl_certfile:
            auto_cert, auto_key = ensure_ssl_certificates(force=True)
            if auto_cert and auto_key:
                ssl_certfile = auto_cert
                ssl_keyfile = auto_key
            else:
                candidate_cert = BASE_DIR / "cert.pem"
                candidate_key = BASE_DIR / "key.pem"
                if candidate_cert.exists() and candidate_key.exists():
                    ssl_certfile = str(candidate_cert)
                    ssl_keyfile = str(candidate_key)
    use_https = bool(enable_https and ssl_certfile and ssl_keyfile)
    proto = "https" if use_https else "http"
    local_url = f"{proto}://127.0.0.1:{port}"
    # Initialiser target_url à la valeur locale par défaut (évite UnboundLocalError en mode desktop)
    target_url = local_url

    if server_mode:
        import atexit
        if _is_termux_env:
            manage_termux_wake_lock(acquire=True)
            atexit.register(manage_termux_wake_lock, False)
        if os.name == "nt":
            ensure_windows_firewall_rule(port)

        lan_ip = os.environ.get("FAB_LAN_IP") or (get_local_ip() if host == "0.0.0.0" else host)
        client_host = lan_ip if host == "0.0.0.0" else host
        target_url = f"{proto}://{client_host}:{port}"
        print(f"  Local  : {local_url}", flush=True)
        print(f"  Mobile : {target_url}", flush=True)
        print_qr_code(target_url)
        show_system_notification("FABOuanes ERP", f"Serveur en ligne sur {target_url}", target_url)
        monitor_network_changes(port)

    launch_url = target_url if server_mode else local_url
    auto_open_browser(launch_url)

    ws_protocol = "auto"
    try:
        import websockets  # noqa: F401
    except ImportError:
        try:
            import wsproto  # noqa: F401
        except ImportError:
            ws_protocol = "none"

    is_termux = "com.termux" in os.environ.get("PREFIX", "") or "com.termux" in sys.prefix or Path("/data/data/com.termux").exists()
    log_level = os.environ.get("FAB_UVICORN_LOG_LEVEL") or "warning"
    limit_concurrency = int(os.environ.get("FAB_UVICORN_CONCURRENCY", "100" if is_termux else "500"))
    timeout_keep_alive = int(os.environ.get("FAB_UVICORN_KEEP_ALIVE", "60"))

    config_kwargs: dict = dict(
        app="app.main:app",
        host=host,
        port=port,
        reload=False,
        log_level=log_level,
        access_log=False,
        use_colors=False,
        ws=ws_protocol,
        limit_concurrency=limit_concurrency,
        timeout_keep_alive=timeout_keep_alive,
        backlog=2048,
        loop="asyncio",
        http="h11",
    )
    if is_termux:
        print("  Mode Termux/Mobile détecté — optimisations mémoire et réactivité actives.", flush=True)
    if use_https:
        config_kwargs["ssl_certfile"] = ssl_certfile
        config_kwargs["ssl_keyfile"] = ssl_keyfile
        print(f"  SSL activé — cert: {ssl_certfile}", flush=True)
    config = uvicorn.Config(**config_kwargs)
    server = uvicorn.Server(config)
    server.run()


def wait_server(port: int, timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not port_free(port):
            return True
        time.sleep(0.2)
    return False


def get_window_icon() -> Path | None:
    if DESKTOP_ICON_PATH.exists():
        return DESKTOP_ICON_PATH
    if FALLBACK_ICON_PATH.exists():
        return FALLBACK_ICON_PATH
    return None


def show_startup_splash(port: int, timeout: float = 45.0) -> bool:
    try:
        import tkinter as tk
    except Exception:
        return wait_server(port, timeout=timeout)

    bg_color = "#0F172A"
    border_color = "#263449"
    fg_title = "#F8FAFC"
    fg_muted = "#94A3B8"
    fg_version = "#64748B"
    track_color = "#1E293B"
    accent_color = "#0A84FF"

    ready = False
    deadline = time.time() + timeout
    root = tk.Tk()
    root.title(APP_NAME)
    root.configure(bg=bg_color)
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.resizable(False, False)

    icon_path = get_window_icon()
    if icon_path is not None and icon_path.exists():
        try:
            root.iconbitmap(default=str(icon_path))
        except Exception:
            pass

    frame = tk.Frame(
        root,
        bg=bg_color,
        highlightbackground=border_color,
        highlightthickness=1,
        padx=38,
        pady=30,
    )
    frame.pack(fill="both", expand=True)

    logo_image = None
    if SPLASH_LOGO_PATH.exists():
        try:
            from PIL import Image, ImageTk

            pil_img = Image.open(str(SPLASH_LOGO_PATH)).convert("RGBA")
            pil_img.thumbnail((82, 82), Image.Resampling.LANCZOS)
            logo_image = ImageTk.PhotoImage(pil_img)
        except Exception:
            try:
                logo_image = tk.PhotoImage(file=str(SPLASH_LOGO_PATH))
                if logo_image.width() > 96:
                    scale = max(1, round(logo_image.width() / 82))
                    logo_image = logo_image.subsample(scale, scale)
            except Exception:
                logo_image = None

    if logo_image is not None:
        logo_label = tk.Label(frame, image=logo_image, bg=bg_color, bd=0)
        logo_label.image = logo_image
        logo_label.pack(pady=(0, 14))

    tk.Label(
        frame,
        text=APP_NAME,
        bg=bg_color,
        fg=fg_title,
        font=("Segoe UI", 21, "bold"),
    ).pack()

    status_var = tk.StringVar(value="Démarrage en cours…")
    tk.Label(
        frame,
        textvariable=status_var,
        bg=bg_color,
        fg=fg_muted,
        font=("Segoe UI", 10),
    ).pack(pady=(4, 18))

    bar_w, bar_h, pill_w = 240, 5, 84
    canvas = tk.Canvas(frame, width=bar_w, height=bar_h, bg=track_color, highlightthickness=0, bd=0)
    canvas.pack()
    pill = canvas.create_rectangle(-pill_w, 0, 0, bar_h, fill=accent_color, outline="")

    tk.Label(
        frame,
        text=f"{APP_VERSION}",
        bg=bg_color,
        fg=fg_version,
        font=("Segoe UI", 8),
    ).pack(pady=(14, 0))

    root.update_idletasks()
    width = max(360, frame.winfo_reqwidth())
    height = max(270, frame.winfo_reqheight())
    screen_width = root.winfo_screenwidth()
    screen_height = root.winfo_screenheight()
    pos_x = int((screen_width - width) / 2)
    pos_y = int((screen_height - height) / 2)
    root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

    # Native Windows 11 rounded corners + dark frame for frameless splash
    if sys.platform == "win32":
        try:
            import ctypes

            hwnd = root.winfo_id()
            dwm = ctypes.windll.dwmapi
            corner_pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
            dark_flag = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_flag), ctypes.sizeof(dark_flag))
        except Exception:
            pass

    step = 0
    try:
        while time.time() < deadline:
            offset = ((step * 14) % (bar_w + pill_w)) - pill_w
            canvas.coords(pill, offset, 0, offset + pill_w, bar_h)
            step += 1
            if step == 18:
                status_var.set("Connexion au serveur local…")
            root.update_idletasks()
            root.update()
            if not port_free(port):
                canvas.coords(pill, 0, 0, bar_w, bar_h)
                root.update_idletasks()
                ready = True
                break
            time.sleep(0.05)
    except Exception:
        ready = not port_free(port)
    finally:
        try:
            root.destroy()
        except Exception:
            pass

    return ready


WINDOW_STATE_FILE = DATA_DIR / "window_state.json"

class DesktopApi:
    def __init__(self, window_ref=None, app_url=""):
        self._window = window_ref
        self._app_url = app_url

    def _on_register_page(self):
        from urllib.parse import urlsplit

        current = urlsplit(self._window.get_current_url())
        origin = urlsplit(self._app_url)
        return (current.scheme, current.netloc) == (origin.scheme, origin.netloc) and current.path == "/bons/registre"

    def open_register_excel(self, token):
        from app.modules.workbooks.desktop import launch_excel

        return self._on_register_page() and launch_excel(token)

    def choose_register_folder(self):
        import webview

        from app.modules.workbooks.folders import remember_folder

        if not self._on_register_page():
            return None
        dialog = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
        selection = self._window.create_file_dialog(dialog, allow_multiple=False)
        if not selection:
            return None
        try:
            return {"token": remember_folder(selection[0])}
        except ValueError:
            return {"error": "Aucun classeur .xlsx dans ce dossier."}
        except OSError:
            return {"error": "Dossier inaccessible. Vérifiez les droits de lecture."}

    def set_window(self, win):
        self._window = win

    def open_data_folder(self):
        try:
            if sys.platform == "win32":
                os.startfile(str(DATA_DIR))
                return True
        except Exception:
            pass
        return False

    def open_backup_folder(self):
        try:
            if sys.platform == "win32":
                os.startfile(str(LOCAL_BACKUP_DIR))
                return True
        except Exception:
            pass
        return False

    def open_logs_folder(self):
        try:
            if sys.platform == "win32":
                os.startfile(str(LOG_DIR))
                return True
        except Exception:
            pass
        return False

    def toggle_fullscreen(self):
        if self._window:
            self._window.toggle_fullscreen()
            return True
        return False

    def minimize(self):
        if self._window:
            self._window.minimize()
            return True
        return False

    def is_maximized(self):
        try:
            if not self._window or self._window.native is None:
                return False
            win = self._window.native
            if sys.platform == "win32":
                from System import Action
                import System.Windows.Forms as WinForms

                state = {"max": False}

                def _read():
                    state["max"] = win.WindowState == WinForms.FormWindowState.Maximized

                if getattr(win, "InvokeRequired", False):
                    win.Invoke(Action(_read))
                else:
                    _read()
                return state["max"]
            return str(win.WindowState) == "Maximized"
        except Exception:
            return False

    def toggle_maximize(self):
        if not self._window:
            return False
        try:
            import time

            now = time.monotonic()
            last = getattr(self, "_last_toggle_ts", 0.0)
            if now - last < 0.15:
                return self.is_maximized()
            self._last_toggle_ts = now

            win = self._window.native
            if sys.platform == "win32" and win is not None:
                from System import Action
                from System.Drawing import Rectangle
                import System.Windows.Forms as WinForms

                result = {"maximized": False}

                def _toggle():
                    screen = WinForms.Screen.FromHandle(win.Handle)
                    wa = screen.WorkingArea
                    sb = screen.Bounds
                    win.MaximizedBounds = Rectangle(wa.X - sb.X, wa.Y - sb.Y, wa.Width, wa.Height)
                    if win.WindowState == WinForms.FormWindowState.Maximized:
                        win.WindowState = WinForms.FormWindowState.Normal
                        result["maximized"] = False
                    else:
                        win.WindowState = WinForms.FormWindowState.Maximized
                        result["maximized"] = True

                if getattr(win, "InvokeRequired", False):
                    win.Invoke(Action(_toggle))
                else:
                    _toggle()
                return result["maximized"]

            if self.is_maximized():
                self._window.restore()
                return False
            self._window.maximize()
            return True
        except Exception:
            return False

    def close_window(self):
        if not self._window:
            return False
        try:
            if sys.platform == "win32" and self._window.native is not None:
                import ctypes
                hwnd = int(self._window.native.Handle.ToInt64())
                if hwnd:
                    ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                    return True
            self._window.destroy()
            return True
        except Exception:
            return False

    def start_drag(self):
        if sys.platform != "win32" or not self._window or self._window.native is None:
            return False
        try:
            import ctypes
            hwnd = int(self._window.native.Handle.ToInt64())
            if hwnd and not self.is_maximized():
                ctypes.windll.user32.ReleaseCapture()
                ctypes.windll.user32.SendMessageW(hwnd, 0x00A1, 2, 0)  # WM_NCLBUTTONDOWN, HTCAPTION
                return True
        except Exception:
            pass
        return False

    def get_app_info(self):
        return {"version": APP_VERSION, "data_dir": str(DATA_DIR), "platform": sys.platform, "frameless": True}


def load_window_state() -> dict:
    if WINDOW_STATE_FILE.exists():
        try:
            data = json.loads(WINDOW_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "width": max(1024, int(data.get("width", 1360))),
                    "height": max(640, int(data.get("height", 860))),
                    "maximized": bool(data.get("maximized", True)),
                }
        except Exception:
            pass
    return {"width": 1360, "height": 860, "maximized": True}


def save_window_state(window) -> None:
    """Persist Windows desktop window dimensions and maximized state cleanly."""
    try:
        ensure_desktop_paths()
        is_max = False
        try:
            if window.native is not None and hasattr(window.native, "WindowState"):
                is_max = str(window.native.WindowState) == "Maximized"
        except Exception:
            is_max = False
        payload = {
            "width": max(1024, int(getattr(window, "width", 1360) or 1360)),
            "height": max(640, int(getattr(window, "height", 860) or 860)),
            "maximized": is_max,
        }
        WINDOW_STATE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


def _apply_windows_dark_titlebar(window, dark: bool = False) -> None:
    """Enable native Windows 10/11 immersive dark titlebar when requested."""
    if sys.platform != "win32" or not dark:
        return
    try:
        import ctypes
        hwnd = int(window.native.Handle.ToInt64()) if window.native is not None else 0
        if hwnd:
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


_ICON_HANDLES: list[int] = []


def _apply_windows_icon(window, icon_path: Path | None) -> None:
    """Override pywebview's hardcoded python.exe icon with FABOuanes.ico on window and taskbar."""
    if sys.platform != "win32" or icon_path is None or not icon_path.exists():
        return
    ico_str = str(icon_path.resolve())
    try:
        win = window.native
        if win is None:
            return
        # 1. WinForms Form.Icon (controls taskbar button + Alt-Tab icon)
        try:
            from System import Action
            from System.Drawing import Icon as NetIcon

            def _set_net_icon():
                try:
                    win.Icon = NetIcon(ico_str)
                except Exception:
                    pass

            if getattr(win, "InvokeRequired", False):
                win.Invoke(Action(_set_net_icon))
            else:
                _set_net_icon()
        except Exception:
            pass

        # 2. Win32 WM_SETICON (ICON_SMALL & ICON_BIG) at exact system DPI metrics
        import ctypes
        hwnd = int(win.Handle.ToInt64())
        if hwnd:
            user32 = ctypes.windll.user32
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            sm_cx = user32.GetSystemMetrics(49) or 16  # SM_CXSMICON
            sm_cy = user32.GetSystemMetrics(50) or 16  # SM_CYSMICON
            lg_cx = user32.GetSystemMetrics(11) or 32  # SM_CXICON
            lg_cy = user32.GetSystemMetrics(12) or 32  # SM_CYICON
            h_small = user32.LoadImageW(None, ico_str, IMAGE_ICON, sm_cx, sm_cy, LR_LOADFROMFILE)
            h_big = user32.LoadImageW(None, ico_str, IMAGE_ICON, lg_cx, lg_cy, LR_LOADFROMFILE)
            if h_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, h_small)
                _ICON_HANDLES.append(h_small)
            if h_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, h_big)
                _ICON_HANDLES.append(h_big)
    except Exception:
        pass


def _apply_frameless_maximized_bounds(window) -> None:
    """Keep the Windows taskbar visible when a frameless WinForms window is maximized."""
    if sys.platform != "win32":
        return
    try:
        win = window.native
        if win is None:
            return
        from System import Action
        from System.Drawing import Rectangle
        import System.Windows.Forms as WinForms

        def _set_bounds():
            try:
                screen = WinForms.Screen.FromHandle(win.Handle)
                wa = screen.WorkingArea
                sb = screen.Bounds
                win.MaximizedBounds = Rectangle(wa.X - sb.X, wa.Y - sb.Y, wa.Width, wa.Height)
                # If created maximized, WinForms applied full monitor bounds before MaximizedBounds existed
                if win.WindowState == WinForms.FormWindowState.Maximized and win.Bounds.Height > wa.Height:
                    win.WindowState = WinForms.FormWindowState.Normal
                    win.WindowState = WinForms.FormWindowState.Maximized
            except Exception:
                pass

        if getattr(win, "InvokeRequired", False):
            win.Invoke(Action(_set_bounds))
        else:
            _set_bounds()
    except Exception:
        pass


def _apply_frameless_window_styles(window) -> None:
    """Restore resize/snap/minimize capability on frameless WinForms windows."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win = window.native
        if win is None:
            return
        hwnd = int(win.Handle.ToInt64())
        if not hwnd:
            return
        GWL_STYLE = -16
        WS_MINIMIZEBOX = 0x00020000
        WS_MAXIMIZEBOX = 0x00010000
        WS_THICKFRAME = 0x00040000
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        new_style = style | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_THICKFRAME
        if new_style != style:
            user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
    except Exception:
        pass


def open_ui(url: str) -> None:
    try:
        import webview

        if "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS" not in os.environ and "--disable-gpu" not in sys.argv:
            os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
                "--enable-gpu-rasterization --enable-zero-copy --ignore-gpu-blocklist "
                "--enable-features=CanvasOopRasterization,UseSkiaRenderer"
            )

        # Autoriser le téléchargement de fichiers dans l'application de bureau
        webview.settings['ALLOW_DOWNLOADS'] = True
        webview.settings['ALLOW_FILE_URLS'] = True

        # Vider le cache HTTP de WebView2 uniquement lors d'une mise à jour ou avec --clear-cache
        clear_webview_http_cache(force=("--clear-cache" in LAUNCH_ARGS))

        api = DesktopApi(app_url=url)
        w_state = load_window_state()
        w_width = w_state.get("width", 1360)
        w_height = w_state.get("height", 860)
        w_maximized = w_state.get("maximized", True)

        window = webview.create_window(
            APP_NAME,
            url,
            width=w_width,
            height=w_height,
            min_size=(1024, 640),
            resizable=True,
            maximized=w_maximized,
            frameless=True,
            easy_drag=False,
            confirm_close=True,
            text_select=True,
            background_color="#0f172a",
            js_api=api
        )
        api.set_window(window)
        window.events.closing += lambda: save_window_state(window)
        icon_path = get_window_icon()
        window.events.shown += lambda: (
            _apply_frameless_maximized_bounds(window),
            _apply_frameless_window_styles(window),
            _apply_windows_icon(window, icon_path),
        )

        def setup_webview_permissions(win):
            import time
            import threading

            def configure():
                try:
                    # Wait for window.native to become available
                    for _ in range(50):
                        if win.native is not None:
                            break
                        time.sleep(0.1)
                    if win.native is None:
                        return

                    # Immediately replace pywebview's hardcoded python.exe icon and clamp maximized bounds
                    _apply_windows_icon(win, icon_path)
                    _apply_frameless_maximized_bounds(win)
                    _apply_frameless_window_styles(win)
                    if w_maximized:
                        try:
                            win.maximize()
                        except Exception:
                            pass

                    # Wait for webview attribute
                    for _ in range(50):
                        if hasattr(win.native, "webview"):
                            break
                        time.sleep(0.1)
                    if not hasattr(win.native, "webview"):
                        return

                    webview_ctrl = win.native.webview

                    def on_init_completed(sender, args):
                        try:
                            core_wv2 = sender.CoreWebView2
                            if core_wv2 is not None:
                                try:
                                    wv_settings = core_wv2.Settings
                                    wv_settings.IsScriptEnabled = True
                                    wv_settings.IsWebMessageEnabled = True
                                    wv_settings.AreDefaultScriptDialogsEnabled = True
                                    wv_settings.IsGeneralAutofillEnabled = True
                                except Exception:
                                    pass

                                def on_permission_requested(s, e):
                                    try:
                                        from urllib.parse import urlparse
                                        origin = urlparse(str(getattr(e, "Uri", "") or ""))
                                        app_origin = urlparse(url)
                                        allowed_hosts = {"127.0.0.1", "localhost", app_origin.hostname}
                                        if origin.hostname in allowed_hosts:
                                            e.State = 1  # CoreWebView2PermissionState.Allow
                                            e.Handled = True
                                    except Exception:
                                        pass
                                core_wv2.PermissionRequested += on_permission_requested
                        except Exception:
                            pass

                    _apply_windows_icon(win, icon_path)
                    webview_ctrl.CoreWebView2InitializationCompleted += on_init_completed
                    if webview_ctrl.CoreWebView2 is not None:
                        on_init_completed(webview_ctrl, None)
                except Exception:
                    pass

            t = threading.Thread(target=configure, daemon=True)
            t.start()

        webview.start(
            setup_webview_permissions,
            window,
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=str(WEBVIEW_STORAGE_DIR),
            icon=str(icon_path) if icon_path is not None else None,
        )
    except Exception:
        webbrowser.open(url)
        print(f"{APP_NAME} demarre sur {url}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


def main() -> None:
    args = LAUNCH_ARGS
    if "--bootstrap-only" in args:
        try:
            reason = "installer_post_install" if "--post-install" in args else "bootstrap_only"
            summary = bootstrap_desktop_install(reason=reason)
            print(f"Bootstrap OK: {summary['database_path']}")
            sys.exit(0)
        except Exception as exc:
            write_bootstrap_log(f"Bootstrap echec: {exc}")
            print(f"Bootstrap failed: {exc}")
            sys.exit(1)

    if args & SERVER_MODE_ARGS:
        host = get_bind_host()
        start_port = int(os.environ.get("FAB_PORT", "5000") or "5000")
        port = find_port(start_port, host)
        os.environ["FAB_HOST"] = host
        os.environ["FAB_PORT"] = str(port)
        lan_ip = get_local_ip() if host == "0.0.0.0" else host
        if host == "0.0.0.0":
            os.environ["FAB_LAN_IP"] = lan_ip
        run_server(host, port)
        return

    bootstrap_desktop_install(reason="desktop_launch")
    host = get_bind_host()
    start_port = int(os.environ.get("FAB_PORT", "5000") or "5000")
    port = find_port(start_port, host)
    os.environ["FAB_HOST"] = host
    os.environ["FAB_PORT"] = str(port)
    os.environ["FAB_NO_BROWSER"] = "1"  # Désactiver le lancement du navigateur externe en mode desktop
    if host == "0.0.0.0":
        os.environ["FAB_LAN_IP"] = get_local_ip()
    else:
        os.environ.pop("FAB_LAN_IP", None)
    thread = threading.Thread(target=run_server, args=(host, port), kwargs={"skip_bootstrap": True}, daemon=True)
    thread.start()

    if not show_startup_splash(port):
        print("Erreur: le serveur n'a pas demarre. Verifie les logs ou requirements.txt.")
        sys.exit(1)

    lan_ip = os.environ.get("FAB_LAN_IP") or (get_local_ip() if host == "0.0.0.0" else host)
    print_server_access(host, port, lan_ip)

    open_ui(f"http://127.0.0.1:{port}")


if __name__ == "__main__":
    main()
