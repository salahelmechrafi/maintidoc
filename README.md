# MaintiDoc : assistant documentaire multimodal pour la maintenance

**Équipe ELMECHRAFI-GHZAOUNI** · Module IA générative multimodale · EMSI 2026
Version rendue pour le livrable 2 : tag `v0.2-L2` (RAG multimodal : ingestion, recherche et contrôle d'accès).

| Membre | Rôle principal |
|---|---|
| Salah ELMECHRAFI | ingestion, recherche multimodale, VLM, fine-tuning du reranker |
| Adam GHZAOUNI | API, contrôle d'accès, serveur MCP, workflow LangGraph, interface |

MaintiDoc est un assistant documentaire multimodal et agentique pour la maintenance de **pompes
centrifuges** et de **compresseurs**. Au livrable 2, une question en français, avec ou sans photo,
retrouve les bons passages, tableaux et figures du corpus, **uniquement parmi les documents que
l'utilisateur a le droit de consulter**. La génération de la réponse par le modèle vision-langage
arrive en semaine 3.

Le corpus est **100 % synthétique** (marque fictive « FICTIA Industrie ») : 44 documents, dont 3 scans
et 6 photos. Il comprend des cas contradictoires, ambigus et piégés, signalés dans `corpus/inventaire.csv`.

---

## 1. Installation (depuis un clone neuf)

Prérequis : Docker Desktop (avec Compose), Python **3.11**, environ 10 Go de disque libre (modèles
compris), 8 Go de RAM. **Aucun GPU n'est nécessaire** : tout tourne sur CPU.

```bash
git clone https://github.com/salahelmechrafi/maintidoc.git
cd maintidoc
git checkout v0.2-L2

# 1. Variables d'environnement : copier puis renseigner les deux mots de passe
cp .env.example .env            # POSTGRES_PASSWORD=...  MINIO_ROOT_PASSWORD=...

# 2. Services de stockage : Qdrant, PostgreSQL, MinIO
docker compose up -d

# 3. Environnement Python
py -3.11 -m venv .venv          # Linux / macOS : python3.11 -m venv .venv
.venv\Scripts\activate          # Linux / macOS : source .venv/bin/activate
pip install -r requirements.txt # PyTorch en version CPU (index déclaré dans le fichier)

# 4. Vérification des services
python scripts/check_infra.py   # doit afficher 3 x [OK]
```

**Image MinIO.** MinIO ne publie plus ses images Docker. `docker-compose.yml` utilise l'image officielle
figée `minio/minio:RELEASE.2025-09-07T16-13-09Z`. Sur une machine où elle n'est pas en cache, mettre
dans `.env` : `MINIO_IMAGE=pgsty/minio:RELEASE.2026-08-04T00-00-00Z`. C'est un fork communautaire :
même logiciel, même API S3.

**Windows.** Laisser `127.0.0.1` dans `.env`, et non `localhost` : sinon, chaque connexion perd environ
2 s à cause d'un essai en IPv6.

## 2. Ingestion et indexation : un seul script

```bash
python scripts/ingest.py --corpus corpus/ --reset
```

Le script enchaîne les étapes suivantes :
- lecture de `corpus/inventaire.csv` ;
- extraction PyMuPDF : texte, tableaux, figures et rendu des pages ;
- **OCR RapidOCR** des 3 scans ;
- découpage par section et par page ;
- enregistrement des métadonnées dans PostgreSQL et des fichiers (PDF, pages, figures, photos) dans MinIO ;
- contrôle de cohérence avec l'inventaire (`data/rapport_coherence.csv`) ;
- **indexation dans Qdrant** : `maintidoc_texte` (BGE-M3) et `maintidoc_images` (OpenCLIP XLM-R).

Options :

| Option | Effet |
|---|---|
| `--docs id1,id2` | traite seulement ces documents (les index sont reconstruits à partir de toute la base) |
| `--sans-index` | ingestion seule |
| `--index-seul` | réindexation seule, à partir de PostgreSQL et MinIO |
| `--sans-stockage` | extraction seule, vers `data/elements.jsonl` (sans base, fichiers ni index) |

Au premier lancement, les modèles sont téléchargés dans le cache Hugging Face (environ 4 Go) et
RapidOCR télécharge ses modèles ONNX (quelques dizaines de Mo).

### Modèles utilisés (révisions figées dans le code)

| Rôle | Modèle | Révision | Licence | Choix |
|---|---|---|---|---|
| Embeddings texte | `BAAI/bge-m3` (1 024 dim., vecteurs denses) | `5617a9f6` | MIT | imposé |
| Encodeur texte-image | OpenCLIP `xlm-roberta-base-ViT-B-32` (`laion5b_s13b_b90k`, 512 dim.) | `506d40eb` | MIT | benchmark de 3 modèles |
| OCR | RapidOCR 3.10 : détection PP-OCRv6 + reconnaissance « latin » PP-OCRv5 (ONNX) | pip 3.10.0 | Apache 2.0 | benchmark de 3 outils |
| Extraction PDF | PyMuPDF 2.1 | pip 2.1 | AGPL / commerciale | imposé |

### Volumes et temps mesurés (i5-7300U, 2 cœurs, 8 Go de RAM, sans GPU)

| Étape | Résultat | Temps |
|---|---|---|
| Ingestion (44 documents, 104 pages, OCR compris) | 275 éléments : 88 textes, 53 tableaux, 24 figures, 6 photos, 104 pages | 107 s |
| Index textuel BGE-M3 | 171 points (texte, tableau, figure, photo) | 348 s d'encodage (+ chargement du modèle) |
| Index visuel OpenCLIP XLM-R | 30 points (24 figures, 6 photos) | 7 s d'encodage + 28 s de chargement |

Les pages ne sont pas indexées en texte : leur contenu est déjà dans les passages. Elles restent
consultables, avec contrôle d'accès, via l'API.

## 3. Recherche

> **Toujours utiliser le Python du `.venv`.** Si `uvicorn` ou `streamlit` sont aussi installés dans un
> Python global, la commande nue lance ce Python-là, qui n'a pas les bibliothèques du projet
> (`ModuleNotFoundError: No module named 'qdrant_client'`). Lancer donc avec `python -m`, dans un
> terminal où `.venv` est activé (le prompt affiche `(.venv)`), ou avec le chemin complet :
> `.\.venv\Scripts\python.exe -m uvicorn …` sous Windows.

**API** (FastAPI) :

```bash
python -m uvicorn src.api.main:app --port 8000
```

| Méthode | Chemin | Rôle |
|---|---|---|
| POST | `/search` | formulaire `question`, `configuration` (`texte` ou `texte+images`), `photo` facultative ; en-tête `X-Utilisateur` |
| GET | `/fichiers/{cle}` | figure, photo, page ou PDF (403 si interdit) |
| GET | `/documents/{id}/pages/{n}` | image d'une page (403 si interdite) |
| GET | `/utilisateurs` | utilisateurs fictifs |

Exemple :

```bash
curl -X POST http://127.0.0.1:8000/search -H "X-Utilisateur: tech_compresseurs" \
     -F "question=Que signifie ce code ?" -F "photo=@eval/photos/q02.jpg"
```

**Page de test** (Streamlit, l'API doit tourner) :

```bash
python -m streamlit run src/ui/app.py
```

Chaîne de recherche (`src/recherche/moteur.py`) :
1. recherche textuelle (BGE-M3, 20 candidats) ;
2. recherche visuelle à partir de la question (OpenCLIP, 5 candidats) ;
3. recherche par photo, si une photo est fournie (5 candidats) ;
4. fusion **RRF** (k = 60) puis top 5.

Chaque résultat indique le document, la version, la page, le type, le label, un extrait ou une
miniature, et le score. Le filtre d'accès est passé à Qdrant **avec chaque requête**.

## 4. Contrôle d'accès

Les utilisateurs fictifs sont définis dans `config/utilisateurs.yaml` :

| Utilisateur | Groupe |
|---|---|
| `tech_pompes` | `techniciens_pompes` |
| `tech_compresseurs` | `techniciens_compresseurs` |
| `resp_maintenance` | `responsables` |

Deux protections, toutes deux dans `src/acces/controle.py` :
- **filtrage avant la recherche** : un filtre Qdrant sur `groupes_acces` limite la recherche aux éléments autorisés ;
- **ouverture d'un fichier protégée** : les groupes sont vérifiés dans PostgreSQL avant toute lecture dans MinIO.

```bash
pytest tests/ -v        # 18 tests (services démarrés et corpus indexé)
```

## 5. Évaluation et benchmarks

| Commande | Rôle | Sorties |
|---|---|---|
| `python scripts/evaluer_recherche.py` | 20 questions (6 avec photo), 2 configurations, Recall@5 et MRR@10 | `eval/resultats_evaluation.csv`, `eval/resultats_metriques.csv` |
| `python scripts/benchmark_ocr.py` | Tesseract, docTR, RapidOCR sur les 3 scans | `eval/benchmark_outils.csv`, `eval/ocr/` |
| `python scripts/benchmark_encodeurs.py` | 3 encodeurs texte-image sur 24 requêtes dédiées | `eval/benchmark_outils.csv`, `eval/encodeurs/` |
| `python scripts/generer_photos_test.py` | génère les photos des questions | `eval/photos/` |

Résultats (`eval/resultats_metriques.csv`) :

| Configuration | Recall@5 | MRR@10 | Questions d'accès respectées |
|---|---|---|---|
| texte seul | 0,94 (16/17) | 0,773 | 3/3 |
| texte + images (RRF) | 0,94 (16/17) | 0,642 | 3/3 |

**Relancer le benchmark OCR** demande aussi Tesseract (`winget install UB-Mannheim.TesseractOCR`) et
le modèle français dans `models/tessdata/` :
https://github.com/tesseract-ocr/tessdata/raw/4.1.0/fra.traineddata

## 6. Structure du dépôt

```
maintidoc/
├── README.md  requirements.txt  docker-compose.yml  .env.example  pytest.ini
├── config/utilisateurs.yaml        utilisateurs fictifs et groupes
├── src/
│   ├── config.py                   lecture de .env
│   ├── ingestion/                  inventaire, extraction PyMuPDF, OCR, découpage, stockage, cohérence
│   ├── indexation/                 encodeurs (BGE-M3, OpenCLIP) et index Qdrant
│   ├── recherche/moteur.py         recherche texte / image / photo et fusion RRF
│   ├── acces/controle.py           filtre Qdrant et contrôle d'ouverture des fichiers
│   ├── api/main.py                 API FastAPI
│   └── ui/app.py                   page de test Streamlit
├── scripts/                        ingest.py, evaluer_recherche.py, benchmarks, check_infra.py, corpus/
├── tests/test_acces.py
├── eval/                           questions, photos, résultats, benchmarks
├── docs/                           diagrammes, livrables, veille, notes pour le rapport
├── corpus/                         44 documents + inventaire.csv
└── data/                           sorties générées (ignorées par git)
```

## 7. Ressources et limites

- **Sur CPU**, le premier appel de recherche charge les deux modèles, ce qui prend 1 à 2 minutes. Les appels suivants prennent quelques secondes.
- **Les deux modèles chargés ensemble occupent environ 3,3 Go de RAM.** Il faut prévoir au moins 5 Go de disque libre : sous Windows, la mémoire virtuelle s'appuie sur le disque.
- **L'API et Streamlit tournent en local**, pas dans Docker. Leur équivalent Docker est décrit dans `docs/notes_rapport_L2.md`.
- **Aucun secret n'est versionné** : `.env` est ignoré par git.

Régénération du corpus (livrable 1) : `pip install reportlab matplotlib`, puis
`python scripts/corpus/build.py corpus && python scripts/corpus/write_inv.py corpus && python scripts/corpus/check.py corpus`.
