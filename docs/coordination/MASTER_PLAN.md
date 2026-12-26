# FABouanes ERP — coordination locale

Point de départ commun : 4e0cab2. Ce tableau se trouve dans coordination/docs/coordination, branche team/coordination. C'est le même dossier sur disque pour les deux agents. Il n'y a pas de notification automatique. Lire ce fichier, sa liste de missions et REVIEW_REQUESTS.md au démarrage et entre chaque lot. Relire avant d'écrire. Ne jamais travailler sur la copie du code située dans coordination.

## Répartition

- Gemini : FABouanes-gemini, branche gemini/frontend. Templates, CSS, JS, tests_frontend et tests/browser*.py. Lire GEMINI.md et README.md du projet avant de commencer.
- Codex : FABouanes-codex, branche codex/backend. Python applicatif, PostgreSQL, API, tests backend, CI. Ne pas modifier les fichiers frontend en parallèle.
- FABouanes-main : intégration seulement, après revue et accord de l'utilisateur. Pas de changement de branche, commit, push ou fusion sans demande explicite. Ne pas intervenir dans l'ancien dossier Downloads/FABouanes-main.
- Le tableau partagé est la seule exception à la séparation des dossiers. Chaque agent modifie uniquement sa liste et ajoute des entrées préfixées de son nom dans les journaux communs. Ne pas effacer les entrées de l'autre. Aucun secret, extrait de base réelle ou donnée personnelle.

## Flux de travail

1. Dans le dossier de code attribué, vérifier le chemin, git branch --show-current et git status -sb. En cas de mauvaise branche ou de conflit sur un fichier, s'arrêter et signaler. Ne pas écraser le travail présent.
2. Choisir la première mission libre. Indiquer EN COURS dans sa liste. Reproduire sur données synthétiques, établir une assertion métier qui échoue avant correction, puis vérifier après. Si rien n'est reproduit, consigner le périmètre et les limites sans inventer de défaut.
3. Attribuer un identifiant à chaque anomalie dans BUG_TRACKER.md. Toute modification du format d'une requête ou réponse passe par API_CONTRACTS.md et revue des deux côtés avant application.
4. Mettre à jour COVERAGE_TRACKER.md et REVIEW_REQUESTS.md avec les preuves. État : À FAIRE → EN COURS → À RELIRE → VALIDÉ, ou BLOQUÉ avec motif. L'autre agent valide après reproduction. Pour un travail non commité, consulter le diff et les fichiers non suivis en lecture seule ; ne pas lancer de tests dans l'espace actif de l'autre.
5. Avant intégration, Codex vérifie les deux lots réunis sur une branche dédiée après accord : suites backend, Node, Chromium, lint et contrôle des migrations si nécessaire. Aucun seuil abaissé ni exclusion pour améliorer le score.

## Tests isolés

Depuis le dossier du code, en PowerShell uniquement : powershell -NoProfile -File ..\qa.ps1 check. Le lanceur redémarre la base locale si nécessaire. Utiliser ses actions tests, full, browser ou js. Les variables de test ne persistent pas après la commande : ne pas lancer pytest directement. Ne pas utiliser les bases de production, les dossiers local-* ni les services de l'autre agent. Ne pas lancer deux suites PostgreSQL sur une même instance simultanément.
