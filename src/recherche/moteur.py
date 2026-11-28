"""Recherche multimodale de MaintiDoc (partie 2.3).

Pour une question (texte, avec ou sans photo) et un utilisateur :
  1. recherche textuelle : question -> BGE-M3 -> collection maintidoc_texte ;
  2. recherche visuelle  : question -> encodeur texte d'OpenCLIP XLM-R -> collection
     maintidoc_images (une question en français retrouve une figure) ;
  3. si une photo est fournie : photo -> encodeur image d'OpenCLIP -> maintidoc_images ;
  4. fusion des listes par Reciprocal Rank Fusion (RRF) ;
  5. restitution des 5 meilleurs éléments : document, version, page, type, label, extrait
     ou miniature (image_key), score.

Chaque requête Qdrant reçoit le filtre d'accès de l'utilisateur (src/acces/controle.py) :
le filtrage a lieu PENDANT la recherche, jamais après l'affichage.

Deux configurations, comparées dans l'évaluation (partie 2.5) :
  - "texte"        : recherche textuelle seule ;
  - "texte+images" : recherches textuelle, visuelle (et par photo) fusionnées par RRF.
Le reclassement (reranking) n'est pas demandé dans ce livrable.
"""
from __future__ import annotations

import io
from dataclasses import asdict, dataclass, field

from src.acces.controle import Utilisateur, filtre_qdrant
from src.indexation import encodeur_image, encodeur_texte
from src.indexation.index_qdrant import COLLECTION_IMAGES, COLLECTION_TEXTE, client

# Constante de la RRF (valeur standard de Cormack et al., 2009) : amortit l'écart entre
# les premiers rangs, pour qu'un élément bien classé dans DEUX listes passe devant un
# élément premier dans une seule.
K_RRF = 60
# Profondeur des listes avant fusion. L'index visuel ne contient que 30 images : une liste
# visuelle de 20 candidats contiendrait presque toutes les figures, qui recevraient TOUTES
# un bonus RRF et passeraient devant les passages de texte pertinents (constaté : le
# tableau 6.1, 1er en recherche textuelle sur le voyant orange, sortait du top 5).
# On ne garde donc que les 5 images les plus proches : une figure n'est favorisée que si
# elle ressemble vraiment à la question ou à la photo.
CANDIDATS_TEXTE = 20
CANDIDATS_VISUELS = 5
CANDIDATS_PAR_LISTE = CANDIDATS_TEXTE
CONFIGURATIONS = ("texte", "texte+images")


@dataclass
class Resultat:
    element_id: str
    document_id: str
    version: str
    page: int | None
    type_element: str
    label: str | None
    section: str | None
    extrait: str
    image_key: str | None
    page_key: str | None
    score: float                          # score RRF (ou cosinus si une seule liste)
    sources: dict = field(default_factory=dict)   # rang dans chaque liste : {"texte": 1, "visuel": 3}

    def en_dict(self) -> dict:
        return asdict(self)


def _interroger(collection: str, vecteur, u: Utilisateur, limite: int) -> list:
    """Recherche vectorielle FILTRÉE par les groupes de l'utilisateur."""
    reponse = client().query_points(collection, query=vecteur.tolist(), query_filter=filtre_qdrant(u),
                                    limit=limite, with_payload=True)
    return reponse.points


def recherche_textuelle(question: str, u: Utilisateur, limite: int = CANDIDATS_TEXTE) -> list:
    return _interroger(COLLECTION_TEXTE, encodeur_texte.encoder_requete(question), u, limite)


def recherche_visuelle(question: str, u: Utilisateur, limite: int = CANDIDATS_VISUELS) -> list:
    return _interroger(COLLECTION_IMAGES, encodeur_image.encoder_textes([question])[0], u, limite)


def recherche_par_photo(photo: bytes, u: Utilisateur, limite: int = CANDIDATS_VISUELS) -> list:
    from PIL import Image
    image = Image.open(io.BytesIO(photo)).convert("RGB")
    return _interroger(COLLECTION_IMAGES, encodeur_image.encoder_images([image])[0], u, limite)


def fusion_rrf(listes: dict[str, list], k: int = K_RRF) -> list[tuple[dict, float, dict]]:
    """Reciprocal Rank Fusion : score(e) = somme sur les listes de 1 / (k + rang(e)).

    La RRF n'utilise que les RANGS, pas les scores : elle ne suppose pas que les cosinus
    de BGE-M3 et d'OpenCLIP soient comparables (ils ne le sont pas). Un même élément
    (ex. une figure trouvée par sa légende ET par son image) cumule ses contributions.
    """
    scores, charges, rangs = {}, {}, {}
    for nom, points in listes.items():
        for rang, p in enumerate(points, start=1):
            eid = p.payload["element_id"]
            scores[eid] = scores.get(eid, 0.0) + 1.0 / (k + rang)
            charges[eid] = p.payload
            rangs.setdefault(eid, {})[nom] = rang
    ordre = sorted(scores, key=scores.get, reverse=True)
    return [(charges[e], scores[e], rangs[e]) for e in ordre]


def rechercher(question: str, u: Utilisateur, photo: bytes | None = None,
               configuration: str = "texte+images", top: int = 5) -> list[Resultat]:
    """Point d'entrée de la recherche (utilisé par l'API, l'interface et l'évaluation)."""
    if configuration not in CONFIGURATIONS:
        raise ValueError(f"configuration inconnue : {configuration} (attendu : {CONFIGURATIONS})")

    listes: dict[str, list] = {}
    if question.strip():
        listes["texte"] = recherche_textuelle(question, u)
        if configuration == "texte+images":
            listes["visuel"] = recherche_visuelle(question, u)
    if photo is not None and configuration == "texte+images":
        listes["photo"] = recherche_par_photo(photo, u)

    if len(listes) == 1:
        # Une seule liste : pas de fusion, le score affiché est le cosinus
        nom, points = next(iter(listes.items()))
        fusion = [(p.payload, float(p.score), {nom: r}) for r, p in enumerate(points, start=1)]
    else:
        fusion = fusion_rrf(listes)

    return [Resultat(element_id=c["element_id"], document_id=c["document_id"], version=c["version"],
                     page=c["page"], type_element=c["type_element"], label=c["label"], section=c["section"],
                     extrait=c["extrait"], image_key=c["image_key"], page_key=c["page_key"],
                     score=round(score, 4), sources=rangs)
            for c, score, rangs in fusion[:top]]
