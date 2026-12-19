# Tests

## Panoptic

### Backend (`panoptic_back/test`, pytest)

```sh
cd panoptic_back && python -m pytest test panoptic/core/task/tests
```

- `python -m pytest` (pas `pytest` seul) : c'est ce qui rend `panoptic` importable sans l'installer.
- `panoptic/core/task/tests` contient les tests du cycle de vie des plugins.
- Les écritures d'un plugin via `PluginProjectInterface` (`test_plugin_interface.py`) : elles
  préviennent les clients (callback de commit du projet), création de groupes de propriétés ; la mise à
  jour des params d'un plugin (validation, `Enum` enregistrés en JSON puis rechargés), lecture des
  valeurs de tags par tag (`get_sha1_tag_values` / `get_instance_tag_values`).
- Les bases (`*_db.py`), le modèle undo / redo (`test_undo_redo.py`), la migration des anciens
  projets (`test_legacy_migration.py`, `test_conversion.py`), l'import de dossier et l'import / export
  CSV (`test_import_export.py`, sur les images et CSV de `test/data`).
- Les actions de plugin (`test_action_registry.py`) : conditions d'affichage des paramètres
  (`visible_if`), un paramètre caché garde sa valeur par défaut même si l'UI l'envoie. Un nombre ou un
  booléen reçu en texte (champ vidé, saisie en cours) est converti, ou garde sa valeur par défaut.
- La commande de mise à jour d'un plugin pip (`test_plugin_installer.py`) : un torch CUDA passe par
  uv avec `--torch-backend=auto` pour rester CUDA, les autres cas gardent `pip install -U` ; sans uv,
  la mise à jour est refusée si pip remplacerait un torch CUDA (rapport `--dry-run`).
- L'option `--db` du CLI (`test_cli.py`) : fichier ou dossier, appliquée aussi aux sous-commandes.
- Le fichier de configuration (`test_config.py`, `test_cli.py`) : priorités CLI > env > fichier, chemins
  relatifs au fichier, erreurs de validation, restriction `data_paths`
  des routes filesystem / images (y compris `..` et liens symboliques).
- `test/scripts/` contient des benchmarks, ce ne sont pas des tests.

### Frontend (`panoptic_front/test/group`, `panoptic_front/test/map`, node)

```sh
cd panoptic_front
npm test            # grouping / clustering (test/group) + vue spatiale (test/map)
npm run test:sim    # simulation aléatoire du grouping
npm run bench:grid  # qualité et temps de calcul du mode grille (hors CI)
```

Nécessite Node 24. Détails dans `test/group/README.md` et `test/map/README.md`.

`test/map` couvre le placement en grille de la vue spatiale (`src/mixins/mapview/GridLayout.ts`) :
une case distincte par image (cas limites compris), déterminisme, et la conservation de la
projection mesurée sur des nuages synthétiques (voisinages, corrélation des distances, groupes
d'un seul tenant, groupes distincts qui ne se touchent pas), ainsi que le cache de grille par carte, la géométrie de l'outil de sélection par cases (curseur, rectangle, tracé continu), les contours et îlots de groupes, les règles du snake caché dans le mode grille et le seuil de score de la recherche par similarité (`ScoreFilter.ts`).

### Action « Tests » (`.github/workflows/tests.yml`)

Lancée sur chaque PR (et à la main) : tests backend (Python 3.13) et frontend (Node 24), sur Linux.
Le job « Tests OK » agrège les deux : c'est le check à rendre obligatoire dans la protection de
`main` pour interdire le merge tant qu'un test est rouge.

### Action « Test Installation » (`.github/workflows/test-install-scripts.yml`)

Lance le script d'installation de chaque OS (Linux, macOS, Windows), puis `install/verify_install.py`
(import de torch et vectorisation d'une image avec CLIP).

- Déclenchement manuel (onglet Actions ou `gh workflow run test-install-scripts.yml`), et avant
  chaque publication (voir plus bas).
- Installe `panoptic` depuis le checkout de la branche, pas depuis PyPI.
- Option `panopticml_branch` : branche GitHub de PanopticML à installer (vide : version PyPI).
- La vérification tourne sur CPU (`PANOPTICML_DEVICE=cpu`) : sur les runners macOS, MPS échoue
  parfois à compiler ses kernels Metal.

### Tests avant une release

Publier une release sur GitHub (pas un brouillon) crée le tag `v*.*.*`, qui lance « Hatch Build and
Publish ». Ce workflow lance d'abord « Tests » et « Test Installation » sur le code du tag. La
publication sur PyPI, puis l'image Docker, n'a lieu que si tout est vert. Le front est rebuildé
(`npm run build` vers `panoptic_back/panoptic/html`) juste avant le build du paquet, et commité sur
la branche avec la version.

Le commit visé par le tag ne doit pas contenir `[skip ci]` dans son message : GitHub ignore alors
aussi le push du tag, et aucun workflow ne se lance.

Lancement à la main (onglet Actions) : l'option `version` fixe la version publiée. Vide, la version
est incrémentée (`1.0.0rc3` → `1.0.0rc4` pour une pré-version, sinon `1.0.0` → `1.0.1`).

Si un test échoue, rien n'est publié et la release repasse en brouillon. Le tag reste : après
correction, il faut en faire une nouvelle (ou supprimer le tag avant de republier).

## PanopticML

### Tests (`tests/test_transformers.py`, pytest)

Pour chaque modèle de `ModelEnum` : image→vecteur, texte→vecteur, index faiss, recherche
image→image et texte→image, et le chemin de calcul utilisé en prod (`forward_from_arrays`).

`tests/test_cluster_by_tags.py` : `cluster_by_tags` sans modèle (vecteurs factices), vérifie que
chaque tag garde ses images quand une partie des vecteurs texte vient du cache.

`tests/test_recommend_tags.py` : `recommend_tags` (recommandation automatique de tags) sans
modèle : classement pour une image et pour un groupe (similarité moyenne), embeddings des tags
calculés une seule fois, refus d'une propriété non-tag ou d'un modèle sans texte.

`tests/test_suggest_images_for_tag.py` : `suggest_images_for_tag` (suggestions du pinceau) sur un
vrai index faiss et des vecteurs synthétiques : images proches des images taggées et leur ancre,
texte seul sans image taggée, effet du poids texte/images, propriété en mode instance, modèle sans texte.

`tests/test_clustering.py` : kNN cosinus torch (comparé à un calcul exhaustif numpy, sur CPU) et
action HDBSCAN `compute_density_clusters` (UMAP + HDBSCAN) sur des groupes synthétiques bien
séparés, plafond de taille des clusters, rattachement des images non classées, très petites
sélections. Tourne avec ou sans CUDA ; sans CUDA, c'est le kNN pynndescent d'UMAP qui est utilisé.
Vérifie aussi que le préchauffage du chemin HDBSCAN part une seule fois, au premier clustering
k-means, que sans sélection les vecteurs sont lus sans filtre sha1, que la réduction UMAP est
mise en cache par type de vecteur (réutilisée pour le projet et ses sous-ensembles, recalculée
après un import, jamais remplacée par celle d'une sélection plus petite).

`tests/test_api_embedder.py` : types de vecteurs calculés par une API d'embeddings, contre un faux
serveur local aux formats llama.cpp et vLLM (batchs, ordre des vecteurs, erreurs, tâche de calcul,
actions du plugin). Avec `PANOPTICML_TEST_API_URL` (et `PANOPTICML_TEST_API_KEY` si besoin), teste
aussi un vrai serveur : recherche texte→image sur les photos de `tests/resources`.

```sh
cd PanopticML
PYTHONPATH=../Panoptic/panoptic_back pytest tests
```

- `PYTHONPATH` n'est utile que si `panoptic` n'est pas installé dans l'environnement.
- `PANOPTICML_TEST_MODELS=clip,siglip,dinov3` : ne teste que ces modèles (noms de `ModelEnum`).
  Vide ou `all` : tous les modèles (~11 Go à télécharger au premier lancement).
- `PANOPTICML_DEVICE=cpu|cuda|mps` : force le device, sinon il est détecté automatiquement.
  En auto, si un modèle échoue sur MPS au chargement, PanopticML repasse sur CPU.
- Ne pas lancer `pytest` à la racine : il récupère `mistral_test.py`, qui n'est pas un test.

### Action « Tests Multi-Plateformes » (`.github/workflows/workflow.yaml`)

Lance les tests sur Python 3.11 à 3.13. Déclenchée sur chaque PR, avec les valeurs par défaut sauf
`panoptic-branch=main`, et à la main avec ces options :

| Option | Défaut | Rôle |
|---|---|---|
| `os` | `all` | `ubuntu-latest`, `windows-latest`, `macos-latest` ou `all` |
| `panoptic-branch` | vide | Branche GitHub de Panoptic à installer. Vide : dernière version sur PyPI |
| `all-models` | non | Teste tous les modèles, sinon seulement clip, siglip et dinov3 |
| `debug` | non | Ouvre une session tmate si un job échoue (30 min max) |

```sh
gh workflow run workflow.yaml --ref <branche> -f os=macos-latest -f panoptic-branch=main
```

- Le job « Tests OK » agrège toute la matrice : c'est le check à rendre obligatoire dans la
  protection de `main`.
- Tant que Panoptic 1.0 n'est pas sur PyPI, il faut indiquer `panoptic-branch=main`.
- Sur macOS, les tests tournent sur CPU (`PANOPTICML_DEVICE=cpu`), parce que le GPU virtualisé
  des runners donne des vecteurs CLIP / SigLIP faux.
