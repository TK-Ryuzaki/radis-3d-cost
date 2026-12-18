# RADIS Laboratory — Calculateur impression 3D

RADIS 3D Cost aide un atelier à calculer le coût d’une impression, préparer des devis et factures PDF, suivre les consommables et consulter les dépenses depuis une interface web.

L’application tourne avec Docker Compose et conserve ses données sur des dossiers locaux. Une nouvelle installation démarre sans prix, machines, tarifs d’électricité ou coordonnées de démonstration : chaque atelier configure ses propres valeurs.

## Fonctionnalités

- Calcul détaillé du filament, de l’électricité, de l’amortissement, de l’entretien, de la main-d’œuvre, des frais et de la TVA.
- Devis et factures avec PDF, historique, versions, envoi par e-mail et lien de consultation temporaire pour les clients.
- Inventaire des bobines et du matériel, emplacements, mouvements, étiquettes QR et import/export depuis InvenTree ou Spoolman.
- Sources de prix de filament, tarifs d’électricité, conversions monétaires et interface française ou anglaise.
- Raccourcis vers Manyfold et TigerStudio, configurables dans les paramètres et ouverts dans un nouvel onglet.
- Comptes utilisateurs et rôles, avec authentification locale, Authentik ou OIDC (dont Synology SSO).

Le classeur Excel V4 a servi de référence aux écrans et calculs; il n’est pas utilisé par l’application.

## Aperçu

Les images sont hébergées avec le dépôt afin qu’elles restent disponibles dans le temps. Clique sur une capture pour l’ouvrir en taille réelle.

| Stock de filaments | Matériel et consommables |
| --- | --- |
| <a href="docs/images/stock-filaments.png"><img src="docs/images/stock-filaments.png" alt="Gestion des bobines et import ou export du stock de filaments" width="460"></a> | <a href="docs/images/stock-materiels.png"><img src="docs/images/stock-materiels.png" alt="Gestion du matériel, des catégories et des consommables" width="460"></a> |

| Catalogues de fabricants | Exemple de devis PDF |
| --- | --- |
| <a href="docs/images/catalogues.png"><img src="docs/images/catalogues.png" alt="Configuration des catalogues de filament Bambu Lab, SUNLU, eSUN, Polymaker et ArianePlast" width="460"></a> | <a href="docs/images/devis-pdf.png"><img src="docs/images/devis-pdf.png" alt="Exemple de devis PDF généré par RADIS 3D Cost" width="350"></a> |

## Dépôt public et licence

Le code du projet est distribué sous **PolyForm Noncommercial License 1.0.0**. Cette licence autorise l’usage, les modifications et leur redistribution pour des buts non commerciaux, avec les mentions requises. Elle ne permet pas l’usage commercial. Les dépendances tierces conservent leurs propres licences; voir `LICENSE` et `NOTICE`.

## Branches et contributions

- **Dev** est la branche de travail : les modifications et contributions publiques y sont proposées par pull request.
- Une fois les changements vérifiés et validés, les mainteneurs les publient dans **Release**, mettent à jour `VERSION` et consignent les changements dans `CHANGELOG.md`.
- Le workflow GitHub valide `Dev`, puis publie les images de test `dev` et `brother-print-dev` dans GHCR, avec un tag `*-sha-<commit>` immuable. `Release` publie les images de distribution (`latest` et tags versionnés) et la release GitHub.

Le package public est `ghcr.io/tk-ryuzaki/3dcost`. Utilise le tag `dev` uniquement pour un environnement de développement; il suit le dernier push validé sur `Dev`. Chaque publication Dev fournit aussi les tags immuables `dev-sha-<commit>` et `brother-print-dev-sha-<commit>` pour reproduire exactement une révision. Pour une installation de production, le Compose Release utilise des tags applicatifs versionnés et des empreintes d’image PostgreSQL, Redis et Alpine.

L’impression directe Brother QL utilise un conteneur de pont réseau séparé; les PDF d’étiquettes restent disponibles sans imprimante Brother.

## Installation rapide

Guides de déploiement et de configuration : [Installation](docs/Installation.md) · [Guide utilisateur et paramètres](docs/Userguide.md).

1. Clone la branche `Release` et prépare les variables :

   ```sh
   git clone --branch Release https://github.com/TK-Ryuzaki/radis-3d-cost.git
   cd radis-3d-cost
   cp .env.example .env
   ```

2. Crée les quatre dossiers persistants sur l’hôte Docker. Exemple pour un NAS Synology :

   ```sh
   mkdir -p /volume1/docker/radis-3d-cost/{data,devis,postgres-data,redis-data}
   ```

   Dans `.env`, définis `DATA_ROOT` sur le dossier parent. Par exemple, `DATA_ROOT=/volume1/docker/radis-3d-cost` correspond aux dossiers ci-dessus. `data` stocke les réglages et la clé SMTP, `devis` les PDF et documents, `postgres-data` la base de données et `redis-data` la file des tâches du worker. Compose crée aussi deux volumes Docker privés pour le jeton et la liste des imprimantes autorisées du pont Brother.

3. Renseigne au minimum `POSTGRES_PASSWORD`, `INITIAL_ADMIN_PASSWORD` et `DATA_ROOT` dans `.env`. Utilise des secrets uniques; ne les ajoute jamais au dépôt. L’installation détaillée explique aussi la configuration Portainer, les permissions, Caddy et HTTPS.
4. Lance la stack :

   ```sh
   docker compose pull
   docker compose up -d
   ```

L’image et les releases sont publiques; Portainer n’a donc pas besoin d’un jeton GHCR pour les télécharger. Le worker vérifie les releases GitHub anonymement au plus toutes les 6 heures et enregistre le résultat dans Redis. Le pied de page le lit depuis ce cache partagé; les pages n’envoient aucune requête à GitHub. Les requêtes conditionnelles et les délais de reprise limitent les appels et évitent de répéter rapidement une requête en erreur.

Le port applicatif par défaut est `8084` sur l’hôte et `8080` dans le conteneur. PostgreSQL et Redis sont sur le réseau de données; l’application et le worker peuvent aussi joindre le pont Brother sur un réseau séparé. Le pont n’accède ni à PostgreSQL ni à Redis, ne voit pas `/data` et ne publie aucun port. Ses volumes privés contiennent le jeton et les seules adresses IPv4 configurées. Pour limiter aussi les connexions sortantes au niveau du NAS, autorise le conteneur du pont vers les seules IP des imprimantes, sur TCP 9100. Les quatre emplacements de données sont des dossiers locaux sous `DATA_ROOT`; Compose crée séparément les volumes privés de Brother. Le Compose ne publie pas les ports PostgreSQL ou Redis.

À la première connexion, le compte `admin` utilise le secret `INITIAL_ADMIN_PASSWORD` et doit choisir un nouveau mot de passe. Après avoir confirmé que l’accès fonctionne, retire cette variable de la configuration de la stack. Dans Portainer, renseigne les mêmes variables dans **Environment variables**.

Pour installer une nouvelle version, tire l’image mise à jour et redémarre la stack. Le contrôle **Paramètres → Système** permet ensuite de vérifier PostgreSQL, les réglages, les documents et le worker.

## Calcul repris de V4

- Matière : somme des grammes (modèle + supports/purge) multipliés par le prix €/kg.
- Électricité : durée × puissance moyenne / 1000 × prix €/kWh.
- Amortissement : durée × prix machine / durée de vie utile.
- Entretien : durée × provision horaire.
- Main-d'œuvre : minutes actives / 60 × taux horaire.
- Provision pour échecs : (matière + électricité + amortissement + entretien) × taux / (1 − taux).
- Coût du lot : somme de ces composantes et des autres frais.
- Prix unitaire HT : coût par pièce × (1 + majoration); prix TTC : prix HT × (1 + TVA).

Les machines et leurs paramètres se gèrent dans **Paramètres**; ils sont affichés en lecture seule sur la page du calculateur. Les réglages sont répartis dans des onglets (devis, facturation, identité, sources et machines, e-mail, utilisateurs). L'écran permet d'ajouter des catalogues Shopify compatibles, le catalogue officiel eSUN EU et le catalogue ArianePlast PrestaShop, ainsi que des tarifs électriques manuels. Le tarif personnel ponctuel peut toujours remplacer le tarif enregistré. Sur la page principale, une ligne de matière est affichée au départ; chaque ligne permet de choisir la marque/le catalogue et peut être ajoutée ou retirée. La marque apparaît également dans le tableau et le PDF du devis.

La section SMTP de **Paramètres** configure le serveur, le port, STARTTLS/SSL, l'identifiant, le mot de passe et l'adresse d'expédition. L'identifiant et le mot de passe sont chiffrés avec Fernet (chiffrement authentifié) dans `/data/smtp-settings.json`; les installations déjà configurées sont migrées depuis les anciens champs en clair dès la première lecture. La clé est créée automatiquement dans `/data/.smtp-encryption.key` avec des permissions `0600` et doit être sauvegardée avec les données. Ainsi, une copie du seul fichier JSON ne révèle pas les identifiants. Pour protéger aussi contre la lecture ou le vol complet du dossier `DATA_ROOT/data`, configure une clé hors de ce dossier et monte-la en lecture seule; `SMTP_ENCRYPTION_KEY_FILE` permet d'indiquer son chemin. Exemple de montage Compose après création d'une clé persistante sur l’hôte Docker :

Pour une nouvelle installation, génère la clé une fois sur l’hôte Docker avec Python 3 :

```sh
mkdir -p /volume1/docker/radis-3d-cost
python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())' > /volume1/docker/radis-3d-cost/smtp-encryption.key
chmod 600 /volume1/docker/radis-3d-cost/smtp-encryption.key
```

Puis ajoute ce montage au Compose :

```yaml
environment:
  SMTP_ENCRYPTION_KEY_FILE: /run/secrets/smtp_encryption_key
volumes:
  - /volume1/docker/radis-3d-cost/smtp-encryption.key:/run/secrets/smtp_encryption_key:ro
```

Sur une installation existante, réutilise `/data/.smtp-encryption.key` (copie-le hors du dossier local avant d'ajouter le montage) au lieu d'en générer un autre. Ne remplace pas une clé existante sans reprendre l'ancienne : sans elle, les identifiants chiffrés ne peuvent pas être déchiffrés. Le bouton de test envoie un e-mail de validation à l'adresse indiquée. Le calculateur permet ensuite de générer et envoyer un devis ou une facture au client, ou de renvoyer un document depuis son historique.

Le logo et le favicon n'acceptent plus d'URL distante. La page **Paramètres** accepte les formats PNG, JPEG et WebP, jusqu'à 5 Mo par fichier; SVG, GIF et les fichiers dont le contenu n'est pas une image valide sont refusés. Le serveur retire les métadonnées, redresse les photos, puis redimensionne le logo à 1200 × 360 pixels maximum et l'icône à 128 × 128; les images traitées ne dépassent pas 2 Mo. Le site fournit aussi son logo et son favicon RADIS par défaut. Les fichiers personnalisés sont enregistrés sous des noms fixes dans `/data/uploads`.

## Catalogues, sources et conservation des valeurs

Le détecteur reconnaît les 41 marques demandées : Polymaker, eSUN, SUNLU, Overture, Hatchbox, Eryone, Geeetech, JAYO, Bambu Lab, Prusament, Creality, ELEGOO, Anycubic, Flashforge, Raise3D, UltiMaker, Zortrax, FormFutura, ColorFabb, Fiberlogy, Spectrum Filaments, Rosa3D, Extrudr, Fillamentum, ArianePlast, Francofil, Dailyfil, Reflow, Recreus, BASF Forward AM, Nanovia, Kimya, 3DXTech, MatterHackers, Taulman3D, NinjaTek, Igus, Protopasta, Amolen, Cookiecad et Panchroma.

Une URL officielle est préconfigurée pour Bambu Lab, SUNLU, eSUN, Polymaker (Panchroma), Overture, Hatchbox, Eryone, Geeetech, JAYO, Creality, ELEGOO, Anycubic, Flashforge, Raise3D, Fillamentum, ArianePlast, Recreus, 3DXTech, Protopasta, Amolen, Cookiecad, Fiberlogy, Francofil, Nanovia, Prusament, UltiMaker, Zortrax, FormFutura, ColorFabb, Spectrum, Rosa3D, Extrudr, MatterHackers, NinjaTek et igus. Pour les autres, l’Admin doit fournir l’URL publique HTTPS de la boutique. La détection d’une marque ne signifie pas que son site de vente utilise une plateforme importable : les adaptateurs couvrent Shopify, eSUN/Magento, ArianePlast/PrestaShop, WooCommerce Store API, les fiches Schema.org, l’API GraphQL publique Prusa, GraphQL Magento UltiMaker et les fiches Magento paginées de ColorFabb. Les adaptateurs Prusa et UltiMaker parcourent leurs pages de résultats; ColorFabb lit les variantes, leurs SKU, prix, tailles de bobine et disponibilités depuis les données intégrées aux pages. Les boutiques personnalisées sans flux public exploitable peuvent encore nécessiter un adaptateur dédié.

Les sources se configurent dans **Paramètres → Sources et machines**. L’assistant inspecte les sitemaps et propose les collections et fiches produit reconnues avec leur nombre de références tarifées, la devise et le marché détectés. Les fiches Shopify peuvent être ajoutées séparément si elles sont absentes de la collection principale. Les boutiques WooCommerce publiques de Fiberlogy, Francofil et Nanovia utilisent leur Store API anonyme; prix, variantes, poids et devise sont lus par pages, sans appel individuel à chaque fiche. Le PLN est accepté comme devise de source puis converti en EUR avec le taux BCE. Une boutique non encore référencée peut aussi être détectée automatiquement comme WooCommerce. Les actualisations manuelles sont réservées aux Admins; le worker vérifie chaque catalogue chaque heure et ne remet en file que ceux dont la dernière réussite date d’au moins 24 heures. Les tarifs CREG et devises BCE conservent leur actualisation quotidienne. En cas de limitation, l’application lit `Retry-After` et les en-têtes `X-RateLimit-Reset` ou `RateLimit-Reset` quand ils sont fournis, puis espace les reprises avec un backoff exponentiel et une gigue aléatoire. Les demandes du worker restent séquentielles et l’interface affiche l’heure effective de la prochaine reprise. Le dernier catalogue valide est conservé pendant l’attente.

Les fiches récupérées enregistrent notamment marque, matière, couleur, SKU, format, poids, prix et date de collecte. Une installation neuve ne contient aucun tarif catalogue. Les références retirées par le fabricant restent marquées indisponibles dans l’historique. Si une actualisation échoue, l’application conserve le dernier catalogue valide au lieu de le remplacer par des données incomplètes.

Le catalogue Bambu utilise par défaut la collection officielle EU indiquée par `BAMBU_COLLECTION_URL`. L’assistant peut aussi découvrir des collections et fiches produit comme **PETG Basic**, si le fabricant les publie dans son sitemap. Les prix et variantes récupérés peuvent inclure matière, couleur, SKU, format et poids. La devise sélectionnée pour chaque source sert à convertir les prix en EUR à partir des taux BCE. Les prix de fournisseur sont indicatifs et peuvent différer du prix final affiché par la boutique; vérifie le tarif officiel avant de facturer.

Les prix de filament, les machines, les tarifs électriques et les autres réglages servent aux nouveaux calculs. La mise à jour des catalogues ne réécrit pas les documents déjà créés : devis et factures conservent leurs montants, devise, taux de conversion et langue tels qu’ils ont été émis. Les valeurs d’entreprise, machines et contacts sont communes à tous les utilisateurs de l’installation.

La source CREG est le tableau de bord mensuel PDF. L'import retient la ligne résidentielle « prix moyen commercial de l'électricité (all in) » à 3 500 kWh/an et divise les factures annuelles des quatre zones par 3 500. L'import valide les valeurs avant remplacement; sur erreur, le dernier tarif reste enregistré et l'erreur est montrée dans l'interface.

Les URL européennes connues sont [SUNLU](https://fr.store.sunlu.com/en/collections/3d-printer-filament), [eSUN](https://eu.esun3d.com/filaments), [ArianePlast](https://www.arianeplast.com/fr/brand/2-arianeplast), [Fiberlogy](https://fiberlogy.com/en/store/), [Francofil](https://francofil.fr/en/product-category/filaments/) et [Nanovia](https://nanovia.tech/en/cat/filament-en/). Les anciennes adresses `esun3dstoreeu.com` sont automatiquement remplacées par l'URL eSUN EU. L'import eSUN lit les configurations Magento pour obtenir les prix et coloris par variante; quand une référence ne précise pas son poids, il utilise le format standard de 1 kg. Les tailles spécifiques publiées dans le nom ou l'URL (par exemple 2,5 kg ou 250 g × 8) restent prises en compte. ArianePlast est importé depuis ses pages PrestaShop paginées. Si l’URL d’une source change, modifiez sa ligne pour conserver le même identifiant : en cas d’échec, le catalogue précédent reste actif; après une réussite, les références disparues sont archivées. Les sources supprimées ou désactivées sont conservées indisponibles pour l’historique.

Chaque bobine possède un `Lot / ID` unique, généré automatiquement si le champ est vide. Les identifiants en double saisis à la main sont refusés; lors de la migration, les anciennes bobines vides ou en doublon reçoivent un nouvel ID et restent en stock. Les changements complets d'une bobine ou d'un matériel se font dans **Détails**; les quantités modifiées ajoutent un mouvement de correction à l'historique. La page **Budget** ne charge que 25 factures et 25 achats par page, avec filtres, recherche et graphiques mensuels sur 12 mois.

Le PDF d'un devis inclut le logo configuré du site, la description facultative du projet, les lignes de filament, les autres frais détaillés, le numéro de version, le détail des coûts et les prix du lot. Chaque devis est conservé avec son PDF dans l'historique persistant et peut être chargé pour modification; chaque modification augmente sa version et archive le PDF précédent. L'historique peut être filtré par référence ou nom du client. La page d'accueil s'ouvre toujours sur un devis vierge et ne restaure pas automatiquement le dernier devis.

Les archives sont séparées de la page principale : **Devis** (`/quotes`) conserve la recherche, le PDF, l'envoi e-mail, le chargement et la modification; **Factures** (`/invoices`) conserve la création, la recherche, le PDF, l'e-mail, les échéances et les statuts. Chaque page comporte le filtre **Mes documents**, appliqué par le serveur au compte connecté. Les nouveaux devis et factures affichent aussi le nom d'utilisateur de leur créateur dans la liste et le PDF; les documents déjà présents n'ont pas de créateur historique et ne figurent donc pas dans ce filtre. Les deux pages permettent aussi de supprimer un document; un devis encore lié à une facture doit d'abord être libéré, et une facture payée ne peut être supprimée que par Admin.

Un devis peut être émis en facture avec une numérotation distincte, les coordonnées complètes du client et les montants figés du devis d'origine. Le logo du site figure sur les PDF des devis et des factures. Les factures PDF et JSON sont conservées dans `/devis/factures/AAAA/MM/JJ`. La recherche porte sur le numéro de facture, le devis source, le nom, l'e-mail ou le numéro TVA du client. La liste suit l'échéance et l'état; elle permet de renvoyer le PDF par e-mail, changer l'échéance, marquer une facture comme payée ou l'annuler. Une facture payée ou annulée reste archivée et son état ne peut plus être réouvert. Le nom légal, l'adresse et un IBAN valide doivent être renseignés dans **Paramètres** avant la première émission. Chaque PDF affiche l'IBAN enregistré à la date d'émission et sa communication libre reprend le numéro de facture.

Dans **Identité du site**, configure une origine publique HTTPS (sans chemin) pour les liens invités et les étiquettes QR. Lorsqu'un devis ou une facture est envoyé par e-mail, le message inclut un lien temporaire, la référence et un code d’identification aléatoire unique; les deux champs sont requis pour ouvrir le document et télécharger son PDF. Le jeton et le code sont hachés en base, le code n’est jamais conservé en clair et le lien expire selon la rétention configurée. Lors d’un renvoi, le lien précédent reste valide jusqu’à ce que le serveur SMTP confirme le nouvel envoi. Après confirmation, les anciens liens sont révoqués. Si le résultat SMTP est incertain, les deux liens restent utilisables jusqu’à confirmation ou expiration. La rétention concerne l’accès invité en ligne; l’historique interne reste conservé. Un devis peut être créé sans adresse e-mail; dans ce cas, il n’est pas envoyé. L'adresse e-mail, le téléphone et le site renseignés dans **Contact** apparaissent sur les nouveaux PDF. Le logo et le favicon du site sont aussi appliqués aux pages Compte et Connexion.

La page **Stock** (`/stock`) est réservée au groupe **GestionStock**. Elle suit les bobines une par une (catalogue, marque, couleur, poids initial et restant, emplacement, lot, coût) et les matériels d'entretien et de réparation. Les détails sont modifiables; les achats, consommations et corrections restent horodatés. Une bobine peut être associée à un devis; la sortie de matière se valide après fabrication. Les liens PDF génèrent une étiquette QR ronde de 24 mm ou une étiquette de 54 × 17 mm avec code-barres Code 128, scannable depuis la recherche Stock avec un lecteur configuré pour envoyer Entrée. Le pont Brother permet aussi l'envoi direct vers une QL-810W ou QL-820NWB sur le réseau privé. La page **Budget** (`/budget`) montre les dépenses d'achat enregistrées, les factures payées ou en attente et une estimation du stock matériel local (quantité disponible × coût unitaire enregistré). En mode TigerSystem, ses prix produit sont HT; l'Admin peut choisir dans les paramètres si un taux de TVA doit être ajouté aux coûts matière des nouveaux devis. Les prix manuels restent finaux et les devis existants ne sont pas recalculés.

Le stock accepte les exports CSV/TSV/XLSX InvenTree et les exports CSV/JSON Spoolman, avec aperçu avant validation. Les identifiants de bobine source empêchent un nouvel import en double; les quantités InvenTree sont séparées en bobines distinctes. Si le poids est absent, l'opérateur indique un poids par défaut à l'import. L’export **RADIS CSV – complet** est versionné et conserve les textes sans perte, y compris les notes longues et les SKU commençant par un caractère interprété comme une formule dans les tableurs. Il s’agit d’un export d’inventaire, pas d’une sauvegarde complète : les seuils d’alerte et l’historique des mouvements n’y figurent pas. Les CSV Spoolman et InvenTree gardent leur protection des cellules. Les tableaux de bobines, matériels et historique ont des filtres de recherche. Les catégories de matériels se créent, se renomment et se suppriment; leur suppression laisse les éléments sans catégorie.

Les formats PDF des devis et des factures sont versionnés. Après une mise à jour de l'application, le contrôle dans **Paramètres** indique combien de PDF ont besoin de la nouvelle fonction. Le bouton ne s'active que lorsqu'une mise à niveau est nécessaire. Les factures qui n'ont pas encore d'IBAN archivé attendent qu'un IBAN valide soit enregistré; les devis peuvent être mis à niveau indépendamment. La migration est idempotente, conserve le PDF précédent à côté du document et journalise l'action. Les documents déjà au format courant ou plus récent restent inchangés.

Après un déploiement, **Paramètres → Système → Lancer le contrôle** vérifie l’accès à PostgreSQL et aux tables attendues, la lecture des réglages, l’accès aux fichiers JSON/PDF enregistrés et la file Redis. Une absence de documents est signalée comme non applicable; l’absence d’un worker est un avertissement. Consultez le résultat avant de remettre l’application à ses utilisateurs.

## Utilisateurs, rôles et authentification

Toutes les pages et API applicatives nécessitent une session, sauf `/login`, les ressources minimales de Connexion et `/guest`. Cette page invitée ne donne accès qu'au document associé à son lien, après vérification de la référence et du code d’identification aléatoire reçu par e-mail. Aucune inscription publique n'existe. Un administrateur crée, désactive, modifie ou supprime les comptes locaux dans **Paramètres**; les mots de passe temporaires sont remplacés à la première connexion. Les mots de passe sont hachés en Argon2id. Les sessions utilisent des jetons aléatoires dont seuls les condensats sont conservés dans PostgreSQL, expirent après 12 heures et peuvent être révoqués par déconnexion, changement ou réinitialisation du mot de passe. Les écritures vérifient l'origine et un jeton CSRF. Les tentatives de connexion et les accès invités sont limités par Redis; si Redis est indisponible, la connexion locale échoue sans ouvrir l'accès.

Les rôles locaux sont **Admin**, **Devis**, **Facturation**, **Budget** et **GestionStock**. Un compte peut cumuler plusieurs groupes. Admin gère les paramètres et tous les écrans; Devis crée, consulte, modifie, envoie et supprime les devis; Facturation émet et gère les factures; Budget accède aux graphiques et données budgétaires; GestionStock gère les bobines et les matériels. Admin seul voit les factures d'achat des machines et leurs numéros de série. Les factures payées ne peuvent être supprimées que par Admin. Les devis liés à une facture ne peuvent être supprimés qu'après suppression de la facture. Les actions de compte et les suppressions de documents sont inscrites dans le journal d'audit PostgreSQL. **Utilisateurs** affiche la dernière connexion, l'adresse IP et, si le proxy fournit un en-tête GeoIP de confiance, le pays.

Le choix **Authentik** délègue les identités et groupes au proxy. Les en-têtes par défaut sont `X-authentik-username` et `X-authentik-groups`, avec les groupes `Admin`, `Devis`, `Facturation`, `Budget` et `GestionStock`. OIDC (Synology SSO) propose aussi le mapping du groupe Budget. Renseigne le CIDR des proxies de confiance que l'application voit sur la connexion réseau. Uvicorn n'interprète pas les en-têtes `X-Forwarded-*`; le proxy doit retirer les en-têtes d'identité reçus du navigateur puis définir ses propres en-têtes après authentification. Les en-têtes venant d'une autre adresse sont ignorés. Le bouton de déconnexion renvoie vers le point de sortie de l'outpost Authentik puis revient à `/login`; vérifie que le proxy route `/outpost.goauthentik.io/` vers l'outpost.

Le mode **OIDC (OpenID Connect)** utilise l'URL Well-known, l'Application ID et le secret du fournisseur; en mode Synology, déclarez `/api/auth/oidc/callback` comme URL de retour sur l'origine HTTPS publique. Le FQDN du répertoire est obligatoire pour normaliser les claims `name` et `groups`. La page **Compte** montre les claims de profil en lecture seule et les groupes RADIS de l'utilisateur connecté. Les claims de profil sont conservées côté serveur dans PostgreSQL; les jetons ne sont pas inclus dans le cookie de session. Les modes externes gardent le compte Admin local comme secours. La restriction de ses adresses IP/CIDR est facultative et désactivée par défaut. Les connexions locales Admin peuvent être limitées à un ou plusieurs réseaux dans **Paramètres**. Les en-têtes GeoIP sont lus uniquement depuis un proxy de confiance; aucune géolocalisation externe n'est appelée.

## Limites de cette version

- Une installation neuve ne contient aucune machine, bobine de filament, prix catalogue ni tarif électrique. Ajoutez une machine et actualisez les sources ou saisissez vos propres tarifs avant de créer un devis.
- Les pages publiques des catalogues et le PDF CREG peuvent évoluer. Toute extraction échouée conserve les données valides déjà présentes; le statut et le journal indiquent l'échec par source.
- Les coordonnées et mentions TVA de l'émetteur et du client doivent être vérifiées avant usage commercial. Tous les utilisateurs partagent les mêmes réglages et archives; les documents ne sont pas cloisonnés par utilisateur.
- Les liens invités et QR nécessitent une origine HTTPS publique configurée. L’impression directe exige une QL réseau compatible, le pont Brother actif et un accès TCP 9100 depuis le réseau Docker vers l’IP configurée de l’imprimante.
- Pas de modification ni d'export Excel.

## Devis multidevises et anglais

La devise et la langue se choisissent dans **Paramètres**. Les devis peuvent être établis en EUR, USD, GBP, CHF, CAD, AUD ou JPY. Les taux de référence sont récupérés une fois par jour depuis le flux XML officiel de la Banque centrale européenne et lors de l'actualisation manuelle. Le tarif du catalogue, les coûts machine et les tarifs électriques restent conservés en EUR; l'application les convertit à l'affichage et au calcul. Chaque devis enregistre sa devise, son taux et sa langue afin que les anciens PDF et modifications restent cohérents. Les taux BCE sont nécessaires avant d'activer une devise autre que l'euro. USD et CAD couvrent les principaux marchés d'Amérique du Nord; EUR, GBP et CHF couvrent les principaux marchés européens.

## Audit de sécurité

Les contrôles revus pour cette version couvrent l'authentification avant les routes HTML et API, l'autorisation par rôle côté serveur, l'absence d'inscription publique, l'obligation de remplacer les mots de passe temporaires, le hachage Argon2id, les sessions révocables, la protection CSRF et la validation d'origine. La configuration Authentik n'accepte les en-têtes d'identité que lorsque la connexion vient d'un CIDR de proxy administrativement configuré. Les pièces d'achat machine sont protégées par le rôle Admin. Les liens invités ont un jeton et un code d’identification aléatoires, des empreintes stockées en base, une vérification de la référence et du code, une date d'expiration, une révocation et une limitation par IP et jeton; aucun secret ne passe dans le chemin HTTP. Les pages `/docs`, `/redoc` et l'OpenAPI sont désactivées. Les réponses applicatives ne sont pas mises en cache.

Garde le port applicatif lié à `127.0.0.1` si le proxy HTTPS tourne sur le même hôte. Si Caddy tourne sur un autre serveur, utilise `APP_BIND_IP` avec l’adresse LAN de l’hôte Docker, puis limite ce port dans le pare-feu à l’adresse de Caddy. Ne définis pas `COOKIE_SECURE=false` sur un accès exposé. En mode Authentik, une liste CIDR trop large ou un proxy qui ne supprime pas les en-têtes entrants peut permettre l'usurpation d'identité; n'y inscris que l'adresse ou le petit sous-réseau réellement utilisé par le proxy. Le compte Admin local est conservé comme secours en mode SSO; configure une restriction IP si l'accès ne doit être possible que depuis le réseau local.

Les archives sont communes aux rôles autorisés, pas privées par utilisateur; une séparation par propriétaire demanderait un modèle de données et des règles métier supplémentaires. Les suppressions sont définitives pour les fichiers et les lignes documentaires, mais la référence de l'action reste dans le journal d'audit. Sauvegarde PostgreSQL et `/devis` ensemble. Les contrôles effectués ici sont une revue statique du nouveau flux d'authentification et de ses routes, pas un audit d'intrusion sur une installation de production.

Les protections précédentes restent en place : URL de catalogue HTTPS, refus des adresses IP privées/locales, revalidation des redirections, plafonds de taille, politique CSP, champs numériques et PDF validés, images converties côté serveur, et clé Fernet pour les identifiants SMTP. Le chiffrement SMTP ne protège pas contre le vol conjoint de la clé et des données; monter une clé externe en lecture seule pour ce scénario. La validation DNS SSRF ne fixe pas l'adresse résolue au socket; le filtrage réseau sortant reste recommandé pour une exposition non fiable.
