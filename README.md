# MaintiDoc : assistant documentaire multimodal pour la maintenance

**Équipe ELMECHRAFI-GHZAOUNI** · Module IA générative multimodale · EMSI 2026
Livrable 3 : branche `livrable-3` (agent : réponse sourcée, workflow LangGraph, outils MCP, validation humaine).
Livrable 2 : tag `v0.2-L2` (RAG multimodal : ingestion, recherche et contrôle d'accès).

| Membre | Rôle principal |
|---|---|
| Salah ELMECHRAFI | ingestion, recherche multimodale, VLM, fine-tuning du reranker |
| Adam GHZAOUNI | API, contrôle d'accès, serveur MCP, workflow LangGraph, interface |

MaintiDoc est un assistant documentaire multimodal et agentique pour la maintenance de **pompes
centrifuges** et de **compresseurs**. À partir d'une question en français, avec ou sans photo, l'agent
retrouve les passages et figures du corpus **que l'utilisateur a le droit de consulter**, consulte si besoin
l'historique de l'équipement, rédige une réponse dont chaque citation est vérifiée, et prépare un ticket
qui n'est créé **qu'après l'approbation explicite de l'utilisateur**.

Le corpus est **100 % synthétique** (marque fictive « FICTIA Industrie ») : 44 documents, dont 3 scans
et 6 photos. Il comprend des cas contradictoires, ambigus et piégés, signalés dans `corpus/inventaire.csv`.

---

## 1. Installation (depuis un clone neuf)

Prérequis : Docker Desktop (avec Compose), environ 15 Go de disque libre, 8 Go de RAM, et un GPU pour le
modèle vision-langage (Colab gratuit suffit, voir [Modèle](#8-agent-livrable-3)). Tout le reste tourne sur CPU.

```bash
git clone -b livrable-3 https://github.com/salahelmechrafi/maintidoc.git
cd maintidoc

# 1. Variables d'environnement
cp .env.example .env
#    à renseigner : POSTGRES_PASSWORD, MINIO_ROOT_PASSWORD, SIGNATURE_SECRET,
#    puis VLM_BASE_URL, VLM_MODELE et VLM_CLE_API (affichées par le carnet Colab)

# 2. Tous les services : Qdrant, PostgreSQL, MinIO, serveur MCP, API, interface, MLflow
docker compose up -d --build

# 3. Première fois seulement : ingestion et indexation du corpus
docker compose exec api python scripts/ingest.py --corpus corpus/ --reset
```

| Service | Adresse |
|---|---|
| Interface | http://127.0.0.1:8501 |
| API (documentation) | http://127.0.0.1:8000/docs |
| MLflow | http://127.0.0.1:5000 |
| Console MinIO | http://127.0.0.1:9001 |

Le serveur MCP n'est joignable que par l'API : son port n'est pas publié.

**Sans Docker pour l'API** (PC avec peu de mémoire) : `docker compose up -d qdrant postgres minio mlflow`, puis,
dans un environnement Python 3.11 où `requirements.txt` est installé :

```bash
python -m src.mcp_server.serveur                       # terminal 1
python -m uvicorn src.api.main:app --port 8000         # terminal 2
python -m streamlit run src/interface/app.py           # terminal 3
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

**Page de recherche seule** : page « Recherche » de l'interface (l'API doit tourner) :

```bash
python -m streamlit run src/interface/app.py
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
pytest tests/test_acces.py -v   # 18 tests (services démarrés et corpus indexé)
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
├── config/                         utilisateurs.yaml, budgets.yaml
├── prompts/                        prompts versionnés (un fichier par usage)
├── docker/  notebooks/             images Docker, serveur du modèle sur Colab
├── src/
│   ├── config.py                   lecture de .env
│   ├── ingestion/                  inventaire, extraction PyMuPDF, OCR, découpage, stockage, cohérence
│   ├── indexation/                 encodeurs (BGE-M3, OpenCLIP) et index Qdrant
│   ├── recherche/moteur.py         recherche texte / image / photo et fusion RRF
│   ├── acces/controle.py           filtre Qdrant et contrôle d'ouverture des fichiers
│   ├── generation/                 prompts, appel du modèle, vérification des citations, garde-fous
│   ├── agent/                      état, budgets, graphe LangGraph, client MCP, service, suivi MLflow
│   ├── schemas/sorties.py          schémas Pydantic
│   ├── mcp_server/                 serveur MCP, dépôt PostgreSQL, données fictives
│   ├── api/main.py                 API FastAPI
│   └── interface/                  Streamlit : agent (app.py) et recherche seule
├── scripts/                        ingest.py, evaluer_recherche.py, benchmarks, check_infra.py, corpus/
├── tests/                          test_acces, test_ticket, test_injection, test_agent
├── eval/                           questions, photos, résultats, benchmarks
├── docs/                           diagrammes, livrables, veille, notes pour le rapport
├── corpus/                         44 documents + inventaire.csv
└── data/                           sorties générées (ignorées par git)
```

## 7. Ressources et limites

- **Sur CPU**, le premier appel de recherche charge les deux modèles, ce qui prend 1 à 2 minutes. Les appels suivants prennent quelques secondes.
- **Les deux modèles chargés ensemble occupent environ 3,3 Go de RAM.** Il faut prévoir au moins 5 Go de disque libre : sous Windows, la mémoire virtuelle s'appuie sur le disque.
- **Aucun secret n'est versionné** : `.env` est ignoré par git.

Régénération du corpus (livrable 1) : `pip install reportlab matplotlib`, puis
`python scripts/corpus/build.py corpus && python scripts/corpus/write_inv.py corpus && python scripts/corpus/check.py corpus`.

## 8. Agent (livrable 3)

La recherche du livrable 2 n'a pas été modifiée : l'agent appelle `rechercher()` comme une étape de son graphe.

![Graphe de l'agent, généré par LangGraph](docs/diagrammes/graphe_agent.png)

(Image produite par `python scripts/dessiner_graphe.py`. Les traits pointillés sont des transitions conditionnelles.)

| Décision | Qui la prend |
|---|---|
| Étapes utiles (historique, tickets, schéma) | le modèle, à partir de la **seule** question, jamais d'un document |
| Transitions, budgets, erreurs | le code |
| Droits d'accès | le code et le serveur MCP, à chaque appel |
| Création d'un ticket | l'utilisateur |

**Budgets** (`config/budgets.yaml`) : 3 appels MCP, 6 appels au modèle, 60 s de traitement hors attente humaine.
En cas de dépassement, de panne ou de sortie non conforme, l'agent s'abstient avec un message clair.

**Citations.** Le code vérifie que l'élément a été retrouvé pour cette demande, que le document et la page
correspondent, que l'utilisateur y a droit et que les valeurs citées y figurent. Le modèle juge ensuite si
l'élément soutient l'affirmation ; il peut seulement retirer une citation.

**Ticket.** Le graphe s'interrompt et l'interface affiche le contenu exact. L'approbation produit un
`approval_token` signé, valable 10 minutes, lié à l'utilisateur et à l'empreinte de l'équipement, du titre et
de la description. Modifier le ticket change l'empreinte et impose une nouvelle validation. La clé
d'idempotence est unique dans PostgreSQL : un second envoi renvoie le ticket existant.

**Injections.** Les passages suspects sont retirés et les données sont balisées, mais la protection ne repose pas
sur ce filtre : le modèle ne dispose d'aucun outil, donc un document piégé ne peut rien déclencher.

### Modèle vision-langage

`Qwen/Qwen2.5-VL-7B-Instruct`, derrière une API compatible OpenAI. Ouvrir
`notebooks/serveur_vlm_colab.ipynb` dans Colab (GPU T4), choisir une configuration, puis copier les trois lignes
affichées dans `.env` et relancer `docker compose up -d api`.

| Configuration | Moteur |
|---|---|
| A | vLLM, modèle AWQ 4 bits, sortie contrainte au schéma JSON |
| B | Transformers, bitsandbytes 4 bits (`scripts/serveur_vlm.py`) |

`python scripts/benchmark_inference.py --option ... --version ... --memoire ...` mesure chaque configuration dans
les mêmes conditions et complète `eval/benchmark_outils.csv`.

### Tests et évaluation

```bash
pytest tests/ -v                                  # services démarrés et corpus indexé
python scripts/evaluer_agent.py                   # 15 scénarios (modèle joignable)
```

| Tests | Ce qu'ils vérifient |
|---|---|
| `test_ticket.py` | refus sans approbation, après modification, avec le jeton d'un autre ; pas de doublon |
| `test_injection.py` | injection dans un document, une image lue par OCR et une réponse MCP, avec un modèle qui **obéit** à l'attaque |
| `test_agent.py` | statuts, citations fautives, budgets, pannes, validation humaine, API |

Ces tests utilisent le vrai serveur MCP et PostgreSQL ; seuls les réseaux de neurones sont remplacés. Tests et
évaluation créent leurs tickets dans des schémas séparés, supprimés à la fin.

**MLflow** reçoit pour chaque demande les versions du modèle, des prompts et de l'index, les compteurs et la
durée de chaque étape, sans question, réponse ni document. L'état d'une demande est effacé dès qu'elle se
termine ; un ticket laissé en attente reste dans PostgreSQL.
