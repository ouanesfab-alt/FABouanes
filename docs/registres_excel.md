# Registres clients Excel

## Activer sur un poste de test

Utiliser une base de test et un dossier dédié contenant des classeurs de test. Vérifier la sauvegarde de la base et des classeurs avant toute activation sur des données réelles.

1. Appliquer les migrations Alembic du projet jusqu’à `0023_register_sync` (démarrage avec migration ou `alembic upgrade head`).
2. Définir dans le fichier local `.env` le chemin **absolu** du dossier, par exemple `FAB_REGISTER_DIR=C:/ERP/Registres-test`.
3. Laisser `FAB_REGISTER_WRITE=0` pour la consultation seule. Pour tester la synchronisation, choisir `FAB_REGISTER_WRITE=1`, puis redémarrer le serveur.
4. Avec le rôle administrateur, ouvrir **Registres clients**. La liste est recalculée à chaque consultation. Elle ne parcourt pas les sous-dossiers. Les liens symboliques et fichiers temporaires Excel sont ignorés.

Le chemin est celui du serveur FABouanes, pas du navigateur. Ne pas partager le même dossier entre plusieurs installations indépendantes. Le dossier doit être privé et accessible au seul compte applicatif et aux personnes autorisées à utiliser Excel.

## Première association

Dans la fiche du classeur, choisir la feuille, puis **Rapprochement et opérations ERP**. Une seule feuille peut être associée à un client et un seul classeur par client. Ne pas renommer ou déplacer un classeur associé : son identité dépend du dossier et du nom.

La reprise attend les colonnes A à E : date, désignation, montant à payer, versement, reste à payer. Les soldes doivent être calculés et enregistrés par Excel. Les dates absentes, les soldes incohérents, les doublons potentiels et les différences de solde sur un compte existant nécessitent un contrôle manuel. Ne pas inventer de date ou remplacer un solde non calculé par zéro.

Vérifier le client et le solde avant confirmation. La reprise conserve les opérations dans l’historique client, sans recréer des ventes, mouvements de stock ou paiements historiques. Les lignes déjà reconnues ne sont pas rejouées. Sur un compte vierge, le solde final Excel devient le solde d’ouverture ERP. Le dossier d’archives ne doit pas servir de reprise des soldes actuels.

## Opérations

- Sélectionner la date, le type et les produits du stock. Chaque montant saisi est le **total de la ligne** : `1 bv 2400 et 3 croissance 12000` donne 14 400 DA. Un tarif est en DA/kg.
- Une désignation supplémentaire peut être associée manuellement à un produit fini. Les suggestions reprennent les dernières ventes confirmées du client, hors annulations. Ne pas valider une correspondance incertaine.
- Vérifier l’aperçu, puis confirmer. Les ventes au comptant portent débit et versement sur la même ligne. Le versement réduit la dette et l’avance constitue un crédit client. Les ventes enregistrées ailleurs dans l’ERP ne sont pas exportées automatiquement par cet écran.
- L’annulation concerne la dernière opération synchronisée non annulée dans le registre. Elle ajoute des lignes de contrepassation dans Excel. Les opérations modifiées ou liées à un paiement doivent être vérifiées.
- Le bouton d’impression concerne la page affichée. Sélectionner « Enregistrer au format PDF » dans la fenêtre d’impression. L’aperçu HTML n’est pas un rendu Excel au pixel près.

## Reprise et incidents

La transaction PostgreSQL conserve l’opération métier et la demande de synchronisation ensemble. Le fichier est modifié après validation en base. Il n’existe pas de transaction atomique commune à PostgreSQL et au système de fichiers.

Si Excel est verrouillé ou indisponible, **ne pas ressaisir la vente**. Fermer Excel, vérifier le dossier, puis cliquer sur **Réessayer la synchronisation**. Les demandes sont traitées dans l’ordre. Le remplacement utilise un fichier temporaire dans le même dossier. Les empreintes avant et après publication permettent la reprise après interruption.

En cas de modification externe, comparer les différences. Une modification de présentation à écritures identiques peut être acceptée. Pour un ajout compatible avec une seule opération, ressaisir la ventilation, vérifier la date, les montants et les soldes puis confirmer : seul l’ERP est modifié. Les suppressions, corrections d’anciennes écritures et lots hétérogènes nécessitent un rapprochement manuel. Ne pas écraser le classeur.

Les feuilles protégées, les cellules fusionnées, les formules cibles inconnues et les tableaux sans place disponible peuvent empêcher la publication. Ne pas éditer simultanément le fichier pendant la synchronisation. Les classeurs et la base doivent être sauvegardés et restaurés ensemble. Désactiver l’écriture avant toute restauration et contrôler les opérations en attente avant réactivation.
