# Registres clients Excel

## Choisir le dossier et saisir une vente

Dans la fenêtre Windows de FABouanes, administrateur connecté, ouvrir **Outils → Bons et registres → Clients → Choisir un dossier**. Sélectionner le dossier qui contient directement les fichiers .xlsx. Le dossier est mémorisé sur le poste, sans import ni copie des classeurs. Le choix actif est propre à la session. Depuis un navigateur, sélectionner un dossier déjà autorisé puis **Ouvrir**.

Après vérification de la sauvegarde et des soldes, associer la feuille au client ERP une seule fois via **Ajouter à la fin de cette feuille**. Une fois la feuille associée, la saisie des ventes est aussi disponible sous la grille : **Ajouter une ligne**, **Vérifier avant insertion**, puis confirmer. Les lignes sont ajoutées à la fin du registre, même si la page affichée est antérieure. Pour un versement ou une avance, utiliser **Nouvelle opération**. En cas de changement de dossier, rouvrir le bon classeur avant de reprendre une saisie.

## Activer sur un poste de test

Utiliser une base de test et un dossier dédié contenant des classeurs de test. Vérifier la sauvegarde de la base et des classeurs avant toute activation sur des données réelles.

1. Appliquer les migrations Alembic du projet jusqu’à `0023_register_sync` (démarrage avec migration ou `alembic upgrade head`).
2. Facultatif sous Windows : définir dans le fichier local `.env` un dossier par défaut, par exemple `FAB_REGISTER_DIR=C:/ERP/Registres-test`.
3. Laisser `FAB_REGISTER_WRITE=0` pour la consultation seule. Pour tester la synchronisation, choisir `FAB_REGISTER_WRITE=1`, puis redémarrer le serveur.
4. Avec le rôle administrateur, ouvrir **Outils → Bons et registres → Clients**. La liste est recalculée à chaque consultation. Elle ne parcourt pas les sous-dossiers. Les liens symboliques et fichiers temporaires Excel sont ignorés. L’onglet **Bons et PDF** reste accessible sans droits sur les classeurs.

Le chemin est celui du serveur FABouanes, pas du navigateur. Ne pas partager le même dossier entre plusieurs installations indépendantes. Le dossier doit être privé et accessible au seul compte applicatif et aux personnes autorisées à utiliser Excel.

## Première association

Dans la fiche du classeur, choisir la feuille, puis **Rapprochement et opérations ERP**. Une seule feuille peut être associée à un client et un seul classeur par client. Ne pas renommer ou déplacer un classeur associé : son identité dépend du dossier et du nom.

La reprise attend les colonnes A à E : date, désignation, montant à payer, versement, reste à payer. Les soldes doivent être calculés et enregistrés par Excel. Les dates absentes, les soldes incohérents, les doublons potentiels et les différences de solde sur un compte existant nécessitent un contrôle manuel. Ne pas inventer de date ou remplacer un solde non calculé par zéro.

Vérifier le client et le solde avant confirmation. La reprise conserve les opérations dans l’historique client, sans recréer des ventes, mouvements de stock ou paiements historiques. Les lignes déjà reconnues ne sont pas rejouées. Sur un compte vierge, le solde final Excel devient le solde d’ouverture ERP. Le dossier d’archives ne doit pas servir de reprise des soldes actuels.

## Opérations

- Ouvrir le classeur du client, sélectionner la feuille puis **Ajouter à la fin de cette feuille**. En lecture seule, **Nouvelle opération · aperçu** permet uniquement de simuler le calcul.
- Après association, vérifier les dernières lignes du classeur, le numéro de la prochaine ligne et le solde ERP. Saisir les articles, choisir **Vérifier l’opération**, puis **Insérer dans Excel et enregistrer dans l’ERP**. Le serveur tente la synchronisation après validation ERP et avant de réafficher la feuille. En attente, réessayer la synchronisation sans ressaisir la vente.
- En cas de date ou solde incohérent, vérifier la ligne indiquée dans Excel avant toute nouvelle tentative. Ne pas associer un ancien dossier à un compte actuel dont le solde ne correspond pas.
- Saisir une désignation, la quantité et le **total de la ligne** en DA. L’unité automatique utilise le prix au kg du catalogue. En cas de tarif négocié, sélectionner le conditionnement explicitement. Les lignes libres sans correspondance stock restent limitées à l’aperçu.
- La désignation accepte aussi `3 croissance`, `2 sacs de 40 kg BV` ou `1 qtvl`. Quitter le champ pour répartir quantité et unité dans la grille. Si la quantité ou l’unité contredit une valeur déjà saisie, corriger la ligne avant de continuer.
- Pour une vente ERP, la vérification déduit les quantités cumulées de chaque produit du stock disponible et affiche le solde client prévu. La confirmation reste nécessaire. Si le stock ou le solde a changé depuis la vérification, refaire le contrôle.
- Pour coller plusieurs lignes, ouvrir **Saisir plusieurs produits en une phrase** : `1 bv 2400 et 3 croissance 12000` donne 14 400 DA. Entrée dans la colonne du montant ajoute une ligne. Pour une opération ERP, Ctrl+Entrée demande la vérification, jamais la validation définitive.
- Une désignation supplémentaire peut être associée manuellement à un produit fini. Les suggestions reprennent les dernières ventes confirmées du client, hors annulations. Ne pas valider une correspondance incertaine.
- Vérifier l’aperçu, puis confirmer. Les ventes au comptant portent débit et versement sur la même ligne. Le versement réduit la dette et l’avance constitue un crédit client. Les ventes enregistrées ailleurs dans l’ERP ne sont pas exportées automatiquement par cet écran.
- L’annulation concerne la dernière opération synchronisée non annulée dans le registre. Elle ajoute des lignes de contrepassation dans Excel. Les opérations modifiées ou liées à un paiement doivent être vérifiées.
- Le bouton d’impression concerne la page affichée. Sélectionner « Enregistrer au format PDF » dans la fenêtre d’impression. L’aperçu HTML n’est pas un rendu Excel au pixel près.

## Reprise et incidents

La transaction PostgreSQL conserve l’opération métier et la demande de synchronisation ensemble. Le fichier est modifié après validation en base. Il n’existe pas de transaction atomique commune à PostgreSQL et au système de fichiers.

Quand le fichier est lisible, FABouanes simule l’ajout en mémoire avant de valider la transaction, y compris les lignes déjà en attente. Si une protection, une formule inconnue ou un manque de place empêche l’ajout, la nouvelle opération est refusée : elle ne modifie ni le solde ERP ni la file existante. Corriger le modèle, vérifier le rapprochement et refaire l’aperçu. Si le fichier est temporairement inaccessible, cette vérification est reportée à la synchronisation.

Si Excel est verrouillé ou indisponible, **ne pas ressaisir la vente**. Fermer Excel, vérifier le dossier, puis cliquer sur **Réessayer la synchronisation**. Les demandes sont traitées dans l’ordre. Le remplacement utilise un fichier temporaire dans le même dossier. Les empreintes avant et après publication permettent la reprise après interruption.

En cas de modification externe, comparer les différences. Une modification de présentation à écritures identiques peut être acceptée. Pour un ajout compatible avec une seule opération, ressaisir la ventilation, vérifier la date, les montants et les soldes puis confirmer : seul l’ERP est modifié. Les suppressions, corrections d’anciennes écritures et lots hétérogènes nécessitent un rapprochement manuel. Ne pas écraser le classeur.

Les feuilles protégées, les cellules fusionnées, les formules cibles inconnues et les tableaux sans place disponible peuvent empêcher la publication. Ne pas éditer simultanément le fichier pendant la synchronisation. Les classeurs et la base doivent être sauvegardés et restaurés ensemble. Désactiver l’écriture avant toute restauration et contrôler les opérations en attente avant réactivation.
