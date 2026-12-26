# IVAO AIRAC Builder — Guide d'installation

L'application s'ouvre via un serveur local qui tourne en arrière plan et qui s'arrête avec l'application.
L'application tourne à la fois sur Mac et Windows.

## Prérequis

- macOS ou Window, avec **Python 3.9 ou plus** d'installé (https://www.python.org/downloads/).
- environ 500 Mo d'espace disque pour la compilation.

## Installation — méthode recommandée

1. Téléchargez le fichier de l'application de la dernière version disponible sur le **GitHub**.
2. **Double-cliquez sur le fichier `IVAO-AIRAC-Builder-...` pour extraire l'application.
   - Si vous êtes sur Mac, vous devez glissez-déposez l'application dans le dossier des applications.
   - Si vous êtes sur Windows, vous devez lancer le fichier de l'application qui a été extrait du zip.
   -  Lors de l'installer, veillez à autoriser l'installer car les système d'exploitation le bloque par défaut ;)
   - Une fois l'installation terminée, vous pouvez supprimer les fichiers d'installations.
3. La fenêtre **« IVAO AIRAC Builder »** s'ouvre.

> Si macOS refuse d'ouvrir l'app (« développeur non identifié ») : faites un
> **clic droit** sur « IVAO AIRAC Builder » dans `/Applications` → **Ouvrir** →
> confirmez. Cela n'arrive qu'une fois (l'app n'est pas signée).

## Installation — méthode manuelle

```bash
./build.sh                                    # construit dist/IVAO AIRAC Builder.app
open "dist/IVAO AIRAC Builder.app"            # lance directement
# ou : ouvrir dist/IVAO-AIRAC-Builder.dmg puis glisser l'app vers Applications
```

## FAQ 

### ⚠️ Que faire si macOS / Windows bloquent l'app ?

L'application n'est **pas signée numériquement** (ni notarisation Apple, ni certificat Windows), donc les deux systèmes affichent un avertissement au **premier** lancement. C'est normal pour une app indépendante — il suffit de confirmer une fois :

**macOS**

1. Faites un **clic droit** sur « IVAO AIRAC Builder » → **Ouvrir** → confirmez **Ouvrir**.
2. Si macOS refuse encore (« l'app est endommagée ») : ouvrez **Réglages Système → Confidentialité et sécurité**, puis cliquez **« Ouvrir quand même »**.
3. En dernier recours (dans un Terminal) : `xattr -dr com.apple.quarantine "/Applications/IVAO AIRAC Builder.app"`

**Windows**

1. Sur l'écran bleu « Windows a protégé votre PC », cliquez **Plus d'informations** → **Exécuter quand même**.
2. Si besoin : clic droit sur l'exe → **Propriétés** → cochez **Débloquer** → OK.
3. Si Defender l'a mis en quarantaine : *Sécurité Windows → Protection contre les virus et menaces → Historique de protection → Restaurer*.

Ensuite, l'app se lance normalement — et vos données (base, analyses) sont conservées à chaque mise à jour.

### Où vivent les données ?

| Contenu | Emplacement |
|---|---|
| Base de référence, sessions, cache IA, `.env`, paramètres | `~/Library/Application Support/IVAO-AIRAC-Builder/` (installation packagée) — ou le dossier du projet en développement |
| Analyses en cours | sous-dossier `.sessions/` du dossier de données |

Vos fichiers de configuration existants (`aerodromes_militaires.txt`,
`chapitres_exclus.txt`, `donnees_exclues.txt`, `volumes.json`) sont copiés tels
quels au premier lancement et **jamais écrasés** ensuite.

> **Développeurs : app téléchargée ≠ app de dev.** L'app installée depuis le
> `.dmg` utilise `~/Library/Application Support/…` ; le serveur lancé depuis le
> dépôt (`python web_app.py`) utilise le dossier du dépôt. Les deux peuvent
> tourner en même temps sans se mélanger. Attention : `./build.sh` +
> `installer.command` installent votre build local dans `/Applications` et
> **remplacent** l'app téléchargée — pour retester une version publiée,
> réinstallez-la depuis le `.dmg` de la release.

### Mettre à jour vers une nouvelle version

```bash
git pull
./build.sh          # ou re-double-cliquer installer.command
```

### Désinstaller

1. Glissez « IVAO AIRAC Builder » depuis `/Applications` vers la corbeille.
2. (Optionnel) Supprimez `~/Library/Application Support/IVAO-AIRAC-Builder/`
   pour effacer aussi les données.
