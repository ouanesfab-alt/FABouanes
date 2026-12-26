# Missions Gemini — frontend

Depuis FABouanes-gemini uniquement, contrôler la branche gemini/frontend. Ne pas modifier app/, alembic/, tests/conftest.py, la CI ou les dépendances. Respecter les règles de reconstruction CSS et de cache de GEMINI.md. Pas de refonte visuelle sans besoin démontré.

## FE-01 — À RELIRE — paiement mobile et connexion

- Vérifier le point de départ avec les trois commandes ci-dessous. Examiner tests/browser_payment_edit.py, templates/payment_edit.html et templates/login.html.
- Rejouer à froid le parcours connexion → paiement → montant invalide → correction → historique → impression. Une attente après connexion à 360 px a expiré une fois ; ce n'est pas un défaut confirmé. Distinguer réponse POST, redirection et disponibilité du formulaire. Ne pas masquer les échecs par des délais plus longs ou des relances automatiques.
- Compléter la couverture des largeurs 320, 360, 390, 768, 1024, 1280 et 1920 px. Vérifier absence de débordement horizontal et d'erreurs JS, libellés, focus au clavier, conservation des notes au refus, statut 422 puis 303, montant imprimé. Distinguer somme des décalages et CLS par fenêtres de session. Consigner ce qui a réellement été mesuré.
- Corriger uniquement les anomalies frontend reproduites et ajouter une régression. Demander une revue avant FE-02.
- Résultat Gemini (2026-12-26, diff non commité sur `gemini/frontend`, base `4e0cab2`) :
  - `FE-R01` non reproduit : 12/12 connexions à froid réussies (7 largeurs : POST 303 en 296–484 ms, `domcontentloaded` 546–812 ms ; 5 répétitions 360 px : POST 303 en 1 125–1 188 ms, `domcontentloaded` 1 422–1 610 ms).
  - `FE-01-A` corrigé (`templates/client_history_print.html`) : débordement `@media print` à 320/360/390 px (718 px → 537 px → ≤ largeur viewport) via `body.print-route .app-content { min-width: 0 !important; }` + `@media print and (max-width: 560px)` (mise en page A4 794 px préservée).
  - `FE-01-B` corrigé (`templates/login.html`) : `aria-label` de `#togglePassword` bascule désormais entre « Afficher le mot de passe » et « Masquer le mot de passe ».
  - `FE-01-C` escaladé à Codex (`BUG_TRACKER.md` + `REVIEW_REQUESTS.md`) : 32 erreurs console HTTP 401 par parcours authentifié (`offline-sync.js` appelle `/api/v1/*` par cookie alors que `require_api_user` exige un JWT Bearer).
  - `tests/browser_payment_edit.py` étendu aux 7 largeurs (320, 360, 390, 768, 1024, 1280, 1920 px), double mesure somme des décalages / CLS par fenêtres de session, vérification du focus `#paymentErrors` au 422, `aria-describedby`, bouton non désactivé, `aria-label` login, débordement `@media print`.
  - Vérifications finales vertes : `qa.ps1 browser` (8/8), `qa.ps1 js` (24/24), `qa.ps1 check` (EXIT 0), `ruff` sur `tests/browser_payment_edit.py` (OK). En attente de revue Codex avant `FE-02`.

## FE-02 — À RELIRE — ventes et crédit

Tester création et édition : ancien encours, limite désactivée, montant égal au plafond et dépassement d'un centime, changements de quantité, prix et suppression de ligne. Comparer badge, montant soumis et réponse du serveur. Toute divergence côté serveur est à transmettre à Codex.
- Résultat Gemini (2026-12-26, diff non commité sur `gemini/frontend`, base `4e0cab2`) :
  - `FE-01-C` résolu suite au retour Codex : `static/js/offline-sync.js` ignore les 4 préchargements `/api/v1/*` sans header `Authorization: Bearer` explicite (`syncPendingOperations()` intact), `CACHE_NAME` passé à `fabouanes-v2.47` dans `static/sw.js`. Vérifié en Node (25/25) et Chromium sur l'événement `request` (zéro requête vers `/api/v1/{clients,sellable-items,suppliers,raw-materials}`).
  - `FE-02-A` corrigé (`static/js/modules/forms.js`) : `#saleEditClientCreditBadge` était vide/masqué au chargement initial de `sale_edit.html` (événement `fab:sale-total` émis avant le chargement du module différé). `initFormsModule()` initialise désormais les badges pré-sélectionnés. Correction également de `toCents()` (chaîne décimale exacte, ex. `1,005` → `101` centimes) et comparaison entière `newProjectedCents > limitCents`.
  - `FE-02-B` corrigé (`templates/sale_edit.html`) : liaison des 4 labels (`for`/`id` pour Client, Règlement, Date de vente, Notes) et ajout de `tonne`/`tonnes`/`t` dans `unitFactor()`.
  - `FE-02-C` escaladé à Codex (`BUG_TRACKER.md` + `REVIEW_REQUESTS.md`) : divergence d'arrondi multi-lignes entre le frontend (somme non arrondie puis affichage 2 décimales : `2 × 5,004` = `10,01 DA` → alerte dépassement) et le backend (`app/modules/sales/commands.py:418-420`, arrondi par ligne `round(Decimal, 2)` : `5,00 + 5,00 = 10,00 DA` → accepté `303`).
  - `FE-02-D` signalé à Codex (`BUG_TRACKER.md`) : refus serveur sur dépassement sans `allow_overlimit` renvoie `303 → /operations/sales/new` (formulaire vidé, contrairement au `422` conservant la saisie sur `payment_edit`).
  - Nouveau test de régression : `tests/browser_sales_credit.py`. Suite verte : `qa.ps1 js` (25/25), `qa.ps1 browser` (8/8), `qa.ps1 tests tests/browser_sales_credit.py` (1/1), contrôle renforcé `request` `[360]` + `browser_sales_credit.py` (2/2), `qa.ps1 check` (EXIT 0), `ruff` (OK).

## FE-03 — À RELIRE — navigation et impression

Vérifier menus tactiles et clavier, retour navigateur, tableaux, historique client et impression multipage sur données synthétiques. Documenter les tailles testées, les montants et les erreurs console. Ne retirer du code qu'après vérification des références dynamiques et test de remplacement.
- Résultat Gemini (2026-12-26, diff non commité sur `gemini/frontend`, base `4e0cab2`) :
  - `FE-02-C` clôturé (À RELIRE) : `toCentsHalfEven` et `lineTotalCents` en `BigInt` (`ROUND_HALF_EVEN` par ligne, puis addition des centimes) dans `static/js/modules/forms.js`, importés par `templates/operation_new.html` et `templates/sale_edit.html` avec `data-total-cents`. Les 4 exemples d'`API_CONTRACTS.md` passent en Node (25/25) et Chromium (`tests/browser_sales_credit.py` 1/1).
  - `FE-02-D` : proposition de contrat rédigée dans `API_CONTRACTS.md` (réhydratation `422` des lignes/en-tête/notes/focus). En attente de validation des deux côtés avant modification backend.
  - `FE-03-A` corrigé (`templates/print_document.html`) : même bug de spécificité que `FE-01-A` (`scrollWidth = 718` à 320/360/390 px en `@media print`). Corrigé via `body.print-route .app-content { min-width: 0 !important; }` + `@media print and (max-width: 560px)` (mise en page A4 portrait 794 px intacte).
  - Navigation, retour arrière, tableaux et impression multipage vérifiés via `tests/browser_fe03_nav_print.py` (1/1) : `Ctrl+K`/Escape OK, dropdown desktop OK, tiroir mobile `#drawerBtn` + `#drawerToolsToggle` + Escape + `#drawerClose` OK, `bfcache` opacity `1` / pas de `page-hidden`, `overscroll-behavior-y: auto` sur 320/360/768/1280/1920 px et historique, pagination 55 ventes (`page=2` OK), PDF multipage `client_history_print` (4 pages, `650 DA`, `thead` `table-header-group`, `tr` `break-inside: avoid`, 0 overflow print) et `print_document` (3 pages, 0 overflow print 320/360/390/768/1280 px). Zéro `pageerror`, zéro requête `/api/v1/*`.
  - Aucun code supprimé dans ce lot.

## FE-04 — À RELIRE — achats et stock mobile

Vérifier les formulaires achats et stock sur mobile (320→1920 px), saisie décimale, double clic, retrait de ligne, erreurs et conservation des valeurs (mission proposée par Codex dans `REVIEW_REQUESTS.md`).
- Résultat Gemini (2026-12-26, diff non commité sur `gemini/frontend`, base `4e0cab2`) :
  - `FE-02-D` (template prêt pour essais combinés) : restitution échappée `submitted` + `errors` implémentée dans `templates/operation_new.html` (en-tête client/type/date/notes/`print_after`, lignes `lines[]` via `tojson`, alerte `#saleErrors` `role="alert" tabindex="-1"`, focus et `allow_overlimit` restaurés sur `DOMContentLoaded`, garde pour ne pas écraser `sale_date` dans `handlePrefillAndCache()`). Vérifié par rendu Jinja autoescape (XSS `<script>`/`<b>` échappés + GET normal intact). Test Chromium `422` prêt à jouer une fois les deux lots réunis.
  - `FE-04-A` corrigé (`templates/purchase_edit.html`) : liaison des 3 labels (`for`/`id` : Fournisseur, Date, Notes) et ajout de `tonne`/`tonnes`/`t` dans `unitFactor()`.
  - `FE-04-B` corrigé (`templates/purchase_edit.html`, `templates/operation_new.html` section Achats) : calcul `ROUND_HALF_EVEN` par ligne via `lineTotalCents()` importé depuis `static/js/modules/forms.js` (avant fix : `2 × (1 × 5,004)` affichait `10,01 DA` au lieu de `10,00 DA`).
  - `FE-04-C` signalé à Codex : quantité négative sur édition d'achat renvoie `303 → edit` (même pattern que `FE-02-D` avant correctif).
  - Nouveau test : `tests/browser_fe04_purchases.py` (matière dédiée non-custom, 320→1920 px 0 overflow, labels liés, 4 exemples `ROUND_HALF_EVEN` création & édition, double clic = 1 POST, retrait de ligne & vidage dernière ligne, zéro `pageerror`, zéro requête `/api/v1/*`).
  - Suites vertes : `FE04` 1/1, `FE03` 1/1, `SC` 1/1, `browser` 8/8, `js` 25/25, `check` OK, `ruff` OK, rendu Jinja `FE-02-D` OK.

## Commandes PowerShell depuis FABouanes-gemini

    powershell -NoProfile -File ..\qa.ps1 check
    powershell -NoProfile -File ..\qa.ps1 js
    powershell -NoProfile -File ..\qa.ps1 browser

Pour un nouveau fichier navigateur, utiliser l'action tests suivie de son chemin. Mettre à jour ici l'état et les résultats après chaque lot.
