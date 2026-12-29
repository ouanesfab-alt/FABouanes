# Registres clients Excel

## Choisir le dossier et saisir une vente

Dans **Outils → Bons et registres → Clients**, cliquer sur le bouton du dossier. Dans la fenêtre, choisir un dossier autorisé ou, sur le poste Windows, **Choisir un dossier**. Sélectionner le répertoire contenant directement les fichiers .xlsx. Le choix est mémorisé pour cet administrateur sur cette installation. À la prochaine connexion, le dossier est réactivé si son identifiant et son chemin correspondent encore.

La liste affiche les fichiers clients du dossier sur deux colonnes, ou une seule sur téléphone. Chercher un nom et cliquer dessus. Sur le poste Windows avec l’écriture activée et le connecteur Excel, choisir **Grille FABouanes** ou **Fichier Excel original** dans la fenêtre du client. Dans le navigateur, seule la grille est disponible.

Avec l’écriture activée, cliquer sur un fichier dans la liste lance la première synchronisation. Un nom unique est recherché dans l’ERP. S’il manque, FABouanes crée la fiche avec le nom du fichier et reprend le solde d’ouverture. La reprise ne rejoue pas le stock. Les noms ambigus, les doublons, les différences de solde et les fichiers incohérents sont bloqués pour vérification.

La recherche reste en place pendant le défilement de la liste. Seuls les fichiers ouverts dans Excel, en attente ou à vérifier affichent un état à côté du nom.

La grille s’ouvre sur la dernière page du registre. La ligne verte suit la dernière opération réelle, même si des lignes vides sont déjà formatées. Échap ou la croix ramène à la liste filtrée.

Dans **Grille FABouanes**, saisir la date en A et le produit en B. Deux modes de prix sont possibles :

- **Auto** : saisir le montant total en C. Le tarif au kg permet de proposer le conditionnement.
- **Unité explicite** : choisir kg, sac de 25, 40 ou 50 kg, ou quintal. La grille propose le total du catalogue pour la quantité choisie. Un montant saisi manuellement reste prioritaire.

Pour une même vente, appuyer sur **Maj+Entrée** depuis le montant ou cliquer sur la ligne vide suivante. Les articles partagent la date et le mode de vente (crédit ou comptant). La colonne E calcule le solde. Une saisie complète est enregistrée en quittant la zone de saisie, avec **Entrée** depuis le montant ou le versement, ou avec **Ctrl+S**. Le lien **Opérations** ouvre la liste ERP filtrée sur ce client.

Pour un versement distinct, partir d’une seule ligne vide, laisser le montant de vente vide et saisir le versement en D. En B, laisser vide ou saisir « Versement ». Le versement ne peut pas dépasser la dette.

Les lignes importées sont directement modifiables dans les colonnes A à D. Quitter la ligne ou appuyer sur **Entrée** pour appliquer la correction. **Échap** abandonne une saisie non envoyée. La date, le libellé et les montants sont corrigés dans le fichier et l’historique ERP. Une variation du solde corrige le solde d’ouverture et les cumuls suivants, sans rejouer les anciennes ventes ni le stock. Les formules et les en-têtes ne sont pas des champs de saisie.

Pour corriger une opération enregistrée après la reprise, cliquer sur la cellule correspondante. Un bon groupé est corrigé dans son ensemble. La grille conserve l’original, la contrepassation et le remplacement. Une annulation reste une action distincte.

Dans une désignation vide, saisir `1 bv 2400 et 3 croissance 12000` puis Entrée, ou coller plusieurs lignes avec quantité, produit et montant. Les abréviations BV, VL, SP, CR, FIN, DEM et OV s’appuient sur les noms des produits du catalogue. Un prix ne suffit pas à lui seul pour sélectionner un produit. Lorsqu’il manque une correspondance unique, choisir le produit et vérifier le conditionnement avant de valider.

## Activer sur un poste de test

Utiliser une base de test et un dossier dédié contenant des classeurs de test. Vérifier la sauvegarde de la base et des classeurs avant toute activation sur des données réelles.

1. Appliquer les migrations Alembic du projet jusqu’à `0023_register_sync` (démarrage avec migration ou `alembic upgrade head`).
2. Facultatif sous Windows : définir dans le fichier local `.env` un dossier par défaut, par exemple `FAB_REGISTER_DIR=C:/ERP/Registres-test`.
3. Laisser `FAB_REGISTER_WRITE=0` pour la consultation seule. Pour tester la synchronisation, choisir `FAB_REGISTER_WRITE=1`, puis redémarrer le serveur.
4. Avec le rôle administrateur, ouvrir **Outils → Bons et registres → Clients**. La liste est recalculée à chaque consultation. Elle ne parcourt pas les sous-dossiers. Les liens symboliques et fichiers temporaires Excel sont ignorés. L’onglet **Bons et PDF** reste accessible sans droits sur les classeurs.

Le chemin est celui du serveur FABouanes, pas du navigateur. Ne pas partager le même dossier entre plusieurs installations indépendantes. Le dossier doit être privé et accessible au seul compte applicatif et aux personnes autorisées à utiliser Excel.

## Première ouverture

Une seule feuille peut alimenter le registre d’un client. Si le classeur contient plusieurs feuilles visibles, choisir **Feuille du registre** à la première ouverture. FABouanes mémorise cet onglet pour la grille et Excel. Ne pas renommer ou déplacer un classeur synchronisé : son identité dépend du dossier et du nom.

La reprise attend les colonnes A à E : date, désignation, montant à payer, versement, reste à payer. Les soldes doivent être calculés et enregistrés par Excel. Une nouvelle ligne sans date valide, un solde incohérent ou un doublon possible bloque la reprise. Ne pas inventer de date ou remplacer un solde non calculé par zéro.

### Client déjà importé avant la première synchronisation

Quand le dossier est sélectionné, FABouanes recherche aussi les ajouts sur les classeurs de clients déjà importés, même si leur grille n’a pas encore été ouverte. Pour reprendre automatiquement un classeur, le nom doit identifier un seul client et un seul fichier, avec une seule feuille visible. S’il existe plusieurs feuilles, ouvrir le client et choisir la feuille voulue.

La reprise compare les lignes dans l’ordre avec l’historique importé. Le dernier solde importé doit correspondre au solde d’ouverture. Les opérations ultérieures de l’ERP doivent expliquer exactement la différence avec la dette actuelle. Lorsqu’une date ancienne est illisible mais que le libellé, les montants et le solde correspondent, **Date ERP conservée** indique la cellule concernée. La date déjà enregistrée est affichée dans la grille sans la réécrire dans Excel. Pour la corriger, saisir la date vérifiée dans la grille.

Seuls les ajouts certains sont enregistrés comme opérations. La reprise de l’historique, l’enregistrement des ajouts et la mise en attente des écritures à publier dans Excel partagent la même transaction PostgreSQL. En cas d’écart, de produit ambigu ou d’ajouts des deux côtés avec la même date et les mêmes montants, le lot est bloqué. Ne pas ressaisir un versement déjà présent dans Excel.

### Ajouts simultanés dans les deux sens

Si Excel et FABouanes ont tous les deux reçu des opérations, les lignes déjà dans Excel restent en place. FABouanes importe uniquement les nouvelles lignes Excel vérifiées et ajoute à la suite les opérations ERP manquantes. Les soldes suivent cet ordre dans le classeur, même quand les dates sont différentes. Les ventes et les versements existants gardent leurs références : aucune vente ni sortie de stock n’est recréée.

Vérifier le dossier et les soldes avant la première ouverture. La reprise conserve les opérations dans l’historique client, sans recréer des ventes, mouvements de stock ou paiements historiques. Les lignes déjà reconnues ne sont pas rejouées. Sur un compte vierge, le solde final Excel devient le solde d’ouverture ERP. Le dossier d’archives ne doit pas servir de reprise des soldes actuels.

## Opérations

- En lecture seule, **Nouvelle opération · aperçu** permet uniquement de simuler le calcul.
- Dans la grille, l’enregistrement automatique valide les écritures dans l’ERP puis déclenche leur publication dans Excel. En cas d’attente, fermer le fichier Excel sans ressaisir la vente.
- En cas de blocage, vérifier la cellule indiquée dans Excel (A : date, C : vente, D : versement, E : solde). Pour un solde non calculé, recalculer la feuille dans Excel puis enregistrer. Pour un écart, contrôler les opérations d’origine plutôt que forcer la valeur attendue. Pour des doublons possibles, comparer les numéros de ligne signalés avant toute correction. Ne pas utiliser les archives pour remplacer un solde actuel différent.
- Saisir une désignation, la quantité et le **total de la ligne** en DA. L’unité automatique utilise le prix au kg du catalogue. En cas de tarif négocié, sélectionner le conditionnement explicitement. Les lignes libres sans correspondance stock restent limitées à l’aperçu.
- La désignation accepte aussi `3 croissance`, `2 sacs de 40 kg BV` ou `1 qtvl`. Quitter le champ pour répartir quantité et unité dans la grille. Si la quantité ou l’unité contredit une valeur déjà saisie, corriger la ligne avant de continuer.
- Les ventes du registre utilisent le stock disponible. Les désignations incertaines, prix inexpliqués et stocks insuffisants demandent une vérification.
- Coller directement plusieurs lignes dans la désignation ou saisir `1 bv 2400 et 3 croissance 12000` puis Entrée : le total est de 14 400 DA.
- Une désignation supplémentaire peut être associée manuellement à un produit fini. Les suggestions reprennent les dernières ventes confirmées du client, hors annulations. Ne pas valider une correspondance incertaine.
- Les ventes au comptant portent débit et versement sur la même ligne. Le versement réduit la dette et l’avance constitue un crédit client. Les nouvelles ventes de produits finis et matières premières, les versements et les avances saisis dans l’ERP sont détectés sur les fiches synchronisées même si le classeur n’a pas changé. Les bons contenant des matières premières ne sont pas modifiables comme des produits finis dans la grille.
- Pour annuler une opération active, cliquer sur sa ligne puis sur **Annuler l’opération**. Vérifier le solde proposé directement dans la grille. **Retour** ou **Échap** abandonne l’annulation ; la confirmation ajoute les lignes de contrepassation dans Excel.
- Le bouton d’impression concerne la page affichée. Sélectionner « Enregistrer au format PDF » dans la fenêtre d’impression. L’aperçu HTML n’est pas un rendu Excel au pixel près.

## Contrôle du compte client

Le rapprochement est automatique. Le calcul part du solde d’ouverture corrigé, ajoute les ventes du registre et soustrait les encaissements (ventes au comptant comprises une seule fois). Il vérifie les références des ventes, les bons groupés, les règlements, les sorties de stock, les annulations et les soldes successifs. Les nouvelles opérations conservent leurs lignes de contrôle débit/crédit dans le journal du registre, sans dupliquer les ventes ni générer une seconde comptabilité.

Un écart avec les données ERP bloque la validation. Le contrôle porte sur le registre de ce client, pas sur l’ensemble des écritures fournisseurs et des charges de l’entreprise.

## Reprise et incidents

La transaction PostgreSQL conserve l’opération métier et la demande de synchronisation ensemble. Le fichier est modifié après validation en base. Il n’existe pas de transaction atomique commune à PostgreSQL et au système de fichiers.

Quand le fichier est lisible, FABouanes simule l’ajout en mémoire avant de valider la transaction, y compris les lignes déjà en attente. Si une protection, une formule inconnue ou un manque de place empêche l’ajout, la nouvelle opération est refusée : elle ne modifie ni le solde ERP ni la file existante. Corriger le modèle, vérifier le rapprochement et refaire l’aperçu. Si le fichier est temporairement inaccessible, cette vérification est reportée à la synchronisation.

Si Excel est verrouillé ou indisponible, **ne pas ressaisir la vente**. Fermer Excel et revenir dans FABouanes. La reprise automatique traite les opérations dans l’ordre. Si FABouanes est fermé, la synchronisation reprend à la prochaine connexion de l’administrateur qui a sélectionné ce dossier. En cas de conflit, vérifier le dossier et les différences signalées sur la fiche. Les empreintes avant et après publication permettent la reprise après interruption.

Avant chaque remplacement effectué par FABouanes, la version précédente est sauvegardée et vérifiée dans `register-backups` sous le répertoire des données locales. Il s’agit d’une sauvegarde tournante par chemin, pas d’un deuxième registre actif. Elle ne remplace ni les sauvegardes périodiques ni l’historique des modifications externes.

## Modifications faites dans Excel

Avec un compte administrateur et l’écriture activée, enregistrer le classeur client dans Excel. FABouanes relit les ajouts enregistrés au retour dans la fenêtre et périodiquement quand elle reste visible, même si le classeur est encore ouvert et lisible. La lecture se fait toutes les 5 secondes dans la liste en attente d’Excel, sinon toutes les 30 secondes. Une saisie en cours empêche le rechargement de la grille. La publication ERP vers Excel attend la fermeture du fichier. Aucun service ne continue à importer une fois FABouanes fermé.

Les ajouts en fin de feuille sont importés dans l’ERP sans réécriture du fichier source. Un lot de 1 à 50 lignes est traité en une transaction par classeur. Une vente exige un produit unique du stock, une quantité et une unité déterminables, un tarif concordant et un stock suffisant. Pour un paiement seul, écrire **Versement** en B et le montant en D. Les soldes en E doivent être calculés et enregistrés par Excel. Les lignes au comptant doivent avoir le même montant en C et D.

Si les écritures et les soldes sont identiques, le contrôle mémorise la nouvelle version sans recréer d’opération. Un ajout incertain, un doublon possible ou un solde incohérent empêche l’import automatique du lot.

### Corriger ou supprimer des opérations dans Excel

1. Modifier ou supprimer une ou plusieurs opérations synchronisées après la première ouverture. Vérifier les soldes successifs en E, enregistrer et fermer Excel.
2. Revenir dans FABouanes. Si la grille du client est déjà ouverte et sans saisie en cours, elle affiche la correction. Sinon, cliquer sur le nom du fichier dans la notification. Comparer dans la grille les lignes à annuler et à enregistrer, les variations de stock et le solde final.
3. Cliquer sur **Confirmer la correction dans FABouanes** ou **Confirmer l’annulation dans FABouanes**. En cas d’échec, aucune modification du lot n’est validée dans l’ERP. Le fichier Excel reste celui enregistré par l’utilisateur.

Le rapprochement prend en charge jusqu’à 50 différences portant sur des opérations simples identifiables. Un versement inchangé dont seul le solde cumulé a changé conserve son identifiant. Les libellés de la grille, par exemple `1 sac (50kg) · Aliment Croissance`, sont reconnus si le produit et le tarif correspondent.

Pour une vente groupée, corriger un seul bon à la fois. Les articles doivent rester groupés avec une seule date et un seul mode de paiement. Le bon complet est vérifié puis remplacé ensemble. Pour corriger l’historique initial, utiliser la grille FABouanes. Les modifications externes de cet historique, les doublons ambigus et les réordonnancements nécessitent un rapprochement manuel. Une vente qui conserve un paiement lié ne peut pas être annulée. Si le classeur change entre l’aperçu et la confirmation, rouvrir le comparatif.

Les feuilles protégées, les cellules fusionnées, les formules cibles inconnues et les tableaux sans place disponible peuvent empêcher la publication. Ne pas éditer simultanément le fichier pendant la synchronisation. Les classeurs et la base doivent être sauvegardés et restaurés ensemble. Désactiver l’écriture avant toute restauration et contrôler les opérations en attente avant réactivation.
