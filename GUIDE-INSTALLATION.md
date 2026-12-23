# IVAO AIRAC Builder — guide d'installation (application fenêtrée)

L'application s'ouvre dans une **fenêtre native** (« IVAO AIRAC Builder »),
sans navigateur et sans terminal. Le serveur local démarre et s'arrête
avec la fenêtre.

## Prérequis (une seule fois)

- macOS, avec **Python 3.9 ou plus** installé (https://www.python.org/downloads/).
- ~500 Mo d'espace disque pour la compilation (le dossier `dist/` représente
  environ 150–250 Mo une fois construit).

## Installation — méthode recommandée (double-clic)

1. Ouvrez le dossier du projet dans le **Finder**.
2. **Double-cliquez `installer.command`**.
   - Une fenêtre Terminal s'ouvre : c'est normal, elle affiche la progression.
   - Premier lancement : le script construit l'application (quelques minutes),
     l'installe dans `/Applications`, puis la lance.
   - Les lancements suivants : réutilise le build existant et réinstalle en
     quelques secondes.
3. La fenêtre **« IVAO AIRAC Builder »** s'ouvre. Fermez la fenêtre Terminal
   quand elle vous invite à appuyer sur une touche.

> Si macOS refuse d'ouvrir l'app (« développeur non identifié ») : faites un
> **clic droit** sur « IVAO AIRAC Builder » dans `/Applications` → **Ouvrir** →
> confirmez. Cela n'arrive qu'une fois (l'app n'est pas signée).

## Installation — méthode manuelle (terminal)

```bash
./build.sh                                    # construit dist/IVAO AIRAC Builder.app
open "dist/IVAO AIRAC Builder.app"            # lance directement
# ou : ouvrir dist/IVAO-AIRAC-Builder.dmg puis glisser l'app vers Applications
```

## ⚠️ Premier lancement : macOS / Windows bloquent l'app ?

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

## Premier lancement : vos tests rapides

1. La fenêtre s'ouvre (1400×900). Les **analyses sauvegardées** de votre
   dossier projet sont-elles listées ? (En développement, les données restent
   dans le dossier projet ; pour une copie de l'app installée ailleurs, les
   données seront créées dans
   `~/Library/Application Support/IVAO-AIRAC-Builder/`.)
2. **Glissez-déposez un PDF AIRAC** dans la fenêtre : l'analyse démarre-t-elle ?
3. Importez un petit zip Aurora, copiez un texte et **collez-le** quelque part
   (les sélections des listes, l'édition des rapports).
4. Réglez un paramètre dans **Paramètres**, fermez l'app, rouvrez-la :
   le réglage doit être conservé.
5. Fermez la fenêtre : **aucune console ne doit rester ouverte**, et un second
   lancement fonctionne normalement.

## Où vivent les données ?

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

## Mettre à jour vers une nouvelle version

```bash
git pull
./build.sh          # ou re-double-cliquer installer.command
```

## Désinstaller

1. Glissez « IVAO AIRAC Builder » depuis `/Applications` vers la corbeille.
2. (Optionnel) Supprimez `~/Library/Application Support/IVAO-AIRAC-Builder/`
   pour effacer aussi les données.
