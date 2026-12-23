#!/data/data/com.termux/files/usr/bin/bash

# ==============================================================================
# Script d'installation & de supervision automatique Termux
# pour FABOuanes (Optimisé ARM64 / Mobile & Résilience Anti-Kill Android)
#
# INSTALLATION EN UNE COMMANDE :
#   curl -fsSL https://raw.githubusercontent.com/ouanesfab-alt/FABouanes/main/setup_termux.sh | bash
#
# OPTIONS :
#   --refresh-scripts  Régénère uniquement ~/start_fab.sh, fab, boot & widgets
#   --skip-upgrade     Ignore 'pkg upgrade' pour accélérer la réinstallation
# ==============================================================================

set -u
set -o pipefail

# Couleurs ANSI
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BOLD='\033[1m'
RESET='\033[0m'

REFRESH_ONLY=0
SKIP_UPGRADE=0
for arg in "$@"; do
    case "$arg" in
        --refresh-scripts) REFRESH_ONLY=1 ;;
        --skip-upgrade)    SKIP_UPGRADE=1 ;;
        -h|--help)
            echo "Usage: bash setup_termux.sh [--refresh-scripts] [--skip-upgrade]"
            exit 0
            ;;
    esac
done

# ─── Garde-fou : environnement Termux ─────────────────────────────────────────
if [ -z "${TERMUX_VERSION:-}" ] && [ ! -d "/data/data/com.termux" ]; then
    echo -e "${RED}❌ Ce script est conçu uniquement pour Android / Termux.${RESET}"
    echo "Installez Termux depuis F-Droid : https://f-droid.org/packages/com.termux/"
    exit 1
fi

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
PG_DATA="$PREFIX/var/lib/postgresql"
PG_CONF="$PG_DATA/postgresql.conf"
APP_DIR="$HOME/FABouanes"
REPO_URL="https://github.com/ouanesfab-alt/FABouanes.git"

# Helper idempotent pour configurer postgresql.conf (profil mobile fiable)
apply_pg_config() {
    if [ ! -f "$PG_CONF" ]; then
        return 0
    fi
    # Écoute locale uniquement (sécurité : la BDD ne doit jamais être exposée au Wi-Fi)
    if grep -Eq "^[[:space:]]*#?[[:space:]]*listen_addresses[[:space:]]*=" "$PG_CONF"; then
        sed -i "s|^[[:space:]]*#\?[[:space:]]*listen_addresses[[:space:]]*=.*|listen_addresses = 'localhost'|" "$PG_CONF" 2>/dev/null || true
    else
        echo "listen_addresses = 'localhost'" >> "$PG_CONF"
    fi

    local opt key
    for opt in \
        "shared_buffers = 32MB" \
        "work_mem = 2MB" \
        "maintenance_work_mem = 16MB" \
        "effective_cache_size = 64MB" \
        "max_connections = 20" \
        "wal_buffers = 1MB" \
        "min_wal_size = 32MB" \
        "max_wal_size = 128MB" \
        "max_parallel_workers = 0" \
        "max_parallel_maintenance_workers = 0" \
        "fsync = on" \
        "synchronous_commit = on"; do
        key=$(printf '%s' "$opt" | cut -d= -f1 | xargs)
        if grep -Eq "^[[:space:]]*${key}[[:space:]]*=" "$PG_CONF" 2>/dev/null; then
            sed -i "s|^[[:space:]]*${key}[[:space:]]*=.*|${opt}|" "$PG_CONF" 2>/dev/null || true
        else
            echo "$opt" >> "$PG_CONF"
        fi
    done
}

wait_for_pg() {
    local max_wait="${1:-20}"
    local i
    for i in $(seq 1 "$max_wait"); do
        if pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    return 1
}

install_service_scripts() {
    echo "⚡ Création du gestionnaire de service 'fab' et des raccourcis Android..."

    cat << 'EOF' > "$HOME/start_fab.sh"
#!/data/data/com.termux/files/usr/bin/bash
set -u

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
APP_DIR="$HOME/FABouanes"
PG_DATA="$PREFIX/var/lib/postgresql"
PG_CONF="$PG_DATA/postgresql.conf"
PG_LOG="$HOME/postgres_server.log"
LOG_FILE="$HOME/fab_server.log"
PID_FILE="$HOME/.fab_uvicorn.pid"
WATCHDOG_PID_FILE="$HOME/.fab_watchdog.pid"
STOP_FLAG="$HOME/.fab_stop_flag"
RESTART_COUNT_FILE="$HOME/.fab_restart_count"
PORT="${FAB_PORT:-}"
if [ -z "$PORT" ] && [ -f "$APP_DIR/.env" ]; then
    PORT="$(grep -E '^FAB_PORT=' "$APP_DIR/.env" 2>/dev/null | head -n 1 | cut -d= -f2- | tr -d '\r' || true)"
fi
PORT="${PORT:-5000}"

# ─── Couleurs ANSI ───────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
RESET='\033[0m'

# ─── Wakelock CPU (anti-veille Android) ──────────────────────────────────────
enable_wakelock() {
    if command -v termux-wake-lock >/dev/null 2>&1; then
        termux-wake-lock >/dev/null 2>&1 || true
    fi
}

disable_wakelock() {
    if command -v termux-wake-unlock >/dev/null 2>&1; then
        termux-wake-unlock >/dev/null 2>&1 || true
    fi
}

# ─── Notification Android persistante ────────────────────────────────────────
update_android_notification() {
    local status="$1"
    local url="$2"
    if command -v termux-notification >/dev/null 2>&1; then
        termux-notification \
            --id "fabouanes_server" \
            --title "FABOuanes ERP ($status)" \
            --content "$url" \
            --ongoing \
            --priority high \
            --button1 "Arrêter" \
            --button1-action "$PREFIX/bin/fab stop" \
            >/dev/null 2>&1 || true
    fi
}

clear_android_notification() {
    if command -v termux-notification-remove >/dev/null 2>&1; then
        termux-notification-remove "fabouanes_server" >/dev/null 2>&1 || true
    fi
}

# ─── Rotation des journaux (> 2 Mo) ──────────────────────────────────────────
rotate_log_file() {
    local target="$1"
    local label="$2"
    if [ -f "$target" ]; then
        local size
        size=$(wc -c < "$target" 2>/dev/null || echo "0")
        if [ "${size:-0}" -gt 2097152 ]; then
            mv -f "$target" "${target}.old" 2>/dev/null || true
            echo -e "${YELLOW}🔄 Journal ${label} archivé (taille > 2 Mo)${RESET}"
        fi
    fi
}

rotate_logs() {
    rotate_log_file "$LOG_FILE" "FAB"
    rotate_log_file "$PG_LOG" "PostgreSQL"
}

# ─── Synchronisation des sauvegardes vers le stockage interne Android ────────
sync_backups_to_sdcard() {
    local source_dir="$HOME/FABOuanes/backups/local"
    local dest_dir="$HOME/storage/shared/Documents/FABouanes_Backups"
    if [ ! -d "$HOME/storage/shared" ]; then
        return 0
    fi
    mkdir -p "$dest_dir" 2>/dev/null || true
    if [ -d "$source_dir" ] && [ -d "$dest_dir" ]; then
        local count=0
        local backup base_name
        for backup in "$source_dir"/*; do
            if [ -f "$backup" ]; then
                base_name=$(basename "$backup")
                if [ ! -f "$dest_dir/$base_name" ]; then
                    cp "$backup" "$dest_dir/" 2>/dev/null && count=$((count + 1)) || true
                fi
            fi
        done
        if [ "$count" -gt 0 ]; then
            echo -e "${GREEN}💾 $count sauvegarde(s) synchronisée(s) vers Documents/FABouanes_Backups/${RESET}"
        fi
    fi
}

# ─── Lecture propre de la config .env ────────────────────────────────────────
get_env_value() {
    local key="$1"
    local env_file="$APP_DIR/.env"
    if [ -f "$env_file" ]; then
        grep -E "^${key}=" "$env_file" | head -n 1 | cut -d= -f2- | tr -d '\r'
    fi
}

ensure_env_file() {
    local env_file="$APP_DIR/.env"
    if [ -f "$env_file" ]; then
        chmod 600 "$env_file" 2>/dev/null || true
        return 0
    fi
    local termux_user secret_token admin_pin
    termux_user=$(whoami 2>/dev/null || echo "postgres")
    secret_token=$(python -c "import secrets; print(secrets.token_hex(32))")
    admin_pin=$(python -c "import secrets; bad={'0000','1111','2222','3333','4444','5555','6666','7777','8888','9999','1234','4321','1230','0123','9876','7508'}; print(next(p for p in (f'{secrets.randbelow(9000)+1000:04d}' for _ in range(100)) if p not in bad))")
    cat << ENVEOF > "$env_file"
FASTAPI_ENV=production
DATABASE_URL=postgresql://${termux_user}@127.0.0.1:5432/fabouanes
SECRET_KEY=${secret_token}
FAB_HOST=0.0.0.0
FAB_PORT=${PORT}
FAB_DESKTOP=0
FAB_HTTPS=0
SESSION_COOKIE_SECURE=0
DEFAULT_ADMIN_USERNAME=admin
DEFAULT_ADMIN_PASSWORD=${admin_pin}
FAB_PASSWORD_MODE=pin
ENVEOF
    chmod 600 "$env_file"
    echo -e "${GREEN}🔑 Nouveau fichier .env créé — Code PIN initial admin : ${BOLD}${admin_pin}${RESET}"
}

# ─── Gestion PostgreSQL locale ───────────────────────────────────────────────
apply_pg_config() {
    if [ ! -f "$PG_CONF" ]; then
        return 0
    fi
    if grep -Eq "^[[:space:]]*#?[[:space:]]*listen_addresses[[:space:]]*=" "$PG_CONF"; then
        sed -i "s|^[[:space:]]*#\?[[:space:]]*listen_addresses[[:space:]]*=.*|listen_addresses = 'localhost'|" "$PG_CONF" 2>/dev/null || true
    else
        echo "listen_addresses = 'localhost'" >> "$PG_CONF"
    fi
    local opt key
    for opt in \
        "shared_buffers = 32MB" \
        "work_mem = 2MB" \
        "maintenance_work_mem = 16MB" \
        "effective_cache_size = 64MB" \
        "max_connections = 20" \
        "wal_buffers = 1MB" \
        "min_wal_size = 32MB" \
        "max_wal_size = 128MB" \
        "max_parallel_workers = 0" \
        "max_parallel_maintenance_workers = 0" \
        "fsync = on" \
        "synchronous_commit = on"; do
        key=$(printf '%s' "$opt" | cut -d= -f1 | xargs)
        if grep -Eq "^[[:space:]]*${key}[[:space:]]*=" "$PG_CONF" 2>/dev/null; then
            sed -i "s|^[[:space:]]*${key}[[:space:]]*=.*|${opt}|" "$PG_CONF" 2>/dev/null || true
        else
            echo "$opt" >> "$PG_CONF"
        fi
    done
}

start_postgres() {
    echo -e "${CYAN}⚡ Vérification du service PostgreSQL...${RESET}"
    if [ ! -f "$PG_DATA/PG_VERSION" ]; then
        mkdir -p "$PG_DATA"
        initdb -D "$PG_DATA" >/dev/null 2>&1 || initdb -D "$PG_DATA"
    fi
    apply_pg_config

    if pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
        echo -e "${GREEN}🟢 PostgreSQL est actif et prêt sur 127.0.0.1:5432.${RESET}"
        createdb fabouanes >/dev/null 2>&1 || true
        return 0
    fi

    if pg_ctl -D "$PG_DATA" status >/dev/null 2>&1; then
        echo -e "${YELLOW}⚡ Redémarrage propre de PostgreSQL...${RESET}"
        pg_ctl -D "$PG_DATA" stop -m fast >/dev/null 2>&1 || true
        sleep 2
    fi

    # Nettoyage des fichiers PID/socket orphelins après arrêt brutal du téléphone
    rm -f "$PG_DATA/postmaster.pid" "$PG_DATA/postmaster.opts"
    rm -f "$PREFIX/tmp/.s.PGSQL."* "/tmp/.s.PGSQL."* "$PREFIX/var/run/postgresql/.s.PGSQL."* 2>/dev/null || true

    echo -e "${CYAN}⚡ Démarrage de PostgreSQL...${RESET}"
    pg_ctl -D "$PG_DATA" \
        -o "-c listen_addresses='localhost' -c port=5432 -c shared_buffers=32MB -c max_connections=20 -c max_parallel_workers=0" \
        -l "$PG_LOG" start >/dev/null 2>&1 || true

    local i ready=0
    for i in $(seq 1 20); do
        if pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
            ready=1
            break
        fi
        sleep 1
    done

    if [ "$ready" = "1" ]; then
        createdb fabouanes >/dev/null 2>&1 || true
        echo -e "${GREEN}🟢 PostgreSQL a démarré avec succès.${RESET}"
        return 0
    fi

    echo -e "${RED}❌ Échec du démarrage de PostgreSQL. Dernières lignes de $PG_LOG :${RESET}"
    tail -n 20 "$PG_LOG" 2>/dev/null || true
    return 1
}

# ─── Détection des IP locales (compatible Termux/BusyBox, sans grep -P) ──────
get_network_ips() {
    local ips=""
    if command -v ip >/dev/null 2>&1; then
        ips=$(ip -4 addr show 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | grep -v '^127\.' | sort -u)
    fi
    if [ -z "$ips" ] && command -v ifconfig >/dev/null 2>&1; then
        ips=$(ifconfig 2>/dev/null | awk '/inet / {print $2}' | sed 's/addr://' | grep -Ev '^127\.' | sort -u)
    fi
    printf '%s\n' "$ips"
}

get_uvicorn_pid() {
    if [ -f "$PID_FILE" ]; then
        local pid
        pid=$(cat "$PID_FILE" 2>/dev/null || echo "")
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            printf '%s' "$pid"
            return 0
        fi
        rm -f "$PID_FILE"
    fi
    pgrep -f "uvicorn app.main:app" 2>/dev/null | head -n 1 || true
}

get_watchdog_pid() {
    if [ -f "$WATCHDOG_PID_FILE" ]; then
        local wpid
        wpid=$(cat "$WATCHDOG_PID_FILE" 2>/dev/null || echo "")
        if [ -n "$wpid" ] && kill -0 "$wpid" 2>/dev/null; then
            printf '%s' "$wpid"
            return 0
        fi
        rm -f "$WATCHDOG_PID_FILE"
    fi
    return 0
}

stop_watchdog_only() {
    touch "$STOP_FLAG"
    local wpid
    wpid=$(get_watchdog_pid)
    if [ -n "$wpid" ] && [ "$wpid" != "$$" ]; then
        kill -TERM "$wpid" >/dev/null 2>&1 || true
        local i
        for i in $(seq 1 6); do
            if ! kill -0 "$wpid" 2>/dev/null; then
                break
            fi
            sleep 0.5
        done
        if kill -0 "$wpid" 2>/dev/null; then
            kill -KILL "$wpid" >/dev/null 2>&1 || true
        fi
    fi
    rm -f "$WATCHDOG_PID_FILE"
}

spawn_uvicorn_once() {
    cd "$APP_DIR" || return 1
    export FAB_BASE_DIR="$APP_DIR"
    export FAB_DATA_DIR="$HOME/FABOuanes"
    export FAB_DESKTOP=0
    export FAB_HOST=0.0.0.0
    export FAB_PORT="$PORT"
    export FAB_HTTPS=0
    export SESSION_COOKIE_SECURE=0
    export FASTAPI_ENV=production

    local cmd=(
        python -m uvicorn app.main:app
        --host 0.0.0.0
        --port "$PORT"
        --workers 1
        --timeout-keep-alive 15
        --ws-ping-interval 25
        --ws-ping-timeout 25
        --limit-concurrency 100
        --no-access-log
        --log-level info
    )
    if command -v setsid >/dev/null 2>&1; then
        setsid nohup "${cmd[@]}" >> "$LOG_FILE" 2>&1 < /dev/null &
    else
        nohup "${cmd[@]}" >> "$LOG_FILE" 2>&1 < /dev/null &
    fi
    local spid=$!
    echo "$spid" > "$PID_FILE"
    printf '%s' "$spid"
}

watchdog_loop() {
    echo "$$" > "$WATCHDOG_PID_FILE"
    rm -f "$STOP_FLAG"
    local restarts=0
    local backoff=2
    local fail_health=0
    local tick=0
    local healthy_since=0
    local server_pid

    trap 'rm -f "$WATCHDOG_PID_FILE"; exit 0' INT TERM

    while [ ! -f "$STOP_FLAG" ]; do
        sleep 5
        [ -f "$STOP_FLAG" ] && break
        tick=$((tick + 1))

        server_pid=$(get_uvicorn_pid)
        if [ -z "$server_pid" ] || ! kill -0 "$server_pid" 2>/dev/null; then
            restarts=$((restarts + 1))
            echo "$restarts" > "$RESTART_COUNT_FILE"
            printf '[%s] [WATCHDOG] Uvicorn arrete (redemarrage #%s dans %ss)...\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$restarts" "$backoff" >> "$LOG_FILE"
            update_android_notification "Redémarrage #$restarts" "${PRIMARY_URL:-http://127.0.0.1:${PORT}}"
            rotate_logs
            enable_wakelock
            if ! pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
                printf '[%s] [WATCHDOG] PostgreSQL inactif, relance...\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG_FILE"
                start_postgres >> "$LOG_FILE" 2>&1 || true
            fi
            sleep "$backoff"
            [ -f "$STOP_FLAG" ] && break
            server_pid=$(spawn_uvicorn_once || echo "")
            if [ -n "$server_pid" ]; then
                printf '[%s] [WATCHDOG] Uvicorn relance (PID %s).\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$server_pid" >> "$LOG_FILE"
                local w
                for w in $(seq 1 30); do
                    [ -f "$STOP_FLAG" ] && break
                    local hc
                    hc=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "000")
                    if [ "$hc" = "200" ] || [ "$hc" = "503" ]; then
                        update_android_notification "En ligne" "${PRIMARY_URL:-http://127.0.0.1:${PORT}}"
                        break
                    fi
                    sleep 1
                done
            fi
            fail_health=0
            healthy_since=0
            if [ "$backoff" -lt 30 ]; then
                backoff=$((backoff * 2))
                [ "$backoff" -gt 30 ] && backoff=30
            fi
            continue
        fi

        # Controle HTTP /health toutes les ~60s (12 x 5s)
        if [ $((tick % 12)) -eq 0 ]; then
            local hc
            hc=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "000")
            if [ "$hc" = "200" ] || [ "$hc" = "503" ]; then
                fail_health=0
                healthy_since=$((healthy_since + 60))
                if [ "$healthy_since" -ge 120 ]; then
                    backoff=2
                fi
                # Securite : si PostgreSQL est tombe entre-temps, le relancer
                if ! pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
                    printf '[%s] [WATCHDOG] PostgreSQL arrete, relance...\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG_FILE"
                    start_postgres >> "$LOG_FILE" 2>&1 || true
                fi
            else
                fail_health=$((fail_health + 1))
                printf '[%s] [WATCHDOG] Echec /health (%s/3, HTTP=%s)\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$fail_health" "$hc" >> "$LOG_FILE"
                if [ "$fail_health" -ge 3 ]; then
                    printf '[%s] [WATCHDOG] Serveur HTTP fige -> redemarrage force.\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG_FILE"
                    stop_uvicorn_only
                    fail_health=0
                    healthy_since=0
                fi
            fi
        fi
    done
    rm -f "$WATCHDOG_PID_FILE"
}

stop_uvicorn_only() {
    local pid
    pid=$(get_uvicorn_pid)
    if [ -n "$pid" ]; then
        kill -TERM "$pid" >/dev/null 2>&1 || true
        local i
        for i in $(seq 1 10); do
            if ! kill -0 "$pid" 2>/dev/null; then
                break
            fi
            sleep 0.5
        done
        if kill -0 "$pid" 2>/dev/null; then
            kill -KILL "$pid" >/dev/null 2>&1 || true
        fi
    fi
    rm -f "$PID_FILE"
    if command -v fuser >/dev/null 2>&1; then
        fuser -k "${PORT}/tcp" >/dev/null 2>&1 || true
    fi
    pkill -f "uvicorn app.main:app" 2>/dev/null || true
}

print_access_urls() {
    local show_qr="${1:-0}"
    local net_ips primary_url="http://127.0.0.1:${PORT}"
    net_ips=$(get_network_ips)

    echo -e "  ► Local          : ${BOLD}http://127.0.0.1:${PORT}${RESET}"
    local net_ip
    for net_ip in $net_ips; do
        [ -z "$net_ip" ] && continue
        if [ "$net_ip" = "192.168.43.1" ]; then
            echo -e "  ► ${CYAN}Hotspot Mobile : ${BOLD}http://${net_ip}:${PORT}${RESET}"
        else
            echo -e "  ► Wi-Fi Réseau   : ${BOLD}http://${net_ip}:${PORT}${RESET}"
        fi
        primary_url="http://${net_ip}:${PORT}"
        if [ "$show_qr" = "1" ] && command -v qrencode >/dev/null 2>&1; then
            echo -e "\n${CYAN}📱 QR Code pour http://${net_ip}:${PORT} :${RESET}"
            qrencode -t ANSI256 "http://${net_ip}:${PORT}" 2>/dev/null || qrencode -t UTF8 "http://${net_ip}:${PORT}" 2>/dev/null || true
        fi
    done
    PRIMARY_URL="$primary_url"
}

run_start() {
    local detach="${1:-0}"
    if [ ! -d "$APP_DIR" ]; then
        echo -e "${RED}❌ Dossier introuvable : $APP_DIR${RESET}"
        exit 1
    fi

    stop_watchdog_only
    stop_uvicorn_only
    rm -f "$STOP_FLAG"
    echo "0" > "$RESTART_COUNT_FILE"
    sleep 1

    enable_wakelock
    if ! start_postgres; then
        disable_wakelock
        exit 1
    fi
    rotate_logs
    cd "$APP_DIR" || exit 1
    sync_backups_to_sdcard
    ensure_env_file

    echo -e "${CYAN}Démarrage de FABOuanes (avec supervision auto-relance)...${RESET}"

    local server_pid
    server_pid=$(spawn_uvicorn_once)
    if [ -z "$server_pid" ]; then
        echo -e "${RED}❌ ERREUR : impossible de lancer uvicorn.${RESET}"
        disable_wakelock
        exit 1
    fi

    local i ready=0 http_code="000"
    for i in $(seq 1 60); do
        if ! kill -0 "$server_pid" 2>/dev/null; then
            echo ""
            echo -e "${RED}❌ ERREUR : uvicorn s'est arrêté pendant le démarrage !${RESET}"
            tail -n 25 "$LOG_FILE" 2>/dev/null || true
            rm -f "$PID_FILE"
            clear_android_notification
            disable_wakelock
            exit 1
        fi
        http_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "000")
        if [ "$http_code" = "200" ] || [ "$http_code" = "503" ]; then
            ready=1
            break
        fi
        sleep 1
    done

    if [ "$ready" = "1" ]; then
        echo -e "${BOLD}${GREEN}✅ FABOuanes en ligne (PID: $server_pid)${RESET}"
        print_access_urls 1
        # Afficher le PIN initial tant que l'admin ne s'est pas encore connecte
        if [ -f "$HOME/FABOuanes/first_admin_password.txt" ]; then
            echo ""
            echo -e "${BOLD}${YELLOW}==============================================${RESET}"
            echo -e "${BOLD}${YELLOW}  PIN ADMINISTRATEUR INITIAL${RESET}"
            sed 's/^/  /' "$HOME/FABOuanes/first_admin_password.txt"
            echo -e "${BOLD}${YELLOW}==============================================${RESET}"
        elif [ -f "$APP_DIR/.env" ]; then
            local _init_u _init_p _never_logged
            _init_u=$(get_env_value DEFAULT_ADMIN_USERNAME)
            _init_p=$(get_env_value DEFAULT_ADMIN_PASSWORD)
            if [ -n "$_init_p" ]; then
                _never_logged=$(cd "$APP_DIR" && python -c "
import os
from dotenv import load_dotenv
from werkzeug.security import check_password_hash
from sqlalchemy import text
load_dotenv('.env')
from app.core.database import get_database_engine
eng = get_database_engine(os.environ['DATABASE_URL'])
with eng.connect() as c:
    r = c.execute(text('SELECT last_login_at, password_hash FROM users WHERE lower(username)=lower(:u) LIMIT 1'), {'u': os.getenv('DEFAULT_ADMIN_USERNAME','admin')}).mappings().first()
    print('1' if (r and r['last_login_at'] is None and check_password_hash(r['password_hash'], os.getenv('DEFAULT_ADMIN_PASSWORD','').strip())) else '0')
" 2>/dev/null || echo "0")
                if [ "$_never_logged" = "1" ]; then
                    echo ""
                    echo -e "${BOLD}${YELLOW}==============================================${RESET}"
                    echo -e "${BOLD}${YELLOW}  PREMIER LANCEMENT - COMPTE ADMIN INITIAL${RESET}"
                    echo -e "  Utilisateur : ${BOLD}${_init_u:-admin}${RESET}"
                    echo -e "  Code PIN    : ${BOLD}${_init_p}${RESET}"
                    echo -e "${BOLD}${YELLOW}==============================================${RESET}"
                fi
            fi
        fi
        echo -e "  ${CYAN}Commandes : fab status | fab logs | fab pin | fab stop${RESET}"
        update_android_notification "En ligne" "${PRIMARY_URL:-http://127.0.0.1:${PORT}}"
    else
        echo -e "${RED}❌ TIMEOUT : le serveur n'a pas répondu en 60s (dernier HTTP: $http_code).${RESET}"
        tail -n 30 "$LOG_FILE" 2>/dev/null || true
    fi

    if [ "$detach" = "1" ]; then
        if command -v setsid >/dev/null 2>&1; then
            setsid nohup "$HOME/start_fab.sh" _watchdog </dev/null >> "$LOG_FILE" 2>&1 &
        else
            nohup "$HOME/start_fab.sh" _watchdog </dev/null >> "$LOG_FILE" 2>&1 &
        fi
        local wpid=$!
        echo "$wpid" > "$WATCHDOG_PID_FILE"
        echo -e "${GREEN}📡 Mode arrière-plan actif avec auto-relance (Watchdog PID: $wpid).${RESET}"
        echo -e "   Utilisez ${BOLD}fab logs${RESET} pour suivre les journaux ou ${BOLD}fab stop${RESET} pour arrêter."
        exit 0
    fi

    # Premier plan : arrêt propre sur Ctrl+C ou SIGTERM + auto-relance en cas de crash HTTP
    trap 'echo -e "\n${YELLOW}🛑 Arrêt demandé...${RESET}"; touch "$STOP_FLAG"; stop_uvicorn_only; rm -f "$WATCHDOG_PID_FILE"; clear_android_notification; disable_wakelock; exit 0' INT TERM
    echo -e "${GREEN}🛡️ Supervision active : redémarrage automatique si HTTP s'arrête.${RESET}"
    watchdog_loop
    clear_android_notification
}

run_status() {
    echo -e "${BOLD}${CYAN}==================================================${RESET}"
    echo -e "${BOLD}${CYAN}📊 STATUT DU SERVEUR FABOUANES${RESET}"
    echo -e "${BOLD}${CYAN}==================================================${RESET}"

    local uvi_pid w_pid r_count
    uvi_pid=$(get_uvicorn_pid)
    w_pid=$(get_watchdog_pid)
    r_count=$(cat "$RESTART_COUNT_FILE" 2>/dev/null || echo "0")
    if [ -n "$uvi_pid" ]; then
        echo -e "  • Processus Uvicorn : ${GREEN}🟢 ACTIF (PID: $uvi_pid)${RESET}"
    else
        echo -e "  • Processus Uvicorn : ${RED}🔴 ARRÊTÉ${RESET}"
    fi
    if [ -n "$w_pid" ]; then
        echo -e "  • Watchdog auto-up  : ${GREEN}🟢 ACTIF (PID: $w_pid, relances: $r_count)${RESET}"
    else
        echo -e "  • Watchdog auto-up  : ${YELLOW}⚪ ARRÊTÉ${RESET}"
    fi

    if pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
        echo -e "  • PostgreSQL        : ${GREEN}🟢 ACTIF (127.0.0.1:5432)${RESET}"
    else
        echo -e "  • PostgreSQL        : ${RED}🔴 ARRÊTÉ${RESET}"
    fi

    local http_code
    http_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "000")
    if [ "$http_code" = "200" ]; then
        echo -e "  • Endpoint /health  : ${GREEN}🟢 RÉPOND (HTTP 200 OK)${RESET}"
    else
        echo -e "  • Endpoint /health  : ${RED}🔴 INDISPONIBLE (HTTP: $http_code)${RESET}"
    fi

    local disk_free
    disk_free=$(df -h "$HOME" 2>/dev/null | awk 'NR==2 {print $4 " libre / " $2}')
    [ -n "$disk_free" ] && echo -e "  • Stockage libre    : ${CYAN}${disk_free}${RESET}"

    echo ""
    print_access_urls 0
    echo -e "${BOLD}${CYAN}==================================================${RESET}"
}

run_doctor() {
    echo -e "${BOLD}${CYAN}==================================================${RESET}"
    echo -e "${BOLD}${CYAN}🩺 DIAGNOSTIC COMPLET TERMUX — FABOUANES${RESET}"
    echo -e "${BOLD}${CYAN}==================================================${RESET}"
    echo -e "  • Python            : $(python --version 2>&1)"
    echo -e "  • Dossier app       : $([ -d "$APP_DIR" ] && echo "${GREEN}OK ($APP_DIR)${RESET}" || echo "${RED}MANQUANT${RESET}")"
    if [ -f "$APP_DIR/.env" ]; then
        local perm
        perm=$(stat -c '%a' "$APP_DIR/.env" 2>/dev/null || echo "?")
        echo -e "  • Fichier .env      : ${GREEN}OK${RESET} (permissions: $perm)"
    else
        echo -e "  • Fichier .env      : ${RED}MANQUANT${RESET}"
    fi
    if pg_isready -h 127.0.0.1 -p 5432 -d fabouanes >/dev/null 2>&1; then
        echo -e "  • Base PostgreSQL   : ${GREEN}OK (TCP 127.0.0.1:5432)${RESET}"
    else
        echo -e "  • Base PostgreSQL   : ${RED}INJOIGNABLE${RESET}"
    fi
    echo -e "  • Termux:API        : $(command -v termux-notification >/dev/null 2>&1 && echo "${GREEN}Installé${RESET}" || echo "${YELLOW}Non installé (optionnel)${RESET}")"
    echo -e "  • WakeLock          : $(command -v termux-wake-lock >/dev/null 2>&1 && echo "${GREEN}Disponible${RESET}" || echo "${YELLOW}Indisponible${RESET}")"
    echo -e "  • QR Code (qrencode): $(command -v qrencode >/dev/null 2>&1 && echo "${GREEN}Disponible${RESET}" || echo "${YELLOW}Non installé${RESET}")"
    echo -e "  • Stockage partagé  : $([ -d "$HOME/storage/shared" ] && echo "${GREEN}Autorisé${RESET}" || echo "${YELLOW}Lancez termux-setup-storage${RESET}")"
    local disk_free
    disk_free=$(df -h "$HOME" 2>/dev/null | awk 'NR==2 {print $4 " libre / " $2}')
    [ -n "$disk_free" ] && echo -e "  • Espace disque     : $disk_free"
    echo ""
    if [ -f "$APP_DIR/scripts/check_termux_requirements.py" ]; then
        (cd "$APP_DIR" && python scripts/check_termux_requirements.py) || true
    fi
    echo -e "${BOLD}${CYAN}==================================================${RESET}"
}

case "${1:-start}" in
    _watchdog)
        watchdog_loop
        ;;
    stop)
        echo -e "${YELLOW}🛑 Arrêt des services FABOuanes...${RESET}"
        stop_watchdog_only
        stop_uvicorn_only
        pg_ctl -D "$PG_DATA" stop -m fast >/dev/null 2>&1 || true
        disable_wakelock
        clear_android_notification
        sync_backups_to_sdcard
        echo -e "${GREEN}✅ Serveur et base de données arrêtés proprement.${RESET}"
        ;;
    restart)
        echo -e "${CYAN}🔄 Redémarrage de FABOuanes...${RESET}"
        stop_watchdog_only
        stop_uvicorn_only
        sleep 1
        run_start 1
        ;;
    daemon|-d|--daemon)
        run_start 1
        ;;
    start)
        if [ "${2:-}" = "-d" ] || [ "${2:-}" = "--daemon" ]; then
            run_start 1
        else
            run_start 0
        fi
        ;;
    status)
        run_status
        ;;
    doctor)
        run_doctor
        ;;
    pin)
        if [ -f "$APP_DIR/.env" ]; then
            echo -e "  • Utilisateur (.env) : ${BOLD}$(get_env_value DEFAULT_ADMIN_USERNAME)${RESET}"
            echo -e "  • PIN (.env)         : ${BOLD}$(get_env_value DEFAULT_ADMIN_PASSWORD)${RESET}"
        else
            echo -e "${RED}❌ Fichier .env introuvable dans $APP_DIR${RESET}"
        fi
        for pin_file in "$HOME/FABOuanes/first_admin_password.txt" "$APP_DIR/FABOuanes/first_admin_password.txt"; do
            if [ -f "$pin_file" ]; then
                echo -e "  • Fichier PIN trouvé : ${CYAN}${pin_file}${RESET}"
                sed 's/^/      /' "$pin_file"
            fi
        done
        if [ -d "$APP_DIR" ] && [ -f "$APP_DIR/.env" ]; then
            (
                cd "$APP_DIR" || exit 0
                python -c "
import os
from dotenv import load_dotenv
from werkzeug.security import check_password_hash
from sqlalchemy import text
load_dotenv('.env')
pin = os.getenv('DEFAULT_ADMIN_PASSWORD', '').strip()
user_name = os.getenv('DEFAULT_ADMIN_USERNAME', 'admin').strip() or 'admin'
from app.core.database import get_database_engine
eng = get_database_engine(os.environ['DATABASE_URL'])
with eng.connect() as c:
    row = c.execute(text('SELECT password_hash, locked_until FROM users WHERE lower(username)=lower(:u) LIMIT 1'), {'u': user_name}).mappings().first()
    if not row:
        print('  • Base PostgreSQL    : compte introuvable (lancez fab une fois).')
    elif check_password_hash(row['password_hash'], pin):
        print('  • Base PostgreSQL    : OK (le PIN .env correspond)')
    else:
        print('  • Base PostgreSQL    : DÉSYNCHRONISÉ — lancez: fab reset-pin')
    if row and row['locked_until']:
        print('  • Compte verrouillé  : ' + str(row['locked_until']) + ' (lancez: fab reset-pin)')
" 2>/dev/null || true
            )
        fi
        ;;
    reset-pin)
        if [ ! -f "$APP_DIR/.env" ]; then
            echo -e "${RED}❌ Fichier .env introuvable dans $APP_DIR${RESET}"
            exit 1
        fi
        start_postgres || exit 1
        (
            cd "$APP_DIR" || exit 1
            python -c "
import os
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash
from sqlalchemy import text
load_dotenv('.env')
pin = os.getenv('DEFAULT_ADMIN_PASSWORD', '').strip()
user_name = os.getenv('DEFAULT_ADMIN_USERNAME', 'admin').strip() or 'admin'
if not pin:
    raise SystemExit('DEFAULT_ADMIN_PASSWORD vide dans .env')
from app.core.database import get_database_engine
eng = get_database_engine(os.environ['DATABASE_URL'])
with eng.begin() as c:
    res = c.execute(
        text('UPDATE users SET password_hash=:h, failed_login_count=0, locked_until=NULL WHERE lower(username)=lower(:u)'),
        {'h': generate_password_hash(pin), 'u': user_name},
    )
    if res.rowcount:
        print(f'✅ PIN synchronisé et compte déverrouillé : {user_name} / {pin}')
    else:
        print(f'❌ Utilisateur {user_name!r} introuvable dans la base.')
"
        )
        ;;
    logs)
        if [ "${2:-}" = "pg" ]; then
            echo -e "${CYAN}📜 Journaux PostgreSQL en direct (Ctrl+C pour quitter)...${RESET}"
            tail -n 50 -f "$PG_LOG" 2>/dev/null || echo "Aucun journal PostgreSQL disponible."
        else
            echo -e "${CYAN}📜 Journaux FABOuanes en direct (Ctrl+C pour quitter)...${RESET}"
            tail -n 50 -f "$LOG_FILE" 2>/dev/null || echo "Aucun journal disponible pour l'instant."
        fi
        ;;
    battery)
        echo -e "${BOLD}${CYAN}==================================================${RESET}"
        echo -e "${BOLD}${CYAN}🔋 GUIDE ANTI-VEILLE ANDROID (Wakelock & Batterie)${RESET}"
        echo -e "${BOLD}${CYAN}==================================================${RESET}"
        echo -e "1. Paramètres > Applications > Termux > Batterie"
        echo -e "   -> Sélectionner : ${GREEN}Non restreinte${RESET}"
        echo -e "2. Paramètres > Applications > Termux"
        echo -e "   -> Autoriser l'activité en arrière-plan"
        echo -e "3. Xiaomi (MIUI/HyperOS) : activer 'Démarrage automatique'"
        echo -e "4. Samsung (OneUI)       : ajouter à 'Applis jamais en veille'"
        echo -e "5. Oppo / Realme         : autoriser l'exécution en arrière-plan"
        echo -e "6. Android 12/13/14+ (Phantom Process Killer) :"
        echo -e "   -> Options développeur > 'Désactiver les restrictions des processus enfants'"
        echo -e "   -> ou via ADB depuis PC :"
        echo -e "      adb shell \"/system/bin/device_config put activity_manager max_phantom_processes 2147483647\""
        echo -e "7. Guide par marque      : https://dontkillmyapp.com"
        echo -e "${BOLD}${CYAN}==================================================${RESET}"
        ;;
    backup-sync)
        echo -e "${CYAN}💾 Synchronisation des sauvegardes vers Android...${RESET}"
        sync_backups_to_sdcard
        echo -e "${GREEN}✅ Synchronisation terminée.${RESET}"
        ;;
    update)
        echo -e "${YELLOW}🔄 Mise à jour de FABOuanes depuis GitHub...${RESET}"
        was_running=0
        [ -n "$(get_uvicorn_pid)" ] && was_running=1
        cd "$APP_DIR" || exit 1
        if ! git pull --ff-only; then
            echo -e "${RED}❌ 'git pull --ff-only' a échoué (modifications locales ?).${RESET}"
            exit 1
        fi
        CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}" MAKEFLAGS="${MAKEFLAGS:--j2}" \
            pip install --no-cache-dir --find-links=wheels --prefer-binary -r requirements-termux.txt || {
                echo -e "${RED}❌ Échec de l'installation des dépendances Termux.${RESET}"
                exit 1
            }
        start_postgres || true
        FAB_DESKTOP=0 FAB_HTTPS=0 SESSION_COOKIE_SECURE=0 python -m alembic upgrade head || {
            echo -e "${YELLOW}⚠️ Vérification Alembic à contrôler (vérifiez fab doctor).${RESET}"
        }
        # Régénérer les scripts SANS relancer pkg upgrade ni boucle infinie
        bash "$APP_DIR/setup_termux.sh" --refresh-scripts
        if [ "$was_running" = "1" ]; then
            echo -e "${CYAN}🔄 Redémarrage du serveur mis à jour...${RESET}"
            exec "$HOME/start_fab.sh" restart
        fi
        echo -e "${GREEN}✅ Mise à jour terminée ! Lancez 'fab' pour démarrer.${RESET}"
        ;;
    *)
        echo "Usage: fab {start [-d]|daemon|stop|restart|status|doctor|logs [pg]|pin|backup-sync|battery|update}"
        exit 1
        ;;
esac
EOF

    chmod +x "$HOME/start_fab.sh"

    # Raccourci global 'fab'
    cat << 'EOF' > "$PREFIX/bin/fab"
#!/data/data/com.termux/files/usr/bin/bash
exec "$HOME/start_fab.sh" "$@"
EOF
    chmod +x "$PREFIX/bin/fab"

    # Démarrage automatique Termux:Boot (sans double redirection de log)
    mkdir -p "$HOME/.termux/boot"
    cat << 'EOF' > "$HOME/.termux/boot/start_fab_boot.sh"
#!/data/data/com.termux/files/usr/bin/bash
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock >/dev/null 2>&1 || true
sleep 10
"$HOME/start_fab.sh" daemon >/dev/null 2>&1 &
EOF
    chmod +x "$HOME/.termux/boot/start_fab_boot.sh"

    # Raccourcis 1-clic Termux:Widget
    local shortcuts_dir="$HOME/.shortcuts"
    mkdir -p "$shortcuts_dir"

    cat << 'EOF' > "$shortcuts_dir/Demarrer_FAB.sh"
#!/data/data/com.termux/files/usr/bin/bash
"$HOME/start_fab.sh" daemon
EOF

    cat << 'EOF' > "$shortcuts_dir/Arreter_FAB.sh"
#!/data/data/com.termux/files/usr/bin/bash
"$HOME/start_fab.sh" stop
EOF

    cat << 'EOF' > "$shortcuts_dir/Redemarrer_FAB.sh"
#!/data/data/com.termux/files/usr/bin/bash
"$HOME/start_fab.sh" restart
EOF

    cat << 'EOF' > "$shortcuts_dir/Statut_FAB.sh"
#!/data/data/com.termux/files/usr/bin/bash
"$HOME/start_fab.sh" status
echo ""
read -r -p "Appuyez sur Entrée pour fermer..."
EOF

    cat << 'EOF' > "$shortcuts_dir/Diagnostic_FAB.sh"
#!/data/data/com.termux/files/usr/bin/bash
"$HOME/start_fab.sh" doctor
echo ""
read -r -p "Appuyez sur Entrée pour fermer..."
EOF

    cat << 'EOF' > "$shortcuts_dir/Sauvegarde_Android.sh"
#!/data/data/com.termux/files/usr/bin/bash
"$HOME/start_fab.sh" backup-sync
echo ""
read -r -p "Appuyez sur Entrée pour fermer..."
EOF

    chmod +x "$shortcuts_dir"/*.sh 2>/dev/null || true
}

if [ "$REFRESH_ONLY" = "1" ]; then
    install_service_scripts
    echo -e "${GREEN}✅ Scripts et raccourcis Termux régénérés.${RESET}"
    exit 0
fi

echo -e "${BOLD}${CYAN}================================================================${RESET}"
echo -e "${BOLD}${CYAN}🚀 INSTALLATION DU SERVEUR MOBILE FABOUANES SUR ANDROID/TERMUX ${RESET}"
echo -e "${BOLD}${CYAN}================================================================${RESET}"

echo "📱 1. Autorisations stockage partagé Android..."
if command -v termux-setup-storage >/dev/null 2>&1; then
    termux-setup-storage || true
fi

echo "🔄 2. Mise à jour des paquets Termux..."
pkg update -y || pkg update -y --fix-missing || true
if [ "$SKIP_UPGRADE" = "0" ]; then
    pkg upgrade -y || true
fi

echo "📦 3. Installation des dépendances système (Python, PostgreSQL, toolchain ARM, outils)..."
pkg install -y \
    git python postgresql \
    make clang rust binutils pkg-config openssl libffi \
    libjpeg-turbo libpng zlib freetype \
    python-cryptography \
    curl psmisc procps iproute2 net-tools libqrencode \
    termux-api termux-tools || {
        echo -e "${RED}❌ Erreur lors de l'installation des paquets système via pkg.${RESET}"
        exit 1
    }

echo "🗄️ 4. Configuration et optimisation mémoire de PostgreSQL pour mobile..."
mkdir -p "$PG_DATA"
if [ ! -f "$PG_DATA/PG_VERSION" ]; then
    initdb -D "$PG_DATA" || {
        echo -e "${RED}❌ Échec de initdb sur $PG_DATA.${RESET}"
        exit 1
    }
fi

apply_pg_config

rm -f "$PG_DATA/postmaster.pid" "$PG_DATA/postmaster.opts"
if ! pg_isready -h 127.0.0.1 -p 5432 -d postgres >/dev/null 2>&1; then
    pg_ctl -D "$PG_DATA" -l "$HOME/postgres_server.log" start || true
fi

if ! wait_for_pg 20; then
    echo -e "${RED}❌ PostgreSQL n'a pas démarré dans le délai imparti (20s).${RESET}"
    tail -n 20 "$HOME/postgres_server.log" 2>/dev/null || true
    exit 1
fi
createdb fabouanes >/dev/null 2>&1 || true

echo "📂 5. Récupération du dépôt FABOuanes..."
if [ -d "$APP_DIR/.git" ]; then
    echo "Mise à jour du code local dans $APP_DIR..."
    cd "$APP_DIR" || exit 1
    git pull --ff-only || echo -e "${YELLOW}⚠️ Mise à jour git ignorée (modifications locales).${RESET}"
else
    cd "$HOME" || exit 1
    git clone --depth 1 "$REPO_URL" "$APP_DIR" || {
        echo -e "${RED}❌ Échec du clonage de $REPO_URL.${RESET}"
        exit 1
    }
    cd "$APP_DIR" || exit 1
fi

echo "🔒 6. Configuration sécurisée de l'environnement (.env)..."
if [ ! -f .env ]; then
    TERMUX_USER=$(whoami 2>/dev/null || echo "postgres")
    SECRET_TOKEN=$(python -c "import secrets; print(secrets.token_hex(32))")
    ADMIN_PIN=$(python -c "import secrets; bad={'0000','1111','2222','3333','4444','5555','6666','7777','8888','9999','1234','4321','1230','0123','9876','7508'}; print(next(p for p in (f'{secrets.randbelow(9000)+1000:04d}' for _ in range(100)) if p not in bad))")

    cat << EOF > .env
FASTAPI_ENV=production
DATABASE_URL=postgresql://${TERMUX_USER}@127.0.0.1:5432/fabouanes
SECRET_KEY=${SECRET_TOKEN}
FAB_HOST=0.0.0.0
FAB_PORT=5000
FAB_DESKTOP=0
FAB_HTTPS=0
SESSION_COOKIE_SECURE=0
DEFAULT_ADMIN_USERNAME=admin
DEFAULT_ADMIN_PASSWORD=${ADMIN_PIN}
FAB_PASSWORD_MODE=pin
EOF
    chmod 600 .env
    echo -e "${GREEN}🔑 Compte admin initial créé — Utilisateur: ${BOLD}admin${RESET}${GREEN} | PIN: ${BOLD}${ADMIN_PIN}${RESET}"
else
    chmod 600 .env 2>/dev/null || true
    echo "Fichier .env existant préservé (permissions 600 appliquées)."
fi

echo "🔍 7. Vérification des prérequis de compilation C/Rust..."
if [ -f "scripts/check_termux_requirements.py" ]; then
    python scripts/check_termux_requirements.py || {
        echo -e "${RED}❌ Des prérequis natifs Termux manquent. Relancez pkg install puis réessayez.${RESET}"
        exit 1
    }
fi

echo "🐍 8. Installation des dépendances Python optimisées Termux..."
# Limite le parallélisme de compilation pour éviter l'OOM Killer d'Android
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"
export MAKEFLAGS="${MAKEFLAGS:--j2}"

python -m pip install --no-cache-dir --upgrade setuptools wheel --quiet || true
if [ ! -f "requirements-termux.txt" ]; then
    echo -e "${RED}❌ requirements-termux.txt introuvable dans $APP_DIR.${RESET}"
    exit 1
fi
python -m pip install --no-cache-dir --find-links=wheels --prefer-binary -r requirements-termux.txt || {
    echo -e "${RED}❌ Échec de l'installation des paquets requirements-termux.txt.${RESET}"
    echo -e "${YELLOW}💡 Vérifiez la connexion internet ou consultez docs/termux_arm_wheels.md.${RESET}"
    exit 1
}

echo "⚙️ 9. Initialisation de la base de données et migrations Alembic..."
FAB_DESKTOP=0 FAB_HTTPS=0 SESSION_COOKIE_SECURE=0 python launcher.py --bootstrap-only || {
    echo -e "${RED}❌ Échec du bootstrap de la base de données.${RESET}"
    exit 1
}
if [ -f "alembic.ini" ]; then
    FAB_DESKTOP=0 FAB_HTTPS=0 SESSION_COOKIE_SECURE=0 python -m alembic upgrade head || {
        echo -e "${YELLOW}⚠️ Migration Alembic non appliquée automatiquement (vérifiez avec 'fab doctor').${RESET}"
    }
fi

echo "⚡ 10. Installation des raccourcis système..."
install_service_scripts

echo -e "\n${BOLD}${GREEN}================================================================${RESET}"
echo -e "${BOLD}${GREEN}🎉 INSTALLATION MOBILE TERMUX TERMINÉE AVEC SUCCÈS !${RESET}"
echo -e "${BOLD}${GREEN}================================================================${RESET}"
echo "Améliorations activées :"
echo "  ✓ PostgreSQL profil mobile fiable (RAM optimisée + fsync/synchronous_commit ON)"
echo "  ✓ Vrai suivi PID Uvicorn + arrêt propre (Ctrl+C / SIGTERM)"
echo "  ✓ Rotation automatique des journaux FAB & PostgreSQL (> 2 Mo)"
echo "  ✓ Wakelock CPU + Notification persistante avec bouton Arrêt"
echo "  ✓ Sauvegardes miroir vers Documents/FABouanes_Backups/"
echo "  ✓ Démarrage auto Termux:Boot + widgets 1-clic Termux:Widget"
echo "----------------------------------------------------------------"
echo "Commandes rapides dans Termux :"
echo "  • fab             : Démarrer au premier plan (+ QR Code)"
echo "  • fab daemon      : Démarrer en arrière-plan (ou 'fab start -d')"
echo "  • fab stop        : Arrêter proprement serveur & PostgreSQL"
echo "  • fab restart     : Redémarrer le serveur"
echo "  • fab status      : État en direct, espace disque et IP"
echo "  • fab doctor      : Diagnostic complet de l'installation"
echo "  • fab pin         : Afficher l'utilisateur et le PIN initial"
echo "  • fab logs [pg]   : Suivre les journaux FAB (ou PostgreSQL)"
echo "  • fab backup-sync : Synchroniser vers le stockage Android"
echo "  • fab battery     : Guide anti-veille Android par constructeur"
echo "  • fab update      : Mettre à jour (git pull + deps + Alembic)"
echo -e "${BOLD}${GREEN}================================================================${RESET}\n"
