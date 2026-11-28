"""Enregistrement des documents et des éléments : PostgreSQL (métadonnées) et MinIO (fichiers).

L'ingestion est idempotente : relancer sur un document remplace ses éléments
(suppression puis insertion), sans créer de doublons.
"""
from __future__ import annotations

import io
import json

import psycopg
from minio import Minio
from minio.deleteobjects import DeleteObject

from src import config

from .decoupage import ResultatDocument

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    document_id     TEXT PRIMARY KEY,
    fichier         TEXT NOT NULL,
    titre           TEXT NOT NULL,
    famille         TEXT NOT NULL,
    equipement_id   TEXT[] NOT NULL,
    type_document   TEXT NOT NULL,
    version         TEXT NOT NULL,
    nb_pages        INTEGER,
    langue          TEXT NOT NULL,
    format          TEXT NOT NULL,
    groupes_acces   TEXT[] NOT NULL,
    usage_test      TEXT,
    remarques       TEXT,
    pdf_key         TEXT,
    ingere_le       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS elements (
    element_id      TEXT PRIMARY KEY,
    document_id     TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    type_element    TEXT NOT NULL CHECK (type_element IN ('texte','tableau','figure','photo','page')),
    page            INTEGER,
    label           TEXT,
    section         TEXT,
    texte           TEXT NOT NULL,
    texte_indexe    TEXT NOT NULL,
    bbox            REAL[],
    image_key       TEXT,
    page_key        TEXT,
    source_texte    TEXT NOT NULL,
    -- copies des métadonnées du document : servent au filtrage d'accès
    version         TEXT NOT NULL,
    famille         TEXT NOT NULL,
    equipement_id   TEXT[] NOT NULL,
    groupes_acces   TEXT[] NOT NULL,
    ingere_le       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS elements_document_idx ON elements(document_id);
CREATE INDEX IF NOT EXISTS elements_image_key_idx ON elements(image_key);
"""


def connexion_postgres() -> psycopg.Connection:
    return psycopg.connect(config.postgres_dsn())


def client_minio() -> Minio:
    user, mdp = config.minio_identifiants()
    client = Minio(config.MINIO_ENDPOINT, access_key=user, secret_key=mdp, secure=config.MINIO_SECURE)
    if not client.bucket_exists(config.MINIO_BUCKET):
        client.make_bucket(config.MINIO_BUCKET)
    return client


def initialiser_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA)
    conn.commit()


def tout_effacer(conn: psycopg.Connection, minio: Minio) -> None:
    """--reset : vide les tables et les fichiers générés (le bucket est conservé)."""
    conn.execute("DROP TABLE IF EXISTS elements; DROP TABLE IF EXISTS documents;")
    conn.commit()
    for prefixe in ("documents/", "pages/", "figures/", "photos/"):
        _supprimer_prefixe(minio, prefixe)


def _supprimer_prefixe(minio: Minio, prefixe: str) -> None:
    objets = [DeleteObject(o.object_name) for o in minio.list_objects(config.MINIO_BUCKET, prefix=prefixe, recursive=True)]
    if objets:
        for erreur in minio.remove_objects(config.MINIO_BUCKET, objets):
            raise RuntimeError(f"suppression MinIO impossible : {erreur}")


def enregistrer(conn: psycopg.Connection, minio: Minio, res: ResultatDocument) -> None:
    doc = res.document

    # 1. Fichiers : on retire d'abord les anciens fichiers de ce document
    for prefixe in (f"pages/{doc.document_id}/", f"figures/{doc.document_id}/"):
        _supprimer_prefixe(minio, prefixe)
    for f in res.fichiers:
        minio.put_object(config.MINIO_BUCKET, f.cle, io.BytesIO(f.contenu), len(f.contenu), content_type=f.type_mime)

    # 2. Métadonnées (une transaction par document)
    pdf_key = next((f.cle for f in res.fichiers if f.cle.startswith("documents/")), None)
    with conn.transaction():
        conn.execute(
            """INSERT INTO documents (document_id, fichier, titre, famille, equipement_id, type_document, version,
                                      nb_pages, langue, format, groupes_acces, usage_test, remarques, pdf_key)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (document_id) DO UPDATE SET
                 fichier=EXCLUDED.fichier, titre=EXCLUDED.titre, famille=EXCLUDED.famille,
                 equipement_id=EXCLUDED.equipement_id, type_document=EXCLUDED.type_document,
                 version=EXCLUDED.version, nb_pages=EXCLUDED.nb_pages, langue=EXCLUDED.langue,
                 format=EXCLUDED.format, groupes_acces=EXCLUDED.groupes_acces,
                 usage_test=EXCLUDED.usage_test, remarques=EXCLUDED.remarques,
                 pdf_key=EXCLUDED.pdf_key, ingere_le=now()""",
            (doc.document_id, doc.fichier, doc.titre, doc.famille, doc.equipement_ids, doc.type_document,
             doc.version, doc.nb_pages, doc.langue, doc.format, doc.groupes_acces, doc.usage_test,
             doc.remarques, pdf_key),
        )
        conn.execute("DELETE FROM elements WHERE document_id = %s", (doc.document_id,))
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO elements (element_id, document_id, type_element, page, label, section, texte,
                                         texte_indexe, bbox, image_key, page_key, source_texte, version,
                                         famille, equipement_id, groupes_acces)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                [(e["element_id"], e["document_id"], e["type_element"], e["page"], e["label"], e["section"],
                  e["texte"], e["texte_indexe"], e["bbox"], e["image_key"], e["page_key"], e["source_texte"],
                  e["version"], e["famille"], e["equipement_id"], e["groupes_acces"]) for e in res.elements],
            )


def exporter_jsonl(conn: psycopg.Connection, chemin) -> int:
    """Exporte TOUS les éléments présents dans PostgreSQL vers data/elements.jsonl.

    On part de la base, et non des documents traités pendant ce lancement : ainsi,
    après `ingest.py --docs X`, le fichier reste complet (il contenait sinon
    uniquement X). Ordre stable : document, page, identifiant.
    """
    from psycopg.rows import dict_row

    lignes = conn.cursor(row_factory=dict_row).execute(
        "SELECT * FROM elements ORDER BY document_id, page NULLS FIRST, element_id").fetchall()
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with open(chemin, "w", encoding="utf-8") as f:
        for e in lignes:
            e["ingere_le"] = e["ingere_le"].isoformat()   # datetime -> texte pour JSON
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return len(lignes)


def ecrire_jsonl(chemin, resultats: list[ResultatDocument]) -> int:
    """Mode --sans-stockage : écrit seulement les éléments produits pendant ce lancement."""
    chemin.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(chemin, "w", encoding="utf-8") as f:
        for res in resultats:
            for e in res.elements:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
                n += 1
    return n
