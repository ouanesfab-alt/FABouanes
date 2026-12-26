<p align="center">
  <img src="static/FABOuanes.ico" alt="FABOuanes" width="72" />
</p>

<h1 align="center">FABOuanes</h1>
<p align="center"><strong>ERP de Gestion Commerciale, Production & Comptabilité SCF</strong></p>

<p align="center">
  <img src="https://img.shields.io/badge/version-2.3.0-blue.svg?style=flat-square" alt="v2.3.0" />
  <img src="https://img.shields.io/badge/python-3.11+-3776AB.svg?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/framework-FastAPI-009688.svg?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/database-PostgreSQL%2018-336791.svg?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/tests-Pytest%20%2B%20Node-blue.svg?style=flat-square" alt="Tests Pytest et Node" />
  <img src="https://img.shields.io/badge/license-Proprietary-lightgrey.svg?style=flat-square" alt="License" />
</p>

---

**FABOuanes** est un ERP complet destiné aux PME algériennes. Il couvre la facturation, la gestion des stocks et de la production, la comptabilité conforme au Système Comptable Financier (SCF), et intègre un **Assistant IA** conversationnel capable d'exécuter des requêtes métier en langage naturel.

Le projet se déploie en **trois modes** : application desktop Windows autonome (installateur `.exe` avec PostgreSQL embarqué), serveur réseau Linux/Termux pour accès multi-appareils, ou conteneur Docker Compose.

---

## Sommaire

- [Fonctionnalités](#fonctionnalités)
- [Architecture](#architecture)
- [Stack Technique](#stack-technique)
- [Installation](#installation)
  - [Windows Desktop (.exe)](#1-windows-desktop-exe)
  - [Développement Python](#2-développement-python)
  - [Termux / Android](#3-termux--android)
  - [Docker Compose](#4-docker-compose)
- [Configuration](#configuration)
- [Arborescence](#arborescence)
- [Modules Métier](#modules-métier)
- [Tests & Qualité](#tests--qualité)
- [Sécurité & Audit](#sécurité--audit)
- [Licence](#licence)

---

## Fonctionnalités

| Domaine | Description |
|---|---|
| **Gestion commerciale** | Ventes cash ou à crédit, achats fournisseurs, facturation proforma et définitive, acomptes, créances et règlements |
| **Stocks & Production** | Suivi matières premières / produits finis, coût moyen pondéré (CMP), alertes seuil critique, ordres de fabrication |
| **Comptabilité SCF** | Plan comptable algérien, écritures automatiques, journal centralisateur, bilans |
| **Assistant IA** | Requêtes en langage naturel, exécution d'actions métier sécurisées, mémoire de conversation, garde-fou SQL (AST `sqlglot`) |
| **PWA multi-plateforme** | Interface installable sans store, synchronisation hors-ligne (IndexedDB + Service Workers), API REST JWT |
| **Desktop Windows** | Installateur `.exe` tout-en-un (Inno Setup 6 + PyInstaller + PostgreSQL 18 silencieux) |
| **Serveur Termux** | Déploiement sur smartphone Android avec auto-heal PostgreSQL et Wake-Lock CPU |
| **Sécurité** | Audit trail asynchrone, CSRF tokens, CSP nonces dynamiques, rate limiting, RBAC |

---

## Architecture

```mermaid
flowchart TB
    subgraph UI["Interfaces"]
        WEB["Navigateur Web<br/>PWA Offline"]
        DESK["Desktop Windows<br/>pywebview"]
        API["API Mobile<br/>REST + JWT"]
    end

    subgraph CORE["FastAPI Core"]
        SEC["Sécurité<br/>CSRF · CSP · Rate Limit"]
        REG["Registre Modulaire<br/>ModuleDescriptor"]
    end

    subgraph BIZ["Modules Métier"]
        MOD["Sales · Purchases · Catalog<br/>Clients · Payments · Expenses<br/>Production · Accounting · Reports"]
    end

    subgraph IA["Assistant IA"]
        NLP["Intent Parser · RAG<br/>SQLGuard · Gemini / Ollama"]
    end

    subgraph DATA["Persistance"]
        DB[("PostgreSQL 18<br/>SQLAlchemy 2 Async")]
        EVT["Audit Trail<br/>Event Bus"]
    end

    UI --> SEC --> REG --> MOD
    UI --> IA --> MOD
    MOD --> DB
    SEC --> EVT
```

> **Extensibilité** — Chaque domaine métier fournit un `ModuleDescriptor` auto-enregistré. Le cœur applicatif est totalement découplé de la logique métier.

---

## Stack Technique

| Couche | Technologies |
|---|---|
| **Backend** | Python 3.11+, FastAPI, Pydantic v2, Uvicorn |
| **Base de données** | PostgreSQL 18/16, SQLAlchemy 2.0 Async, Alembic |
| **Frontend** | HTML5, Vanilla CSS, Bootstrap 5, ES6 Modules, Chart.js |
| **PWA** | Service Workers, Web App Manifest, IndexedDB |
| **Desktop** | Inno Setup 6, PyInstaller, pywebview |
| **IA** | Google Gemini API (cloud) · Ollama `qwen2.5:7b` (local) |
| **Sécurité** | PyJWT, CSRF Guard, CSP Nonces, RateLimitStore (mémoire / Redis / DB) |
| **Tests** | Pytest, Coverage.py, Ruff linter |

---

## Installation

### 1. Windows Desktop (`.exe`)

1. Téléchargez et exécutez **`installer_output/FABOuanes_Setup.exe`**.
2. L'installateur gère automatiquement :
   - Installation silencieuse de PostgreSQL 18
   - Création de la base de données et migrations Alembic
   - Configuration du pare-feu Windows (port `5000`)
   - Raccourci bureau et démarrage de l'application

Pour re-compiler l'installateur :

```cmd
installer\windows\BUILD_INSTALLATEUR_DESKTOP.bat
```

### 2. Développement Python

```bash
git clone https://github.com/ouanesfab-alt/FABouanes.git
cd FABouanes

python -m venv .venv
# Windows : .venv\Scripts\Activate.ps1
# Linux   : source .venv/bin/activate

pip install -r requirements.txt
python launcher.py --server
```

L'application est disponible sur **`http://localhost:5000`**.

### 3. Termux / Android

Installation en une commande :

```bash
curl -fsSL https://raw.githubusercontent.com/ouanesfab-alt/FABouanes/main/setup_termux.sh | bash
```

Le script `setup_termux.sh` installe Python, PostgreSQL, les dépendances, et génère un lanceur `~/start_fab.sh` qui :
- Active le **Wake-Lock** pour empêcher le sommeil CPU Android
- Nettoie les verrous PostgreSQL orphelins (`postmaster.pid`)
- Démarre le serveur accessible depuis tout appareil sur le même réseau Wi-Fi

### 4. Docker Compose

```bash
docker compose up --build -d
```

Démarre l'infrastructure complète : application FastAPI + PostgreSQL 18 + pgAdmin.

---

## Configuration

Variables d'environnement dans le fichier **`.env`** :

| Variable | Description | Défaut |
|---|---|---|
| `DATABASE_URL` | Connexion PostgreSQL | `postgresql://postgres:postgres@127.0.0.1:5432/fabouanes` |
| `SECRET_KEY` | Clé JWT et sessions | Générée aléatoirement |
| `FAB_HOST` | Adresse d'écoute | `0.0.0.0` |
| `FAB_PORT` | Port TCP | `5000` |
| `GEMINI_API_KEY` | Clé API Assistant IA (Gemini) | — |
| `OLLAMA_BASE_URL` | URL Ollama locale | `http://127.0.0.1:11434` |
| `FAB_HTTPS` | Activer HTTPS auto-signé | `0` |
| `FAB_SLOW_SQL_MS` | Seuil requêtes SQL lentes (ms) | `100` |

---

## Arborescence

```
FABouanes/
├── app/
│   ├── api/              # API REST v1 (JWT Bearer)
│   ├── core/             # DB async, sécurité, audit, permissions, config
│   ├── modules/          # Domaines métier découplés
│   │   ├── accounting/   # Comptabilité SCF
│   │   ├── assistant/    # Assistant IA (RAG, SQLGuard, mémoire)
│   │   ├── catalog/      # Catalogue produits & matières
│   │   ├── clients/      # Gestion des clients
│   │   ├── expenses/     # Charges opérationnelles
│   │   ├── payments/     # Encaissements & décaissements
│   │   ├── production/   # Ordres de fabrication
│   │   ├── purchases/    # Achats fournisseurs
│   │   ├── reports/      # Tableaux de bord & exports
│   │   ├── sales/        # Ventes & facturation
│   │   └── users/        # Authentification & rôles
│   └── web/              # Contrôleurs Jinja2
├── alembic/              # Migrations de schéma
├── installer/            # Scripts Inno Setup 6
├── static/               # CSS, JS ES6, PWA, Service Worker
├── templates/            # Gabarits HTML Jinja2
├── tests/                # Tests Pytest
├── tests_frontend/       # Tests JS Node.js
├── setup_termux.sh       # Installateur automatique Termux
├── launcher.py           # Point d'entrée CLI & GUI
├── LANCER.bat            # Lanceur serveur Windows simplifié
└── docker-compose.yml    # Déploiement conteneurisé
```

---

## Modules Métier

| Module | Responsabilité |
|---|---|
| `sales` | Ventes, articles vendus, devis proforma, facturation |
| `purchases` | Commandes fournisseurs, réception matières premières |
| `catalog` | Produits finis, articles personnalisés, matières premières |
| `clients` | Annuaire clients, créances, relevés de compte |
| `payments` | Encaissements, décaissements, versements |
| `expenses` | Charges opérationnelles et frais généraux |
| `production` | Ordres de fabrication, transformation MP → PF |
| `accounting` | Plan comptable SCF, écritures, journaux, bilans |
| `reports` | Synthèses financières, exports CSV/JSON |
| `assistant` | Assistant IA — requêtes NL, actions métier, mémoire |

---

## Tests & Qualité

```bash
# Suite complète backend
python -m pytest tests/ -q

# Tests frontend JavaScript
node --test tests_frontend/test_js_modules.test.js

# Formulaire de paiement dans Chromium (PostgreSQL de test)
python -m pip install playwright
python -m playwright install chromium
python -m pytest tests/browser_payment_edit.py

# Analyse statique
python -m ruff check app/
```

Le workflow [CI](.github/workflows/ci.yml) applique deux seuils aux données d’une même exécution Python. La couverture globale de `app/` inclut les API, les routes web et les traitements différés (minimum 68 %). Le rapport XML couvre ce périmètre complet. Le second contrôle conserve le périmètre historique et son seuil de 75 %. Les tests Chromium et Node sont exécutés séparément et ne contribuent pas à ces pourcentages.

```bash
python -m pytest --cov=app --cov-fail-under=68 --timeout=30 --cov-report=term --cov-report=xml
python -m coverage report --rcfile=coverage-core.ini
```

### Contrôle avant déploiement HTTPS

Exécuter depuis la racine du dépôt ou le répertoire de travail de l’image Docker, avec les variables du serveur déjà exportées. Le diagnostic ne charge pas `.env`, ne démarre pas l’ERP et n’applique aucune migration.

```bash
python -m scripts.check_deployment
python -m scripts.check_deployment --database
```

Le profil exige `FASTAPI_ENV=production`, `FAB_PASSWORD_MODE=password`, `SESSION_COOKIE_SECURE=1`, une clé `SECRET_KEY` explicite d’au moins 32 caractères et une `DATABASE_URL` PostgreSQL avec hôte et nom de base. Conserver `FAB_STRICT_CSP=1`, `FAB_DESKTOP=0` et `FAB_TESTING=0`. Ce profil ne vise pas le mode bureau ou un serveur HTTP local.

Le résultat JSON contient `ok`, `errors` et `database`. Le code de sortie est 0 si les contrôles demandés passent, 1 sinon. Sans option, `not_checked` signifie qu’aucune connexion n’a été tentée. Avec `--database`, la comparaison en lecture seule des révisions Alembic renvoie `current` (à jour), `unversioned` (aucune révision), `mismatch` (révisions différentes) ou `unavailable` (contrôle impossible). Ce contrôle ne vérifie ni la structure de chaque table ni la configuration TLS du proxy.

Le test Chromium démarre un serveur Uvicorn local sur un port temporaire, utilise un compte de test puis soumet le formulaire de modification d’un paiement à 360 et 1 280 pixels. Il vérifie les libellés, les décalages au chargement, l’absence de débordement horizontal et la conservation des valeurs après refus. Il ne couvre pas les autres pages ni les autres moteurs de navigateur.

### Reprise des événements différés

Une tâche dont le JSON est illisible ou dont les arguments sont mal formés passe en échec avant l’appel du traitement. Pour la diffusion des événements, une erreur de publication ou de traitement local laisse l’événement en attente. Après cinq échecs, il passe dans `dead_letter_events`. Une nouvelle exécution de `replay_dead_letter_events_task` replace les événements de cette file dans `outbox_events` avec un compteur à zéro.

Avant de relancer, vérifier la cause de l’échec et les effets déjà appliqués. La transaction PostgreSQL protège l’enregistrement de la publication, mais ne peut pas annuler un effet externe déjà exécuté par un traitement local.

### Rapprochement et paiements

- Le rapprochement client tient compte des écarts dès 0,01 DA. Un excédent de paiement fournisseur est signalé dès le premier centime, sans modification automatique des écritures.
- Le contrôle du stock compare la quantité enregistrée au solde du dernier mouvement par type et identifiant d’article. En l’absence de mouvement, seuls les contrôles de quantité et de coût s’appliquent. Ce contrôle ne remplace ni un inventaire physique ni la vérification de toute la chaîne des mouvements.
- Pour `GET /api/v1/payments`, omettre les filtres inutilisés. Utiliser les dates `YYYY-MM-DD` dans `date_from` et `date_to`, et `versement` ou `avance` dans `kind`. Les filtres invalides et périodes inversées renvoient HTTP 422.
- Les créations et modifications de paiements exigent un montant positif avec deux décimales au maximum et refusent les dates futures. Les erreurs de validation JSON contiennent les champs `loc`, `type` et `msg` sans renvoyer les valeurs soumises.

Le [registre de recette du 26 décembre 2026](docs/recette_erp.md) détaille les mesures et les limites de la simulation. Pour inventorier les modèles, les fonctions et les déclarations de routes sans démarrer le serveur, exécuter `python scripts/erp_inventory.py`.

## Production, stock et contrôle financier

La révision Alembic `0016_trade_precision` conserve six décimales pour les quantités et prix unitaires des lignes d'achat et de vente. Leur conversion en kg est arrondie à quatre décimales avant le mouvement et lors de l'annulation. Le retour à deux décimales est refusé si des lignes perdraient de la précision. Prévoir une fenêtre de maintenance pour la modification des trois tables.

- Les quantités de fabrication, les coûts unitaires et les mouvements conservent quatre décimales. Le coût interne de chaque ligne et du lot en conserve huit pour éviter un arrondi intermédiaire lors de l'annulation.
- `POST /api/v1/production-batches` accepte `items` (liste de couples `raw_material_id`, `quantity`) ou les deux listes historiques `raw_material_id[]` et `quantity[]` de même longueur. Utiliser un seul format. Toutes les lignes doivent être valides et les quantités strictement positives.
- La disponibilité est vérifiée sur le cumul par matière. L'annulation restitue les quantités et utilise le coût historique de chaque ligne. Un stock de produit fini insuffisant empêche l'annulation.
- Après consommation partielle d'un achat, le calcul existant soustrait la valeur de l'achat de la valeur courante. Si le reliquat de valeur est non positif, le coût moyen courant est conservé. Faire contrôler ce cas par la comptabilité avant de changer de méthode.
- En cas d'échec intercepté par les formulaires de fabrication ou d'achat, les écritures en attente et les actions après validation sont abandonnées. Une erreur de rapprochement produit « Audit incomplet » avec `failed_checks` et `error_count`. Les écarts métier restent comptés dans `total_anomalies`.

### Mise à niveau

Sauvegarder et vérifier une restauration sur une base isolée avant la migration. Comparer les stocks et les historiques avant et après `python -m alembic upgrade head`. La révision 0014 augmente la précision sans reconstituer les décimales déjà perdues. Son retour arrière refuse de tronquer des valeurs. La révision 0015 complète les valeurs par défaut SQL et le journal des sauvegardes. Planifier la migration hors des saisies concurrentes en raison des verrous de modification de schéma.

**Synchronisation hors ligne (0017).** Suspendre les envois mobiles, laisser finir les travaux en cours et rapprocher les anciennes demandes en échec avec les ventes, paiements et mouvements déjà enregistrés. Arrêter les anciens workers avant la migration, puis redémarrer l’API et les workers avec la même version. Les anciennes lignes restent sans utilisateur associé. Ne pas les renvoyer automatiquement avec un compte connecté : leurs reçus ne sont pas attribuables à ce compte. Le retour à 0016 supprime l’association aux utilisateurs et échoue si plusieurs utilisateurs ont réutilisé la même clé dans une même file.

Pour les nouvelles demandes, `staged` (202) confirme uniquement la mise en file. Renvoyer la même opération avec la même clé et le même compte pour obtenir le reçu `synced` ou remettre en attente une opération en échec. Ne pas changer le contenu d’une demande en réutilisant sa clé.

**Coût moyen des achats (0018).** Appliquer `python -m alembic upgrade head` avant de redémarrer les services. Chaque nouvelle ligne d’achat conserve la quantité initiale et le coût moyen avant et après l’entrée. Si la quantité et le coût au moment de l’annulation correspondent à ceux de cette entrée, l’annulation rétablit le coût initial sans recalcul à partir d’une moyenne arrondie. Pour les anciens achats ou si ces valeurs ont changé, le calcul sur la valeur restante reste utilisé. Cette migration ne corrige pas rétroactivement les stocks ou les coûts. Un retour à 0017 supprime les trois valeurs mémorisées.

---

## Sécurité & Audit

- **Audit Trail** — Enregistrement asynchrone des modifications avec états avant/après, auteur et horodatage IP.
- **SQLGuard** — Analyse AST via `sqlglot` bloquant les instructions destructrices (`DROP`, `TRUNCATE`, `DELETE` de masse) dans le contexte de l'assistant IA.
- **Protection Web** — CSRF tokens, nonces CSP dynamiques, en-têtes HTTP sécurisés (`X-Content-Type-Options`, `X-Frame-Options`, `Strict-Transport-Security`).
- **Rate Limiting** — Triple backend (mémoire, Redis, DB) avec backoff exponentiel et lockout automatique.
- **RBAC** — Contrôle d'accès basé sur les rôles avec permissions granulaires par module.

---

## Licence

**Propriétaire** — Tous droits réservés.

Dépôt : [github.com/ouanesfab-alt/FABouanes](https://github.com/ouanesfab-alt/FABouanes)
