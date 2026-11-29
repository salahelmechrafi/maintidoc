# Veille sur les bonnes pratiques RAG multimodales : choix pour MaintiDoc

Équipe ELMECHRAFI-GHZAOUNI · Livrable 2 · Source du document `L2_MaintiDoc_ELMECHRAFI-GHZAOUNI_Veille.pdf`

> **À faire par l'équipe avant le dépôt** : ouvrir et lire chaque source, puis renseigner la colonne
> `verifie_par` de `sources_veille.csv`. Une source non vérifiée ne compte pas. Les liens ont été testés
> le 29/11/2026 et tous répondaient.

## 1. Méthode

**Questions posées.** Comment découper des manuels techniques riches en tableaux et en figures ?
Faut-il combiner plusieurs recherches, et comment fusionner leurs résultats ? Comment retrouver une
figure à partir d'une question en français ou d'une photo ? Où appliquer le contrôle d'accès ?
Comment évaluer la recherche sans se tromper soi-même ?

**Outils.** Documentation officielle des outils imposés (Qdrant, PyMuPDF), articles scientifiques
(arXiv, SIGIR), blogs techniques d'éditeurs, moteur de recherche web. Un assistant IA a proposé des pistes ;
chaque source a ensuite été ouverte, et son titre, ses auteurs et sa date ont été vérifiés.

**Période.** Du 27 au 29 novembre 2026, en parallèle du développement. Les décisions ont été
confrontées aux mesures faites sur notre corpus (benchmarks OCR et encodeurs, évaluation sur 20 questions).

## 2. Fiches thématiques

### Fiche 1 : découpage des documents

**Problème.** Un passage trop long dilue le sens et rend la citation imprécise. Un passage trop court
perd son contexte : « serrer à 35 N·m », mais serrer quoi ?

**Approches courantes.**
- Blocs de taille fixe avec chevauchement.
- Découpage récursif selon les séparateurs.
- Découpage selon la **structure** (titres, tableaux, figures) [S7].
- Découpage sémantique.
- Ajout d'un **contexte** à chaque passage avant l'indexation (« contextual retrieval ») [S6].

**Avantages et limites.** La taille fixe est simple mais coupe les tableaux et les procédures. Le
découpage par structure respecte les unités de sens, mais il dépend de la qualité de l'extraction ;
sur un scan, il faut reconstruire la structure. Le contexte ajouté améliore nettement la recherche selon
[S6], au prix de textes un peu plus longs.

**Choix pour MaintiDoc.**
- Découpage **par section et par page** : un passage ne traverse jamais une page, pour que chaque citation
  renvoie à une seule page (exigence de la semaine 3).
- Plafond de 1 000 caractères avec une phrase de chevauchement.
- Tableaux et figures traités comme des éléments séparés.
- Titre du document et de la section ajoutés en tête du texte indexé : c'est une version simple du
  contexte ajouté de [S6], sans appel à un modèle.

Pourquoi : nos manuels sont structurés en sections et en tableaux numérotés. Les sections sont courtes
(223 caractères en moyenne), donc la structure, et non la limite de taille, fixe le découpage.
BGE-M3 accepte des entrées longues [S4], mais des passages courts donnent des citations plus précises.

### Fiche 2 : recherche hybride et fusion des résultats

**Problème.** Les embeddings captent le sens, mais ratent parfois les identifiants exacts (codes
d'alarme `A04`, références `PROC-VID-PC80`). La recherche par mots-clés fait l'inverse.

**Approches courantes.**
- Combinaison de vecteurs denses et de vecteurs creux (BM25, SPLADE, ou la sortie lexicale de BGE-M3 [S4]).
- Fusion par **Reciprocal Rank Fusion** [S5] ou par score normalisé.
- Qdrant permet de combiner plusieurs requêtes et de les fusionner par RRF côté serveur [S3].

**Avantages et limites.** La RRF n'utilise que les rangs : elle fusionne des listes dont les scores ne
sont pas comparables, sans aucun réglage, et elle reste robuste [S5]. En contrepartie, elle ignore l'écart
de confiance entre deux listes. Une liste peu pertinente (par exemple une recherche visuelle sur une
question purement textuelle) ajoute alors du bruit : nous l'avons mesuré sur Q10.

**Choix pour MaintiDoc.**
- **RRF (k = 60) appliquée** pour fusionner les recherches texte, image et photo, dont les scores
  (cosinus de BGE-M3 et d'OpenCLIP) ne sont pas comparables.
- Recherche hybride dense + lexicale **reportée en semaine 5**. Elle est utile pour les codes d'alarme
  et pour l'échec Q17 (question en français, document en anglais) ; BGE-M3 fournit déjà la partie lexicale.

### Fiche 3 : recherche multimodale

**Problème.** Une question en français (« le panneau avec le voyant orange ») ou une photo de terrain
doit retrouver une figure ou un schéma.

**Approches courantes.**
1. Un **encodeur texte-image** de type CLIP, qui place images et textes dans le même espace [S8, S9, S10].
2. La **description des images** par un modèle vision-langage, puis une recherche textuelle sur ces descriptions.
3. La recherche directe sur l'**image de la page entière**, avec des vecteurs multiples par page (ColPali [S11]).

**Avantages et limites.**
- (1) est léger et fonctionne pour la recherche par photo, mais les modèles multilingues sont rares et
  distinguent mal les images très proches.
- (2) est très lisible, mais coûteux, et ses descriptions peuvent être fausses.
- (3) donne d'excellents résultats sur les documents visuels [S11], mais demande un modèle de plusieurs
  milliards de paramètres et un GPU, que nous n'avons pas.

**Choix pour MaintiDoc.**
- **(1) appliquée.** Après un benchmark de 3 encodeurs multilingues (CLIP-multilingue, SigLIP2 [S10],
  OpenCLIP XLM-R entraîné sur LAION-5B [S8, S9]), OpenCLIP XLM-R est retenu : 15/20 requêtes françaises
  réussies, et 60 % de réussite sur les panneaux très proches.
- Les légendes et les étiquettes lues par OCR restent indexées en texte, ce qui couvre une partie de (2).
- **(3) reportée en semaine 5**, à évaluer sans GPU.

### Fiche 4 : métadonnées et contrôle d'accès

**Problème.** Un technicien ne doit jamais voir un document d'un autre groupe, même si sa question le cible.

**Approches courantes.**
- **Post-filtrage** : on recherche, puis on retire les résultats interdits.
- **Pré-filtrage ou filtrage pendant la recherche** : on passe un filtre sur les métadonnées au moteur vectoriel [S1].
- Une collection par groupe.

**Avantages et limites.** Le post-filtrage est simple, mais il peut renvoyer moins de 5 résultats et
il expose des données interdites dans la chaîne de traitement. Avec un **index de charge utile** [S2],
Qdrant applique le filtre pendant le parcours du graphe HNSW [S1] : le top 5 est complet et ne contient
que des éléments autorisés. Une collection par groupe ne gère pas les documents partagés entre plusieurs
groupes, comme notre fiche de consignation.

**Choix pour MaintiDoc.**
- **Filtre Qdrant sur `groupes_acces`, appliqué pendant la recherche** [S1, S2].
- Métadonnées complètes de l'inventaire dans chaque point : document, version, page, équipement, famille, groupes.
- **Contrôle à l'ouverture** des pages et des images, vérifié dans PostgreSQL avant toute lecture dans MinIO.
- 18 tests automatiques.

### Fiche 5 : évaluation de la recherche

**Problème.** Sans mesure, on ne sait pas si un réglage améliore ou dégrade le système, et on finit par
régler le système sur ses propres exemples.

**Approches courantes.**
- Métriques de recherche : Recall@k, MRR, nDCG.
- Métriques de réponse : fidélité, pertinence (Ragas [S12]).
- Jeux de questions écrits à la main ou générés, avec les éléments attendus.

**Avantages et limites.** Recall@5 et MRR@10 sont simples et interprétables, mais ils dépendent de la
définition des éléments attendus. Ragas évalue les réponses générées, ce qui n'a de sens qu'à partir
de la semaine 3. Un jeu de test réutilisé pour régler les paramètres surestime la qualité.

**Choix pour MaintiDoc.**
- **Appliqué** : Recall@5 et MRR@10 calculés par script sur 20 questions (6 avec photo, 5 ambiguës ou
  contradictoires, 3 d'accès).
- **Appliqué** : des jeux **séparés** pour les benchmarks (24 requêtes pour les encodeurs) et pour
  l'évaluation, sans aucun réglage sur les 20 questions.
- Ragas **reporté en semaine 5**, pour évaluer les réponses.

## 3. Tableau de synthèse

| Bonne pratique | Sources | Décision | Justification pour MaintiDoc |
|---|---|---|---|
| Découper selon la structure (sections, tableaux, figures) plutôt qu'en blocs fixes | [S7] | Appliquée | Manuels organisés en sections et tableaux numérotés ; `src/ingestion/decoupage.py` |
| Ajouter le contexte (document, section) à chaque passage indexé | [S6] | Appliquée | Un passage « serrer à 35 N·m » reste compréhensible ; champ `texte_indexe` |
| Fusionner des listes hétérogènes par RRF | [S5], [S3] | Appliquée | Cosinus BGE-M3 et OpenCLIP non comparables ; `src/recherche/moteur.py` |
| Recherche hybride dense + lexicale | [S4], [S3] | Reportée (semaine 5) | Utile pour les codes d'alarme et les questions multilingues (échec Q17) |
| Encodeur texte-image multilingue choisi par benchmark | [S8], [S9], [S10] | Appliquée | OpenCLIP XLM-R : 15/20 en texte FR → image ; `src/indexation/encodeur_image.py` |
| Recherche sur l'image de la page entière (ColPali) | [S11] | Reportée (semaine 5) | Prometteuse, mais demande un GPU ; à tester sur CPU avec un modèle réduit |
| Filtrer par métadonnées PENDANT la recherche, avec index de charge utile | [S1], [S2] | Appliquée | Aucun document interdit dans le top 5, même ciblé ; 18 tests |
| Évaluer avec Recall@5 et MRR@10 sur un jeu non utilisé pour le réglage | [S12] | Appliquée | `scripts/evaluer_recherche.py` ; jeux séparés pour les benchmarks |
| Évaluer les réponses générées (fidélité, pertinence) avec Ragas | [S12] | Reportée (semaine 5) | Pas de génération avant la semaine 3 |
| OCR local choisi par benchmark (CER et valeurs critiques) | [S13] | Appliquée | RapidOCR : CER 4,6 %, 33/34 valeurs critiques |

## 4. Sources

Les sources sont détaillées dans `docs/veille/sources_veille.csv`.

- [S1] Qdrant, *Filtering*, documentation.
- [S2] Qdrant, *Indexing*, documentation.
- [S3] Qdrant, *Hybrid Queries*, documentation.
- [S4] Chen et al., *M3-Embedding…*, arXiv 2402.03216, 2024.
- [S5] Cormack, Clarke, Büttcher, *Reciprocal Rank Fusion outperforms Condorcet…*, SIGIR 2009. Texte fondateur de la RRF : il justifie la valeur k = 60, d'où une date antérieure à 2023.
- [S6] Anthropic, *Contextual retrieval in AI systems*, 2024.
- [S7] Pinecone, *Chunking Strategies for LLM Applications*.
- [S8] LAION / ML Foundations, *OpenCLIP*, dépôt GitHub et documentation.
- [S9] Cherti et al., *Reproducible scaling laws for contrastive language-image learning*, CVPR 2023 (arXiv 2212.07143). Article de référence des modèles OpenCLIP LAION-5B, dont le modèle retenu.
- [S10] Tschannen et al., *SigLIP 2…*, arXiv 2502.14786, 2025.
- [S11] Faysse et al., *ColPali…*, arXiv 2407.01449, 2024.
- [S12] Ragas, documentation.
- [S13] RapidAI, *RapidOCR*, dépôt GitHub et documentation.
