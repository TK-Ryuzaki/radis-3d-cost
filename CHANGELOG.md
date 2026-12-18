# Changelog

Les images suivent le versionnage sémantique. Les notes de chaque version sont reprises dans une Release GitHub et restent consignées ici.

## [Unreleased]

## [0.6.16] - 2026-12-18

### Ajouté

- Le Budget inclut la valeur estimée du stock matériel local, calculée à partir des quantités disponibles et du coût unitaire enregistré; les éléments archivés sont exclus.
- TigerStudio (`https://studio.tigersystem.io/`) est proposé dans **Sites externes** avec URL modifiable et affichage du bouton activable ou désactivable.
- Les réglages TigerSystem indiquent que les prix produits sont hors TVA et permettent à l’Admin d’ajouter un taux choisi au coût matière des nouveaux devis. Les prix manuels restent finaux; les documents déjà émis ne changent pas.

### Amélioré

- Le worker vérifie chaque catalogue une fois par heure et ne le met en file que si sa dernière réussite remonte à au moins 24 heures. Les catalogues ayant reçu une limitation HTTP 429 restent soumis au système de reprise différée existant; CREG et BCE gardent leur cadence quotidienne.

## [0.6.15] - 2026-12-18

### Corrigé

- Les aides de facturation et d’impression, le choix « Français » dans les réglages anglais et le nom accessible de la carte Stock sont maintenant traduits en anglais.

## [0.6.14] - 2026-12-18

### Ajouté

- Les pages Stock et Budget affichent le nombre de bobines, le poids restant cumulé et une valeur estimée du stock de filaments. En mode local, l’estimation répartit le coût enregistré au prorata du poids restant; avec TigerSystem, elle utilise le prix produit HT disponible. Les prix manquants rendent le total explicitement partiel et une indisponibilité TigerSystem n’empêche pas d’afficher le reste du Budget.

- Les paramètres de facturation distinguent le pays d’établissement (Belgique, France ou autre) et le régime de TVA pris en charge. La franchise belge ou française applique 0 % aux nouveaux devis et ajoute sa mention aux PDF; les factures à 0 % en régime normal demandent le motif et la mention correspondants.
- Les mentions françaises sont adaptées à la date du document : références du CGI jusqu’au 31 décembre 2026, puis références du CIBS qui entre en vigueur le 1er janvier 2027.
- Une facture à 0 % avec motif connu exige les numéros TVA de l’émetteur et du client pour l’autoliquidation et les livraisons intracommunautaires de biens. RADIS rappelle les limites de ses contrôles et les justificatifs à conserver.

- Les paramètres permettent de choisir TigerSystem comme source des filaments. Le connecteur lit les bobines, emplacements et prix HT de produit disponibles via Firebase/Firestore, chiffre le mot de passe dans le volume Docker, et ne recopie aucun identifiant externe ni secret dans les devis/factures. Les bobines externes sont proposées dans le calculateur, restent en lecture seule et ne sont pas déduites par les devis; le prix produit est indicatif, avec saisie d’un prix au kg s’il manque. Les matériels, catégories et leur historique restent locaux dans RADIS, accessibles et modifiables même en mode TigerSystem; les alertes de stock des matériels continuent de fonctionner.

- La sélection de bobines peut maintenant envoyer jusqu’à 200 étiquettes QR ou descriptives à la file du worker, une par une, avec une progression visible dans Stock et dans le suivi des tâches.
- Les paramètres Brother QL proposent un test d’impression séparé pour le QR rond et l’étiquette descriptive 17 × 54 mm. Le test utilise l’adresse et le modèle saisis, imprime un exemple fictif et ne sauvegarde pas les réglages.
- L’étiquette 17 × 54 mm utilise maintenant un code-barres Code 128 qui remplace la ligne d’ID minuscule. Un scanner configuré pour envoyer Entrée peut le lire dans la recherche Stock et ouvrir la fiche de la bobine.

### Amélioré

- Quand l’imprimante correspondant au format est configurée, le tableau des bobines affiche son bouton d’impression et masque le lien PDF de ce même format.
- Les impressions groupées s’arrêtent sur la première erreur et conservent les bobines restantes sélectionnées; une étiquette à l’état incertain n’est jamais relancée automatiquement.
- Les accents français sont rendus avec une police Unicode; le texte long est réduit puis tronqué proprement pour tenir sur l’étiquette. Le favicon du site apparaît sur l’étiquette quand il est configuré, avec l’icône RADIS par défaut.
- Le code-barres Code 128 17 × 54 mm utilise davantage la largeur, tout en gardant sa zone de silence; le favicon est agrandi et la légende imprimée supprimée.

### Corrigé

- Les totaux et factures du Budget ne sont plus retardés par une lecture lente de TigerSystem : la valorisation est chargée par une requête séparée, réutilisée pendant la pagination et le changement de période. Le bouton Actualiser relance aussi cette lecture.
- Si la source de stock change pendant la lecture de la valorisation, la carte Budget adopte la nouvelle source et ses données au lieu de rester en chargement.
- Le poids restant total s’affiche en grammes sous 10 g, afin que les petits restes ne s’arrondissent plus à 0,00 kg.
- L’interface et la documentation précisent que le CSV RADIS est un export d’inventaire qui ne remplace pas une sauvegarde complète de la base et des volumes.

- Lors d’un renvoi d’e-mail, un lien invité précédent reste valide après un refus SMTP; il est révoqué uniquement après confirmation du nouvel envoi. Un résultat SMTP incertain conserve les deux liens utilisables.
- Le CSV complet RADIS passe au format version 2 : les textes risqués pour les tableurs sont encodés de manière réversible, les SKU et notes longues sont restaurés sans apostrophe ajoutée ni troncature. Le format version 1 reste importable.
- Les factures annulées ne sont plus proposées pour déduire le stock; l’API refuse aussi une consommation même si un ancien écran envoie encore leur identifiant.
- La modification descriptive d’un devis conserve désormais les matières TigerSystem historiques sans exiger une nouvelle connexion; une modification de prix requiert une nouvelle bobine ou un prix manuel explicite, sans enregistrer l’identifiant externe dans le devis.
- Le prix TigerSystem privilégie l’identifiant produit, puis le SKU, puis les attributs descriptifs; une ambiguïté au niveau prioritaire n’est pas masquée par un résultat plus faible.
- Le client OIDC d’Authlib utilise HTTPX2 dans l’image Python 3.12; HTTPX reste installé pour la compatibilité des outils de test.
- L’endpoint de test d’impression charge les paramètres du site avant de produire l’étiquette descriptive; il ne renvoie plus une erreur 500.
- La mise à jour des anciens PDF ne fabrique pas une justification pour une facture à 0 % qui n’en avait pas enregistré; elle signale le blocage et conserve le document existant.
- Modifier uniquement la description, le client ou la validité d’un ancien devis conserve le calcul, les tarifs, la devise et le taux de change d’origine dans son JSON et son PDF. Les nouveaux devis continuent d’utiliser les réglages actuels.

### Sécurité

- Le pont Brother n’accède plus à `/data`; il partage seulement un jeton et une liste d’adresses d’imprimantes via des volumes dédiés en lecture seule. Compose isole le pont de PostgreSQL et Redis et l’application limite les destinations d’impression aux IP configurées. Le pare-feu NAS peut restreindre le trafic aux IP des imprimantes sur TCP 9100.
- Les Compose Release utilisent des images applicatives versionnées et des empreintes pour les images de base Python, PostgreSQL, Redis et Alpine; Dev conserve les tags mobiles pour les essais et produit aussi des tags SHA immuables.
- Les instantanés de devis et factures n’enregistrent qu’une liste explicite de réglages nécessaires aux documents; le secret OIDC et les réglages de connexion ne sont plus repris.
- Les jetons et inventaires TigerSystem expirés sont purgés et leurs caches ont une taille maximale; les changements de compte invalident le cache, les tests de connexion ne gardent pas leur session, et les appels refusent les redirections HTTP.
- Les lectures TigerSystem nécessaires à un devis ont lieu avant le verrou transactionnel PostgreSQL.
- Les GitHub Actions sont épinglées à leur SHA de commit et les images de l’application et du pont Brother sont analysées avec Trivy dans la validation CI.
- Les paramètres du récapitulatif interne précisent les données de stock et de factures qui sont envoyées aux destinataires configurés.

## [0.6.13] - 2026-12-17

### Ajouté

- TigerSystem peut servir de source externe en lecture seule pour les filaments. Le connecteur récupère les bobines et les emplacements; le prix HT produit est utilisé s’il est disponible, sinon un prix au kg peut être indiqué dans le devis. Le mot de passe est chiffré dans le volume de données et les identifiants externes ne sont pas copiés dans les devis ou factures.

### Amélioré

- TigerSystem remplace uniquement l’inventaire des filaments. Le stock matériel, ses catégories et son historique restent locaux à RADIS et modifiables; les alertes de stock bas des matériels continuent de fonctionner.
- Si l’inventaire TigerSystem ne peut pas être chargé, les matériels et leur historique restent accessibles et un message indique l’échec de chargement des filaments.

## [0.6.12] - 2026-12-08

### Ajouté

- Les paramètres de facturation distinguent le pays d’établissement et le régime de TVA. RADIS prend en charge la franchise des petites entreprises en Belgique et la franchise en base en France, avec les mentions correspondant au pays et à la date du document.
- Pour une facture à 0 % en régime normal, l’utilisateur peut choisir l’autoliquidation, une livraison intracommunautaire, une exportation, une prestation B2B hors du pays d’établissement ou un autre motif. Les numéros de TVA requis sont demandés; RADIS rappelle les contrôles et justificatifs qui restent à la charge de l’entreprise.
- Les paramètres permettent de choisir le tarif électrique par défaut des nouveaux devis, de définir un tarif personnel et d’ajouter une description aux frais personnalisés. La description est imprimée sur les devis et factures. Les quantités initiales et seuils des matériels sont des nombres entiers.

### Amélioré

- Une modification limitée à la description, au client ou à la validité d’un ancien devis conserve le calcul, les tarifs, la devise et le taux de change d’origine dans le JSON et le PDF. Modifier un paramètre de calcul déclenche son recalcul; un nouveau devis utilise les réglages actuels.
- Après émission d’une facture, son numéro et son PDF restent visibles même si l’envoi de l’e-mail échoue. L’interface permet de relancer uniquement l’e-mail.
- La file d’impression des étiquettes reprend le lot d’origine après expiration de session ou réponse perdue, sans créer un second lot ni transmettre une étiquette deux fois.

### Corrigé

- Authlib utilise HTTPX2 sous Python 3.12.
- La migration d’une ancienne facture à 0 % sans motif sauvegardé ne fabrique pas de justification légale; elle signale le blocage et conserve le PDF existant.


## [0.6.11] - 2026-12-08

### Ajouté

- La sélection de bobines peut envoyer jusqu’à 200 étiquettes QR ou descriptives à la file du worker, une par une, avec une progression visible dans Stock et dans le suivi des tâches.

### Amélioré

- Quand l’imprimante correspondant au format est configurée, le tableau des bobines garde le bouton d’impression et masque le lien PDF de ce même format.
- En cas d’erreur, la file s’arrête et conserve les bobines restantes sélectionnées. Une étiquette à l’état incertain n’est pas relancée automatiquement; l’état de la file indique l’acceptation par le service d’impression, pas la sortie physique.

## [0.6.10] - 2026-12-08

### Amélioré

- Le code-barres Code 128 17 × 54 mm utilise presque toute la largeur avec une zone de silence de sécurité. Le favicon est agrandi, la légende imprimée supprimée et l’étiquette test emploie un identifiant fictif de longueur réaliste.

## [0.6.9] - 2026-12-07

### Corrigé

- L’endpoint de test d’impression charge les paramètres du site avant de produire l’étiquette descriptive; il ne renvoie plus une erreur 500.

## [0.6.8] - 2026-12-07

### Ajouté

- Les étiquettes 17 × 54 mm utilisent un code-barres Code 128 compact à la place de l’identifiant en petits caractères; les étiquettes rondes conservent leur QR. Le lecteur de code-barres peut ouvrir la fiche de la bobine depuis la recherche Stock.

### Amélioré

- Les étiquettes rendent les accents français, réduisent puis raccourcissent proprement les textes trop longs, et affichent le favicon du site ou l’icône RADIS par défaut. Les PDF, l’impression directe et l’étiquette test descriptive partagent le même rendu.

## [0.6.7] - 2026-12-07

### Ajouté

- Depuis la page Stock, les étiquettes QR rondes et descriptives 17 × 54 mm peuvent être envoyées directement aux imprimantes Brother QL sur le réseau privé.
- Les deux formats se configurent séparément avec leur adresse IP, leur activation et leur profil Brother. Les modèles QL-810Wc et QL-820NWBc utilisent les profils d’impression QL-810W et QL-820NWB.
- Chaque configuration propose un bouton de test qui envoie une étiquette fictive selon les valeurs saisies sans enregistrer le reste des paramètres.
- Un pont d’impression Docker isolé et protégé transmet les étiquettes aux imprimantes sur TCP 9100 sans publier de port sur l’hôte. L’image du pont est publiée avec sa propre balise versionnée dans GHCR.

### Amélioré

- Les anciennes configurations d’une imprimante sont reprises pour les deux formats afin de conserver le réglage existant après mise à jour.
- Le guide d’installation et le guide utilisateur expliquent la configuration réseau, les rouleaux attendus et les tests d’impression.

## [0.6.6] - 2026-12-07

### Corrigé

- Une modification de devis écrit les nouveaux PDF et JSON avant de rendre la version active. Si la génération ou l’écriture échoue, l’ancienne version reste accessible et la modification peut être retentée.
- Après une déduction de stock liée à un devis, les grammes et les bobines de ce devis ne peuvent plus être modifiés; le document ne peut donc pas diverger des mouvements déjà enregistrés.
- Les mouvements de bobines refusent les poids plus précis que 0,01 g avec un message clair, au lieu de laisser le solde et le journal diverger par arrondi.
- L’export CSV RADIS complet est versionné et les colonnes sont lues par leur en-tête. Les anciens CSV RADIS non versionnés de v0.6.5 sont bloqués avant import; les conflits de données empêchent la confirmation et les doublons n’ajoutent aucun mouvement.

## [0.6.5] - 2026-12-05

### Corrigé

- Les totaux HT et TVA sont calculés au niveau du lot et conservés dans les devis et factures; le prix unitaire arrondi n’est plus remultiplié dans le Budget.
- Les documents historiques sans total HT utilisent leur total TTC et leur taux de TVA pour retrouver le montant HT dans le Budget et dans les PDF régénérés.
- Le Budget conserve les bons montants dans les lignes de factures, les indicateurs et le graphique mensuel, que la facture soit en attente ou payée.
- Une déduction liée à un document additionne les grammes en décimal exact : vider une bobine exactement à zéro fonctionne, une sortie supérieure au solde est refusée et une seconde déduction du document reste bloquée.
- Les saisies de stock acceptent la virgule ou le point décimal en français; une valeur mal formée affiche une erreur et ne crée pas de mouvement.
- La quantité d’un frais personnalisé ne remplace plus le nombre de pièces du devis.

### Amélioré

- L’aperçu et les PDF indiquent le total HT du lot et le montant de TVA en plus des prix unitaires et du total TTC.

## [0.6.4] - 2026-12-04

### Amélioré

- Les catalogues respectent `Retry-After` et les en-têtes `X-RateLimit-Reset` / `RateLimit-Reset`; un HTTP 403 n’est traité comme une limitation que si `X-RateLimit-Remaining` indique un quota épuisé.
- Les reprises combinent le délai annoncé par le fournisseur avec un backoff exponentiel et une gigue positive aléatoire, sans retenter avant la date demandée. En l’absence d’en-tête utile, le worker conserve son délai de secours.
- Les appels de catalogue restent séquentiels et une seule tâche d’actualisation peut s’exécuter à la fois.
- L’interface montre la vraie échéance planifiée par le worker au lieu du délai de 60 secondes indiqué par l’erreur brute.

## [0.6.3] - 2026-12-03

### Corrigé

- Prusament est importé depuis son API GraphQL publique avec pagination; les références reconnues enregistrent leur poids, prix EUR, couleur et disponibilité.
- UltiMaker utilise son API Magento GraphQL publique et importe les filaments et variantes tarifés avec SKU, devise et poids indiqué sur les fiches.
- ColorFabb utilise les pages Magento publiques paginées, y compris les prix, tailles de bobine, SKU et disponibilités des variantes configurables. L’import ne fait pas une requête supplémentaire par produit.
- Les réponses HTTP 429 des API GraphQL suivent la même reprise différée par le worker que les autres catalogues; le dernier catalogue valide est conservé pendant l’attente.

## [0.6.2] - 2026-12-03

### Amélioré

- La recherche de catalogues reconnaît désormais les 41 marques demandées. Des liens de boutique officiels sont préremplis pour Bambu Lab, SUNLU, eSUN, Polymaker (y compris Panchroma), Overture, Hatchbox, Eryone, Geeetech, JAYO, Creality, ELEGOO, Anycubic, Flashforge, Raise3D, Fillamentum, ArianePlast, Recreus, 3DXTech, Protopasta, Amolen, Cookiecad, Fiberlogy, Francofil, Nanovia, Prusament, UltiMaker, Zortrax, FormFutura, ColorFabb, Spectrum, Rosa3D, Extrudr, MatterHackers, NinjaTek et igus.
- Des adaptateurs WooCommerce publics prennent en charge Fiberlogy, Francofil et Nanovia, avec lecture paginée des produits et variantes, extraction des prix/devise et du poids, et filtre des granulés et consommables hors filament.
- Une détection WooCommerce générique et une lecture de secours des offres Schema.org élargissent la prise en charge quand une boutique ne propose pas de flux Shopify, eSUN/Magento ou ArianePlast/PrestaShop.
- La devise PLN est disponible pour les prix d’achat de catalogues et convertie en EUR avec les taux BCE; elle n’est pas ajoutée aux devis ni factures.
- Les autres marques reconnues ne sont plus confondues avec une saisie inconnue : l’assistant demande une URL publique lorsqu’aucun profil de boutique fiable n’est préconfiguré et rappelle les plateformes d’import prises en charge.

## [0.6.1] - 2026-12-03

### Ajouté

- Paramètres > Sites externes permet de configurer l’URL Manyfold et de choisir si son raccourci s’affiche dans le header; il s’ouvre dans un nouvel onglet pour les utilisateurs connectés.
- Le pied de page relie les notes de la version installée et affiche la licence PolyForm Noncommercial 1.0.0, que l’application soit à jour ou non.
- Paramètres > Catalogues propose une recherche asynchrone par marque ou URL publique. Elle inspecte le sitemap et affiche les collections/fiches produit reconnues, leur nombre de références tarifées, la devise et le marché avant ajout.
- Les fiches Shopify peuvent être ajoutées directement comme source, ce qui permet d’intégrer un produit absent de sa collection principale, comme PETG Basic.

### Corrigé

- Le champ Nom des matériels accepte du texte libre et ne suggère que les matériels déjà enregistrés; le catalogue de filaments ne fournit plus de suggestions dans cette section.
- En cas d’échec d’actualisation, l’état du catalogue indique aussi la date et l’heure de sa dernière réussite connue.
- Les échecs de catalogue sont signalés par un voyant dans l’en-tête du panneau; ils ne sont plus répétés dans le bandeau orange de la page principale.
- Les utilisateurs non-Admins ne voient plus le bouton d’actualisation manuelle des catalogues. Les endpoints de recherche et d’actualisation restent protégés côté serveur.
- Les HTTP 429 interrompent les requêtes vers la boutique et programment une reprise dans le worker selon `Retry-After`, avec temporisation croissante si le fournisseur limite encore les accès. La reprise ne recharge que les sources concernées et conserve les derniers prix valides.
- Après une modification d’URL sur la même ligne, l’ancien catalogue est conservé si la nouvelle adresse échoue. Après réussite, les anciennes références absentes sont archivées; les sources retirées ou désactivées sont conservées indisponibles.

### Amélioré

- Les liens et boutons du menu principal sont plus grands et restent confortables à lire sur ordinateur, tablette et mobile.

## [0.6.0] - 2026-12-02

### Ajouté

- Une page **Alertes** affiche les stocks bas aux groupes GestionStock/Admin et les factures en retard aux groupes Facturation/Budget/Admin.
- Les bobines peuvent alerter par poids individuel ou par poids total d’une matière; les matériels utilisent leur seuil minimum. Une alerte de stock se réarme après un retour au-dessus du seuil puis une nouvelle baisse.
- Paramètres > Notifications permet d’activer les alertes, de définir des adresses internes et de choisir un récapitulatif quotidien, hebdomadaire ou sur certains jours. Le courriel regroupe les alertes actives en BCC et ne contient ni adresse client ni lien invité.
- Les envois SMTP de devis/factures sont traités par le worker avec état, relance manuelle limitée et protection contre les doublons en cours. Les imports et exports volumineux du stock affichent leur progression.
- Un compteur discret signale les échecs et envois incertains près des liens Devis/Factures; seuls les groupes autorisés et Admin le voient.
- Le worker nettoie les sessions expirées, les liens invités expirés depuis 30 jours et les fichiers temporaires de stock de plus de 7 jours; les documents PDF conservés ne sont pas touchés.

### Amélioré

- Le worker réconcilie les alertes une fois par jour; les modifications de stock et de facture les recalculent aussi immédiatement. Les factures payées, annulées ou dont l’échéance est repoussée disparaissent tout de suite.
- Un envoi d’e-mail resté sans confirmation est marqué comme incertain et n’est pas renvoyé automatiquement, pour éviter les doublons.
- Les imports et exports volumineux exposent le pourcentage et le nombre d’éléments traités; un import échoué peut être relancé tant que son fichier temporaire est conservé.
- Le worker vérifie les releases publiques GitHub au plus une fois toutes les 6 heures et partage le résultat via Redis; les pages ne contactent plus GitHub.
- Le contrôle de version utilise les requêtes conditionnelles ETag/Last-Modified et respecte `Retry-After` ainsi que la fenêtre de limite GitHub, avec reprise exponentielle bornée en cas d’erreur.

## [0.5.0] - 2026-12-02

### Ajouté

- La page Compte affiche en lecture seule les claims de profil OIDC et les groupes RADIS attribués à l’utilisateur connecté.
- La page Système classe les tâches en onglets Réussies, En cours et Échecs, avec compteur et pagination responsive de cinq tâches par page.

### Amélioré

- OIDC demande le FQDN exact du répertoire. Les installations existantes doivent le renseigner avant la prochaine connexion SSO; les suffixes LDAP configurés sont retirés des noms et groupes avant l’attribution des rôles, et le nom affiché privilégie le claim `name`.
- Les claims de profil sont conservées côté serveur dans PostgreSQL; les claims de protocole et jetons ne sont pas inclus dans le cookie de session.
- Le fournisseur est présenté sous le nom standard « OIDC (OpenID Connect) », sans spécialisation Synology.
- Après une actualisation ou une migration totalement réussie, les anciens échecs et traitements partiels de même type sont retirés de la liste des tâches; les exécutions réussies restent visibles.
- L’aide des proxies explique comment reconnaître le pair réseau direct dans les journaux, y compris si Docker ou NAT substitue une passerelle, et recommande de limiter le port publié au proxy inverse.

### Sécurité

- Les claims OIDC de profil sont nettoyées et limitées; les claims de protocole et les clés faisant référence aux jetons, secrets, mots de passe ou autorisations sont exclues.
- Une migration PostgreSQL ajoute le stockage serveur des claims pour les comptes OIDC existants.

## [0.4.8] - 2026-12-02

### Amélioré

- Uniformise la taille et l’alignement de toutes les cases à cocher, en conservant l’interrupteur d’envoi de facture.
- Le worker vérifie l’ancienneté des sources toutes les heures et ne met une actualisation automatique en file que si la dernière réussite et la dernière tentative datent d’au moins 12 heures. La vérification et sa réservation survivent aux redémarrages.
- Les requêtes HTTP 429 respectent `Retry-After`, appliquent des reprises exponentielles bornées et arrêtent une source qui reste limitée; les fiches produits eSUN et Shopify sont lues séquentiellement pour réduire les pointes.
- Retire `REFRESH_ON_START` du compose et du modèle `.env`; le worker décide automatiquement si une actualisation est due.

## [0.4.7] - 2026-12-02

### Corrigé

- La connexion OIDC récupère aussi les claims de l’endpoint UserInfo et ne les accepte que si son `sub` correspond au sujet vérifié dans le jeton d’identité.
- En cas de refus lié aux groupes, le journal serveur indique désormais les groupes reçus et ceux attendus, sans journaliser de jeton ni de secret.
- Le scope OIDC par défaut est compatible avec les scopes Synology annoncés (`openid email groups`); les scopes non annoncés par un fournisseur sont retirés de la demande, y compris pour les réglages déjà enregistrés.

## [0.4.6] - 2026-12-02

### Corrigé

- Les cases à cocher ont maintenant une taille compacte et s’alignent avec leur libellé, notamment dans les réglages OIDC, les restrictions IP, les utilisateurs, les devis et le stock.

## [0.4.5] - 2026-12-01

### Corrigé

- Les bobines archivées après suppression ne bloquent plus leur réimportation depuis InvenTree ou un export RADIS; l’historique des anciennes bobines est conservé et les doublons sont toujours écartés parmi les bobines actives.
- La contrainte d’unicité des références externes s’applique uniquement aux bobines actives, avec une migration automatique du schéma PostgreSQL.

## [0.4.4] - 2026-12-01

### Corrigé

- Les poids de bobines acceptent désormais les valeurs décimales au dixième de gramme, y compris à l’import, à la création et à l’édition; les bobines jusqu’à 100 kg sont prises en charge.

### Ajouté

- La sélection de plusieurs bobines permet leur suppression groupée, avec confirmation et conservation des bobines ayant un historique.

## [0.4.3] - 2026-12-01

### Corrigé

- eSUN : lit les configurations Magento et importe les coloris, prix et formats des variantes; le poids standard est interprété depuis la référence plutôt que depuis des caractéristiques techniques sans rapport.
- Polymaker : reprend les variantes structurées de la fiche publique lorsque l’API produit Shopify répond 429, avec une actualisation séquentielle et des reprises limitées.
- ArianePlast : utilise son catalogue PrestaShop avec pagination et lecture des prix, poids et variantes au lieu des points d’accès Shopify.

## [0.4.2] - 2026-12-01

### Modifié

- Les nouvelles installations commencent sans imprimante, filament, prix, tarif électrique, identité légale ou coordonnées de démonstration. Les données de calcul doivent être actualisées ou saisies dans les paramètres.
- Les taux par défaut de TVA, main-d’œuvre et échec commencent à zéro, et l’interface signale clairement les tarifs manquants.
- Le contrôle de version valide et relie exclusivement les releases publiques de `TK-Ryuzaki/radis-3d-cost`; aucun jeton GitHub n’est requis.
- Le modèle `.env.example` ne contient plus de valeur de remplacement pouvant être confondue avec un vrai mot de passe.

## [0.4.1] - 2026-12-01

### Publication

- Prépare le dépôt public `radis-3d-cost` avec les branches de collaboration `Dev` et de distribution `Release`.
- Le contrôle de version consulte désormais les releases du dépôt public sans exiger de jeton GitHub.
- La validation de la branche `Release` construit et publie l’image GHCR ainsi que la release GitHub correspondante.
- Le code RADIS original est placé sous PolyForm Noncommercial 1.0.0; les composants tiers gardent leurs propres licences.

## [0.4.0] - 2026-12-01

### Ajouté

- L’onglet **Paramètres → Système** conserve les 100 dernières tâches du worker dans Redis, montre les erreurs et résultats partiels, et permet de relancer uniquement les actualisations de sources et migrations documentaires reconnues.
- Ajoute un contrôle post-mise à jour accessible à Admin pour vérifier PostgreSQL, la version du schéma, les réglages, l’accès aux fichiers JSON/PDF, Redis et la présence du worker.
- Les pages Paramètres et les diagnostics système prennent en charge le français et l’anglais pour ces nouvelles fonctions.

### Sécurité

- La relance ne peut pas exécuter de chemin de tâche fourni par l’utilisateur; elle utilise une liste fixe de tâches internes et exige un état en échec ou partiel.
- L’historique n’expose que le résumé de l’exception et masque les paramètres d’URL et les valeurs ressemblant à des secrets.
- Le contrôle des documents ne lit que les fichiers situés dans les répertoires documentaires autorisés et refuse les liens symboliques.

## [0.3.1] - 2026-12-01

### Corrigé

- La migration documentaire applique maintenant le logo actuellement configuré aux devis et factures archivés; chaque PDF remplacé est conservé dans les archives.
- Le panneau de maintenance des documents précise que le logo actuel sera appliqué lors de la mise à jour.

## [0.3.0] - 2026-12-01

### Ajouté

- Sécurise les liens invités avec un code d’identification aléatoire unique, envoyé avec la référence par e-mail; seul son condensat est conservé en base.
- Ajoute le groupe **Budget** avec un contrôle d’accès indépendant pour la page et l’API du budget, y compris les mappings Authentik et OIDC.
- Affiche la durée de consultation en ligne dans les devis, factures et e-mails, et décrit dans les paramètres sa portée (l’historique interne reste conservé).

### Amélioré

- Remplace la case d’envoi de facture par un interrupteur accessible aligné avec son libellé.
- Permet de créer un devis sans adresse e-mail; le bouton d’envoi l’enregistre sans envoi si l’adresse est absente.
- À la mise à jour, révoque les anciens liens invités qui ne possèdent pas de code; renvoyer le devis ou la facture pour créer une nouvelle invitation sécurisée.

## [0.2.9] - 2026-12-01

### Amélioré

- Complète les traductions anglaises des pages de devis, factures, compte, paramètres, stock et budget, y compris les messages de validation et attributs d’aide.
- La devise du site et des nouveaux documents peut être EUR, USD, GBP, CHF, CAD, AUD ou JPY; les taux BCE sont utilisés pour les calculs et les documents gardent leur devise, leur taux et leur langue.
- Ajoute les guides d’installation Docker/Portainer/Caddy et de paramétrage utilisateur, reliés depuis le README.
- Ajoute `APP_BIND_IP` au Compose pour permettre à Caddy sur un autre hôte d’accéder au port applicatif via le réseau local.

### Sécurité

- Les nouvelles bases PostgreSQL exigent un secret initial unique pour le compte Admin; le mot de passe public `admin` n'est plus créé.
- Le serveur recalcule les coûts machine, main-d’œuvre, TVA, énergie configurée et tarifs de stock à partir des données persistées, sans faire confiance aux valeurs protégées du navigateur.
- Authlib passe à une version corrigée des avis signalés par `pip-audit`; le flux BCE utilise `defusedxml` avec une limite de taille dédiée.
- Le parseur BCE refuse explicitement les DTD et entités; les API JSON sont plafonnées à 1 Mio et les imports/téléversements gardent leurs limites dédiées.
- Les requêtes SQL dynamiques utilisent les identifiants psycopg composables et les valeurs restent paramétrées. L'en-tête HSTS est ajouté aux réponses.

### Tests

- Ajoute des tests des conversions pour les sept devises disponibles, des valeurs de calcul faisant autorité côté serveur et du rejet des DTD/entités XML.

## [0.2.8] - 2026-11-30

### Ajouté

- Les paramètres définissent le tarif horaire de main-d’œuvre, le taux d’échec par défaut et une liste de frais prédéfinis réutilisables dans les devis.
- Sur la page principale, le taux de main-d’œuvre est en lecture seule, le taux d’échec reste ajustable et la TVA propose le taux configuré ou 0 %.

### Corrigé

- L’ajout d’une matière ajoute uniquement la nouvelle ligne au tableau; les lignes déjà saisies restent intactes.

## [0.2.7] - 2026-11-30

### Ajouté

- Le Budget récapitule le prix d’achat configuré pour chaque machine et leur total en euros.
- Les pages Devis et Factures affichent leurs archives par tranches de 25 documents, avec recherche et filtres conservés.

### Corrigé

- Le résumé du calculateur passe sous le formulaire quand l’écran ou la taille du texte ne permet plus une grille à deux colonnes.
- Les formulaires, l’en-tête, les tableaux et les filtres s’adaptent mieux aux écrans étroits; les tableaux larges restent consultables avec défilement horizontal.

## [0.2.6] - 2026-11-29

### Ajouté

- Réglages globaux d’apparence dans les paramètres : tailles de texte, largeur du contenu et densité d’espacement, avec des valeurs validées côté serveur.
- Le Budget permet de choisir une période mensuelle (par défaut janvier à décembre de l’année en cours), sépare le montant hors TVA et la TVA, et filtre ses graphiques et listes sur cette période.
- Les tableaux de bobines, matériels et historique du stock sont paginés; la référence fabricant réutilise le champ SKU existant des matériels.

### Amélioré

- Les graphiques du Budget affichent les échelles monétaires et des montants mensuels au survol.
- L’état des catalogues de la page d’accueil se replie par défaut; le badge d’état des sources n’a plus de fond opaque dans l’en-tête.

## [0.2.5] - 2026-11-29

### Ajouté

- Vérification des releases GitHub avec avertissement de mise à jour et numéro de version dans le pied de page; le jeton privé facultatif est configuré dans `.env`.
- Fuseau horaire IANA configurable pour les références, dates, affichages et horaire quotidien du worker; l'horloge reste celle du serveur Docker/NAS.
- Graphiques mensuels de dépenses et de factures sur 12 mois, avec sélection de devise.

### Amélioré

- La migration répare les Lot/ID vides ou en double sans supprimer de bobine, puis impose l'unicité en base; les nouveaux lots vides obtiennent un identifiant automatique et les doublons saisis sont refusés.
- L'édition complète des bobines et matériels se fait dans le bouton **Détails**; les quantités corrigées créent un mouvement d'historique, et les tableaux ne contiennent plus de champs éditables.
- Les catégories de matériel sont repliées par défaut et l'ajout ne dépend plus d'un formulaire détaché après la requête.
- Le Budget filtre et pagine les factures et achats côté serveur, par 25 lignes, au lieu de charger l'historique entier.

## [0.2.4] - 2026-11-28

### Ajouté

- Import de bobines au format CSV, TSV, XLSX et JSON, avec prise en charge des colonnes InvenTree et des exports Spoolman courants.
- Export du stock de filaments en CSV RADIS, Spoolman et InvenTree.
- Recherche et filtres par marque, matière et emplacement pour les bobines; recherche et filtres par catégorie et emplacement pour les matériels; filtres de l’historique par texte et type de mouvement.
- Gestion des catégories de matériels; une catégorie supprimée laisse ses matériels sans catégorie.
- Accueil personnalisé avec message selon l’heure, nom affiché et horloge en direct; avertissement visible lorsqu’un administrateur est connecté.

### Amélioré

- Les importations conservent chaque bobine séparément, décomposent les quantités InvenTree, utilisent un poids par défaut configurable et ignorent les identifiants déjà importés.
- Les indicateurs d’actualisation passent au vert, à l’orange ou au rouge selon l’état réel des catalogues; l’état global se trouve sous le bouton d’actualisation.
- Les catalogues suppriment les références dupliquées, ignorent les URL configurées plusieurs fois et privilégient le flux Shopify groupé; les boutiques qui le bloquent repassent aux fiches produit avec quatre requêtes simultanées au maximum.

## [0.2.3] - 2026-11-28

### Corrigé

- Import de `connect_database` dans les routes de stock; il manquait et faisait échouer la lecture et les mouvements du stock avec une erreur 500.

## [0.2.2] - 2026-11-28

### Corrigé

- Les erreurs des routes ne sont plus renvoyées à tort comme une indisponibilité du service d’authentification; elles sont journalisées comme erreurs internes.
- Les PDF de devis version 2 migrent vers la ligne « Établi par » de la version 3.
- Les factures version 4 migrent vers les coordonnées de contact de la version 5.
- Ajout du stock de filaments comme source sélectionnable dans **Marque / catalogue** sur la page du calculateur.

## [0.2.1] - 2026-11-28

### Corrigé

- Ajout de `httpx`, requis par le client OpenID Connect d'Authlib, afin que l'application démarre correctement dans l'image Docker.

## [0.2.0] - 2026-11-28

### Ajouté

- Identité configurée du site (favicon, logo, titre de navigateur et titre des pages) sur toutes les pages, avec les valeurs intégrées comme valeurs de repli.
- Historique de dernière connexion, adresse IP et pays visible aux administrateurs pour les comptes locaux et SSO.
- Connexion de secours réservée aux comptes Admin locaux lors de l’utilisation d’Authentik ou d’OIDC Synology; restriction IP/CIDR facultative, désactivée par défaut.
- Factures d’achat et numéros de série des machines, visibles uniquement aux administrateurs.
- Liens invités temporaires pour consulter un devis ou une facture et télécharger son PDF, transmis par e-mail avec contrôle de référence, jeton haché, expiration, révocation et limitation de débit.
- Coordonnées de contact dans les PDF de devis et de facture.
- Groupe `GestionStock`, inventaire de filaments et de matériel, emplacements, historique d’achats et de sorties, liaison des bobines aux devis et déduction manuelle après fabrication.
- Étiquettes PDF réelles pour QR ronds de 24 mm et formats descriptifs de 54 × 17 mm, imprimables depuis le navigateur sur Brother QL ou une autre imprimante.
- Page Budget avec dépenses d’inventaire et factures payées ou en attente, regroupées par devise.
- Authentification OpenID Connect pour Synology SSO, en complément d’Authentik.

### Sécurité et migrations

- Les données utilisateur et inventaire restent dans PostgreSQL; les nouvelles colonnes sont ajoutées sans supprimer les données existantes.
- Le jeton invité reste dans le fragment d’URL, n’est jamais envoyé dans le chemin HTTP, et seule son empreinte est persistée.
- Les détails de facture machine sont retirés de l’API de calcul et protégés par le rôle Admin.
- L’image Docker versionnée `0.2.0` permet de revenir à une version précédente sans remplacer l’historique des documents.

## [0.1.0] - 2026-11-27

### Ajouté

- Première version sémantique de l'image du calculateur RADIS 3D.
- Calcul des coûts d'impression, catalogues de filaments, devis et factures PDF, envoi par e-mail et archivage PostgreSQL.
- Comptes locaux ou Authentik, groupes multiples par compte et filtres « Mes documents ».
- Worker Redis pour les actualisations et migrations en arrière-plan.

### Modifié

- Le taux de conversion de la devise sélectionnée est affiché dans l'onglet **Devis** des paramètres.
- L'écran **Matières utilisées** commence avec une ligne, que l'utilisateur peut compléter selon ses besoins.
- Les paramètres sont répartis par onglets pour faciliter leur lecture.
