# Notes pour le rapport du livrable 2

Fichier de travail : chaque écart par rapport au livrable 1 ou au cahier des charges est noté
ici au fil de l'eau, avec sa justification, pour alimenter la partie 1 du rapport
(« Rappel de l'architecture et écarts par rapport au livrable 1 »).

## Machine de développement

| Élément | Valeur |
|---|---|
| Processeur | Intel Core i5-7300U (2 cœurs / 4 threads) |
| RAM | 7,9 Go |
| GPU | aucun (calcul sur CPU uniquement) |
| Système | Windows 10 Pro, Docker Desktop 29.8, Docker Compose v5.6 |
| Python | 3.11 (environnement virtuel local) |

## Écart 1 : API et interface lancées en local, pas dans Docker

**Ce qui est fait.** Docker Compose lance les trois services de stockage (Qdrant, PostgreSQL,
MinIO). L'API FastAPI et la page Streamlit tournent dans un environnement virtuel Python 3.11 :

```
uvicorn src.api.main:app --port 8000
streamlit run src/ui/app.py
```

**Justification.** L'API charge les modèles d'embeddings (BGE-M3 et l'encodeur texte-image) avec
PyTorch. Une image Docker contenant PyTorch et ces modèles dépasse 3 Go, et la machine n'a que
7,9 Go de RAM, dont 2 à 3 Go déjà pris par Docker Desktop et les trois services. Lancer l'API en
local évite de dupliquer PyTorch dans une image et laisse plus de mémoire aux modèles.

**Équivalent Docker (non lancé, prévu pour le déploiement en semaine 6).**

Dockerfile de l'application :

```dockerfile
FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ src/
COPY config/ config/
```

Services à ajouter dans `docker-compose.yml` :

```yaml
  api:
    build: .
    command: uvicorn src.api.main:app --host 0.0.0.0 --port 8000
    env_file: .env
    environment:
      QDRANT_HOST: qdrant
      POSTGRES_HOST: postgres
      MINIO_ENDPOINT: minio:9000
    ports:
      - "127.0.0.1:8000:8000"
    volumes:
      - hf_cache:/root/.cache/huggingface   # modèles téléchargés une seule fois
    depends_on:
      qdrant:   { condition: service_healthy }
      postgres: { condition: service_healthy }
      minio:    { condition: service_healthy }
    mem_limit: 4g

  ui:
    build: .
    command: streamlit run src/ui/app.py --server.address 0.0.0.0 --server.port 8501
    environment:
      API_URL: http://api:8000
    ports:
      - "127.0.0.1:8501:8501"
    depends_on: [api]
    mem_limit: 512m
```

La seule différence de configuration entre les deux modes est le nom d'hôte des services
(`localhost` en local, nom du service dans le réseau Docker en conteneur). Le code lit ces
valeurs depuis les variables d'environnement, donc il fonctionne sans modification dans les
deux modes.

## Écart 2 : image MinIO officielle figée, avec un fork en repli

**Constat (27/11/2026).** MinIO ne publie plus ses images Docker : `docker pull minio/minio`
renvoie « repository does not exist », sur Docker Hub comme sur quay.io. Les postes de l'équipe
ont l'image officielle en cache (`RELEASE.2025-09-07T16-13-09Z`), mais une machine neuve ne
peut plus la télécharger.

**Choix.** L'outil imposé est conservé : `docker-compose.yml` utilise l'image officielle avec
cette version figée. La variable `MINIO_IMAGE` du fichier `.env` permet, sur une machine neuve,
d'utiliser le fork communautaire `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`, qui reste le même
logiciel avec la même API S3. Aucun benchmarking n'est nécessaire, puisque l'outil reste MinIO.

## Versions figées des services

| Service | Image | Remarque |
|---|---|---|
| Qdrant | `qdrant/qdrant:v1.19.2` | v1.20.x trop récente (moins de 2 semaines) au 27/11/2026 |
| PostgreSQL | `postgres:16.15-alpine` | branche 16, image légère |
| MinIO | `minio/minio:RELEASE.2025-09-07T16-13-09Z` | voir écart 2 |

Limites mémoire : Qdrant 1 Go, PostgreSQL 512 Mo, MinIO 512 Mo. Les ports ne sont exposés que
sur `127.0.0.1` (pas d'accès depuis le réseau).

## Environnement Python

Environnement virtuel Python 3.11 local (`.venv/`, ignoré par git) :

```
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Toutes les versions sont figées dans `requirements.txt` : chacune est publiée depuis au moins 2 semaines au
27/11/2026 et est compatible avec Python 3.11 sous Windows. `pip check` ne signale aucun conflit.

| Rôle | Paquet | Version |
|---|---|---|
| Extraction PDF (imposé) | pymupdf | 2.1 |
| Base vectorielle | qdrant-client | 1.20.0 |
| Métadonnées | psycopg[binary] | 3.3.9 |
| Fichiers | minio | 7.2.20 |
| API | fastapi / uvicorn / python-multipart | 0.162.5 / 0.54.0 / 0.0.33 |
| Interface | streamlit | 1.67.0 |
| Modèles | torch (CPU) / transformers / sentence-transformers / open-clip-torch | 2.15.0+cpu / 5.22.2 / 6.3.0 / 4.2.2 |
| Données | numpy / pandas / pillow | 2.4.6 / 3.1.1 / 13.0.0 |
| Utilitaires | pyyaml / python-dotenv / httpx | 6.0.3 / 1.2.4 / 0.28.1 |
| Tests | pytest | 9.2.0 |

Choix à justifier :
- **PyTorch CPU** (index `download.pytorch.org/whl/cpu`) : aucun GPU, et cela évite la version CUDA de plus de 2 Go sous Linux.
- **NumPy 2.4.6** au lieu de 2.5 : la 2.5 exige Python 3.12 ou plus.
- **BGE-M3 via sentence-transformers** (vecteurs denses), sans FlagEmbedding, pour limiter les dépendances.
  La partie lexicale (sparse) de BGE-M3 pourra être ajoutée si la recherche hybride est retenue.
- **Bibliothèques d'OCR** ajoutées plus tard, après le benchmark OCR (au moins 2 outils comparés).
- Dans le code, on importe PyMuPDF par `import pymupdf` : l'ancien nom `fitz` est déprécié.

## Ingestion : problèmes rencontrés et corrections (étapes 4a et 4b)

| Problème constaté | Cause | Correction |
|---|---|---|
| Mots collés dans certains tableaux (« Débitinsuffisant », « Causeprobable ») | `Table.extract()` de PyMuPDF supprime parfois les espaces | Chaque cellule est reconstruite à partir des mots de la page situés dans sa zone (`page.get_text("words")`) |
| Ingestion lente (24 s pour un seul document) | `find_tables` (environ 0,8 s par page) était appelé deux fois par page | Une seule extraction par page, résultat réutilisé |
| Ingestion très lente avec stockage (147 s pour 5 documents) | Sous Windows, `localhost` est d'abord essayé en IPv6, alors que Docker n'écoute qu'en IPv4 : 2 s perdues à chaque connexion | Hôtes fixés à `127.0.0.1` : 22 s pour les 5 documents |
| Légende du tableau 3.1 de `note_vibrations_pompes_en` non rattachée | La zone du tableau détectée par PyMuPDF déborde de 6 points sur la légende | Les légendes sont reconnues avant le filtrage des cellules, avec un chevauchement toléré de 10 points |

Test sur 5 documents (`manuel_pompe_a`, `codes_alarme_pompe_b`, `manuel_compresseur_v`,
`note_vibrations_pompes_en`, `plan_preventif_pompes`) : 75 éléments (23 textes, 19 tableaux,
6 figures, 27 pages). Toutes les figures et tous les tableaux listés dans l'inventaire sont
retrouvés avec le bon numéro et la bonne page. En plus, les 2 sommaires (tableaux sans légende)
sont détectés.

Défaut du corpus du livrable 1, repéré pendant l'ingestion : dans `manuel_compresseur_v` p.4,
la figure 4.1 a le haut du bloc « Réservoir séparateur » coupé dans l'image d'origine. Ce n'est
pas un problème d'extraction ; à corriger éventuellement dans `scripts/corpus/figures.py`.

## Ingestion du corpus complet (étape 4c)

Commande : `python scripts/ingest.py --corpus corpus/ --reset`, en **63 s** sur la machine décrite plus haut.

| Type d'élément | Nombre |
|---|---|
| texte (passages) | 81 |
| tableau | 48 |
| figure | 23 |
| photo | 6 |
| page | 104 |
| **total** | **262** |

- Passages de texte : 52 à 844 caractères, 223 en moyenne. Les sections du corpus sont courtes : la
  limite de 1 000 caractères n'est presque jamais atteinte, et c'est le découpage par section qui
  détermine la taille.
- MinIO : 38 PDF d'origine, 104 pages, 23 figures et 6 photos (24,5 Mo).
- Groupes d'accès : 139 éléments pompes, 104 compresseurs, 14 réservés aux responsables, 5 communs
  (fiche de consignation).

Contrôle de cohérence avec l'inventaire (`data/rapport_coherence.csv`) : **39 documents OK, 5 écarts, 0 erreur**.
- 2 écarts attendus : les sommaires de `manuel_pompe_a` et `manuel_compresseur_v` sont détectés comme
  tableaux sans légende (ils ne figurent pas dans l'inventaire).
- 3 écarts attendus : les scans n'ont pas encore de texte, car l'OCR est traité à l'étape 5.
- Aucune erreur sur les groupes d'accès (identiques à l'inventaire pour tous les éléments) ni sur
  les fichiers MinIO (tous présents).

Correction supplémentaire : le tableau 3.1 de `proc_vidange_pompe_a_v2` (formulaire vide, seule la
ligne d'en-tête contient du texte) n'était pas détecté par `find_tables`. Un repli convertit le
bloc de texte situé juste au-dessus d'une légende « Tableau » orpheline en tableau ; les colonnes
sont reconstituées à partir des espaces horizontaux entre les mots.

## Modifications du corpus du livrable 1

- **Figure « circuit air / huile »** (`scripts/corpus/figures.py`, fonction `circuit_air_huile`) :
  le haut du bloc « Réservoir séparateur » était coupé (limite du graphique `ylim` = 3,5, égale au
  haut du bloc). Limite portée à 3,65. Cette figure est utilisée dans 3 PDF, qui ont été régénérés :
  `manuel_compresseur_v` (fig. 4.1), `proc_separateur_compresseur_v` (fig. 1.1) et
  `schema_circuit_compresseur_v` (fig. 1.1). Leur texte est identique (vérifié page par page) ; seule
  la police des figures change (DejaVu, au lieu de la police par défaut de matplotlib au livrable 1).
  Les 35 autres PDF et les photos n'ont pas été modifiés.
- **Génération du corpus portable sous Windows** : les polices DejaVu étaient cherchées dans un
  chemin Linux. `scripts/corpus/refs_polices.py` utilise ce chemin s'il existe, sinon les mêmes
  polices fournies par matplotlib.
- `inventaire.csv` : aucune modification nécessaire (pages, figures et tableaux inchangés).

## Benchmark OCR (étape 5)

Script : `python scripts/benchmark_ocr.py`. Résultats : `eval/benchmark_outils.csv`,
`eval/ocr/resultats_ocr_par_page.csv`, et les textes bruts dans `eval/ocr/<outil>/`.

**Protocole.**
- Pages : les 3 documents `pdf_scanne` de l'inventaire, soit 7 pages (gris, rotation ±1,2°, bruit, JPEG à 140 dpi).
- Mêmes conditions pour tous : même image (celle intégrée au scan, recadrée sur le corps de page) et même machine.
- Un processus par outil, pour que la mesure de mémoire de l'un ne fausse pas celle de l'autre. La mémoire inclut les sous-processus (tesseract.exe).
- Un préchauffage préalable, pour que le téléchargement des modèles ne compte pas dans le temps mesuré.
- Vérité terrain : le texte des PDF propres avant numérisation, conservés par `scripts/corpus/build.py`.
- Métriques : CER et WER (`jiwer`), rappel des mots indépendant de l'ordre, et rappel des valeurs
  critiques (codes d'alarme, valeurs avec unité, références de documents).

| Outil | CER | WER | Rappel des mots | Valeurs critiques | Temps (7 p.) | Chargement | RAM | Licence | Décision |
|---|---|---|---|---|---|---|---|---|---|
| Tesseract 5.4 (fra) | 15,4 % | 25,8 % | 89,4 % | 31/34 | 8 s | 0 s | 161 Mo | Apache 2.0 | Écarté |
| docTR 1.1 | 7,5 % | 11,4 % | 94,1 % | 32/34 | 96 s | 22 s | 1 164 Mo | Apache 2.0 | Écarté |
| **RapidOCR 3.10** | **4,6 %** | **7,5 %** | **97,0 %** | **33/34** | 46 s | 2 s | 496 Mo | Apache 2.0 | **Retenu** |

Exemples pour l'analyse :
- **Tesseract** lit « 1,9 mm/s » comme « 19 mms » : la valeur est multipliée par 10, une erreur dangereuse en maintenance.
- **docTR** manque « 52 °C » et le code « C11 », et lit « vl » au lieu de « v1 ».
- **RapidOCR** ne manque qu'une valeur, et seulement en partie : il lit « 4,5 imm/s », le chiffre est juste.
- Les 3 outils lisent « vidaAggouplement », à cause d'un défaut du corpus : dans la figure 2.1 de
  `proc_vidange_pompe_a_v1`, les étiquettes « 7 Bouchon de vidange » et « 5 Accouplement » se chevauchent.

Ajustements du protocole, faits pendant l'exécution et justifiés :
1. Mesure sur le corps de page seulement. Le pied de page (7 pt gris italique) pénalisait un outil,
   alors que l'ingestion retire de toute façon les bandeaux.
2. Normalisation des variantes d'écriture équivalentes : « N-m », « Nm » et « N·m » ; `∆` et `Δ`.

Pour RapidOCR, le modèle de reconnaissance est explicitement le modèle « latin » PP-OCRv5 mobile.
La configuration par défaut (PP-OCRv6, chinois et anglais) ne gère pas les accents français.

## Intégration de l'OCR dans l'ingestion (étape 5c)

Les lignes lues par RapidOCR sont converties en blocs (titre, paragraphe, légende, tableau, figure)
et passent par **la même fonction de découpage que les PDF texte**. Les règles de passage sont donc
les mêmes, et chaque élément porte `source_texte = "ocr"` pour la traçabilité.

Comme un scan n'a ni police ni structure, on utilise d'autres indices :
- **Titres** : largeur moyenne par caractère d'au moins 1,3 fois la médiane de la page. La hauteur des
  boîtes OCR n'est pas fiable (« Préparation » mesure 1,03 fois la médiane, contre 1,10 pour une ligne
  de corps) ; la largeur l'est (titres à 13,7–16 px par caractère, corps à 9–10).
- **Tableaux** : rangées à plusieurs cellules juste au-dessus d'une légende « Tableau ». Jusqu'à
  2 rangées sans cellule séparée sont tolérées (cases vides d'un formulaire).
- **Figures** : zone située entre la dernière ligne longue de corps de texte et la légende, découpée
  dans l'image du scan. Les étiquettes du schéma lues par l'OCR sont ajoutées au texte de la figure.
- Limite connue : le sous-titre « (version 1) » est pris pour un titre de section.

Résultat sur les 3 scans : les 7 visuels de l'inventaire sont retrouvés (6 tableaux et 1 figure).

**Ingestion complète finale** (`--reset`) : 275 éléments (88 textes, 53 tableaux, 24 figures, 6 photos,
104 pages) en 107 s. Cohérence avec l'inventaire : 42 OK, 2 écarts (les 2 sommaires), 0 erreur.
