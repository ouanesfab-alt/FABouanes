# Missions Codex — backend

Branche codex/backend, dossier FABouanes-codex. Commencer par vérifier les demandes de Gemini.

## BE-01 — À RELIRE — contacts et paiements

BE-01-A/B/C corrigés et testés. Rapprochement solde initial 7,03 + ventes 50 − paiement 35 = 22,03 ; après modification 44,52 puis 57,03 après annulation, inchangé à la seconde tentative.

Comparer API, formulaire et état PostgreSQL après création, modification partielle, refus, paiement et annulation. Vérifier les centimes, le solde d'ouverture, les notes et l'unicité de l'effet dans l'historique, depuis une seconde session. Répondre aux cas FE-01 et FE-02 dans le tableau partagé.

    powershell -NoProfile -File ..\qa.ps1 tests tests/test_contacts_http.py tests/test_payment_reversal_integration.py

## BE-02 — À RELIRE — stock et concurrence

BE-02-A/B : paiement fournisseur contrôlé, achat payé protégé sur les deux chemins, double annulation concurrente vérifiée sur deux sessions. Coût restauré à 10,1234 et mouvements 3 → 10 → 3. Tests d'interruption existants inclus dans la suite complète.

Suivi FE-02-D : coordonner la conservation des lignes de vente après refus du plafond avec Gemini avant de modifier le contrat HTML.

Tester deux écritures simultanées, annulation rejouée et interruption entre document et mouvement. Rapprocher quantités, coûts pondérés et compte fournisseur. Utiliser des transactions indépendantes et vérifier l'état après rollback.

## BE-03 — VALIDÉ (intégré sur `main`) — persistance et reprise

- `BE-03-A/B/C` corrigés et vérifiés (`f127189`).
- Worker (`tests/test_worker_delivery.py`) : **10/10 réussis en 1,79 s**.
- Benchmark SQL 100 000 lignes (`scripts/benchmark_client_history.sql`, PostgreSQL 18 isolé, transaction `ROLLBACK`) : **319,586 ms** (`Seq Scan` + `Sort external merge Disk: 8616kB`) → **49,319 ms** (`Index Scan`, ×6,5 plus rapide).
- Correction supplémentaire (`b7acef4`, `app/utils/tool_pages.py`) : collision de noms de fichiers d'historique de notes sur la même microseconde Windows (`tests/test_document_workflows.py` 9/9 verts).
- Suite complète intégrée sur `main` : **1 129/1 129 réussis**, **72,17 %** (`17 019 / 23 581` instructions, seuil CI 70 % atteint, cible 95 % à poursuivre).

## BE-04 — À RELIRE — audit, achats et CI

BE-04-A/B/C corrigés. FE-04-C côté serveur validé, en attente du template et de la vérification combinée. CI élargie aux fichiers tests_frontend/*.test.js et tests/browser_*.py. Vérifications locales dans COVERAGE_TRACKER.md. Aucune fusion effectuée par Codex.

## BE-05 — EN COURS — finances et stock

Contrôler les rapprochements sur données PostgreSQL réelles, les écarts de valorisation et les annulations de production. Vérifier les résultats publiés, puis la suite complète. Demande phase 3 transmise à Gemini via REVIEW_REQUESTS.md.
- BE-05 | EN REVUE | 1148 tests réussis, Ruff et diff OK, Alembic 0021_production_cost_snapshot head sur fab_test_codex. Tests combinés FE-04-C et bilan 42/42 sur copie séparée, sans fusion. Suite : rapprochements par tiers (soldes de sens opposé), annulations avec mouvements intermédiaires et concurrence, traiter les retours FE-05.
