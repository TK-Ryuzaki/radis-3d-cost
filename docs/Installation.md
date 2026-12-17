# Installation — RADIS 3D Cost

Ce guide décrit une installation neuve avec Docker Compose ou Portainer, PostgreSQL, Redis et le worker. Les données applicatives sont conservées dans des dossiers locaux sous `DATA_ROOT`; les identifiants du pont Brother utilisent des volumes Docker séparés.

## Prérequis

- Un NAS ou serveur Linux avec Docker Engine et Docker Compose v2.
- Un accès au package GHCR public `ghcr.io/tk-ryuzaki/3dcost`.
- Un nom de domaine et un proxy HTTPS Caddy.
- Des dossiers persistants accessibles en écriture au NAS.

Ce guide et le [Guide utilisateur](Userguide.md) sont publiés dans le dépôt GitHub public.

## 1. Créer les dossiers persistants

Sur l’hôte Docker, crée les dossiers suivants :

```text
/volume1/docker/radis-3d-cost/data
/volume1/docker/radis-3d-cost/devis
/volume1/docker/radis-3d-cost/postgres-data
/volume1/docker/radis-3d-cost/redis-data
```

`data` contient les fichiers de configuration et la clé SMTP. `devis` contient les PDF/JSON des documents. PostgreSQL conserve les réglages, utilisateurs et archives structurées dans `postgres-data`. Redis conserve la file du worker dans `redis-data`. Deux volumes Docker privés stockent le jeton et la liste des IP d’imprimantes autorisées.

Les quatre chemins sont des bind mounts locaux définis dans `compose.yaml`. Les deux volumes Brother sont gérés séparément par Docker; le service d’initialisation leur attribue les permissions de `PUID`/`PGID`. Le service d’initialisation Redis prépare automatiquement le propriétaire de `redis-data`. Les identifiants `PUID`/`PGID` doivent correspondre à un compte qui peut écrire dans les dossiers applicatifs sur votre NAS.

## 2. Régler `.env`

Dans le dossier de l’application, copiez le modèle :

```sh
cp .env.example .env
```

Configurez au minimum ces valeurs dans `.env` ou dans l’environnement de la stack Portainer :

```dotenv
POSTGRES_DB=radis
POSTGRES_USER=radis
POSTGRES_PASSWORD=
INITIAL_ADMIN_PASSWORD=
DATA_ROOT=/volume1/docker/radis-3d-cost
APP_BIND_IP=127.0.0.1
APP_HOST_PORT=8084
PUID=1001
PGID=1001
COOKIE_SECURE=true
```

Remplacez les deux valeurs vides par des secrets dédiés et uniques, par exemple avec `openssl rand -hex 32`; ne réutilisez pas le mot de passe GitHub, Portainer ou NAS. `POSTGRES_PASSWORD` est requis par Compose. `INITIAL_ADMIN_PASSWORD` sert uniquement à créer l’Admin dans une base PostgreSQL neuve. La première connexion impose un nouveau mot de passe d’au moins 12 caractères. Après avoir vérifié que la connexion Admin fonctionne, retirez `INITIAL_ADMIN_PASSWORD` de l’environnement de Portainer ou videz-la dans `.env`.

Pour une base existante contenant déjà un compte, ne changez pas les secrets PostgreSQL sans effectuer la procédure de rotation des identifiants de base. `INITIAL_ADMIN_PASSWORD` n’y réinitialise pas le compte.

Le service de pont Brother est défini dans Compose et démarre avec la stack. Il n’ouvre aucun port sur l’hôte et ne partage pas le réseau de PostgreSQL/Redis. L’application et le worker sont les seuls services Compose à pouvoir lui envoyer des demandes; le pont ne peut imprimer que vers les IP privées autorisées dans les paramètres. Pour limiter également les connexions au niveau du NAS, filtrez son trafic sortant sur les seules IP des imprimantes et TCP 9100. La fonction d’impression reste désactivée tant que vous ne l’activez pas dans les paramètres. Il est distribué sous un tag d’image distinct du même package GHCR et utilise `brother-ql-inventree` sous GPL-3.0; cela ne change pas la licence du code RADIS.

La clé de chiffrement SMTP est générée dans `data/.smtp-encryption.key` si elle n’est pas configurée séparément. Sauvegardez-la avec `data`; une sauvegarde du fichier SMTP sans la clé ne suffit pas à restaurer les identifiants chiffrés. Une clé montée dans Docker Secret peut être définie avec `SMTP_ENCRYPTION_KEY_FILE`.

## 3. Accès à l’image GHCR

L’image `ghcr.io/tk-ryuzaki/3dcost` est construite depuis le dépôt public `TK-Ryuzaki/radis-3d-cost`. Après la publication, vérifiez que sa visibilité est **Public** dans **GitHub → Packages**. Portainer peut alors la tirer sans compte GitHub ni jeton `read:packages`.

Le worker contrôle les releases publiques sans `GITHUB_TOKEN`, au plus toutes les 6 heures. Il partage la dernière version connue via Redis; les pages consultent ce cache sans appeler GitHub. Des requêtes conditionnelles et un délai de reprise en cas d’erreur limitent les appels. Aucun jeton GitHub ne doit être ajouté au fichier `.env`.

## 4. Déployer la stack

Dans Portainer, créez une stack depuis le dépôt ou collez le `compose.yaml`, puis définissez les variables de `.env` dans **Environment variables**. Vérifiez que `DATA_ROOT` est le chemin hôte réel, puis déployez.

Le Compose démarre l’application web, le pont Brother, PostgreSQL, Redis, le worker RQ et deux services d’initialisation des permissions. PostgreSQL, Redis et le pont Brother n’ont aucun port publié. La web app écoute dans le container sur `8080`; par défaut le port hôte `8084` est lié à `127.0.0.1`.

La stack ajoute `radis-brother-print`. Ce service partage en lecture seule des volumes Docker dédiés, avec seulement le jeton et les IP des imprimantes configurées. Il ne voit pas le dossier `data`, n’a pas accès au réseau PostgreSQL/Redis et n’expose aucun port sur l’hôte. Le pont refuse une adresse qui ne figure pas dans sa liste autorisée; le pare-feu du NAS peut restreindre le trafic sortant à ces IP sur TCP 9100.

Avec Docker Compose en ligne de commande :

```sh
docker compose pull
docker compose up -d
docker compose ps
```

Attendez que PostgreSQL et Redis soient sains avant de diagnostiquer l’application. Consultez les logs du service web et du worker si l’interface ou l’actualisation ne démarre pas.

## 5. Configurer Caddy et HTTPS

Quand Caddy tourne sur le même hôte Docker, gardez `APP_BIND_IP=127.0.0.1` et faites le proxy vers le port hôte `8084`.

Quand Caddy tourne sur un autre hôte, liez le port à l’adresse LAN de l’hôte Docker, par exemple :

```dotenv
APP_BIND_IP=192.168.1.50
APP_HOST_PORT=8084
```

Pointez Caddy vers `192.168.1.50:8084` (remplacez cette adresse d’exemple par l’adresse LAN de votre hôte Docker). Dans le pare-feu, autorisez le port `8084` uniquement depuis l’adresse IP du serveur Caddy. Ne publiez pas ce port directement sur Internet. Conservez `COOKIE_SECURE=true` pour le domaine HTTPS.

Dans les paramètres Caddy, configurez le nom de domaine public et le certificat TLS. Dans l’application, ouvrez **Paramètres → Identité du site** et indiquez cette origine publique en HTTPS, sans chemin, si les liens invités par e-mail ou les QR codes sont utilisés.

## 6. Première connexion et vérifications

Connectez-vous avec le compte `admin` et le secret `INITIAL_ADMIN_PASSWORD`, puis changez immédiatement ce secret. Dans **Paramètres → Utilisateurs**, créez des comptes dédiés et attribuez seulement les groupes nécessaires. Évitez les tâches quotidiennes avec le compte Admin.

Une base neuve ne contient pas de machine, prix filament, tarif électrique ou coordonnées d’entreprise préremplis. Configurez vos machines et paramètres de calcul dans **Paramètres**, puis actualisez les catalogues et les sources électriques avant de produire un devis.

Vérifiez ensuite :

- le cadenas HTTPS et le certificat sur le domaine public;
- les statuts sains PostgreSQL et Redis et l’état actif du worker;
- l’accès aux pages correspondant aux groupes créés;
- l’actualisation des catalogues et des taux BCE;
- la création d’un devis de test et l’ouverture de son PDF;
- le chemin de stockage des fichiers sous `DATA_ROOT`.

Configurez le SMTP dans **Paramètres → E-mail** et utilisez l’adresse de test avant d’envoyer des documents.

## Mises à jour et sauvegardes

Avant chaque mise à jour, sauvegardez PostgreSQL, `data`, `devis` et `redis-data`. La base contient les paramètres, les comptes et les données de l’application; les fichiers sous `devis` contiennent les PDF/JSON nécessaires à l’historique. Le Compose Release utilise des tags applicatifs versionnés et des empreintes pour Python, PostgreSQL, Redis et Alpine; vérifiez leurs mises à jour dans les changements du dépôt avant de les remplacer.

Après sauvegarde, sélectionnez **Pull and redeploy** dans Portainer ou exécutez `docker compose pull && docker compose up -d`. Les mises à jour peuvent modifier le schéma de base. Pour revenir en arrière, restaurez une sauvegarde complète de la base et des fichiers prise ensemble et redéployez l’image correspondante; ne démarrez pas une ancienne image sur une base migrée sans restauration.

Après le redémarrage, connectez-vous comme Admin et lancez **Paramètres → Système → Lancer le contrôle**. Confirmez que PostgreSQL, les réglages, les documents et Redis sont accessibles; un worker absent apparaît comme avertissement. Consultez aussi les erreurs ou tâches partielles dans l’historique de la même page avant de remettre l’application en service.

## Environnement de développement isolé

Après validation du workflow GitHub Actions, la branche `Dev` publie les images sous les tags mobiles `ghcr.io/tk-ryuzaki/3dcost:dev` et `ghcr.io/tk-ryuzaki/3dcost:brother-print-dev`, ainsi que les tags immuables `dev-sha-<commit>` et `brother-print-dev-sha-<commit>`. Pour reproduire un test ou un audit, utilisez les tags SHA du même commit pour l’application et le pont; les tags mobiles servent au déploiement courant de Dev. Ces images sont distinctes des versions de production. Le fichier [`compose.dev.yaml`](../compose.dev.yaml) les tire directement; Portainer n’a pas à construire le code sur le NAS. Le fichier [`.env.dev.example`](../.env.dev.example) est un modèle sans secrets.

Sur Vaerminia, crée ces dossiers. Pour exécuter Compose en ligne de commande, clone la branche `Dev` afin d’obtenir les fichiers de stack; avec le Web editor de Portainer, colle `compose.dev.yaml` et reporte les valeurs du modèle dans **Environment variables** :

```sh
mkdir -p /volume1/docker/3dcost_dev/{data,devis,postgres-data,redis-data}
git clone --branch Dev https://github.com/TK-Ryuzaki/radis-3d-cost.git
cd radis-3d-cost
cp .env.dev.example .env.dev
```

Remplace `POSTGRES_PASSWORD` et `INITIAL_ADMIN_PASSWORD` dans `.env.dev` par deux secrets différents (par exemple `openssl rand -hex 32`). Vérifie que `DATA_ROOT` pointe vers `/volume1/docker/3dcost_dev`; ne le règle jamais sur le dossier de production. `APP_BIND_IP=172.16.0.16` et `APP_HOST_PORT=8085` permettent à Caddy sur OPNsense (`172.16.0.10`) de joindre cette instance sans réutiliser le port de production. Configure son domaine de test vers `172.16.0.16:8085` et limite l’accès au port 8085 au serveur Caddy dans le pare-feu. `COOKIE_SECURE=true` est prévu pour le domaine HTTPS.

Lance l’instance avec :

```sh
docker compose -f compose.dev.yaml --env-file .env.dev pull
docker compose -f compose.dev.yaml --env-file .env.dev up -d
docker compose -f compose.dev.yaml --env-file .env.dev ps
```

Dans Portainer, crée une stack avec `compose.dev.yaml` et définis les variables de `.env.dev.example` dans **Environment variables**. Tu peux utiliser le Web editor ou la source Git; Portainer tire les images publiées depuis GHCR et n’a pas à construire le code. Après un push validé sur `Dev`, choisis **Pull and redeploy** pour récupérer les images récentes. Les containers et dossiers de données restent distincts de la production; ne monte pas les dossiers de production et n’importe pas de données de production dans cette base de test.
