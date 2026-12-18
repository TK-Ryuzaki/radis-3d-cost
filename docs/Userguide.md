# Guide utilisateur — paramètres du site

Ce guide explique les réglages globaux de RADIS 3D Cost. La page **Paramètres** est réservée au groupe **Admin**. Les modifications s’appliquent aux nouveaux devis et factures; chaque document conserve les valeurs importantes avec lesquelles il a été créé.

## Réglages des devis

- **Titre et préfixe** définissent l’en-tête et les références des prochains devis.
- **TVA par défaut**, **validité**, **main-d’œuvre par heure**, **taux d’échec** et **frais prédéfinis** fournissent les valeurs initiales du calculateur.
- Les frais prédéfinis apparaissent dans la liste de frais de la page principale. Le calculateur permet aussi d’ajouter des frais propres à un devis.
- **Langue de l’application** sélectionne le français ou l’anglais pour les pages et les nouveaux documents.
- **Devise des devis** choisit la devise par défaut du site et des nouveaux devis.

### Langue et devises

Les devises disponibles sont EUR, USD, GBP, CHF, CAD, AUD et JPY. Les taux officiels sont lus auprès de la Banque centrale européenne, avec l’euro comme devise de base. Les devises autres que l’EUR sont activées après réception d’un taux exploitable; utilisez **Actualiser les tarifs** sur la page principale ou attendez la tâche du worker.

Les taux BCE indiquent le nombre d’unités de la devise pour un euro. Le catalogue filament, les coûts des machines, le stock et les tarifs électriques sont conservés en EUR, puis convertis pour l’affichage et les calculs. USD et CAD conviennent aux devis destinés aux principaux marchés d’Amérique du Nord; EUR, GBP et CHF couvrent plusieurs marchés européens. La liste ne comprend pas toutes les devises locales d’Europe ou d’Amérique.

Chaque devis enregistre sa devise, son taux de conversion et sa langue. Les PDF et factures issus d’un ancien devis gardent ces valeurs; changer les paramètres ne réécrit pas les documents historiques. Les graphiques de factures du Budget conservent les montants séparés par devise.

## Facturation

Dans l’onglet **Facturation**, réglez le titre, le préfixe, le délai de paiement, le pays d’établissement, le régime de TVA, le nom légal, l’adresse, le numéro de TVA et l’IBAN. Le nom légal, l’adresse et l’IBAN doivent être valides avant l’émission d’une facture. L’IBAN est imprimé sur les nouvelles factures avec la communication libre correspondant à la référence de la facture.

Choisissez **Belgique**, **France** ou **Autre pays** selon l’établissement qui émet la facture. Pour la Belgique et la France, le régime **Franchise des petites entreprises** force la TVA à 0 % sur les nouveaux devis et ajoute la mention correspondante au PDF. N’activez ce régime que si l’entreprise est effectivement éligible : RADIS ne calcule pas les seuils et ne vérifie pas les opérations exclues, les ventes transfrontalières ou une éventuelle inscription au régime européen des PME.

En régime normal, un devis à 0 % demande de choisir le motif lors de l’émission de la facture : autoliquidation, livraison intracommunautaire de biens, exportation, prestation B2B située hors du pays d’établissement ou autre motif avec mention saisie. Pour l’autoliquidation et la livraison intracommunautaire, les numéros de TVA de l’émetteur et du client sont obligatoires. RADIS ne vérifie pas leur validité dans VIES, le statut du client, le lieu de taxation ni les preuves de transport ou d’exportation; conservez les justificatifs et confirmez le traitement applicable à l’opération avec votre comptable. Le pays d’établissement sélectionne les règles de mention par défaut, mais ne suffit pas à décider de la TVA d’une vente.

Les références françaises du CGI sont utilisées jusqu’au 31 décembre 2026. Pour les documents datés à partir du 1er janvier 2027, RADIS utilise les références du Code des impositions sur les biens et services (CIBS), entré en vigueur à cette date. Chaque nouveau document conserve la mention enregistrée à son émission. Une ancienne facture à 0 % sans motif sauvegardé ne peut pas être mise à jour automatiquement : l’application bloque cette migration au lieu d’inventer une justification.

Le contrôle des documents permet de repérer les PDF plus anciens qui peuvent être mis à jour avec les fonctionnalités récentes. Lancez une migration uniquement lorsque l’interface indique qu’il reste des documents à corriger. Sauvegardez la base et le dossier des devis avant une migration importante.

## Contrôle après mise à jour et tâches du worker

Dans **Paramètres → Système**, lancez le contrôle après un déploiement. Il vérifie l’accès à PostgreSQL et aux tables attendues, la lecture des réglages, chaque paire de fichiers JSON/PDF enregistrée et la file Redis. Une liste vide de documents est signalée comme « sans objet ». Si le worker n’est pas détecté, le contrôle affiche un avertissement; les vérifications en erreur doivent être résolues avant de reprendre l’utilisation.

La même page garde jusqu’à 100 tâches récentes dans Redis et les présente dans les onglets **Réussies**, **En cours** et **Échecs**, avec un compteur par onglet et une pagination de cinq lignes. Les tâches partielles apparaissent avec les échecs. Chaque ligne affiche le type, l’état, l’heure, les erreurs et le résultat partiel lorsqu’il existe. Les actualisations et migrations échouées ou incomplètes proposent **Relancer la tâche**. Après une réussite complète d’un type, ses anciens échecs et traitements partiels sont retirés de la liste; les réussites antérieures restent visibles. La relance est limitée à ces tâches connues; une migration peut être relancée après avoir corrigé son prérequis, par exemple l’IBAN manquant. Les e-mails de documents se relancent depuis le devis ou la facture concernée; un état incertain doit d’abord être vérifié dans la boîte d’envoi SMTP. Un import de stock échoué peut être relancé depuis son message d’état tant que le fichier temporaire n’a pas expiré. Les imports et exports volumineux affichent leur progression dans **Stock**. Les résultats des tâches terminées sont conservés par RQ pendant 7 jours et ceux des tâches en échec jusqu’à 30 jours; l’historique Redis est borné aux 100 dernières entrées.

Le worker vérifie aussi la dernière release GitHub au démarrage puis au plus une fois toutes les 6 heures. Le pied de page utilise l’information partagée dans Redis; si GitHub limite ou refuse une requête, le worker attend selon les indications du serveur ou applique un délai progressif avant de réessayer. Le lien **Notes de version** ouvre les changements de la version installée, même si une mise à jour Docker est faite manuellement ou automatiquement. Le pied de page indique aussi la licence du projet et mène à son texte officiel.

## Identité du site et apparence

L’onglet **Identité du site** règle le titre de l’onglet du navigateur, le titre affiché sur les pages, le fuseau horaire et l’origine HTTPS publique. Le fuseau choisit comment les dates sont montrées; l’heure réelle vient de l’horloge du NAS/serveur. Configurez la synchronisation NTP dans DSM ou sur l’hôte Docker.

Le logo et le favicon se chargent avec les contrôles d’envoi. Les formats PNG, JPEG et WebP sont acceptés jusqu’à 5 Mo; le serveur les redimensionne et les convertit aux tailles adaptées. La même identité est utilisée dans les pages, devis et factures.

L’onglet **Apparence / CSS** ajuste les tailles des textes, la largeur maximale des pages et la densité de l’interface. Il ne permet pas d’exécuter du CSS libre.

## Catalogues, tarifs électriques et machines

Une installation neuve ne contient aucun profil de machine, prix de filament, tarif électrique, nom légal ou coordonnée personnelle. Ajoutez vos machines, actualisez ou saisissez les tarifs, puis définissez vos paramètres de calcul avant le premier devis. Les valeurs par défaut de TVA, main-d’œuvre et taux d’échec sont à 0; vérifiez-les selon votre situation.

Dans **Sources et machines**, la section **Découvrir un catalogue** accepte les marques reconnues (Bambu Lab, SUNLU, eSUN et Polymaker) ou une URL HTTPS publique. L’assistant s’exécute dans le worker, inspecte un petit nombre de fichiers sitemap puis teste les collections et fiches produit reconnues. Il affiche le nombre de références tarifées, la devise et le marché avant que vous ajoutiez les sources choisies au formulaire. Pour une marque non reconnue, collez une URL de catalogue; les résultats dépendent des liens publics publiés par le fabricant. Une fiche produit Shopify peut être ajoutée seule si elle n’est pas incluse dans la collection principale.

Chaque source a une devise. Choisissez celle affichée par la boutique; les prix sont convertis en EUR depuis les derniers taux BCE enregistrés. La valeur de marché est indicative et doit être vérifiée sur le site du fabricant. Ajoutez, modifiez ou désactivez les catalogues dans ce même onglet. Gardez une source et sa ligne lorsque son URL change : si la nouvelle adresse échoue, l’ancien catalogue valide reste actif. Après une actualisation réussie, les références absentes sont conservées comme indisponibles pour l’historique. Une source supprimée ou désactivée est aussi gardée dans cet état, sans apparaître comme un tarif disponible.

Seuls les **Admins** peuvent lancer une actualisation manuelle; les autres rôles ne voient pas ce bouton. Le worker vérifie les sources chaque heure et n’en met une actualisation automatique en file que si sa dernière réussite et sa dernière tentative remontent à au moins 12 heures. Si une boutique répond HTTP 429, la requête s’arrête immédiatement. Le worker conserve l’échéance `Retry-After`, puis ne remet que la source limitée en file une fois cette pause écoulée. En l’absence d’un délai fourni par le serveur ou après un nouveau refus, il applique une temporisation croissante. Les derniers prix valides restent disponibles pendant l’attente; le détail et la date de reprise s’affichent dans l’état du catalogue et dans **Paramètres → Système → Tâches en arrière-plan**.

Chaque profil de machine contient son nom, sa puissance moyenne, son prix d’achat, sa durée de vie et le tarif d’entretien horaire. Le calculateur affiche ces valeurs en lecture seule. La facture d’achat et le numéro de série d’une machine ne sont visibles que par les administrateurs.

## E-mail et contact

Dans **E-mail**, configurez le serveur SMTP, le port, STARTTLS ou SSL/TLS, l’utilisateur, le mot de passe et l’adresse d’envoi. Le mot de passe est chiffré dans les données du container et n’est pas réaffiché. Le bouton de test enregistre les réglages et envoie un courriel à l’adresse fournie.

Dans **Contact**, ajoutez l’e-mail, le téléphone et le site web à imprimer sur les nouveaux documents. L’origine HTTPS publique, dans **Identité du site**, sert aux liens temporaires d’accès invité. Réglez aussi la rétention de l’accès en ligne (1 à 365 jours). Lorsqu’un devis ou une facture est envoyé, l’e-mail contient le lien, la référence et un code d’identification aléatoire unique. L’invité doit renseigner la référence et ce code pour consulter le document ou son PDF. La rétention expire l’accès invité; elle ne supprime pas l’historique interne. Lors d’un renvoi, l’ancien lien reste valide jusqu’à ce que le SMTP confirme la livraison du nouveau; un résultat SMTP incertain laisse les deux liens actifs. Un devis peut être enregistré sans e-mail; il ne sera alors pas envoyé.

## Sites externes

Dans **Paramètres → Sites externes**, saisissez l’adresse complète HTTP ou HTTPS de votre instance Manyfold et activez **Afficher le bouton Manyfold dans le header**. Le raccourci s’affiche dans le menu des utilisateurs connectés et ouvre Manyfold dans un nouvel onglet. Pour le retirer du menu, désactivez l’option; l’adresse enregistrée pourra être conservée pour une réactivation ultérieure.

## Notifications et envois en arrière-plan

Dans **Paramètres → Notifications**, activez séparément les alertes de stock bas et de factures en retard. Chaque bobine peut suivre son propre poids restant ou contribuer au total d’une matière; dans le second mode, une seule alerte est créée par matière et le seuil le plus élevé des entrées configurées s’applique. Le matériel utilise son seuil minimum. Une alerte de stock reste active jusqu’à ce que le stock repasse au-dessus du seuil; une baisse ultérieure la déclenche de nouveau. Les modifications de stock recalculent les alertes immédiatement; le worker refait un contrôle quotidien de secours. Les alertes de factures concernent les factures impayées après leur échéance et disparaissent dès que la facture est payée, annulée ou que sa date est repoussée.

La page **Alertes** est visible aux groupes GestionStock/Admin pour le stock et Facturation/Budget/Admin pour les factures. Le worker vérifie l’état une fois par jour. Pour recevoir un récapitulatif, activez l’e-mail interne, inscrivez les adresses choisies puis sélectionnez la fréquence et l’heure du site. La fréquence peut être quotidienne, hebdomadaire ou limitée à un ou plusieurs jours de la semaine. Le message est envoyé via SMTP aux destinataires en copie cachée; il ne contient ni adresse client ni lien invité et n’est envoyé que lorsqu’il existe des alertes actives. Un envoi confirmé est unique pour la période choisie. Après un échec SMTP confirmé, le worker retente après au moins une heure. Si le serveur SMTP n’a pas confirmé si un e-mail est parti, l’envoi est marqué **incertain** et n’est pas renvoyé automatiquement.

Les e-mails des devis et factures partent dans la file du worker. La page affiche leur dernier état et permet de relancer un échec jusqu’à cinq tentatives. Un petit compteur apparaît à côté de **Devis** ou **Factures** tant qu’un envoi récent reste en échec ou incertain; il n’est visible qu’aux groupes Devis/Facturation concernés et à Admin. Le compteur pointe vers la liste où l’erreur et l’action de relance sont affichées. Si le worker s’arrête après que le serveur SMTP a accepté le message mais avant que l’application ait pu confirmer l’envoi, l’état passe à **incertain**; vérifiez la boîte d’envoi avant de renvoyer le document afin d’éviter un doublon.

Le worker supprime chaque jour les sessions expirées et les anciennes entrées de liens invités. Les fichiers de devis et factures conservés ne sont pas supprimés. Les fichiers temporaires d’import/export de stock sont nettoyés après sept jours.

## Utilisateurs et authentification

Dans **Utilisateurs**, les administrateurs créent les comptes et peuvent leur attribuer plusieurs groupes : **Admin**, **Devis**, **Facturation**, **Budget** et **GestionStock**. Il n’y a pas d’inscription publique. Utilisez un compte par personne afin que l’auteur du document et l’historique d’accès soient identifiables.

Le mode d’authentification est **local**, **Authentik** ou **OIDC (OpenID Connect)**. Avec OIDC, renseignez le FQDN du répertoire tel que `ldap.example.org`; l’application enlève uniquement le suffixe `@FQDN` configuré des claims de nom et de groupe avant d’attribuer les rôles. La page **Compte** affiche les claims de profil et les groupes RADIS en lecture seule. Les claims de protocole et jetons ne sont pas enregistrés; le profil reste côté serveur dans PostgreSQL et chaque utilisateur ne peut consulter que le sien. La connexion SSO reste standard OpenID Connect et n’est pas limitée à Synology.

Le compte Admin local reste disponible comme secours; la restriction à une ou plusieurs plages IP est facultative et désactivée par défaut. Dans **Réseaux IP des proxies inverses de confiance**, saisissez le pair direct indiqué par les journaux de l’application (par exemple l’adresse source des lignes Uvicorn). Cette adresse peut être celle de Caddy, ou une passerelle Docker si le réseau la substitue. Dans ce dernier cas, ajoutez uniquement l’adresse observée en CIDR hôte — par exemple `172.31.0.1/32` si c’est bien ce que montrent vos journaux; cette valeur n’est pas universelle. Les en-têtes `X-Forwarded-For` et Authentik ne sont acceptés que depuis les pairs inscrits. Si le pair est une passerelle Docker, limitez aussi le port publié de l’application au proxy inverse dans le pare-feu. La restriction IP du secours Admin doit ensuite contenir l’IP du navigateur affichée dans **Dernière connexion**, après traitement du proxy. Reconnectez-vous pour vérifier cette IP avant d’activer la restriction.

L’avertissement affiché lorsque l’Admin est connecté rappelle de ne pas utiliser ce compte pour les opérations quotidiennes. Donnez à chaque employé les groupes requis et réservez l’accès aux paramètres au groupe Admin.

## Stock et Budget

La page **Stock** permet d’importer des filaments, de suivre les bobines individuellement et de gérer consommables, catégories, emplacements et historique. Les devis ne déduisent pas automatiquement le stock : validez la consommation après la fabrication. L’export **RADIS CSV – complet** garde les SKU, lots, emplacements et notes sans perte; les valeurs dangereuses pour les tableurs sont encodées de façon réversible dans la version 2. C’est un export d’inventaire, pas une sauvegarde complète : il n’inclut pas les seuils d’alerte ni l’historique des mouvements. Pour restaurer l’application, sauvegardez PostgreSQL et les volumes Docker RADIS. Les exports destinés à Spoolman et InvenTree gardent leur protection des cellules. La page **Budget**, accessible au groupe Budget, présente les achats enregistrés, les factures payées ou en attente, la TVA et les graphiques par période et par devise.

Les vues Stock et Budget affichent aussi le nombre de bobines, leur poids restant cumulé et une estimation de leur valeur. En stock local, RADIS répartit le coût d’achat enregistré selon le poids restant. Avec TigerSystem, l’estimation s’appuie sur le prix HT du produit associé à la bobine; ce n’est pas le coût historique d’achat de chaque bobine. Les bobines sans prix sont signalées et le total est alors partiel. Si TigerSystem est indisponible, ces indicateurs restent indisponibles jusqu’à la prochaine lecture, sans bloquer les autres données de Budget.

Dans **Paramètres → Sources et machines → Source du stock**, choisissez **Stock local RADIS** ou **Filaments TigerSystem**. Pour TigerSystem, renseignez l’adresse e-mail et le mot de passe du compte, puis utilisez **Tester la connexion TigerSystem** avant d’enregistrer. Le compte doit pouvoir se connecter avec un mot de passe et lire son inventaire privé TigerSystem. Le mot de passe est chiffré dans le volume de données Docker.

Le choix TigerSystem remplace uniquement la source des filaments : les bobines TigerSystem sont affichées en lecture seule et ne sont jamais fusionnées avec les bobines locales RADIS. Les matériels, leurs catégories et leur historique des mouvements restent dans RADIS, visibles et modifiables depuis les onglets **Matériels** et **Historique**, même lorsque TigerSystem fournit les filaments. Les alertes de stock bas des matériels locaux continuent également de fonctionner. Les alertes et opérations de stock locales sur les filaments (ajout, modification, import/export, consommation et étiquettes) sont désactivées tant que TigerSystem est la source des bobines. Revenir au stock local réaffiche les bobines RADIS conservées.

### Étiquettes Brother QL

Les boutons PDF restent utilisables sans configuration supplémentaire. Pour imprimer directement depuis une ligne de bobine, ouvrez **Paramètres → Imprimantes et étiquettes de stock**. Configurez séparément le modèle, l’adresse IPv4 privée et l’activation de l’imprimante QR et de l’imprimante descriptive; elles peuvent être deux Brother différentes ou la même. Le bouton **Imprimer une étiquette test** envoie un exemple fictif à l’imprimante indiquée sans enregistrer les réglages; le QR de test contient une valeur de test et ne pointe vers aucune bobine. Le code-barres de l’étiquette de test est fictif lui aussi. Vérifiez le média chargé et la sortie papier. Le bouton **Imprimer QR** attend un rouleau Brother DK-1202 de 24 mm; **Imprimer descriptif** attend une étiquette 17 × 54 mm. Cette dernière porte les informations de la bobine, le favicon configuré (ou l’icône RADIS) et un code-barres Code 128 qui remplace la ligne d’ID en petits caractères. Le code contient le préfixe `R` suivi de la représentation numérique de l’identifiant unique; il ne s’agit pas d’un QR.

Pour retrouver une bobine avec ce code-barres, ouvrez **Stock → Filaments**, placez le curseur dans **Rechercher une bobine**, puis scannez l’étiquette. Configurez le lecteur pour envoyer **Entrée** après le code : RADIS reconnaît l’identifiant et ouvre les détails de la bobine. Les accents sont pris en charge; les lignes trop longues sont réduites puis raccourcies pour rester dans les limites de l’étiquette. Vérifiez le média chargé dans chaque imprimante avant de lancer l’impression.

Le serveur Docker doit pouvoir joindre l’imprimante sur TCP 9100. Le pont Brother n’ouvre pas de port sur l’hôte et se trouve sur un réseau Docker séparé de PostgreSQL et Redis. Il ne voit que le jeton et les IP configurées, dans des volumes dédiés montés en lecture seule. Pour limiter aussi le trafic sortant, autorisez dans le pare-feu du NAS uniquement les IP des imprimantes sur TCP 9100. Une réponse positive indique que les données ont été envoyées; les modèles réseau ne confirment pas la fin physique de l’impression. Une erreur de connexion ne déclenche pas de nouvelle tentative automatique, afin d’éviter les étiquettes en double.

Les factures d’achat de machines et leurs numéros de série sont réservés au groupe Admin. Les pages Devis, Factures, Stock et Budget sont contrôlées par les groupes correspondants.
