# foo_sonic

Foo Sonic is an open-source, local audio similarity component for foobar2000
on Windows x64. It analyzes your music library and uses the resulting index for
similar tracks, sonic journeys and DJ Stretch.

## English quick start

1. Download the Windows x64 `.fb2k-component` from [GitHub Releases](https://github.com/thomasandro/foo_sonic/releases).
   Open **Preferences → Components → Install**, choose the file, then restart foobar2000.
   The bundle includes Python, FFmpeg, FFprobe and the audio model.
2. Add your music to the foobar2000 media library, then choose
   **Library → Foo Sonic → Index new or changed tracks**. If you already use Foo
   Sonic, the same index works with the new version.
   To index a smaller batch, select tracks in a playlist and right-click **Foo Sonic →
   Index current selection**.
3. Right-click one track for **Find 20 similar tracks** or **Discover similar tracks**,
   or select two or more tracks for **Create sonic journey**.
4. Choose **Playback → Foo Sonic → DJ Stretch** during playback in **Default** or
   **Random** order. By default, it queues three intermediate tracks. Change
   the number or enable Auto in **Playback → Foo Sonic → Track counts…**.
5. To generate a playlist from the active playlist, choose **Playback → Foo Sonic →
   Create DJ Stretch playlist…**. Pick **Normal (playlist order)** or **Random**
   and choose how many tracks to insert between each pair. The command creates
   a separate playlist and keeps every entry from the source playlist.

See the [English installation and user guide](docs/distribution.md) for the
full menu paths, index maintenance and third-party notices.

## Find similar tracks without opening foobar2000

Extract the bundled Windows x64 `.fb2k-component` with a ZIP tool and open
PowerShell in the extracted `engine` folder. This example uses the included
Python and the existing index in the default foobar2000 profile.

```powershell
$db = Join-Path $env:APPDATA 'foobar2000-v2\foo_sonic\sonic.sqlite3'
$seed = 'D:\Music\Artist\Album\Track.flac'
& .\python\python.exe -m foo_sonic --db $db similar $seed --limit 5 --json
```

Replace `$seed` with the full path to a track you have already indexed. For a
portable profile or a custom index location, set `$db` to the full path shown
in **Library → Foo Sonic → Index status**. The search reuses the existing
index and returns up to five matches as JSON, each with a `path` and a `score`.

## Guide en français

Outil Windows de recherche musicale par le son pour foobar2000. Le moteur analyse les fichiers audio localement, calcule un vecteur par titre et retrouve les **20 voisins les plus proches** du morceau de référence. Il s’utilise depuis le menu contextuel de foobar2000 64 bits ou en ligne de commande, sans Plex ni Last.fm.

## Composant foobar2000 64 bits

1. Installez l’archive tout-en-un `.fb2k-component` depuis **Preferences → Components → Install**, puis redémarrez foobar2000. L’archive inclut Python, le modèle et les décodeurs.
2. Sur un nouveau profil, ajoutez vos fichiers dans la médiathèque foobar2000 puis choisissez **Library → Foo Sonic → Index new or changed tracks**. Le premier index sera créé dans `foo_sonic/sonic.sqlite3` sous le profil. Pour reprendre un index existant, **Preferences → Advanced → Tools → Foo Sonic → SQLite index path** accepte son chemin absolu. Une valeur déjà renseignée est réutilisée.
3. Faites un clic droit sur un titre et choisissez **Foo Sonic → Find 20 similar tracks**. La recherche se fait en arrière-plan et les résultats accessibles s’ouvrent dans une nouvelle playlist, dans l’ordre du score.

Dans le clic droit **Foo Sonic → Similar track count**, choisissez un nombre prédéfini ou ouvrez **Custom…** pour choisir de 1 à 100 titres. Foo Sonic mémorise ce réglage commun aux deux recherches et affiche le nombre choisi dans les deux commandes. La valeur par défaut est 20.

**Foo Sonic → Discover similar tracks** propose des voisins plus variés à partir du même index. Le mode garde au plus deux pistes par artiste et une par album lorsque les tags sont renseignés. Il écarte les copies identifiées d’un même enregistrement, y compris celles du titre de départ. Une version live ou un remix peut rester éligible. La playlist peut contenir moins de titres que demandé si trop peu de voisins respectent ces critères. La même recherche est disponible en ligne de commande avec `similar --discover`.

Dans **View → Console**, les recherches de similaires et DJ Stretch affichent les étapes du calcul, la progression du parcours de l’index et le nombre de pistes retenues. DJ Stretch Auto affiche la similarité cosinus de la paire, le seuil de passage direct et le motif quand il garde une transition directe.

Le clic droit **Foo Sonic → Similarity filter…** permet de mémoriser une [requête foobar2000](https://wiki.hydrogenaudio.org/index.php?title=Foobar2000%3AQuery_syntax) pour les deux modes. Seuls les titres de la médiathèque qui correspondent à la requête et figurent dans l’index Foo Sonic sont admissibles. Par exemple, utilisez `GENRE IS Jazz`, `%path% HAS "D:\Music\Jazz\"` ou `NOT ARTIST IS "Dr. Feelgood"`. Laissez le champ vide pour désactiver le filtre. Avec un filtre actif, Discovery privilégie la variété, puis peut compléter la playlist avec d’autres titres du même artiste ou album. Il continue d’écarter les doublons reconnus.

**Library → Foo Sonic → Index status** affiche le chemin de l’index, ses totaux et la couverture de la médiathèque foobar2000. La ligne **not yet in index** compte les fichiers absents du catalogue. Les modifications de fichiers déjà connus sont vérifiées lors de l’indexation. Sélectionnez une ligne dans la liste des erreurs pour voir le chemin et le dernier message du décodeur. La vue affiche jusqu’à 500 erreurs et signale les chemins indisponibles parmi celles affichées. **Retry failed files** retente toutes les erreurs du catalogue, affiche la progression, puis actualise la vue. Si vous arrêtez le traitement, les lots terminés restent enregistrés.

Le bouton **Create playlist of unindexed tracks** crée une playlist foobar2000 avec les fichiers de la médiathèque qui n’ont encore aucune entrée dans l’index. Les erreurs et les silences déjà recensés gardent leur statut. Après avoir fermé la fenêtre, sélectionnez un lot dans la nouvelle playlist et utilisez **Foo Sonic → Index current selection**.

Lors d’une indexation ou d’une reprise, le décodeur de foobar2000 prend le relais quand FFmpeg échoue ou que ses extraits ne contiennent pas de son exploitable. Le décodeur de secours cherche le premier passage audible, ce qui peut récupérer un morceau caché après une longue pause. Une piste dont le décodage complet confirme le silence sur tous les canaux apparaît dans le total **silent**. Foo Sonic mémorise ce résultat jusqu’à la prochaine modification du fichier et écarte la piste des recherches de similarité.

Si les canaux s’annulent au moment de créer le mix mono utilisé par MusiCNN, Foo Sonic analyse le canal le plus énergique des extraits.

Dans **Index status**, **Clean up old paths…** affiche un aperçu et demande confirmation avant de retirer les anciennes entrées de l’index. Un chemin est proposé si son fichier a disparu d’un dossier local accessible où Foo Sonic retrouve au moins un titre déjà indexé et inchangé. Les chemins des disques débranchés, des partages réseau et des dossiers impossibles à vérifier restent dans l’index. Foo Sonic revérifie chaque chemin au moment de la suppression. Les fichiers musicaux restent sur le disque.

**Playback → Foo Sonic → DJ Stretch** active les transitions pendant la lecture. En ordre normal, Foo Sonic prépare un parcours jusqu’à la ligne suivante. En **Random**, il tire la destination dans la playlist en cours et la programme après les intermédiaires. Si Auto garde une transition directe, il programme la destination seule. Dans **Playback → Foo Sonic → Track counts…**, choisissez un nombre fixe ou cochez **Use Auto mode** et réglez le maximum. Les deux réglages vont de 0 à 20, valent 3 par défaut et sont mémorisés séparément. Avec 0, la transition est toujours directe. Le DJ écarte les intermédiaires déjà joués et les versions qu’il reconnaît grâce aux tags artiste et titre. Cet historique est réinitialisé à l’arrêt de la lecture ou à la désactivation de DJ Stretch. Le DJ laisse la priorité à la file manuelle et laisse la lecture suivre son cours si le calcul arrive trop tard ou si le nombre fixe ne peut pas être atteint.

Pour créer un parcours, sélectionnez au moins deux titres dans une playlist, puis choisissez **Foo Sonic → Create sonic journey** dans le menu contextuel. Dans le dialogue, **Move up** et **Move down** changent l’ordre de lecture. Sélectionnez une ligne et réglez **Tracks to next** sur 0 à 20 (9 par défaut). Le nombre s’applique au passage vers la ligne suivante. **Apply to all gaps** applique cette valeur à toutes les paires. Choisissez 0 pour enchaîner deux titres directement. **Create playlist** lance le calcul en arrière-plan et affiche la progression par paire. Si l’index manque de titres intermédiaires, Foo Sonic indique la paire concernée pour que vous puissiez réduire le nombre demandé.

Cochez **Auto** et réglez **Maximum added per pair** pour laisser Foo Sonic choisir de 0 à 20 intermédiaires par paire, dans la limite indiquée. Auto garde l’enchaînement direct quand les morceaux sont déjà proches ou que les intermédiaires disponibles améliorent trop peu la transition la plus abrupte. **Preview route** affiche l’ordre de lecture et le nombre de pistes ajoutées. **Create playlist** reprend cet aperçu si les réglages et l’ordre des étapes sont identiques. Le mode Auto utilise le même index et respecte la fourchette de durée des morceaux intermédiaires.

Foo Sonic évite de répéter un même morceau du même artiste sur l’ensemble du parcours. Pour la comparaison, il regroupe les titres dont les mentions de version sont reconnues, par exemple `Reel 4: Loose [take 13]` et `Loose (Live)`. Choisissez une seule version d’un morceau comme point de passage.

Dans **Intermediate track duration**, les champs **Minimum** et **Maximum** filtrent les morceaux ajoutés sur tout le parcours, bornes comprises. Saisissez les durées au format `m:ss` (par exemple `2:30`) ou en secondes. Laissez un champ vide pour désactiver la borne correspondante. **Create playlist** mémorise ces deux champs pour les prochains parcours, y compris après redémarrage. Les titres sélectionnés servent de points de passage quelle que soit leur durée. Foo Sonic utilise en priorité les durées déjà connues de la médiathèque foobar2000 et vérifie au besoin les autres fichiers candidats avec FFprobe. L’index existant est réutilisé.

Pour actualiser l’index, choisissez **Library → Foo Sonic → Index new or changed tracks**. La commande vérifie les fichiers de la médiathèque foobar2000 et réutilise les entrées inchangées de la base configurée. Les fichiers nouveaux ou modifiés sont analysés en arrière-plan. Les erreurs déjà enregistrées pour des fichiers inchangés restent en mémoire. Après une annulation, relancez la même commande pour reprendre à partir des lots enregistrés.

**Library → Foo Sonic → Parallel analyses** mémorise le choix de **1**, **2** ou **4** analyses à la fois, avec **4** par défaut. Le réglage s’applique au prochain traitement de la médiathèque, d’une sélection ou des fichiers en erreur.

Pour indexer un lot, sélectionnez un ou plusieurs titres dans une playlist, puis faites un clic droit et choisissez **Foo Sonic → Index current selection**. La commande traite les fichiers sélectionnés et réutilise les entrées inchangées du même index. Un nouveau profil peut commencer son indexation de cette façon.

Pour compiler l’archive, extrayez le [SDK officiel de foobar2000](https://www.foobar2000.org/SDK) dans un dossier où Visual Studio peut écrire. Avec Visual Studio 2026 et Python 3.12, exécutez `.\native\build.ps1 -Bundled -SdkPath 'C:\chemin\vers\sdk'` depuis le dépôt. Le script vérifie les empreintes des dépendances et produit l’archive et les sources FFmpeg dans `data/native-build`. Sans `-Bundled`, il produit l’archive de développement. Celle-ci utilise **Folder containing foo_sonic** et le moteur préparé par `setup.ps1`. Voir [les notices et sources](docs/distribution.md).

## Démarrage sous Windows

1. Installez [Python 3.12 x64](https://docs.python.org/3.12/using/windows.html) et FFmpeg avec FFprobe. Si vous utilisez WinGet, `winget install --id Gyan.FFmpeg --exact` installe les deux. Rouvrez PowerShell pour actualiser le PATH.
2. Depuis le dossier du dépôt, lancez `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1`. L'installation crée un environnement Python dans `.venv` et télécharge un modèle d'environ 3 Mio dont le SHA-256 est vérifié. Si nécessaire, passez `-PythonExe "C:\chemin\vers\python.exe"` au script.
3. Indexez un dossier représentatif avec au moins 21 fichiers. Cherchez ensuite les voisins d'un titre de ce dossier.

```powershell
$sonic = '.\.venv\Scripts\python.exe'
& $sonic -m foo_sonic index 'D:\Musique\Échantillon'
& $sonic -m foo_sonic status
& $sonic -m foo_sonic similar 'D:\Musique\Échantillon\Un titre.flac' --m3u8 '.\voisins.m3u8'
```

Chargez `voisins.m3u8` depuis **File → Load Playlist** dans foobar2000. Le prototype écrit les chemins absolus en UTF-8 et crée une nouvelle playlist à chaque export vers un nouveau nom. Ajoutez `--json` pour obtenir les chemins et scores sous forme de données ou `--limit 30` pour demander 30 résultats. Le morceau de départ peut être un fichier extérieur au catalogue. La recherche exclut le chemin de référence et renvoie les résultats disponibles si le catalogue contient moins de titres que demandé.

Les téléchargements ont lieu à l'installation. Ensuite, la lecture audio, l'analyse et la recherche s'exécutent sans service Internet. Les fichiers musicaux sont ouverts en lecture.

## Bibliothèque de 400 000 titres

- **Indexation par dossiers.** Passez un ou plusieurs fichiers ou dossiers à `index`. Le scan parcourt les sous-dossiers et traite les fichiers par petits lots. Limitez ou augmentez le parallélisme avec `--workers 1` à `--workers 8` (2 par défaut). Les erreurs sont signalées et mémorisées. Utilisez `index --retry-errors ...` pour les réessayer.
- **Reprise.** Relancez la même commande après une interruption. Les lots déjà validés sont conservés et les fichiers dont la taille et la date de modification correspondent sont réutilisés. Les entrées de chemins déplacés ou supprimés restent dans le catalogue du prototype et peuvent ressortir dans les résultats. Pour repartir d'un catalogue vide, choisissez un nouveau chemin avec `--db` et réindexez les dossiers à conserver.
- **Stockage et recherche.** La base SQLite est `data/sonic.sqlite3` par défaut. Pour imposer un autre emplacement, ajoutez par exemple `--db 'C:\foo_sonic\musique.sqlite3'` avant le sous-ordre, sur un disque local. 400 000 vecteurs de 200 valeurs `float32` occupent environ **305 Mio** avant les chemins, les index SQLite et le journal. La recherche exacte lit au plus 4 096 vecteurs à la fois et conserve les meilleurs scores jusqu’à la limite demandée. La latence augmente avec le nombre de fichiers indexés.
- **Analyse audio.** FFmpeg échantillonne jusqu'à 27 secondes en mono à 16 kHz. Pour les morceaux longs, trois segments de neuf secondes sont centrés autour de 20 %, 50 % et 80 % de la durée. MusiCNN reçoit des spectrogrammes log-mel par fenêtres d'environ trois secondes. Le moteur moyenne et normalise leurs vecteurs, puis classe par similarité cosinus. Le score indique un classement relatif dans le modèle.
- **Périmètre.** Formats ciblés selon le décodeur disponible, dont FLAC, WAV, MP3, AAC/M4A, Ogg et Opus. L'unité d'analyse est le premier flux audio d'un fichier. Les pistes virtuelles CUE et la séparation des sous-pistes restent à traiter. Deux copies du même enregistrement à des chemins différents peuvent apparaître côte à côte.

Le coût principal est le premier décodage de la collection. Mesurez le débit sur des dossiers représentatifs de vos formats et supports, puis divisez 400 000 par le débit en titres par seconde pour obtenir une estimation en secondes. La recherche exacte sert de référence de qualité et de performance pour une éventuelle comparaison avec un index approché.

## Tests

```powershell
& $sonic -m unittest discover -s tests -v
& $sonic -m tests.benchmark --tracks 400000
```

Le test d'intégration crée des fichiers WAV, FLAC, MP3 et M4A aux chemins accentués. Il utilise le vrai modèle, contrôle la reprise, teste le cas d'un fichier illisible et vérifie les 20 résultats ainsi que la playlist. Il est ignoré si FFmpeg, FFprobe ou le fichier ONNX manque. Le benchmark construit une base temporaire de vecteurs synthétiques et mesure l'espace et la latence de recherche. Il isole le coût de la recherche de celui du décodage audio.

Le benchmark Windows de 400 000 vecteurs a produit une base de **400,3 Mio** et une recherche en **3,65 à 3,78 s** sur trois requêtes.

## Architecture et licences

La [comparaison des projets existants](docs/architecture.md) détaille le choix de MusiCNN, ONNX Runtime et SQLite. Le code de foo_sonic est sous [licence MIT](LICENSE). Le modèle téléchargé séparément est l'export ONNX de MusiCNN publié par AudioMuse-AI sous ISC, selon leur [notice de licence](https://github.com/NeptuneHub/AudioMuse-AI/blob/main/LICENSE). FFmpeg est fourni séparément. Sa licence dépend de la distribution utilisée. [Conditions de licence de FFmpeg](https://ffmpeg.org/legal.html).
