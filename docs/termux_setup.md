# Guide de Configuration Termux pour FABOuanes

Ce guide explique comment faire fonctionner **FABOuanes** en mode serveur autonome directement depuis un smartphone Android avec **Termux**.

Il existe deux façons d'utiliser l'application sur mobile :
1. **Smartphone Client (Recommandé si vous avez un PC)** : le serveur tourne sur le PC, le téléphone ouvre `http://<IP_PC>:5000` (installable en PWA).
2. **Smartphone Serveur (100 % mobile via Termux)** : PostgreSQL et FastAPI tournent directement sur le téléphone.

---

## ⚡ Installation automatique en 1 commande (Recommandé)

1. Installez **Termux** depuis [F-Droid](https://f-droid.org/packages/com.termux/) *(évitez le Google Play Store, sa version est obsolète)*.
2. Optionnel mais recommandé (depuis F-Droid) :
   - **Termux:API** — notification persistante avec bouton *Arrêter* et `termux-wake-lock`
   - **Termux:Boot** — démarrage automatique au redémarrage du téléphone
   - **Termux:Widget** — raccourcis 1-clic sur l'écran d'accueil
3. Ouvrez Termux et lancez :

```bash
curl -fsSL https://raw.githubusercontent.com/ouanesfab-alt/FABouanes/main/setup_termux.sh | bash
```

Le script s'occupe automatiquement de :
- Installer tous les paquets système requis (`python`, `postgresql`, `clang`, `rust`, `pkg-config`, `openssl`, `libffi`, `curl`, `psmisc`, `procps`, `iproute2`, `qrencode`, `termux-api`, etc.).
- Configurer **PostgreSQL** en profil mobile basse mémoire (`shared_buffers=32MB`, `max_connections=20`, `max_parallel_workers=0`) **sans sacrifier l'intégrité** (`fsync=on`, `synchronous_commit=on`, écoute stricte sur `localhost`).
- Cloner le dépôt (`--depth 1`) et créer un fichier `.env` sécurisé (`chmod 600`) avec une `SECRET_KEY` aléatoire et un **PIN admin à 4 chiffres** affiché en fin de configuration.
- Installer les dépendances optimisées ARM64 (`requirements-termux.txt`, sans `pywebview`/`pandas`/`pywin32`, avec `CARGO_BUILD_JOBS=2` pour éviter que le gestionnaire mémoire d'Android ne tue la compilation).
- Exécuter le bootstrap de la base **et** les migrations Alembic (`alembic upgrade head`).
- Créer la commande globale `fab`, le script `Termux:Boot` (`~/.termux/boot/start_fab_boot.sh`) et les raccourcis 1-clic `Termux:Widget` (`~/.shortcuts/`).

> [!TIP]
> Options utiles :
> - `bash setup_termux.sh --refresh-scripts` : régénère uniquement `fab`, `Termux:Boot` et les widgets sans relancer `pkg upgrade`.
> - `bash setup_termux.sh --skip-upgrade` : saute `pkg upgrade` pour une réinstallation rapide.

---

## 🛠️ Commandes rapides `fab`

| Commande | Action |
|---|---|
| `fab` ou `fab start` | Démarre PostgreSQL + Uvicorn au premier plan avec QR Code |
| `fab daemon` ou `fab start -d` | Démarre en **arrière-plan** (survit à la fermeture du terminal) |
| `fab stop` | Arrête proprement Uvicorn, PostgreSQL, WakeLock et synchronise les sauvegardes |
| `fab restart` | Redémarre proprement le serveur en arrière-plan |
| `fab status` | Affiche l'état d'Uvicorn (PID), PostgreSQL, `/health`, espace libre et adresses IP |
| `fab doctor` | Diagnostic complet (Python, `.env`, permissions, TCP PostgreSQL, outils natifs, Termux:API) |
| `fab pin` | Réaffiche l'utilisateur et le PIN admin initial du fichier `.env` |
| `fab logs` | Suit les journaux du serveur en direct (`Ctrl+C` pour quitter) |
| `fab logs pg` | Suit les journaux PostgreSQL en direct |
| `fab backup-sync` | Copie les nouvelles sauvegardes vers `Documents/FABouanes_Backups/` |
| `fab battery` | Affiche le guide anti-veille Android par constructeur |
| `fab update` | Met à jour via `git pull --ff-only`, installe `requirements-termux.txt`, lance `alembic upgrade head`, régénère les scripts et redémarre |

---

## 📱 Accès à l'application

- **Sur le smartphone serveur** : `http://127.0.0.1:5000`
- **Depuis un autre appareil (Wi-Fi ou point d'accès mobile)** : scannez le **QR Code** affiché au démarrage ou saisissez l'URL indiquée par `fab status`.
- **PWA** : dans Chrome/Firefox mobile, utilisez *« Ajouter à l'écran d'accueil »*.

---

## 🔋 Indispensable : empêcher Android de couper le serveur

1. **Paramètres Android → Applications → Termux → Batterie** → sélectionner **Non restreinte**.
2. **Xiaomi (MIUI / HyperOS)** : activer **Démarrage automatique** pour Termux et Termux:Boot.
3. **Samsung (OneUI)** : ajouter Termux aux **Applis jamais en veille**.
4. **Oppo / Realme** : autoriser l'exécution en arrière-plan.
5. Référence détaillée par marque : https://dontkillmyapp.com

---

## 🔧 Installation manuelle (dépannage)

Si vous préférez exécuter les étapes à la main :

```bash
pkg update && pkg upgrade -y
pkg install -y git python postgresql make clang rust binutils pkg-config openssl libffi \
  libjpeg-turbo libpng zlib freetype python-cryptography curl psmisc procps iproute2 qrencode

initdb -D $PREFIX/var/lib/postgresql
pg_ctl -D $PREFIX/var/lib/postgresql -l ~/postgres_server.log start
createdb fabouanes

git clone --depth 1 https://github.com/ouanesfab-alt/FABouanes.git ~/FABouanes
cd ~/FABouanes
bash setup_termux.sh --skip-upgrade
```

> [!IMPORTANT]
> Utilisez toujours **`requirements-termux.txt`** (jamais `requirements.txt` qui contient des paquets desktop comme `pywebview` et `pywin32`) et votre nom d'utilisateur Termux (`whoami`, ex. `u0_a123`) dans `DATABASE_URL` :
> `DATABASE_URL=postgresql://u0_a123@127.0.0.1:5432/fabouanes`
