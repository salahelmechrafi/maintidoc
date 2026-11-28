"""Création et remplissage des deux index Qdrant de MaintiDoc.

- maintidoc_texte  : vecteurs BGE-M3 (1 024 dim.) des éléments texte, tableau, figure
                     (légende + étiquettes) et photo (titre). Les pages ne sont pas indexées
                     en texte : leur contenu est déjà dans les passages (évite les doublons).
- maintidoc_images : vecteurs de l'encodeur texte-image (retenu par benchmark) des figures
                     et des photos, calculés à partir de l'IMAGE.

Chaque point porte en charge utile (payload) les métadonnées de l'élément, reprises de
l'inventaire, dont groupes_acces. Des index de charge utile sont créés sur les champs de
filtrage : Qdrant applique alors le filtre d'accès PENDANT la recherche (recherche
filtrée dans le graphe HNSW), et non après coup sur les résultats affichés.

Identifiant de point : UUID v5 calculé à partir de element_id. Il est stable : réindexer
remplace les points existants au lieu de créer des doublons.
"""
from __future__ import annotations

import time
import uuid

import numpy as np
from qdrant_client import QdrantClient, models

from src import config

COLLECTION_TEXTE = "maintidoc_texte"
COLLECTION_IMAGES = "maintidoc_images"
TYPES_INDEX_TEXTE = ("texte", "tableau", "figure", "photo")
TYPES_INDEX_IMAGES = ("figure", "photo")
ESPACE_UUID = uuid.UUID("6f1c2a4e-3b8d-4c1e-9a7f-2d5e8b0c4f13")   # espace de noms propre au projet
TAILLE_EXTRAIT = 500          # caractères de texte recopiés dans la charge utile (affichage)

# Champs de la charge utile sur lesquels on filtre -> index « keyword »
CHAMPS_FILTRE = ("groupes_acces", "document_id", "type_element", "famille", "equipement_id")


def client() -> QdrantClient:
    return QdrantClient(host=config.QDRANT_HOST, port=config.QDRANT_PORT, timeout=60)


def point_id(element_id: str) -> str:
    return str(uuid.uuid5(ESPACE_UUID, element_id))


def creer_collection(qdrant: QdrantClient, nom: str, dimension: int) -> None:
    """(Re)crée une collection vide, distance cosinus, avec les index de filtrage."""
    if qdrant.collection_exists(nom):
        qdrant.delete_collection(nom)
    qdrant.create_collection(nom, vectors_config=models.VectorParams(size=dimension, distance=models.Distance.COSINE))
    for champ in CHAMPS_FILTRE:
        qdrant.create_payload_index(nom, champ, field_schema=models.PayloadSchemaType.KEYWORD)
    qdrant.create_payload_index(nom, "page", field_schema=models.PayloadSchemaType.INTEGER)


def charge_utile(e: dict) -> dict:
    """Métadonnées d'un élément (ligne de la table elements) recopiées dans Qdrant."""
    return {
        "element_id": e["element_id"],
        "document_id": e["document_id"],
        "version": e["version"],
        "page": e["page"],
        "type_element": e["type_element"],
        "label": e["label"],
        "section": e["section"],
        "famille": e["famille"],
        "equipement_id": e["equipement_id"],
        "groupes_acces": e["groupes_acces"],
        "image_key": e["image_key"],
        "page_key": e["page_key"],
        "source_texte": e["source_texte"],
        "extrait": e["texte"][:TAILLE_EXTRAIT],
    }


def _envoyer(qdrant: QdrantClient, nom: str, elements: list[dict], vecteurs: np.ndarray) -> None:
    points = [models.PointStruct(id=point_id(e["element_id"]), vector=v.tolist(), payload=charge_utile(e))
              for e, v in zip(elements, vecteurs)]
    for i in range(0, len(points), 64):          # envoi par lots
        qdrant.upsert(nom, points=points[i:i + 64], wait=True)


def lire_elements(conn, types: tuple[str, ...]) -> list[dict]:
    from psycopg.rows import dict_row
    return conn.cursor(row_factory=dict_row).execute(
        "SELECT * FROM elements WHERE type_element = ANY(%s) ORDER BY element_id", (list(types),)).fetchall()


def indexer_texte(conn, qdrant: QdrantClient) -> dict:
    """Index textuel BGE-M3. Renvoie des statistiques (nombre de points, durées)."""
    from . import encodeur_texte

    elements = lire_elements(conn, TYPES_INDEX_TEXTE)
    t0 = time.perf_counter()
    encodeur_texte.charger()
    t_chargement = time.perf_counter() - t0
    t1 = time.perf_counter()
    vecteurs = encodeur_texte.encoder_textes([e["texte_indexe"] for e in elements])
    t_encodage = time.perf_counter() - t1
    creer_collection(qdrant, COLLECTION_TEXTE, encodeur_texte.DIMENSION)
    _envoyer(qdrant, COLLECTION_TEXTE, elements, vecteurs)
    return {"collection": COLLECTION_TEXTE, "points": len(elements), "modele": encodeur_texte.MODELE,
            "revision": encodeur_texte.REVISION, "chargement_s": round(t_chargement, 1),
            "encodage_s": round(t_encodage, 1)}


def indexer_images(conn, minio, qdrant: QdrantClient) -> dict:
    """Index visuel : vecteurs de l'encodeur texte-image calculés sur les images (MinIO)."""
    import io

    from PIL import Image

    from . import encodeur_image

    elements = lire_elements(conn, TYPES_INDEX_IMAGES)
    images = []
    for e in elements:
        reponse = minio.get_object(config.MINIO_BUCKET, e["image_key"])
        try:
            images.append(Image.open(io.BytesIO(reponse.read())).convert("RGB"))
        finally:
            reponse.close(); reponse.release_conn()
    t0 = time.perf_counter()
    encodeur_image.charger()
    t_chargement = time.perf_counter() - t0
    t1 = time.perf_counter()
    vecteurs = encodeur_image.encoder_images(images)
    t_encodage = time.perf_counter() - t1
    creer_collection(qdrant, COLLECTION_IMAGES, encodeur_image.DIMENSION)
    _envoyer(qdrant, COLLECTION_IMAGES, elements, vecteurs)
    return {"collection": COLLECTION_IMAGES, "points": len(elements), "modele": encodeur_image.NOM,
            "revision": encodeur_image.REVISION, "chargement_s": round(t_chargement, 1),
            "encodage_s": round(t_encodage, 1)}
