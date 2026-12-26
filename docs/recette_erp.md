# FABouanes ERP — registre de recette du 26 décembre 2026

## Périmètre et état initial

Recette locale sous Windows, Python 3.11, PostgreSQL 18 et Chromium piloté par Playwright. Aucune intervention sur une base de production. Trois bases distinctes pour Pytest, le navigateur et la migration neuve. Ce dossier téléchargé ne possède pas de métadonnées Git. La liste des modifications est donc établie à partir des interventions effectuées.

La passe précédente avait obtenu 888 tests Python réussis et 75,19 % de couverture, 20 tests JavaScript et la révision 0015. Cette passe atteint 904 tests Python réussis en 61,09 s sous couverture, 75,31 % (4 175 instructions non couvertes sur 16 913), 20 tests Node réussis et la révision 0016. Les contrôles Ruff du dépôt passent. Le périmètre de couverture existant exclut notamment les routes web et API. Aucune exclusion ajoutée.

### Cartographie reproductible

`python scripts/erp_inventory.py` produit le détail JSON des fichiers, fonctions avec ligne, déclarations de routes et modèles de tables. L'inventaire statique compte 175 fichiers applicatifs Python, 1 637 définitions de fonctions ou méthodes, 255 décorateurs de routes, 23 classes de tables, 50 modèles HTML et 27 fichiers JS/CSS dans static. Les décorateurs incluent les alias. Ce nombre ne représente pas des parcours validés. Aucune occurrence TODO/FIXME trouvée dans app, templates et static/js hors fichiers JS minifiés.

| Domaine | Fonctions | Routes déclarées | Rôle |
|---|---:|---:|---|
| Comptabilité | 37 | 8 | Balance, rapprochement, opérations |
| Administration | 133 | 24 | Diagnostic, sauvegardes |
| API | 103 | 71 | Interfaces JSON |
| Assistant IA | 139 | 7 | Consultation et actions |
| Catalogue | 129 | 13 | Stocks, valorisation |
| Clients | 102 | 42 | Contacts, créances |
| Dépenses | 34 | 6 | Charges |
| Paiements | 63 | 12 | Versements |
| Production | 46 | 8 | Recettes, lots |
| Achats | 50 | 16 | Approvisionnements |
| Rapports | 104 | 23 | Exports et synthèses |
| Ventes | 77 | 16 | Ventes et facturation |
| Utilisateurs | 43 | 5 | Comptes |
| Infrastructure et autres fichiers | 577 | 4 | Noyau, utilitaires, démarrage |

## Registre des anomalies et mesures

| Priorité | Preuve initiale | Modification | Vérification |
|---|---|---|---|
| P0 | Une quantité commerciale à six décimales était enregistrée à deux, alors que le stock avait quatre décimales. | Migration 0016, validation commune et conversion symétrique. | Vente 1,333333 kg à 10,5555, montant 14,07. Stock 10 → 8,6667 → 10. |
| P0 | Deux lignes sur le même compte ou deux lignes nulles pouvaient satisfaire le validateur de partie double. | Au moins deux comptes mouvementés, rejet des valeurs non finies. | Tests unitaires de rejet et écriture équilibrée existante. |
| P1 | Quatre navigations sur 21 expiraient à 12 s. Cinq délais serveur relevés pendant les premiers essais, dont une lecture SQL à 30 s. | Lecture de session dans un thread, avec connexion libérée avant le traitement suivant. | Deux parcours de 21 destinations sans expiration. La saturation exacte en production reste inconnue. |
| P1 | Le formulaire web recevait HTTP 401 en rechargeant une recette sauvegardée. | Route web de lecture avec permission de production et requête partagée avec l'API. | HTTP 200, lignes 6 et 1 kg, repli local signalé hors ligne puis mise à jour après reconnexion. |
| P1 | Onze lectures de pagination convertissaient directement les paramètres. Une chaîne non numérique levait ValueError. | Analyse commune, taille par défaut 50, maximum 100, borne sur la page. | Valeurs vides, négatives, texte et grand entier. |
| P1 | Audit de stock chargé intégralement en mémoire, comparaison impossible avec des coûts absents. | Présélection des anomalies SQL et traitement commun des deux types de stock. | Sur 5 000 matières et 5 000 produits, dont 10 anomalies, médiane de sept appels 190,8 → 7,6 ms. Même nombre d'anomalies. |
| P2 | Le QR de connexion mobile ne réservait pas de place. Somme des décalages observée 0,254. | Dimensions et rapport de forme fixes. | 0,000 sur les parcours suivants. |
| P2 | Requête de détail des ingrédients dupliquée et tri dans le sous-total. | Réutilisation du dépôt de lignes et retrait du tri du décompte. | Page de production chargée avec le lot créé dans Chromium. |

Les deux premières tentatives de validation commerciale étaient trop strictes pour la précision prévue. Les deux tests existants en échec ont retrouvé leur résultat sans modification de leurs assertions. Les anciennes décimales déjà perdues ne sont pas récupérées par la migration.

### Règles comptables

Le contrôle local des comptes distincts s'appuie sur l'article 16 de la [loi algérienne 07-11, JO 74, page 4](https://www.joradp.dz/ftp/jo-francais/2007/f2007074.pdf#page=4). Le test porte sur le validateur. Le passage de chaque flux d'écriture par ce validateur n'est pas établi. Aucun taux fiscal n'a été changé. HT, TVA, TTC, clôtures, avoirs, nomenclature et conformité complète au SCF restent à valider avec les pièces et règles de l'entreprise.

## Matrice de couverture

| Parcours | Niveau et résultat | Limites |
|---|---|---|
| 30 jours d'activité | 120 achats, 210 fabrications, 30 annulations de lots, 660 ventes comptant, 30 annulations de ventes. 1 050 opérations et 1 290 mouvements vérifiés par comptage. | Dates accélérées dans une transaction PostgreSQL, événements externes et audit de fabrication simulés. Pas 30 jours de disponibilité ni 1 050 interactions web. |
| Résultats quotidiens | 840 de chiffre d'affaires net par jour, stock final 600 kg de matières et 450 kg de produits, 180 lots nets. | Un couple matière/produit, coûts constants. |
| Concurrence | Deux sessions SQL concurrentes tentent de vendre la dernière unité. Une réussite, un refus métier et stock final nul. | Pas de mesure de capacité à forte simultanéité. |
| Navigation | 21 destinations dont 3 redirections 303 vers les modes vente, achat et versement. 84 contrôles de largeur à 320, 375, 768 et 1 440 px. Aucune largeur globale excessive ni erreur JS remontée. | Chromium, session administrateur, Service Worker désactivé dans ce seul contexte de test. |
| Profils | Sessions distinctes opérateur et responsable, 4 destinations chacune, contacts, catalogue, opérations et production. | Navigation autorisée uniquement, pas de certification des permissions. |
| Formulaire | 6 + 6 kg sur 10 refusés, 6 + 1 acceptés, création et rechargement du lot avec recette. | Rechargement hors réseau testé sur la page ouverte. La reprise immédiate à 650 ms n'était pas garantie, la nouvelle sélection après stabilisation a réussi. |
| Résilience | Redémarrage de PostgreSQL, puis lecture du lot de 7 kg et des deux lignes par SQL et Chromium. Installation neuve, retour 0016 → 0015 et remontée réussis sur base sans valeurs incompatibles. | Pas d'arrêt brutal pendant un commit ou de reprise multisite. |
| Comptabilité, rapports, dépenses, notes, bons, administration | Ouverture des écrans, suite existante et tests ciblés de cohérence. | Pas de validation exhaustive de chaque bouton, PDF, import massif, export, paiement ou clôture. |

Le dernier relevé à 375 px observe un LCP de 128 à 540 ms et une somme de décalages sans saisie au plus égale à 0,002714. Les observations sont prises 480 ms après DOMContentLoaded, sans réseau distant. Elles ne constituent ni un CLS définitif sur toute la visite, ni un INP, ni des percentiles utilisateurs. Les données, caches et fenêtres de mesure peuvent varier. Le benchmark SQL utilise le même service, la même machine et des lignes synthétiques annulées après chaque série. Aucune mesure avant/après fiable de RAM, CPU ou démarrage.

### Rejouer

- Configurer `TEST_DATABASE_URL` et `DATABASE_URL` sur une base de test dédiée. Exécuter `python -m alembic upgrade head`, puis `python -m pytest --cov=app --cov-fail-under=75 -q`.
- Exécuter `node --test tests_frontend/test_js_modules.test.js`.
- Installer Playwright et Chromium dans l'environnement de recette, démarrer une instance locale de test, définir `FAB_TEST_PORT`, `FAB_TEST_USER` et `FAB_TEST_PASSWORD` pour un administrateur de démonstration et lancer `python scripts/check_erp_pages.py`. Le script ne soumet pas de formulaire métier.
- Utiliser `python -m pytest tests/test_stock_month.py tests/test_trade_integrity.py` pour les contrôles accélérés de stock, de concurrence et d'arrondis.

## Fichiers de cette passe

- Infrastructure et pagination : `app/core/middleware.py`, `app/utils/pagination.py`, `app/api/v1/{admin,clients,payments,production,purchases,sales}.py`.
- Comptabilité et commerce : `app/modules/accounting/{service,scf_service}.py`, `app/modules/catalog/stock_service.py`, `app/modules/purchases/service.py`, `app/modules/sales/commands.py`.
- Modèles : `app/core/models_pkg/{sales,purchases}.py`, `alembic/versions/0016_trade_precision.py`.
- Fabrication et interface : `app/modules/production/{repository,web}.py`, `templates/{mobile_connect,production_new}.html`.
- Recette : `tests/test_stock_month.py`, `tests/test_trade_integrity.py`, `scripts/check_erp_pages.py`, `scripts/erp_inventory.py`, `README.md`, `docs/recette_erp.md`.

## Évaluation et suites

Les notes sont des appréciations de préparation fondées sur les preuves disponibles. Elles ne sont ni des pourcentages de couverture ni une certification.

| Catégorie | Note /100 | Justification |
|---|---:|---|
| Architecture | 78 | 12 domaines métier, persistance mutualisée, plusieurs chemins de vente subsistent. |
| Frontend | 81 | 20 tests Node et 21 destinations Chromium sans erreur JS, un seul moteur testé. |
| Backend | 81 | 11 traitements de pagination unifiés, aucun délai sur le dernier parcours, pas de charge prolongée. |
| UX/UI | 76 | 84 contrôles de largeur et correction du QR. INP et lecteur d'écran non mesurés. |
| Sécurité | Non notée | Trois profils utilisés pour la navigation. Aucun audit de vulnérabilités ni vérification exhaustive des protections. Une note numérique serait trompeuse. |
| Base de données | 82 | 16 révisions, cycle de migration vérifié et concurrence à deux sessions. Pas de migration sur une copie de grande taille. |
| Performance | 77 | Rapprochement environ 25 fois plus rapide sur ce jeu. Pas de mesures de saturation, CPU ou RAM. |
| Fiabilité | 80 | 30 jours simulés et redémarrage réussi, effets différés non exercés pendant le mois. |
| Qualité du code | 80 | Ruff sans erreur sur les sélections du dépôt, duplication réduite, 1 637 fonctions à maintenir. |
| Couverture des tests | 75 | 75,31 % du périmètre Python configuré. Routes exclues du calcul par la configuration existante. |
| Cohérence métier | 73 | 1 050 opérations contrôlées et arrondis vérifiés, couverture fiscale limitée. |
| Préparation à la production | 55 | Absence de recette fiscale exhaustive, d'évaluation sécurité indépendante et de charge représentative. |

1. Avant mise en service, faire valider les écritures et les règles fiscales, rapprocher les historiques arrondis et vérifier les sauvegardes sur une copie représentative.
2. Formaliser la matrice des rôles et entreprises, les exigences de journalisation et les critères de sécurité pour la recette indépendante.
3. Étendre les tests aux paiements, avoirs, clôtures, PDF et imports volumineux. Rejouer sur Firefox, WebKit et appareils physiques, mesurer INP et accessibilité clavier.
4. Mesurer la mémoire et le débit à plusieurs niveaux de concurrence. Réduire les chemins de calcul dupliqués seulement après comparaison des résultats.
