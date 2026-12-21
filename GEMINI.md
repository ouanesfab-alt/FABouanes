# Règles d'Architecture Strictes — FABOuanes

## 1. Architecture Modulaire (Source de vérité unique)
- Toute la logique métier, les routes web et les schémas Pydantic résident dans `app/modules/<domaine>/` (`repository.py`, `service.py`, `schemas.py`, `web.py`).
- Les anciens dossiers/fichiers `app/services/`, `app/core/schema/`, `app/core/schema_bootstrap.py` et `app/web/*_pages.py` ont été supprimés : NE JAMAIS les recréer.
- `app/web/` est strictement réservé à l'infrastructure web transverse (`deps.py`, `exception_handlers.py`, `router.py`).
- INTERDICTION de créer des fichiers de contournement (`*compat*.py`, `*helpers*.py`, `*bootstrap*.py`).
- Runtime cible : **Python 3.11** (annotations natives `X | None`, pas de `Optional[X]` inutile).

## 2. Base de données, Transactions & Calculs
- Toute écriture en base DOIT passer par le Unit of Work (`app/core/uow.py`).
- Dans `app/modules/`, les services et routes web sont asynchrones (SQLAlchemy 2.0 `AsyncSession`). INTERDICTION d'appeler `query_db()`, `execute_db()` ou `db_transaction()` dans une fonction `async def`.
- Les migrations passent EXCLUSIVEMENT par Alembic (`alembic/versions/`).
- Tous les montants financiers et quantités de stock utilisent `Decimal` / `Numeric` (jamais `float`).

## 3. Sécurité, Erreurs & Journalisation
- Authentification : politique **PIN à 4 chiffres** conservée (hachage sécurisé, jamais de PIN en dur).
- Cryptographie : dériver chaque sous-clé via `derive_subkey(purpose)` (HKDF-SHA256) dans `app/core/security.py`.
- RBAC fail-closed : rôle inconnu ou absent = `readonly`.
- Ne JAMAIS retourner `str(exc)` brut dans une réponse HTTP 500 ou JSON d'erreur : journaliser côté serveur (`logger.exception(...)`) et renvoyer un message générique.
- INTERDICTION des `try ... except ...: pass` silencieux : journaliser (`logger.debug` / `logger.warning`) ou restreindre l'exception au type exact attendu.

## 4. Assistant IA
- Les outils dans `app/modules/assistant/tool_actions_*.py` ne doivent JAMAIS exécuter de SQL d'écriture direct ni de `.commit()` manuel : ils doivent appeler les services métiers via `unit_of_work` (`app/core/uow.py`).
- `app/modules/assistant/sql_tools.py` est strictement réservé au `SELECT` en lecture seule.
- Dans les libellés visibles (UI, prompts système, messages d'erreur, docstrings), utiliser **Assistant IA** (les noms de tables `sabrina_threads` / `sabrina_memory` et routes existantes restent stables sauf migration dédiée).

## 5. Frontend, CSP & PWA
- **CSP stricte** (nonce uniquement, jamais de mélange `'nonce'` + `'unsafe-inline'`) : INTERDICTION d'ajouter des attributs inline `onclick`, `onchange`, `onsubmit`, etc. Utiliser des classes `.js-*` et `addEventListener`.
- Après toute modification dans `static/css/`, reconstruire `static/dist/bundle.min.css` avec `python scripts/build_css.py`, incrémenter le `?v=` dans `templates/partials/_head.html` et la version `CACHE_NAME` dans `static/sw.js`.
- Scroll des tableaux : conserver `overscroll-behavior-y: auto !important;` sur les wrappers de tableaux (chaînage vers la page) ; réserver `contain` aux modales, tiroirs et chat.
- Respecter le mode sombre (`bg-body-tertiary`, `text-body`, variables CSS `tokens.css`) — éviter `bg-light` / `text-dark` hors badges contrastés (`bg-warning text-dark`).

## 6. Tests & Qualité
- INTERDICTION de créer des fichiers `test_coverage_boost*` ou `test_ultra_coverage*` ou des tests sans assertion réelle (`try ... except: pass` vide).
- Chaque test doit porter le nom du module métier testé (ex: `tests/test_sales.py`, `tests/test_payments.py`) et vérifier des comportements/résultats concrets.
- Vérifications obligatoires avant commit :
  - `ruff check app/ tests/ --select E,F,W,T201 --ignore E501`
  - `ruff check app/core/ --select S110,UP037,UP045,ASYNC230,ASYNC240`
  - `pytest -q --tb=short`
  - `node --test tests_frontend/test_js_modules.test.js`
  - `alembic current` (en cas de modification de modèle/migration)
