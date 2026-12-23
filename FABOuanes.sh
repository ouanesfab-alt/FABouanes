#!/usr/bin/env bash
# ==============================================================================
# FABOuanes - Installateur autonome Linux (Desktop, Serveur Headless & Termux)
#
# INSTALLATION EN UNE COMMANDE :
#   curl -fsSL https://raw.githubusercontent.com/ouanesfab-alt/FABouanes/main/FABOuanes.sh | bash
#
# OPTIONS :
#   --desktop        Force le mode Bureau (raccourcis .desktop + navigateur)
#   --server         Force le mode Serveur headless (service systemd)
#   --headless       Alias de --server
#   --host <ip>      Adresse d'ecoute (defaut : 127.0.0.1)
#   --port <port>    Port HTTP (defaut : 5000)
#   --no-start       Installe sans demarrer le serveur a la fin
#   -h, --help       Affiche cette aide
# ==============================================================================

set -u
set -o pipefail

# Couleurs ANSI (desactivees si sortie non-TTY)
if [ -t 1 ]; then
    C_CYAN='\033[0;36m'
    C_GREEN='\033[0;32m'
    C_YELLOW='\033[1;33m'
    C_RED='\033[0;31m'
    C_GRAY='\033[0;90m'
    C_BOLD='\033[1m'
    C_RESET='\033[0m'
else
    C_CYAN=''; C_GREEN=''; C_YELLOW=''; C_RED=''; C_GRAY=''; C_BOLD=''; C_RESET=''
fi

log_step() { printf "\n${C_CYAN}>>> %s${C_RESET}\n" "$1"; }
log_ok()   { printf "    ${C_GREEN}[OK]${C_RESET} %s\n" "$1"; }
log_warn() { printf "    ${C_YELLOW}[!]${C_RESET} %s\n" "$1"; }
log_err()  { printf "    ${C_RED}[ERREUR]${C_RESET} %s\n" "$1" >&2; }

REPO_OWNER="ouanesfab-alt"
REPO_NAME="FABouanes"
BRANCH="main"
REPO_URL="https://github.com/${REPO_OWNER}/${REPO_NAME}.git"
ZIP_URL="https://github.com/${REPO_OWNER}/${REPO_NAME}/archive/refs/heads/${BRANCH}.zip"
TERMUX_SCRIPT_URL="https://raw.githubusercontent.com/${REPO_OWNER}/${REPO_NAME}/${BRANCH}/setup_termux.sh"

PG_PORT=5432
PG_DB_NAME="fabouanes"
PG_USER="postgres"

FORCE_MODE=""
CUSTOM_HOST=""
CUSTOM_PORT=""
NO_START=0

while [ $# -gt 0 ]; do
    case "$1" in
        --desktop)
            FORCE_MODE="desktop"
            ;;
        --server|--headless)
            FORCE_MODE="server"
            ;;
        --host)
            shift
            CUSTOM_HOST="${1:-}"
            ;;
        --host=*)
            CUSTOM_HOST="${1#*=}"
            ;;
        --port)
            shift
            CUSTOM_PORT="${1:-}"
            ;;
        --port=*)
            CUSTOM_PORT="${1#*=}"
            ;;
        --no-start)
            NO_START=1
            ;;
        -h|--help)
            cat << 'EOF'
Usage: bash FABOuanes.sh [options]

Options:
  --desktop        Force le mode Bureau (raccourcis .desktop + navigateur)
  --server         Force le mode Serveur headless (service systemd)
  --headless       Alias de --server
  --host <ip>      Adresse d'ecoute (defaut: 127.0.0.1)
  --port <port>    Port HTTP (defaut: 5000)
  --no-start       Installe sans demarrer le serveur
  -h, --help       Affiche cette aide
EOF
            exit 0
            ;;
        *)
            log_warn "Option ignoree : $1"
            ;;
    esac
    shift
done

# ==============================================================================
# 0. Detection automatique de l'environnement (Termux / Linux Desktop / Server)
# ==============================================================================

# 0a. Android / Termux -> delegation transparente vers setup_termux.sh
if [ -n "${TERMUX_VERSION:-}" ] || [ -d "/data/data/com.termux" ]; then
    printf "${C_CYAN}>>> Environnement Android / Termux detecte : delegation vers setup_termux.sh${C_RESET}\n"
    SCRIPT_DIR=""
    if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
        SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
    fi
    if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/setup_termux.sh" ]; then
        exec bash "$SCRIPT_DIR/setup_termux.sh"
    elif command -v curl >/dev/null 2>&1; then
        exec bash <(curl -fsSL "$TERMUX_SCRIPT_URL")
    elif command -v wget >/dev/null 2>&1; then
        exec bash <(wget -qO- "$TERMUX_SCRIPT_URL")
    else
        log_err "curl ou wget introuvable pour lancer setup_termux.sh."
        exit 1
    fi
fi

# 0b. Verification Linux
OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
if [ "$OS_NAME" != "Linux" ]; then
    log_err "OS non supporte par ce script : $OS_NAME (utilisez FABOuanes.bat sur Windows)."
    exit 1
fi

# 0c. Detection mode Desktop vs Serveur headless
detect_mode() {
    if [ -n "$FORCE_MODE" ]; then
        printf '%s' "$FORCE_MODE"
        return 0
    fi
    # Indicateurs directs d'une session graphique active
    if [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
        printf 'desktop'
        return 0
    fi
    if [ "${XDG_SESSION_TYPE:-}" = "x11" ] || [ "${XDG_SESSION_TYPE:-}" = "wayland" ]; then
        printf 'desktop'
        return 0
    fi
    if [ -n "${XDG_CURRENT_DESKTOP:-}" ] || [ -n "${DESKTOP_SESSION:-}" ]; then
        printf 'desktop'
        return 0
    fi
    # Environnements explicitement headless (SSH sans forwarding, conteneur, WSL sans GUI)
    if [ -n "${SSH_CONNECTION:-}" ] || [ -n "${SSH_TTY:-}" ] || [ -f "/.dockerenv" ]; then
        printf 'server'
        return 0
    fi
    # Si un display manager est actif, considerer Desktop
    if command -v systemctl >/dev/null 2>&1; then
        for dm in gdm gdm3 sddm lightdm lxdm display-manager; do
            if systemctl is-active --quiet "$dm" 2>/dev/null; then
                printf 'desktop'
                return 0
            fi
        done
    fi
    printf 'server'
}

APP_MODE="$(detect_mode)"

# Detection sudo / root
IS_ROOT=0
SUDO=""
if [ "$(id -u)" -eq 0 ]; then
    IS_ROOT=1
elif command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
fi

# Emplacements selon le contexte
if [ -n "${FAB_INSTALL_DIR:-}" ]; then
    INSTALL_ROOT="$FAB_INSTALL_DIR"
elif [ "$IS_ROOT" -eq 1 ]; then
    INSTALL_ROOT="/opt/fabouanes"
else
    INSTALL_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/fabouanes"
fi
APP_DIR="${INSTALL_ROOT}/app"
VENV_DIR="${INSTALL_ROOT}/venv"
LOG_DIR="${INSTALL_ROOT}/logs"
if [ "$IS_ROOT" -eq 1 ]; then
    BIN_DIR="/usr/local/bin"
else
    BIN_DIR="$HOME/.local/bin"
fi
ENV_FILE="${APP_DIR}/.env"
FAB_CMD="${BIN_DIR}/fabouanes"

# Detection gestionnaire de paquets Linux
PKG_MGR="unknown"
if command -v apt-get >/dev/null 2>&1; then
    PKG_MGR="apt"
elif command -v dnf >/dev/null 2>&1; then
    PKG_MGR="dnf"
elif command -v yum >/dev/null 2>&1; then
    PKG_MGR="yum"
elif command -v pacman >/dev/null 2>&1; then
    PKG_MGR="pacman"
elif command -v zypper >/dev/null 2>&1; then
    PKG_MGR="zypper"
elif command -v apk >/dev/null 2>&1; then
    PKG_MGR="apk"
fi

DISTRO_NAME="Linux"
if [ -f /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_NAME="${PRETTY_NAME:-${NAME:-Linux}}"
fi

HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    HAS_SYSTEMD=1
fi

run_priv() {
    if [ "$IS_ROOT" -eq 1 ]; then
        "$@"
    elif [ -n "$SUDO" ]; then
        "$SUDO" "$@"
    else
        log_err "Droits administrateur requis pour : $*"
        return 1
    fi
}

pg_exec_sql() {
    local sql="$1"
    if [ "$IS_ROOT" -eq 1 ]; then
        printf '%s\n' "$sql" | su - postgres -s /bin/sh -c "psql -v ON_ERROR_STOP=1 -p ${PG_PORT} -d postgres"
    elif [ -n "$SUDO" ]; then
        printf '%s\n' "$sql" | "$SUDO" -u postgres psql -v ON_ERROR_STOP=1 -p "${PG_PORT}" -d postgres
    else
        return 1
    fi
}

find_python311() {
    local cand ver maj min
    for cand in python3.13 python3.12 python3.11 python3; do
        if command -v "$cand" >/dev/null 2>&1; then
            ver="$("$cand" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null || true)"
            if [[ "$ver" =~ ^([0-9]+)\.([0-9]+)$ ]]; then
                maj="${BASH_REMATCH[1]}"
                min="${BASH_REMATCH[2]}"
                if [ "$maj" -gt 3 ] || { [ "$maj" -eq 3 ] && [ "$min" -ge 11 ]; }; then
                    command -v "$cand"
                    return 0
                fi
            fi
        fi
    done
    return 1
}

get_env_value() {
    local key="$1"
    if [ ! -f "$ENV_FILE" ]; then
        return 0
    fi
    grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | head -n 1 | cut -d= -f2- | tr -d '\r' || true
}

download_file() {
    local url="$1"
    local out="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fSL --retry 2 --connect-timeout 20 -o "$out" "$url"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$out" "$url"
    else
        log_err "curl et wget sont introuvables."
        return 1
    fi
}

random_hex() {
    local bytes="${1:-32}"
    "$PYTHON_BIN" -c "import secrets; print(secrets.token_hex(${bytes}))"
}

random_pin() {
    "$PYTHON_BIN" -c "
import secrets
bad = {'0000','1111','2222','3333','4444','5555','6666','7777','8888','9999','1234','4321','1230','0123','9876','7508'}
while True:
    pin = f'{secrets.randbelow(9000) + 1000:04d}'
    if pin not in bad:
        print(pin)
        break
"
}

random_password() {
    "$PYTHON_BIN" -c "
import secrets, string
alphabet = string.ascii_letters + string.digits
print(''.join(secrets.choice(alphabet) for _ in range(16)))
"
}

url_encode() {
    "$PYTHON_BIN" -c "import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=''))" "$1"
}

url_decode() {
    "$PYTHON_BIN" -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.argv[1]))" "$1"
}

pg_tcp_ok() {
    local pwd="$1"
    PGPASSWORD="$pwd" psql -h 127.0.0.1 -p "$PG_PORT" -U "$PG_USER" -d postgres -tAc "SELECT 1" >/dev/null 2>&1
}

# ==============================================================================
# Banniere
# ==============================================================================
printf "\n${C_CYAN}=============================================================${C_RESET}\n"
printf "${C_BOLD}   FABOUANES - INSTALLATION AUTOMATIQUE LINUX${C_RESET}\n"
printf "${C_CYAN}=============================================================${C_RESET}\n"
printf "${C_GRAY}   Systeme  : %s (%s)${C_RESET}\n" "$DISTRO_NAME" "$PKG_MGR"
printf "${C_GRAY}   Mode     : %s${C_RESET}\n" "$([ "$APP_MODE" = "desktop" ] && echo "Bureau (raccourcis + navigateur)" || echo "Serveur headless (systemd)")"
printf "${C_GRAY}   Systemd  : %s${C_RESET}\n" "$([ "$HAS_SYSTEMD" -eq 1 ] && echo "oui" || echo "non")"
printf "${C_GRAY}   Dossier  : %s${C_RESET}\n" "$APP_DIR"

# ==============================================================================
# 1/8 Paquets systeme (Python 3.11+, venv, Git, curl, PostgreSQL, libpq)
# ==============================================================================
install_system_packages() {
    log_step "1/8 Verification / installation des paquets systeme"

    if [ "$IS_ROOT" -eq 0 ] && [ -z "$SUDO" ]; then
        log_warn "sudo indisponible : verification des outils deja installes uniquement."
        return 0
    fi

    case "$PKG_MGR" in
        apt)
            run_priv env DEBIAN_FRONTEND=noninteractive apt-get update -qq
            run_priv env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
                ca-certificates curl git unzip gcc libpq-dev \
                python3 python3-venv python3-pip \
                postgresql postgresql-client >/dev/null
            if [ "$APP_MODE" = "desktop" ]; then
                run_priv env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xdg-utils >/dev/null 2>&1 || true
            fi
            # Si python3 < 3.11 (ex: Ubuntu 22.04 = 3.10), tenter de trouver/installer 3.11
            if ! find_python311 >/dev/null 2>&1; then
                log_warn "Python 3.11+ absent, tentative d'installation de python3.11..."
                run_priv env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3.11 python3.11-venv >/dev/null 2>&1 || true
            fi
            ;;
        dnf)
            run_priv dnf install -y -q \
                ca-certificates curl git unzip gcc libpq-devel \
                python3 python3-pip \
                postgresql postgresql-server postgresql-contrib >/dev/null
            if [ "$APP_MODE" = "desktop" ]; then
                run_priv dnf install -y -q xdg-utils >/dev/null 2>&1 || true
            fi
            ;;
        yum)
            run_priv yum install -y -q \
                ca-certificates curl git unzip gcc postgresql-devel \
                python3 python3-pip \
                postgresql postgresql-server >/dev/null
            ;;
        pacman)
            run_priv pacman -Sy --noconfirm --needed \
                ca-certificates curl git unzip gcc \
                python python-pip \
                postgresql >/dev/null
            if [ "$APP_MODE" = "desktop" ]; then
                run_priv pacman -S --noconfirm --needed xdg-utils >/dev/null 2>&1 || true
            fi
            ;;
        zypper)
            run_priv zypper --non-interactive install -y \
                ca-certificates curl git unzip gcc postgresql-devel \
                python311 python311-pip \
                postgresql postgresql-server >/dev/null 2>&1 || \
            run_priv zypper --non-interactive install -y \
                ca-certificates curl git unzip gcc postgresql-devel \
                python3 python3-pip \
                postgresql postgresql-server >/dev/null
            ;;
        apk)
            run_priv apk add --no-cache \
                ca-certificates curl git unzip gcc musl-dev libpq-dev \
                python3 py3-pip \
                postgresql postgresql-client >/dev/null
            ;;
        *)
            log_warn "Gestionnaire de paquets non reconnu : assurez-vous d'avoir Python 3.11+, Git, curl et PostgreSQL."
            ;;
    esac

    PYTHON_BIN="$(find_python311 || true)"
    if [ -z "$PYTHON_BIN" ]; then
        log_err "Python 3.11+ introuvable. Installez Python 3.11+ puis relancez FABOuanes.sh."
        exit 1
    fi
    log_ok "Python detecte : $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"
    command -v git >/dev/null 2>&1 && log_ok "Git detecte : $(git --version)"
    command -v psql >/dev/null 2>&1 && log_ok "PostgreSQL client detecte : $(psql --version)"
}

# ==============================================================================
# 2/8 Initialisation et demarrage du service PostgreSQL
# ==============================================================================
ensure_postgres_service() {
    log_step "2/8 Demarrage du service PostgreSQL"

    # Initialisation du cluster si requis (Fedora/RHEL/Arch/Alpine)
    if [ "$PKG_MGR" = "dnf" ] || [ "$PKG_MGR" = "yum" ]; then
        if [ ! -f /var/lib/pgsql/data/PG_VERSION ] && command -v postgresql-setup >/dev/null 2>&1; then
            log_warn "Initialisation du cluster PostgreSQL..."
            run_priv postgresql-setup --initdb >/dev/null 2>&1 || run_priv postgresql-setup initdb >/dev/null 2>&1 || true
        fi
    elif [ "$PKG_MGR" = "pacman" ]; then
        if [ ! -f /var/lib/postgres/data/PG_VERSION ]; then
            log_warn "Initialisation du cluster PostgreSQL..."
            run_priv mkdir -p /var/lib/postgres/data
            run_priv chown postgres:postgres /var/lib/postgres/data
            if [ "$IS_ROOT" -eq 1 ]; then
                su - postgres -s /bin/sh -c "initdb --locale=C.UTF-8 -D /var/lib/postgres/data" >/dev/null
            else
                "$SUDO" -u postgres initdb --locale=C.UTF-8 -D /var/lib/postgres/data >/dev/null
            fi
        fi
    elif [ "$PKG_MGR" = "apk" ]; then
        if [ ! -f /var/lib/postgresql/data/PG_VERSION ] && [ -x /etc/init.d/postgresql ]; then
            run_priv /etc/init.d/postgresql setup >/dev/null 2>&1 || true
        fi
    fi

    # Demarrage
    if [ "$HAS_SYSTEMD" -eq 1 ]; then
        run_priv systemctl enable --now postgresql >/dev/null 2>&1 || run_priv systemctl start postgresql >/dev/null 2>&1 || true
    elif command -v service >/dev/null 2>&1; then
        run_priv service postgresql start >/dev/null 2>&1 || true
    elif command -v rc-service >/dev/null 2>&1; then
        run_priv rc-service postgresql start >/dev/null 2>&1 || true
    fi

    local i
    for i in $(seq 1 20); do
        if command -v pg_isready >/dev/null 2>&1 && pg_isready -h 127.0.0.1 -p "$PG_PORT" >/dev/null 2>&1; then
            log_ok "PostgreSQL pret sur 127.0.0.1:${PG_PORT}."
            return 0
        fi
        sleep 1
    done
    log_warn "PostgreSQL ne repond pas encore sur 127.0.0.1:${PG_PORT}."
}

# ==============================================================================
# 3/8 Telechargement / mise a jour (Git clone, pull, conversion ZIP->Git, fallback ZIP)
# ==============================================================================
download_or_update_app() {
    log_step "3/8 Telechargement / mise a jour de FABOuanes"
    mkdir -p "$INSTALL_ROOT" "$LOG_DIR"

    local env_backup=""
    if [ -f "$ENV_FILE" ]; then
        env_backup="$(cat "$ENV_FILE")"
    fi

    local use_zip=0
    if command -v git >/dev/null 2>&1 && [ -d "$APP_DIR/.git" ]; then
        if (cd "$APP_DIR" && git pull --ff-only); then
            log_ok "Code mis a jour via Git dans $APP_DIR"
        else
            log_warn "git pull ignore (modifications locales conservees)."
        fi
    elif command -v git >/dev/null 2>&1 && [ -f "$APP_DIR/launcher.py" ]; then
        log_warn "Conversion de l'installation ZIP en depot Git..."
        local remote_ref="refs/remotes/origin/${BRANCH}"
        local fetch_spec="+refs/heads/${BRANCH}:${remote_ref}"
        if (
            cd "$APP_DIR" \
            && git init -q \
            && (git remote add origin "$REPO_URL" 2>/dev/null || git remote set-url origin "$REPO_URL") \
            && git fetch --depth 1 origin "$fetch_spec" \
            && git checkout -B "$BRANCH" -f "$remote_ref" -q \
            && (git branch "--set-upstream-to=origin/${BRANCH}" "$BRANCH" >/dev/null 2>&1 || true)
        ); then
            log_ok "Installation ZIP convertie en depot Git (mises a jour rapides activees)."
        else
            rm -rf "$APP_DIR/.git"
            log_warn "Conversion Git impossible, repli sur l'archive ZIP..."
            use_zip=1
        fi
    elif command -v git >/dev/null 2>&1 && [ ! -f "$APP_DIR/launcher.py" ]; then
        rm -rf "$APP_DIR"
        git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
        log_ok "Depot clone dans $APP_DIR"
    else
        use_zip=1
    fi

    if [ "$use_zip" -eq 1 ]; then
        local tmp_dir zip_file extract_dir inner
        tmp_dir="$(mktemp -d)"
        zip_file="${tmp_dir}/fabouanes.zip"
        extract_dir="${tmp_dir}/extract"
        mkdir -p "$extract_dir" "$APP_DIR"
        download_file "$ZIP_URL" "$zip_file"
        if command -v unzip >/dev/null 2>&1; then
            unzip -qo "$zip_file" -d "$extract_dir"
        else
            "$PYTHON_BIN" -m zipfile -e "$zip_file" "$extract_dir"
        fi
        inner="$(find "$extract_dir" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
        if [ -z "$inner" ]; then
            rm -rf "$tmp_dir"
            log_err "Archive GitHub invalide."
            exit 1
        fi
        cp -a "$inner"/. "$APP_DIR"/
        rm -rf "$tmp_dir"
        log_ok "Application installee via archive ZIP dans $APP_DIR"
    fi

    if [ -n "$env_backup" ] && [ ! -f "$ENV_FILE" ]; then
        printf '%s\n' "$env_backup" > "$ENV_FILE"
        chmod 600 "$ENV_FILE"
    fi
}

# ==============================================================================
# 4/8 Environnement virtuel Python et dependances (sans pywebview)
# ==============================================================================
install_python_deps() {
    log_step "4/8 Installation des dependances Python (venv)"

    if [ ! -x "$VENV_DIR/bin/python" ]; then
        "$PYTHON_BIN" -m venv "$VENV_DIR"
        log_ok "Environnement virtuel cree : $VENV_DIR"
    fi

    "$VENV_DIR/bin/python" -m pip install --upgrade pip --quiet

    # Exclure pywebview sur Linux : l'application tourne en mode navigateur / serveur
    local tmp_req
    tmp_req="$(mktemp)"
    grep -viE '^[[:space:]]*pywebview([=<>!~;[:space:]]|$)' "$APP_DIR/requirements.txt" > "$tmp_req"
    if ! "$VENV_DIR/bin/python" -m pip install --prefer-binary -r "$tmp_req"; then
        rm -f "$tmp_req"
        log_err "Echec de l'installation des dependances Python."
        exit 1
    fi
    rm -f "$tmp_req"
    log_ok "Dependances Python installees."
}

# ==============================================================================
# 5/8 Configuration securisee (.env) et base PostgreSQL
# ==============================================================================
ensure_env_and_db() {
    log_step "5/8 Configuration securisee (.env) et base PostgreSQL"

    local db_pwd=""
    ADMIN_CRED=""
    CRED_LABEL="Code PIN"
    BIND_HOST="${CUSTOM_HOST:-127.0.0.1}"
    BIND_PORT="${CUSTOM_PORT:-5000}"

    if [ -f "$ENV_FILE" ]; then
        log_ok "Fichier .env existant conserve."
        local existing_url
        existing_url="$(get_env_value DATABASE_URL)"
        if [[ "$existing_url" =~ ^postgres(ql)?://[^:]+:([^@]+)@ ]]; then
            db_pwd="$(url_decode "${BASH_REMATCH[2]}")"
        fi
        ADMIN_CRED="$(get_env_value DEFAULT_ADMIN_PASSWORD)"
        if [ "$(get_env_value FAB_PASSWORD_MODE)" = "password" ]; then
            CRED_LABEL="Mot de passe"
        fi
        if [ -z "$CUSTOM_HOST" ]; then
            local eh
            eh="$(get_env_value FAB_HOST)"
            [ -n "$eh" ] && BIND_HOST="$eh"
        fi
        if [ -z "$CUSTOM_PORT" ]; then
            local ep
            ep="$(get_env_value FAB_PORT)"
            [ -n "$ep" ] && BIND_PORT="$ep"
        fi
    else
        db_pwd="$(random_hex 16)"
        local secret_key enc_pwd pwd_mode
        secret_key="$(random_hex 32)"
        if [ "$BIND_HOST" = "0.0.0.0" ] || [ "$BIND_HOST" = "::" ]; then
            ADMIN_CRED="$(random_password)"
            pwd_mode="password"
            CRED_LABEL="Mot de passe"
            log_warn "Exposition reseau (--host ${BIND_HOST}) : mot de passe fort genere automatiquement."
        else
            ADMIN_CRED="$(random_pin)"
            pwd_mode="pin"
            CRED_LABEL="Code PIN"
        fi
        enc_pwd="$(url_encode "$db_pwd")"
        cat > "$ENV_FILE" << EOF
FASTAPI_ENV=production
DATABASE_URL=postgresql://${PG_USER}:${enc_pwd}@127.0.0.1:${PG_PORT}/${PG_DB_NAME}
SECRET_KEY=${secret_key}
FAB_HOST=${BIND_HOST}
FAB_PORT=${BIND_PORT}
FAB_HTTPS=0
DEFAULT_ADMIN_USERNAME=admin
DEFAULT_ADMIN_PASSWORD=${ADMIN_CRED}
FAB_PASSWORD_MODE=${pwd_mode}
EOF
        chmod 600 "$ENV_FILE"
        log_ok "Fichier .env cree ($ENV_FILE)."
    fi

    # Configurer mot de passe postgres et creer la base si absente
    if [ -n "$db_pwd" ] && ! pg_tcp_ok "$db_pwd"; then
        if pg_exec_sql "ALTER USER ${PG_USER} WITH PASSWORD '${db_pwd}';" >/dev/null 2>&1; then
            log_ok "Mot de passe PostgreSQL synchronise pour '${PG_USER}'."
        else
            log_warn "Impossible de definir le mot de passe PostgreSQL automatiquement."
        fi
    fi

    if pg_tcp_ok "$db_pwd"; then
        local exists
        exists="$(PGPASSWORD="$db_pwd" psql -h 127.0.0.1 -p "$PG_PORT" -U "$PG_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${PG_DB_NAME}'" 2>/dev/null || true)"
        if [ "$exists" != "1" ]; then
            PGPASSWORD="$db_pwd" createdb -h 127.0.0.1 -p "$PG_PORT" -U "$PG_USER" "$PG_DB_NAME" >/dev/null
            log_ok "Base PostgreSQL '${PG_DB_NAME}' creee."
        else
            log_ok "Base PostgreSQL '${PG_DB_NAME}' prete."
        fi
    elif pg_exec_sql "SELECT 1 FROM pg_database WHERE datname='${PG_DB_NAME}'" 2>/dev/null | grep -q "1"; then
        log_ok "Base PostgreSQL '${PG_DB_NAME}' existante (verifiez pg_hba.conf si la connexion TCP echoue)."
    else
        pg_exec_sql "CREATE DATABASE ${PG_DB_NAME};" >/dev/null 2>&1 || true
        log_warn "Connexion TCP PostgreSQL non validee : verifiez DATABASE_URL dans $ENV_FILE et pg_hba.conf."
    fi
}

# ==============================================================================
# 6/8 Migrations Alembic et bootstrap
# ==============================================================================
init_database() {
    log_step "6/8 Migrations Alembic et initialisation de la base"
    (
        cd "$APP_DIR"
        export PYTHONIOENCODING=utf-8
        export FAB_DESKTOP=0
        if "$VENV_DIR/bin/python" -m alembic upgrade head; then
            log_ok "Migrations Alembic a jour."
        else
            log_warn "Echec partiel Alembic (verifiez PostgreSQL)."
        fi
        if "$VENV_DIR/bin/python" -c "from dotenv import load_dotenv; load_dotenv(); from app.core.database import bootstrap_and_migrate; bootstrap_and_migrate()"; then
            log_ok "Base et compte administrateur initialises."
        else
            log_warn "Bootstrap incomplet (consultez les logs)."
        fi
    )
}

# ==============================================================================
# 7/8 Commande CLI 'fabouanes'
# ==============================================================================
install_cli_command() {
    log_step "7/8 Creation de la commande 'fabouanes'"
    mkdir -p "$BIN_DIR"

    cat > "$FAB_CMD" << EOF
#!/usr/bin/env bash
set -u
INSTALL_ROOT="${INSTALL_ROOT}"
APP_DIR="${APP_DIR}"
VENV_DIR="${VENV_DIR}"
LOG_DIR="${LOG_DIR}"
ENV_FILE="${APP_DIR}/.env"
PID_FILE="\${INSTALL_ROOT}/fabouanes.pid"
LOG_FILE="\${LOG_DIR}/server.log"
SERVICE_NAME="fabouanes"

read_env() {
    grep -E "^\${1}=" "\$ENV_FILE" 2>/dev/null | head -n 1 | cut -d= -f2- | tr -d '\r' || true
}

HOST="\$(read_env FAB_HOST)"; HOST="\${HOST:-127.0.0.1}"
PORT="\$(read_env FAB_PORT)"; PORT="\${PORT:-5000}"
URL="http://127.0.0.1:\${PORT}"
[ "\$HOST" != "127.0.0.1" ] && [ "\$HOST" != "0.0.0.0" ] && URL="http://\${HOST}:\${PORT}"

use_systemd_sys() { command -v systemctl >/dev/null 2>&1 && [ -f "/etc/systemd/system/\${SERVICE_NAME}.service" ]; }
use_systemd_usr() { command -v systemctl >/dev/null 2>&1 && [ -f "\$HOME/.config/systemd/user/\${SERVICE_NAME}.service" ]; }

is_running() {
    if [ -f "\$PID_FILE" ]; then
        local pid
        pid="\$(cat "\$PID_FILE" 2>/dev/null || true)"
        [ -n "\$pid" ] && kill -0 "\$pid" 2>/dev/null && return 0
    fi
    return 1
}

cmd_start() {
    if use_systemd_sys; then
        sudo systemctl start "\$SERVICE_NAME" 2>/dev/null || systemctl start "\$SERVICE_NAME"
    elif use_systemd_usr; then
        systemctl --user start "\$SERVICE_NAME"
    else
        mkdir -p "\$LOG_DIR"
        if is_running; then
            echo "FABOuanes est deja demarre (PID \$(cat "\$PID_FILE"))."
            return 0
        fi
        cd "\$APP_DIR"
        set -a; [ -f "\$ENV_FILE" ] && . "\$ENV_FILE"; set +a
        export FAB_DESKTOP=0 PYTHONUNBUFFERED=1
        nohup "\$VENV_DIR/bin/python" -m uvicorn app.main:app --host "\$HOST" --port "\$PORT" --workers 1 >> "\$LOG_FILE" 2>&1 &
        echo \$! > "\$PID_FILE"
        echo "FABOuanes demarre (\$URL)."
    fi
}

cmd_stop() {
    if use_systemd_sys; then
        sudo systemctl stop "\$SERVICE_NAME" 2>/dev/null || systemctl stop "\$SERVICE_NAME"
    elif use_systemd_usr; then
        systemctl --user stop "\$SERVICE_NAME"
    elif is_running; then
        kill "\$(cat "\$PID_FILE")" 2>/dev/null || true
        rm -f "\$PID_FILE"
        echo "FABOuanes arrete."
    else
        echo "FABOuanes n'est pas en cours d'execution."
    fi
}

cmd_status() {
    if use_systemd_sys; then
        systemctl status "\$SERVICE_NAME" --no-pager
    elif use_systemd_usr; then
        systemctl --user status "\$SERVICE_NAME" --no-pager
    elif is_running; then
        echo "FABOuanes actif (PID \$(cat "\$PID_FILE")) -> \$URL"
    else
        echo "FABOuanes arrete."
        exit 1
    fi
}

cmd_logs() {
    if use_systemd_sys; then
        journalctl -u "\$SERVICE_NAME" -n 80 -f
    elif use_systemd_usr; then
        journalctl --user -u "\$SERVICE_NAME" -n 80 -f
    else
        touch "\$LOG_FILE"
        tail -n 80 -f "\$LOG_FILE"
    fi
}

cmd_open() {
    cmd_start >/dev/null 2>&1 || true
    local i
    for i in \$(seq 1 20); do
        if curl -sf "http://127.0.0.1:\${PORT}/health" >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
    done
    if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "\$URL" >/dev/null 2>&1 &
    else
        echo "Ouvrez \$URL dans votre navigateur."
    fi
}

cmd_update() {
    cd "\$APP_DIR"
    if [ -d ".git" ]; then
        git pull --ff-only
    fi
    "\$VENV_DIR/bin/python" -m alembic upgrade head
    cmd_stop
    cmd_start
}

case "\${1:-open}" in
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_stop; sleep 1; cmd_start ;;
    status)  cmd_status ;;
    logs)    cmd_logs ;;
    open)    cmd_open ;;
    update)  cmd_update ;;
    pin)     echo "Utilisateur: admin | \$(read_env DEFAULT_ADMIN_PASSWORD)" ;;
    *)
        echo "Usage: fabouanes {start|stop|restart|status|logs|open|update|pin}"
        exit 1
        ;;
esac
EOF
    chmod +x "$FAB_CMD"
    log_ok "Commande installee : $FAB_CMD"

    if [ "$IS_ROOT" -eq 0 ] && ! printf '%s' ":$PATH:" | grep -q ":${BIN_DIR}:"; then
        for rc in "$HOME/.bashrc" "$HOME/.profile"; do
            if [ -f "$rc" ] && ! grep -q '\.local/bin' "$rc"; then
                printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc"
            fi
        done
    fi
}

# ==============================================================================
# 8/8 Integration selon le mode detecte (Desktop vs Serveur headless)
# ==============================================================================
setup_integration() {
    log_step "8/8 Configuration du mode '${APP_MODE}'"

    if [ "$APP_MODE" = "desktop" ]; then
        local apps_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
        local icon_path="${APP_DIR}/static/favicon.png"
        [ -f "${APP_DIR}/static/icon-192.png" ] && icon_path="${APP_DIR}/static/icon-192.png"
        mkdir -p "$apps_dir"

        local desktop_entry="${apps_dir}/fabouanes.desktop"
        cat > "$desktop_entry" << EOF
[Desktop Entry]
Type=Application
Name=FABOuanes
Comment=Gestion de production et ventes FABOuanes
Exec=${FAB_CMD} open
Icon=${icon_path}
Terminal=false
Categories=Office;Finance;
StartupNotify=true
EOF
        chmod +x "$desktop_entry"
        log_ok "Raccourci Menu d'applications cree : $desktop_entry"

        local desktop_dir=""
        if command -v xdg-user-dir >/dev/null 2>&1; then
            desktop_dir="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
        fi
        [ -z "$desktop_dir" ] && [ -d "$HOME/Desktop" ] && desktop_dir="$HOME/Desktop"
        [ -z "$desktop_dir" ] && [ -d "$HOME/Bureau" ] && desktop_dir="$HOME/Bureau"

        if [ -n "$desktop_dir" ] && [ -d "$desktop_dir" ]; then
            cp "$desktop_entry" "${desktop_dir}/FABOuanes.desktop"
            chmod +x "${desktop_dir}/FABOuanes.desktop"
            log_ok "Raccourci Bureau cree : ${desktop_dir}/FABOuanes.desktop"
        fi

        if [ "$NO_START" -eq 0 ]; then
            "$FAB_CMD" open || true
        fi
    else
        # Mode Serveur headless : service systemd si disponible
        if [ "$HAS_SYSTEMD" -eq 1 ] && { [ "$IS_ROOT" -eq 1 ] || [ -n "$SUDO" ]; }; then
            local run_user="${SUDO_USER:-$(id -un)}"
            [ "$IS_ROOT" -eq 1 ] && [ -z "${SUDO_USER:-}" ] && run_user="root"
            local unit_file="/etc/systemd/system/fabouanes.service"
            local tmp_unit
            tmp_unit="$(mktemp)"
            cat > "$tmp_unit" << EOF
[Unit]
Description=FABOuanes ERP Server
After=network.target postgresql.service
Wants=postgresql.service

[Service]
Type=simple
User=${run_user}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${ENV_FILE}
Environment=FAB_DESKTOP=0
Environment=PYTHONUNBUFFERED=1
ExecStart=${VENV_DIR}/bin/python -m uvicorn app.main:app --host ${BIND_HOST} --port ${BIND_PORT} --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
            run_priv install -m 644 "$tmp_unit" "$unit_file"
            rm -f "$tmp_unit"
            run_priv systemctl daemon-reload
            run_priv systemctl enable fabouanes.service >/dev/null 2>&1 || true
            if [ "$NO_START" -eq 0 ]; then
                run_priv systemctl restart fabouanes.service
            fi
            log_ok "Service systemd configure et active : fabouanes.service"
        else
            log_warn "systemd indisponible : demarrage via 'fabouanes start' (nohup)."
            if [ "$NO_START" -eq 0 ]; then
                "$FAB_CMD" start
            fi
        fi
    fi

    # Verification rapide /health
    if [ "$NO_START" -eq 0 ] && command -v curl >/dev/null 2>&1; then
        local i ok=0
        for i in $(seq 1 20); do
            if curl -sf "http://127.0.0.1:${BIND_PORT}/health" >/dev/null 2>&1; then
                ok=1
                break
            fi
            sleep 0.5
        done
        if [ "$ok" -eq 1 ]; then
            log_ok "Serveur operationnel sur http://${BIND_HOST}:${BIND_PORT}"
        else
            log_warn "Le serveur met du temps a repondre : verifiez avec 'fabouanes logs'."
        fi
    fi
}

# ==============================================================================
# Execution principale
# ==============================================================================
install_system_packages
ensure_postgres_service
download_or_update_app
install_python_deps
ensure_env_and_db
init_database
install_cli_command
setup_integration

printf "\n${C_GREEN}=============================================================${C_RESET}\n"
printf "${C_GREEN}   INSTALLATION TERMINEE !${C_RESET}\n"
printf "${C_GREEN}=============================================================${C_RESET}\n"
printf "   Mode      : %s\n" "$APP_MODE"
printf "   Dossier   : %s\n" "$APP_DIR"
printf "   URL       : http://%s:%s\n" "$BIND_HOST" "$BIND_PORT"
printf "   Commandes : fabouanes {start|stop|restart|status|logs|open|update|pin}\n"
if [ -n "$ADMIN_CRED" ]; then
    printf "\n   ${C_YELLOW}IDENTIFIANTS INITIAUX :${C_RESET}\n"
    printf "   Utilisateur : admin\n"
    printf "   %-12s: ${C_YELLOW}%s${C_RESET}\n" "$CRED_LABEL" "$ADMIN_CRED"
fi
printf "${C_GREEN}=============================================================${C_RESET}\n\n"
