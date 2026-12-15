# Instances et images : deux choses distinctes

Statut 2026-12-14 : analyse, aucune ligne de code changée. Décision de l'utilisateur à mettre en
œuvre : Panoptic traite les **instances** et les **images** comme deux choses distinctes, au
backend comme au front. Par défaut, importer des images (scan d'un dossier, source IIIF) ne crée
**pas** d'instances. Une instance naît d'une création explicite : import CSV avec la clé `id`
(qui peut maintenant créer des instances avec un id choisi + un chemin), API plugin, et plus
tard peut-être une action « créer des instances ».

Le modèle cible existe déjà dans les notes : [03-elements.md](03-elements.md) (§4 « instances
optionnelles », §7 « ce que voit l'utilisateur », §8 moteur), [04-moves-and-deletions.md](04-moves-and-deletions.md)
(les événements de fichier ne touchent jamais les valeurs d'instance), [05-column-store.md](05-column-store.md)
§2-§3 (niveaux, row kinds), [06-collection-manager.md](06-collection-manager.md) §3 (row kind,
`pile_by`, scope). Ce rapport liste ce qui, dans le code Python et TS actuel, empêche de rendre
la séparation réelle, et propose un ordre de travail.

**Conventions.**

- `back/` = `panoptic_back/panoptic/`, `front/` = `panoptic_front/src/`, `sdk/` =
  `panoptic_plugin_sdk/panoptic_plugin/`. Les numéros de ligne sont ceux de la branche `rust`
  au 2026-12-14, modifications non commitées comprises (importeur, `DataImport.vue`).
- **[V]** : vérifié en lisant le code. **[D]** : déduit (comportement non exécuté, ou
  raisonnement sur le code). Aucun test n'a été lancé pour ce rapport.
- **Vocabulaire.** Ce rapport suit le code : *image* = contenu (sha1, table `images`), *fichier*
  = emplacement (table `files`). La note 01 a renommé ces niveaux le 2026-12-11 (images →
  *files*, files → *paths*, en-tête de 01) ; le code Python et la note 03 n'ont pas suivi. À
  trancher avant d'écrire du code nouveau, sinon le renommage se fera deux fois.

---

## 0. Résumé

Le stockage est prêt (layout 5 : `instances` + `instance_images` ordonnée, `images` et
`subimages` entités propres, propriétés en mode `instance` / `image`). Tout le reste suppose
encore « une instance par fichier, une image par instance » :

1. **Le 1:1 naît à un seul endroit** : `write_batch` crée une instance par fichier
   (`back/core/file_source/base.py:253`, `:276`) [V]. Le retirer est une ligne ; ce qui casse
   ensuite est tout le reste.
2. **L'API ne connaît que des lignes d'instance.** Pas de liste d'images, pas de colonne au
   niveau image, pas d'image dans le delta : `/instances/base`, `/instances/column`,
   `/db_state_*`, `/delta`, `/folders/counts`, `image_stats` comptent et servent des instances
   (§2.3-2.7). Les valeurs d'images sans instance existent en base mais n'atteignent jamais
   l'écran [V].
3. **Le front est bâti sur un seul espace de slots = instances** (`columnStore.slotMap`), les
   valeurs d'image étant **copiées dans chaque slot d'instance** au chargement
   (`front/data/stores/columnStore.ts:557-572`) [V]. Le mode « Image » existant n'est qu'un
   empilement visuel d'instances par sha1 (`GroupManager.applySha1Piles`) : une image sans
   instance n'a pas de slot, donc n'existe pas pour le front.
4. **Plugins et tâches énumèrent les images via les instances** : PanopticML, Faces, DeepFaune,
   l'atlas, le calcul automatique de vecteurs après import (`get_instances(...)`) [V]. Sans
   instances, plus de vecteurs, plus d'atlas, plus de clustering.
5. **Les suppressions détruisent des instances avec leurs fichiers** (D24,
   `back/core/databases/layout3/writer.py:905-921`) [V]. Avec des instances devenues des données
   explicites de l'utilisateur, un rescan qui ne trouve plus un fichier effacerait des
   instances et leurs valeurs. Contraire à la note 04.

Ordre proposé (§5) : sémantique d'abord, puis lectures « image » au backend sans rien changer
de visible, puis plugins/tâches sur les images, puis sémantique des suppressions, puis espace de
lignes image au front, **ensuite seulement** couper la création d'instances au scan, enfin la
migration des projets existants. Le chemin critique est le front (§3.10).

---

## 1. Où en est le code

| couche | images | instances | lien |
|---|---|---|---|
| `data.db` (layout 5) | `images(id, hash, size)`, valeurs `image_values` / `image_tag_values` | `instances(id, key TEXT UNIQUE)`, valeurs `instance_values` / `instance_tag_values` | `instance_images(instance_id, position, image_id, file_id)`, positions 0..n-1 |
| writer / resolver | image créée par un fichier ou une instance, création **non loggée** ; purge loggée | instances loggées (champ `images` = liste entière) | une image apparaît une fois par instance |
| adaptateur (API v2) | nommée par son sha1 hex, jamais par son id | `Instance(id, file_id, sha1)` = position 0 | `_first_image` (`adapter.py:171-174`) |
| front | pas d'existence propre : un sha1 par slot d'instance | slots du `columnStore` | piles par sha1 |

[V] Schéma : `back/core/databases/layout3/schema.py:45-93`. Le modèle API :
`back/core/databases/data/models.py:84-87` (`Instance` sans `key`, sans liste d'images).

Décisions antérieures que ce travail remet en cause, à rouvrir explicitement
(`panoptic_back/notes/layout3_plan.md`) :

- **D2** « le contrat HTTP / WebSocket et le front ne changent pas » : impossible à tenir ; il
  faut au minimum des routes additives (§6).
- **D24** « supprimer dossier / fichiers supprime les instances restées sans fichier » : à
  inverser (§2.8).
- **D8** clé d'instance TEXT `str(id)` : devient la question « l'identité CSV est-elle `id` ou
  `key` ? » (§2.9, §4.7).

---

## 2. Backend : chaque endroit où instance == image

### 2.1 Sources de fichiers, scan, rescan

- **Création 1:1** [V] `back/core/file_source/base.py:245-282` (`write_batch`) : pour chaque
  fichier lu, `allocate_files(n)` et `allocate_instances(n)` (`:252-253`), puis
  `commit.instances[iid] = Instance(id=iid, file_id=fid, sha1=...)` (`:276`). C'est le seul
  appelant de `allocate_instances` hors importeur ; local et IIIF passent tous deux par
  `ImportSourceTask` → `write_batch` (`back/core/task/import_source_task.py:133`, `:142`) [V].
  Couper ici suffit à ne plus créer d'instances, et le writer l'accepte : un fichier crée son
  image seul (`adapter_writes.py:294-309`, `_image`) [V].
- **Rescan / resync** [V] `import_source_task.py:83-99` : les fichiers disparus sont
  supprimés par `delete_folders` / `delete_files`, qui emportent les instances (D24, §2.8).
  Aujourd'hui sans conséquence (ces instances étaient des doublons du fichier) ; demain, perte
  de données utilisateur.
- **Changement de contenu** [V] un fichier déjà connu (même dossier, même nom) est sauté
  (`import_source_task.py:77`) : un fichier modifié sur disque garde son ancienne image.
  Hors sujet ici, mais il faudra décider si une instance suit le contenu (note 04 E6 :
  « values follow », `instances.image_id` re-pointé) [V note 04 l.298].
- **Fin d'import** [V] `on_import_complete` donne aux plugins un `root_folder_id`
  (`import_source_task.py:149-157`) ; les plugins le traduisent en instances (§2.12).

### 2.2 Modèle API et adaptateur

- `Instance(id, file_id, sha1)` [V] `data/models.py:84-87`. Pas de `key`, pas de liste
  d'images : une instance à plusieurs images ne peut pas être décrite par l'API v2.
- `_first_image` [V] `adapter.py:171-174` : l'image (et le fichier) d'une instance à l'API =
  position 0. Utilisé par `_instances` (`:497-501`), `iter_instance_base` (`:622-631`),
  `_system_values` (`:680-699`), le delta (`:1020-1022`, `:1051`).
- **Pas de lecture « image » côté API** [V] : il n'existe ni `get_images`, ni flux d'images, ni
  colonne indexée par image. Les seules lectures d'images sont `get_sha1_values` /
  `get_sha1_tag_values` (`adapter.py:549-564`, `:589-598`, toutes les images, clé sha1),
  `get_files` (chaque fichier porte le sha1 de son image, `:480-495`) et les méthodes du
  `Reader` utilisées par l'API plugin (`reader.py:379-406`, `image_hashes`, `image_ids`).
- Un nouveau lecteur d'images doit définir quelles images sont « visibles ». La création d'une
  image n'est pas loggée : annuler un import laisse les lignes `images` en place, orphelines
  (`writer.py:14-16`, « undoing the commit leaves the image row ») [V]. Une liste naïve
  `SELECT * FROM images` montrerait des images fantômes après chaque annulation d'import. Règle
  proposée : une image est visible si elle a au moins un fichier vivant **ou** une instance
  (les deux index existent : `files_image`, `instance_images_image`, `schema.py:68`, `:90`) [V].

### 2.3 Routes HTTP et flux

Toutes en lignes d'instance [V] (`back/routes/project_routes.py`) :

| route | ligne | hypothèse |
|---|---|---|
| `_structural_chunks` (`/db_state_slim`, `/db_state_stream`) | 93-158 | une `FullInstance` par instance, nom / dimensions / dossier pris du fichier `inst.file_id` |
| `/db_state_stream` valeurs d'image | 233-252 | envoie bien **toutes** les valeurs d'image par sha1, mais le front ne sait les poser que sur des instances (§3.1) |
| `GET /instances` | 577-579 | liste d'instances |
| `POST /instances/values` | 587-601 | valeurs pour des ids d'instance ; valeurs d'image dépliées par `_expanded` |
| `GET /instances/column/{prop}` | 604-629 | colonne indexée par instance, y compris pour une propriété image |
| `GET /instances/base` | 632-645 | `{ids, sha1s, file_ids}` : la seule source d'identité du front |
| `POST /commit/upsert` | 697, `adapter_writes.py:507-508` | `instances` refusé : **le front ne peut pas créer d'instance** |
| `POST /commit/delete` | `adapter_writes.py:532-550` | `empty_instances` → commit à part + `reload` |
| `/folders/counts` | 409-411 | `count_instances_per_folder` |
| `/image_stats`, `/vector_stats` | 1333-1336, 1409-1411 | `sha1_count = count_instance_images()` (images en position 0 d'une instance) |
| `/delete_empty_clones` | 1563-1597 | instances vides en double d'un même sha1 : notion qui disparaît |
| `/export` | 1652-1681 | `images: list[int]` = ids d'**instance** |
| `/image/*/{sha1}` | 1010-1086 | par sha1 : déjà au niveau image, rien à changer |

### 2.4 Socket, delta, watcher

- **Watcher** [V] `back/core/watcher/db_watcher.py` : ne diffuse que la séquence. Aucun
  changement.
- **Delta** [V] `adapter.py:923-1063` : instances changées (position 0), instances mortes,
  fichiers, dossiers, valeurs. Le `Reader.changes_since` lit déjà les lignes `images` changées
  (`reader.py:503-504`) mais le delta ne les expose pas. Les valeurs d'image partent par sha1
  (`image_values`) ; le front les recopie sur les instances de ce sha1 (§3.1). Un delta
  « images » demande : nouvelles images visibles (via fichiers créés), images devenues
  invisibles (fichiers supprimés sans instance, purges) et valeurs par image.
- **Suppression d'instance** [V] `adapter_writes.py:534-536` : « the front cannot drop
  instances from a delta » → `reload`. Même problème pour des images qui disparaissent.

### 2.5 Contrat et goldens (`panoptic_back/test/contract`)

[V] `test_contract.py` :

- `test_05_import_folder` (`:437-451`) construit `inst_by_path` depuis les instances de
  `/db_state_slim` et exige qu'il y en ait une par fichier de la fixture. Sans instances au scan,
  ce test et **tout ce qui suit** (06, 08, 11, 12 utilisent `inst_of(...)`) tombent.
- `test_06` (`:479`) : `lines[0]['total'] == 30` sur `/instances/base`.
- Goldens touchés directement : `05_*`, `06_db_state_slim`, `06_db_state_stream`,
  `06_db_state_arrays`, `06_instances_*`, `06_column_system_*` (10 fichiers),
  `06_folder_counts`, `07_image_stats`, `08_*` (valeurs posées par sha1, mais colonnes servies
  par instance), `10_image_stats`, `11_export*`, `11_column_imported`, `12_delete_empty_clones`,
  `12_folder_counts_*`, `13_init_state_reloaded`.
- Rappel (étape 5 de `sql-changes.md`) : dans cet environnement 10 tests de contrat échouent
  déjà (pas de `websocket-client`, timeouts) ; les goldens 11-13 n'ont pas été revus après le
  +3 des ids de propriétés. Le contrat n'est donc pas un filet fiable aujourd'hui [V note].

Proposition : le test 05 importe le dossier (zéro instance) et vérifie de nouveaux goldens
`/images/base` ; une étape nouvelle crée les instances par CSV clé `id` + colonne `path`
(possible depuis le diff non commité de l'importeur) pour garder 06-12 significatifs.

### 2.6 Valeurs en mode image servies par instance

- [V] `_expanded` (`adapter.py:701-717`) : pour une propriété image, la colonne est dépliée
  sur chaque instance dont l'image **position 0** porte une valeur. Les images en position ≥ 1
  sont invisibles à l'API (déjà noté à l'étape 3 de `sql-changes.md`).
- [V] Les propriétés système « fichier » (`name`, `path`, `created_at`, mode `file`) et
  `folder` (mode `sha1` mais tiré du fichier) sont calculées par instance via son
  `file_id` (`_system_values`, `:680-699` ; table `system_properties.py:15-26`). Pour une ligne
  image, ces valeurs sont **multiples** (une image a 0..n fichiers, scénario S1 de la note 03) :
  il faut choisir (premier fichier présent, comme `resolve_image_ref` `adapter.py:807-827`, ou
  une valeur liste).
- [V] `id` et `file_id` sont des propriétés système **d'instance** (mode `id`) ; `sha1`, `width`,
  `height`, `format` sont d'image. Une vue images a besoin d'un `id` d'image et de colonnes
  dérivées « nombre de fichiers », « nombre d'instances » (note 03 §7).

### 2.7 Comptes et statistiques

| compte | code | aujourd'hui | sans instances |
|---|---|---|---|
| par dossier | `count_instances_per_folder` `adapter.py:882-899` | instances via `instance_images` position 0 → `files.folder_id` | tout à 0 [D] |
| par tag | `get_tag_counts` `adapter.py:854-872` | `instance_count` (cellules d'instance) + `sha1_count` (cellules d'**image**, toutes images) | `sha1_count` compte des images que l'écran ne montre pas [D] |
| images | `count_instance_images` `adapter.py:511-516` | `COUNT(DISTINCT image_id) ... position = 0` | 0 : stats de vignettes / vecteurs fausses [D] |
| projet (liste) | `legacy_migration.py:126-140`, `panoptic_routes.py:442` | `instanceCount` | 0 pour un projet d'images [D] |

`get_tag_counts` charge chaque colonne de tags en Python à chaque appel [V] ; le front le
rappelle après tout delta touchant un tag (`dataStore.ts:410-417`) [V]. Avec deux niveaux, ce
coût double ; à 1M lignes c'est déjà lent [D]. Un `COUNT(*) ... GROUP BY tag_id` sur les index
`*_tag_values_tag` (`schema.py:268`, `:279`) le remplacerait.

### 2.8 Suppressions et purge (D24)

- [V] `writer.py:905-921` `_add_file_instances` : supprimer des fichiers supprime les instances
  dont **tous** les fichiers partent. Appelé par `remove_files`, `delete_folders`,
  `delete_file_sources` (`:560-606`), donc par le rescan (§2.1) et par la suppression d'un dossier
  dans l'UI.
- [V] `_image_used_after` / `_orphans` / `_purge` (`:925-957`) : une image est purgée dans le
  même commit quand plus aucun fichier ni instance ne l'utilise ; la purge est refusée tant
  qu'une instance l'utilise.
- Conséquence voulue par la note 04 (l.243 : « Instance values are never touched by a file
  event ») : supprimer un fichier ne doit plus supprimer d'instance ; l'instance garde son image
  (la purge est alors refusée d'elle-même) et son `file_id` devient NULL ou est re-pointé vers
  un autre fichier de la même image (note 04 l.303). Le writer actuel ne fait ni l'un ni
  l'autre : il faut un re-pointage des indices `file_id` dans `instance_images` [D].
- La note 04 traite les images orphelines comme une corbeille (l.212) ; le code les purge
  immédiatement. Sans instances par défaut, supprimer un dossier purge ses images **et leurs
  valeurs d'image** (annulable, mais non visible ensuite) : c'est le comportement actuel pour les
  valeurs d'image, il ne change pas, mais il concerne désormais toutes les valeurs [D].

### 2.9 Importeur CSV

État (diff non commité de `back/core/importer/importer.py`) [V] :

- La « fusion » (`first` / `last` / `new` / `all`) qui créait des clones d'instance a disparu ;
  `FusionModeDropdown.vue` est supprimé.
- **Clé `path`** : chaque ligne vise une **image** (sha1 via l'index des chemins,
  `_path_index`) ; une colonne de propriété d'instance est refusée (« Instance property: cannot
  be imported with a "path" key »). C'est déjà la sémantique cible.
- **Clé `id`** : une ligne vise une instance existante, ou **crée** l'instance `n` si le CSV a
  une colonne `path` qui nomme un fichier connu (`_map_ids`, raisons `invalid_id`, `deleted`,
  `no_path`, `duplicate`, `key_taken`, `path_not_found`). La création réserve les ids
  (`reserve_instance_ids_through`, `project.py:362-366`) puis écrit des `UpsertCommit`
  (`importer.py:842-854`).

Problèmes :

1. **L'identité CSV est l'id entier interne, pas la clé.** Un id déjà loggé est refusé
   (`deleted`) : après « annuler l'import », réimporter le même CSV refuse toutes les lignes
   créées, car les ids ne sont jamais réutilisés (règle AUTOINCREMENT, note 03 §9) [V raison
   `_MISSING_DELETED`, conséquence D]. La note 03 §4 prévoit l'inverse : la clé TEXT de
   l'utilisateur est l'identité d'import, l'id entier reste interne. Avec `key` comme identité,
   une instance supprimée libère sa clé et la réimportation marche.
2. Une instance créée par CSV n'a qu'**une** image (une colonne `path`) ; pas de syntaxe pour
   une liste ordonnée [V].
3. Le `file_id` donné à la création est le premier fichier qui correspond au chemin ; un chemin
   relatif ambigu prend `matches[0]` sans avertir (note 03 §11 demande un avertissement) [V].

### 2.10 Exporteur

[V] `back/core/exporter.py` :

- `_write_csv` (`:61-104`) part de `get_instances()` ; sans instances, **aucun fichier CSV
  n'est écrit** (`if not all_ids: return`, `:79-80`).
- Clé `path` (`_build_key_column`, `:109-129`) : chemin du `file_id` de l'instance.
- `_copy_images` (`:232-251`) : copie le fichier de chaque instance.
- Il faut un export par image (clé `path` = premier fichier présent, ou `sha1`, une ligne par
  image, propriétés image seulement) et un export par instance (clé `id`/`key`, propriétés
  instance + image via l'image de couverture). Le format « clé path » exporté doit être
  réimportable en clé path, qui écrit maintenant sur des images : cohérent.

### 2.11 Calcul : vecteurs, similarité, clustering, atlas, cartes

Le stockage est déjà au niveau image ; c'est l'**énumération** qui passe par les instances.

- `media.db` [V] `back/core/databases/media/models.py` : `Vector(type_id, sha1)`,
  `Image(type_id, sha1)` (vignettes), `ImageAtlas.sha1_mapping`, `Map.key` (les cartes plates
  sont `key = 'sha1'`, cf. viewer §2.13). Rien à migrer.
- Vignettes [V] `generate_thumbnails_task.py:77-80` : `get_local_paths()` = toutes les images
  avec fichier local. Indépendant des instances.
- **Atlas** [V] `generate_atlas_task.py:39-45` : `sha1s = {i.sha1 for i in get_instances()}` ;
  sans instances : « No instances — skipping atlas generation ». La carte n'a plus d'atlas.
- **PanopticML** [V] `~/PanopticML/panopticml/panoptic_ml.py` : `compute_vectors` et
  `_on_import` → `_get_instances` / `_instances_under_folder` (`:257-323`, `:694-697`) ;
  `_instances_under_folder` résout dossiers → fichiers → `get_instances(file_id=...)`. Sans
  instances : **aucun vecteur calculé après import**, clustering « No instances found ». Les
  résultats sont déjà des `Group(sha1s=...)` (`:357-360`, `:397`, `:460`, `:515`).
- **Faces, DeepFaune** [V] `~/PanopticFaces/faces_plugin/plugin.py:192`, `:272`, `:307` ;
  `~/deepfaune-panoptic-plugin/deepfaune_plugin/plugin.py:181`, `:207`, `:226` : même motif
  `{i.sha1 for i in get_instances()}`.
- `ActionContext.instance_ids` [V] `back/models/action_models.py:74-78` : le contexte d'action
  (la sélection du front) est une liste d'ids d'instance. `Group` accepte déjà `ids` ou `sha1s`
  (`:104-109`).

### 2.12 API plugin et SDK

- [V] `back/core/plugin/plugin_interface.py` : `get_instances`, `instances_of(ctx)` /
  `sha1s_of(ctx)` (`:206-215`, sans contexte = toutes les instances),
  `get_instances_under_folder` (`:217-230`), `set_sha1_values` / `set_instance_values`
  (`:376-432`). Création d'instance possible seulement via `apply_upsert_commit(UpsertCommit)`
  (`:443-445`), donc une image par instance, sans clé.
- [V] L'API layout 5 (`back/core/databases/layout3/plugin_api.py`, étape 5) parle déjà en ids de
  niveau (`instance` / `image` / `subimage`), sets par niveau, sous-images. Il lui manque :
  lister les images (visibles), images d'un dossier, créer / modifier une instance avec une
  liste d'images et une clé, supprimer des instances.
- [V] SDK `sdk/db/reader.py:200-255` : `instances(ids, sha1s)`, `instances_under_folder`,
  `values(property_id, instance_ids)` (« Image values are given to every instance of their
  image »). `sdk/testing.py:102` crée une instance par fichier dans les projets de test : les
  tests de plugins supposent le 1:1. `sdk/models.py:65` `ActionContext.instance_ids`.
- Risque principal : **changer le sens de `get_instances()`** casserait silencieusement les
  plugins tiers (ils calculeraient sur zéro image). Il faut des méthodes nouvelles
  (`get_images`, `images_of(ctx)`, `images_under_folder`) et migrer les trois plugins connus
  avant de couper la création au scan.

### 2.13 Export viewer

[V sur la branche `build` uniquement ; le module n'existe pas sur `rust`, seulement des `.pyc`]
`panoptic/viewer/site.py` : l'ordre des instances devient l'ordre des slots du viewer
(`_instances`, `iter_instance_base`), `folderCounts` via `count_instances_per_folder`, cartes
plates par sha1 (« one point per sha1 »), images exportées = celles d'au moins une instance
(`sha1 in self.sha1_index`). Sans instances, le viewer exporté est vide [D]. Le viewer devra
suivre le même espace de lignes images que le front ; à faire après le front.

### 2.14 Migration des projets existants

[V] Tous les projets existants ont une instance par fichier (scan) plus d'éventuels clones
(ancienne fusion `new`). Le projet « mountains » : 2 915 instances, 2 913 images
(`sql-changes.md`, étape 4). Le layout 5 n'a pas besoin de migration de schéma.

| option | effet | risques |
|---|---|---|
| M1 garder tout | aucun changement de données | projets mixtes : anciens dossiers avec instances, nouveaux sans ; la vue instances des vieux projets ressemble à la vue images ; la séparation reste invisible pour eux |
| M2 retirer les instances « par défaut » | supprimer, en un commit annulable, les instances qui n'ont qu'une image, un fichier, **aucune valeur d'instance**, et qui sont la seule instance de ce fichier | ids d'instance référencés ailleurs : sélections d'onglets persistées (`TabData.selection`, `front/data/models/tab.ts:151`), historique ; une propriété d'instance dont les valeurs ne sont que sur des instances 1:1 perd son sens |
| M3 M2 + conversion de propriétés | M2, et une propriété d'instance dont toutes les valeurs sont sur des instances 1:1 est proposée en conversion vers le mode image (valeurs déplacées sur l'image ; conflit si deux instances d'une même image divergent → rapport, comme la note 03 §6 option 3) | plus de code, mais aucun projet ne perd de valeur |

Repérer « créée par un scan » par la source de commit ne marche pas : le scan et l'import CSV
utilisent tous deux la source `'import'` (`project.py:804`, `importer.py:853`) [V]. Le critère
fiable est structurel (une image, un fichier, seule instance du fichier, aucune valeur) [D].
Recommandation : M1 à l'ouverture (rien ne casse), M3 proposé comme action explicite
« convertir ce projet en projet d'images » ; c'est l'extension naturelle de
`delete_empty_clones`, qui disparaît.

---

## 3. Frontend

### 3.1 Modèle de données et stores

- `Instance { id, imageUrl, dist? }` [V] `front/data/models/instance.ts:5-9` ;
  `InstanceEntry` avec `sha1`, `imageUrl` bâti sur le sha1 du slot
  (`front/data/stores/instanceStore.ts:86-109`).
- **`columnStore` = un seul espace de lignes** [V] `front/data/stores/columnStore.ts:10-34` :
  `slotMap` (id d'instance → slot), `instanceIds`, `sha1s`, `fileIds`, `deletedMask`, masques de
  sélection par namespace, colonnes indexées par slot. Initialisé par `/instances/base`
  (`init`, `:72-147`).
- **Valeurs d'image recopiées par instance** [V] `updateFromLoadResult` (`:557-572`) et
  `dataStore.applyCommit` / `applyDelta` (`dataStore.ts:307-312`, `:403`) :
  `getInstancesBySha1(sha1)` puis écriture dans chaque slot. Une image sans instance n'a aucun
  slot : ses valeurs sont **jetées sans erreur**.
- Écritures [V] `dataStore.setPropertyValue` (`:679-721`), `setTagPropertyValue` (`:751-794`) :
  mode `sha1` → valeur envoyée par sha1, puis répercutée sur toutes les instances du sha1 ; mode
  `id` → par instance.
- Le front ignore les `files` du delta [V] (aucun usage de `.files` dans les stores).
- 40 fichiers TS/Vue dépendent de `slotMap` / `instanceIds()` / `getInstancesBySha1` /
  `instanceData[...]` [V, grep].

### 3.2 Moteur de collections

- [V] `front/core/CollectionManager.ts:1-6` : Filter → Sort → Group « operate on Int32Array of
  column-store slot indices ». Les trois managers lisent le `columnStore` **singleton**
  (`useColumnStore()`), pas un espace de lignes passé en paramètre.
- [V] Mode « Image » actuel = `groupState.sha1Mode` : overlay de piles par sha1
  (`front/core/sha1Piles.ts`, `GroupManager.applySha1Piles` `:418-445`, `setSha1Mode`
  `:810-817`), choisi par `ImageInstanceDropdown.vue` et `ContentFilter.vue:98-106`. En mode
  pile, la grille ne montre que les propriétés image (`GridScroller.vue:52`) : c'est déjà la
  règle « pas de colonne d'instance dans une vue images » de la note 03 §7.
- [V] Résultats d'actions : `convertSearchGroupResult` / `convertClusterGroupResult`
  (`front/core/group/convertGroupResult.ts:17-71`) traduisent `sha1s` → ids d'instance ; une
  image sans instance disparaît du résultat. `ClusterOverlay` est indexé par slot avec
  `slotEpoch`.
- [V] Filtre de dossiers : par la colonne système `folder` lue sur le slot
  (`FilterManager.ts:614-622`), donc via le fichier position 0 de l'instance.

### 3.3 Onglets, vues, scrollers, affichage

- [V] `TabState` (`tab.ts`) : `collections[]` (filtre, tri, groupes, `sha1Mode`), `views`
  (`tree | grid | graph | map | reco | group`), `selectedFolders`, `visibleProperties`.
  `TAB_MODEL_VERSION = 11` : changer la forme **réinitialise** les onglets persistés
  (commentaire `tab.ts:6`) ; ajouter un `rowKind` demande une montée de version **avec
  migration**, sinon les utilisateurs perdent leurs onglets.
- [V] Affichage : `CenteredImage.vue:34` lit le sha1 depuis `instanceData[instanceId]` ;
  `GroupLine.vue:66-68`, `PileLine.vue`, `ImageCell.vue` construisent l'URL depuis le sha1 du
  slot. Les URLs d'image sont déjà par sha1 : une ligne image n'a besoin que de son sha1.
- [V] La modale image a un onglet « Instances » (`components/modals/image/Instances.vue:33-42`)
  qui liste les instances du même sha1 : c'est déjà la vue image → instances, à l'envers du
  modèle actuel.

### 3.4 Saisie des propriétés

- [V] Mode par défaut d'une nouvelle propriété : `sha1` (image), premier membre de
  `PropertyMode` (`property.ts:51-55`, `PropertyModeDropdown.vue:13-17`). Bon défaut pour un
  projet sans instance.
- [V] `PropertyInputTable.vue:80`, `Property.vue:26` signalent le mode image (icône lien).
  `ImageProperties.vue:25` ne montre que les propriétés image.
- [V] Écriture de groupe : `GroupLine.vue:166-185` choisit `sha1` si tous les enfants sont des
  groupes sha1, sinon `id`. `StampDropdown.vue:127`, `RecommendView.vue:226-248` (dédoublonne
  les sha1 à la main), `paintTag.ts:36-61` : chacun reconstruit « image ↔ instances ».
- Sur une ligne image, une propriété d'instance n'a pas de cellule : il faut la masquer ou la
  rendre en lecture seule agrégée (§4.3).

### 3.5 Sélection et actions

- [V] Sélection = masques par slot (`columnStore.ts:600-686`), donc par instance ;
  `TabData.selection: number[]` (`tab.ts:151`) persiste des ids d'instance.
- [V] Le contexte d'action envoyé au backend est `instanceIds` (`front/data/models/plugin.ts:85`).
- Une sélection d'images doit partir comme `sha1s` (ou ids d'image) avec son type ; passer
  d'une vue à l'autre convertit (descendre est exact, monter demande « au moins une » / « toutes »,
  note 03 §7).

### 3.6 Graph, carte, reco, similarité

- [V] Carte `MapView.vue:868-893` : un point par sha1, mais seulement si un slot de l'arbre
  porte ce sha1 ; `MapRenderer.ts:274` et `MapView.vue:972` reviennent du point aux instances.
  La carte est **naturellement au niveau image** : elle y gagne (plus de « premier slot
  gagne »).
- [V] Graph `chartModel.ts:131-145` : compte `group.slots.length`, donc des lignes du type de la
  vue. Rien de spécial, sinon l'étiquette.
- [V] Similarité `Similarity.vue:86-110`, reco `RecommendView.vue:258-266` : résultats sha1 →
  slots d'instance.

### 3.7 Comptes affichés

- [V] `columnStore.instanceCount` (`DataLoad.vue:70`, `ColumnStatusDropdown.vue:23`).
- [V] `applyTagCounts` additionne `instance_count + sha1_count` (`dataStore.ts:420-424`) :
  deux niveaux mélangés dans un seul nombre. À séparer par niveau, et à afficher selon la vue.
- [V] Compte par dossier `FolderRow.vue:63` = `/folders/counts` (instances).

### 3.8 UI d'import

- [V] `DataImport.vue` (diff non commité) : fusion retirée, interrupteur « chemins relatifs »
  pour la clé path, « garder les valeurs des cellules vides » et aperçu (`preview`) pour la clé
  id. Manque : expliquer que la clé `path` écrit sur des **images** et la clé `id` sur des
  **instances** (et en crée) ; c'est le seul endroit où l'utilisateur choisit le niveau.

### 3.9 Un projet avec des images et zéro instance, aujourd'hui

[D, par lecture du code, non exécuté] :

1. `init_state` se charge ; `/instances/base` ne renvoie aucune ligne
   (`04_instances_base_empty.json` : `lines: []`) ; `columnStore` finit à 0 slot.
2. Grille et arbre vides (« No images to display. »), dans les deux modes Instance / Image.
3. Arbre des dossiers : tous les comptes à 0.
4. Comptes de tags : non nuls si des valeurs d'image existent (`sha1_count`), alors que rien
   n'est affiché.
5. Carte : aucun point ; pas d'atlas (tâche sautée).
6. Stats vignettes / vecteurs : `sha1_count = 0`.
7. Plugins : aucun vecteur calculé à l'import ; clustering « No instances found ».
8. Export CSV : aucun fichier ; copie d'images : rien.
9. Import CSV clé path : fonctionne (écrit sur les images) mais le résultat est invisible ;
   clé id + `path` : crée des instances, qui deviennent visibles.

La note du TODO (« la vue instance doit pouvoir montrer rien »,
`panoptic_front/notes/TODO PANPOTIC 1.0.md:22`) dit la même chose : l'état vide doit être un
état normal, avec une invitation à créer des instances.

### 3.10 Ce qu'implique une bascule de niveau (images / instances)

Le sélecteur « Instance / Image » existe déjà, mais il bascule un overlay d'affichage sur un
seul espace de lignes. La séparation demande un **type de ligne par collection**
(`rowKind: 'image' | 'instance'`, note 06 §3), avec des conséquences en chaîne :

1. **Deux espaces de lignes** : slots d'images et slots d'instances, chacun avec ses ids, son
   masque de suppression, ses masques de sélection, son `slotEpoch`. Les ids d'image et
   d'instance partent tous deux de 1 (`AUTOINCREMENT` sur deux tables, `schema.py:45-46`, `:73-74`)
   [V] : ils **collisionnent**, il ne faut jamais les mélanger dans un même `Map`.
2. **Colonnes à leur niveau** : une colonne image stockée une fois par image, lue depuis une
   ligne instance via une table `imageSlotOfInstance` (Int32Array, image de couverture). Fin de la
   recopie par instance. La note 03 §8 mesure ce coût de lecture indirecte : < 0,1 ms sur un
   filtre 1M, rien sur un tri.
3. **Lectures seulement vers le haut** : une vue instance lit les colonnes image ; une vue image
   ne lit pas les colonnes instance, sauf agrégats dérivés (« a au moins une instance avec le tag
   X », « nombre d'instances »).
4. **Filtres, tris, groupes persistés** qui citent une propriété d'instance deviennent invalides
   dans une vue image : `verifyState` doit les retirer ou les marquer.
5. **Piles** : en vue instance, pile par image (l'actuel `sha1Mode`) ; en vue image, pas de pile
   (ou, plus tard, pile par fichier).
6. **Groupes personnalisés et clusters** : `ClusterOverlay` (tableau de propriétaires par slot)
   existe par espace ; un résultat de clustering (sha1s) s'applique directement aux lignes image,
   et via image → instances en vue instance.
7. **Managers paramétrés** : Filter / Sort / Group reçoivent l'espace de lignes de leur
   collection au lieu de `useColumnStore()`. C'est le changement le plus diffus (les 40 fichiers
   de §3.1).

Deux façons de le faire au front :

- **A. Espaces de lignes séparés** (cible des notes 03 / 05 / 06). Propre, mais c'est une
  refonte du moteur TS que la note 06 prévoit de déplacer côté backend Rust : risque de travail
  jeté.
- **B. Transition « lignes fantômes »** : ajouter au même espace de slots une ligne par image
  sans instance (id négatif, masque « kind »), la vue images = piles par sha1 sur instances +
  fantômes, la vue instances = filtre « kind = instance ». Peu de code moteur, mais les deux
  niveaux restent mélangés dans les ids (exactement ce que la décision veut éviter), les comptes
  deviennent faux par construction, et chaque écriture doit refuser une propriété d'instance sur
  un fantôme. À ne retenir que si A est repoussé au moteur Rust ; l'API (§6) reste propre dans les
  deux cas.

Recommandation [D] : A pour l'API et le modèle front (deux espaces), en limitant la refonte du
moteur TS à la paramétrisation de l'espace de lignes (point 7) ; ne pas implémenter les
agrégats inter-niveaux dans le moteur TS (les laisser au moteur Rust).

---

## 4. Questions de sémantique à trancher

### 4.1 Qu'est-ce qu'une image sans instance dans l'UI ?

Une ligne de plein droit dans les vues images ; invisible dans les vues instances. Elle porte les
propriétés image, les colonnes système image (sha1, dimensions, format), des colonnes dérivées
(fichiers, fichiers manquants, instances) et les propriétés fichier de son **premier fichier
présent** (nom, chemin, dossier, date) en attendant mieux. Elle peut être « promue » : action
« créer une instance par image sélectionnée » (un commit, annulable). Visibilité : au moins un
fichier vivant ou une instance (§2.2).

### 4.2 Propriété image sur une instance à plusieurs images

| option | lecture | écriture | coût |
|---|---|---|---|
| couverture (position 0) | valeur de l'image 0 | écrit sur l'image 0 | rien : c'est l'adaptateur actuel |
| toutes | liste / union des valeurs | écrit sur toutes les images | agrégats dans le moteur, ambigu pour nombres / texte |
| interdite | — | — | pas d'instance multi-image dans l'UI |

Recommandation : couverture partout (affichage, tri, filtre, édition), l'UI indiquant « image 1
sur n » ; « toutes » seulement pour les tags plus tard (« une des images a le tag »). Les
instances multi-images ne viennent aujourd'hui que des plugins : rien à faire au front avant que
l'UI sache montrer une liste d'images.

### 4.3 Filtres qui mélangent instance et image

- Vue instance : sans difficulté, la colonne image se lit par l'image de couverture.
- Vue image : une propriété d'instance n'est pas une colonne. Options : la cacher (cohérent avec
  `GridScroller.vue:52`) ; ou des agrégats « au moins une instance » / « toutes les instances ».
  Recommandation : cacher d'abord ; agrégats dans le moteur Rust.
- Filtre de dossier : en vue image, « un des fichiers est dans le dossier » ; en vue instance,
  dossier du fichier indice.

### 4.4 Suppressions

| action | effet proposé | aujourd'hui |
|---|---|---|
| supprimer une instance | l'instance et ses valeurs ; ses images restent si un fichier les porte, sont purgées sinon | identique (`delete_instances`) [V] |
| retirer une image du projet | supprime ses fichiers ; refusé (ou proposé en cascade explicite) si des instances l'utilisent ; purge l'image et ses valeurs | n'existe pas dans l'UI |
| supprimer un dossier / rescan « manquant » | supprime les fichiers ; **les instances restent**, `file_id` re-pointé ou NULL ; images gardées par leurs instances, purgées sinon | supprime aussi les instances (D24) [V] |
| supprimer le fichier sur disque | jamais : Panoptic ne touche pas au disque | identique |

Le changement de D24 est le seul point dur côté writer (§2.8). Il change aussi les goldens
`12_delete_folder*` et les tests `test_layout3_adapter_structure.py`.

### 4.5 Annuler / refaire

- Import d'un dossier : un groupe (D5) ; l'annuler supprime les fichiers, les images restent en
  base mais deviennent invisibles (règle de visibilité) [V pour les lignes `images`, D pour
  l'effet UI].
- « Créer des instances depuis la sélection » : un commit, annulable ; les ids pris restent brûlés.
- Import CSV clé id qui crée : l'annuler puis réimporter échoue avec l'identité par id entier
  (§2.9 point 1) ; marche avec l'identité par `key`.
- Le front ne sait pas retirer des lignes d'un delta pour les instances (`reload`,
  `adapter_writes.py:534-536`) ; il faudra la même chose, ou mieux un vrai retrait par masque,
  pour les images.

### 4.6 Ids : un ou deux espaces au front

Deux espaces, toujours typés (`{kind, id}`), pour la sélection, les groupes personnalisés, les
clusters, `TabData.selection`, le contexte d'action. Identité d'image à l'API : aujourd'hui le
sha1 hex ; pour des Int32Array il faut l'**id entier d'image** (déjà employé par l'API plugin
layout 5). Proposition : `/images/base` donne `ids` (entiers) + `sha1s` (pour les URLs et
`media.db`), les valeurs d'image continuent d'être acceptées par sha1 en écriture.

### 4.7 Identité d'instance à l'import

Colonne `id` du CSV = `instances.id` (actuel) ou `instances.key` (note 03 §4) ? Recommandation :
`key`. Une instance créée sans clé garde `key = str(id)` (D8), donc les exports `id` actuels se
réimportent tels quels ; une clé libre (« sample_0042 ») devient possible ; l'annulation puis
réimportation marche. Coût : l'importeur cherche par `key` (index unique `instances.key`) au lieu
de l'id ; les raisons `deleted` / `key_taken` fusionnent.

### 4.8 Performances à 1M

[D, estimations] :

- `/images/base` : ~1M × (id + sha1 40 car.) ≈ 50 Mo de JSON, comme `/instances/base` aujourd'hui.
  Avec deux espaces de 1M, le front double ses tableaux de base, mais ne recopie plus les colonnes
  image par instance (gain dès qu'il y a des doublons ou plusieurs propriétés image).
- Comptes par dossier en images : `COUNT(DISTINCT image_id) ... GROUP BY folder_id` sur `files`
  (1M lignes, parcours de table) : de l'ordre de 100-300 ms ; à mettre en cache par séquence.
- Comptes de tags : remplacer le chargement Python des colonnes (§2.7) par des `GROUP BY tag_id`
  indexés, par niveau.
- « Instances par image » : `instance_images_image(image_id, instance_id)` le donne par un
  parcours d'index.
- Visibilité des images : union des `image_id` distincts de `files` et de `instance_images`, deux
  parcours d'index.

---

## 5. Ordre de travail proposé

Chaque étape est livrable seule et ne rend pas l'application pire que la précédente. Tailles en
jours de travail concentré, à prendre comme ordres de grandeur [D].

| # | étape | contenu | visible ? | taille | risques |
|---|---|---|---|---|---|
| 0 | Décisions | trancher §4 (couverture, D24, identité `key`, M1/M3, A ou B au front) et le vocabulaire (images/fichiers ou fichiers/chemins, note 01) ; mettre à jour 03 / 04 / `layout3_plan.md` D2, D8, D24 | non | 0,5 | aucun |
| 1 | Lectures « image » au backend | adaptateur : liste des images visibles, `/images/base`, colonne par image (`/images/column/{prop}`), propriétés système image (premier fichier), comptes par niveau (dossiers, tags en SQL), images dans le delta (`images`, `empty_images`), `image_stats` sur les images visibles ; tests unitaires + nouveaux goldens | non (routes additives) | 3-4 | règle de visibilité ; delta des images qui disparaissent |
| 2 | Plugins et tâches sur les images | API plugin : `get_images`, `images_of(ctx)`, `images_under_folder`, création / suppression d'instances avec liste d'images et clé ; `ActionContext` + `sha1s` / `image_ids` (back + SDK) ; atlas sur les images ; resync SDK ; PanopticML, Faces, DeepFaune passent aux images | non (même résultat tant que le scan crée des instances) | 3-4 | plugins tiers inconnus ; garder `get_instances()` inchangé |
| 3 | Suppressions | D24 inversé : les fichiers supprimés ne suppriment plus d'instance, re-pointage / NULL du `file_id` ; rescan ; tests writer, adaptateur, goldens 12 | oui, marginal (aujourd'hui une instance de scan qui perd son fichier disparaît ; ensuite elle reste sans fichier) | 2-3 | règles de purge, annulation des suppressions, compaction |
| 4 | Front : espace de lignes image | `columnStore` par niveau (ou deux stores), colonnes image natives, managers paramétrés par espace, `rowKind` par collection (montée `TAB_MODEL_VERSION` **avec** migration des onglets), sélection typée, actions avec `sha1s`, carte / graph / reco sur les lignes du type de la vue, comptes par niveau, état vide de la vue instances, action « créer des instances depuis la sélection » | oui | 8-12 (A) ; 4-5 (B) | 40 fichiers ; régressions du moteur de groupes (voir mémoire « audit groupes ») ; travail jeté si le moteur passe en Rust |
| 5 | Bascule | `write_batch` ne crée plus d'instances (`base.py:253`, `:276`) ; vues par défaut d'un nouvel onglet = images ; importeur CSV sur `key` ; UI d'import qui nomme le niveau ; goldens 05-13 réenregistrés (test 05 sans instances, création par CSV pour 06-12) | oui : c'est la décision | 2-3 | contrat ; tests d'intégration |
| 6 | Migration | M1 implicite ; action « convertir en projet d'images » (M3) : instances par défaut supprimées en un commit annulable, propriétés d'instance proposées en conversion vers le mode image avec rapport de conflits ; `delete_empty_clones` retiré | oui, à la demande | 3 | sélections persistées ; conflits de valeurs |
| 7 | Plus tard | instances multi-images dans l'UI, agrégats inter-niveaux, lignes fichiers (vue dossiers de la note 03 §7), export viewer (branche `build`), exporteur par image | — | — | — |

Pourquoi cet ordre :

- Les étapes 1-3 ne changent rien pour l'utilisateur et suppriment les raisons pour lesquelles
  couper le scan casserait vecteurs, atlas, comptes et suppressions.
- L'étape 4 doit précéder la bascule : sans elle, un projet nouvellement importé est vide à
  l'écran (§3.9).
- L'étape 5 est petite une fois le reste en place ; c'est elle qui fait bouger les goldens.
- La migration vient en dernier : M1 ne demande rien, et M3 n'a de sens qu'une fois la vue images
  utilisable.

---

## 6. Changement de contrat minimal

Additif seulement : aucune route existante ne change de forme, un front ancien continue de
fonctionner (il ne voit que les instances). Les ajouts :

| ajout | forme proposée |
|---|---|
| `GET /images/base` | NDJSON `{ids, sha1s, file_ids, total}` (images visibles, `file_ids` = premier fichier présent, 0 sinon), même découpage que `/instances/base` |
| `GET /images/column/{prop_id}` | NDJSON `{image_values: [{property_id, ids, values}], state}` pour les propriétés image et système image ; 404 pour une propriété d'instance |
| `POST /images/values` | `{ids, prop_ids}` → `{image_id: {prop_id: value}}` (chargement paresseux) |
| delta | `chunk.images` (`[id, sha1, file_id]` des images devenues visibles ou modifiées) et `chunk.empty_images` (ids devenus invisibles) ; `image_values` gardent leur forme (sha1), plus `ids` en parallèle si le front passe aux ids entiers |
| `POST /instances/create` | `{images: [sha1 \| id], keys?: [str]}` → une instance par image, un commit annulable ; renvoie les ids |
| contexte d'action | `ActionContext.sha1s` (ou `image_ids`) + `row_kind` ; `instance_ids` inchangé |
| comptes | `/folders/counts?level=image\|instance` (défaut `instance`), `/tags/counts` avec `instance_count` et `image_count` déjà séparés (le front cesse de les additionner) ; `image_stats.sha1_count` = images visibles |
| export | `_ExportRequest.level` (`image` \| `instance`) et `sha1s` pour une sélection d'images |

Ce qui ne change pas : les URLs d'images (`/image/*/{sha1}`), l'écriture des valeurs d'image par
sha1, `media.db`, le watcher, les routes d'instance.

---

## 7. Risques transverses

- **Silence** : presque tous les échecs de cette séparation sont muets (valeurs d'image jetées
  par le front, plugins qui calculent sur zéro instance, comptes à 0). Les étapes 1-2 doivent
  ajouter des tests qui échouent bruyamment sur un projet sans instance.
- **Plugins tiers** : seule l'ajout de méthodes est sûr ; ne pas changer `get_instances()`.
- **Onglets persistés** : un `rowKind` sans migration réinitialise tous les onglets
  (`TAB_MODEL_VERSION`).
- **Moteur Rust** : la note 06 déplace le moteur de collections au backend. Tout ce que
  l'étape 4 ajoute au moteur TS au-delà de la paramétrisation de l'espace de lignes risque d'être
  réécrit.
- **Vocabulaire** : la note 01 a renommé images → files et files → paths ; écrire de nouvelles
  routes `/images/...` puis renommer coûterait deux fois. À trancher à l'étape 0.
- **Contrat déjà instable** : 10 tests de contrat échouent dans cet environnement pour des
  raisons d'outillage et les goldens 11-13 sont en retard ; le réparer avant l'étape 5 évite de
  confondre régressions et dette.
