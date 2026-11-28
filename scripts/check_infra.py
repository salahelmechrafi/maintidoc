"""Vérifie que les services de stockage de MaintiDoc répondent.

Usage (après `docker compose up -d`) :
    python scripts/check_infra.py

Lit la configuration dans .env, teste Qdrant, PostgreSQL et MinIO, et crée le
bucket MinIO s'il n'existe pas (seule écriture, sans effet s'il existe déjà).
Code de sortie 0 si tout est OK, 1 sinon.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

RACINE = Path(__file__).resolve().parents[1]
load_dotenv(RACINE / ".env")


def env(nom: str, defaut: str | None = None) -> str:
    valeur = os.getenv(nom, defaut)
    if valeur is None or valeur == "":
        raise RuntimeError(f"variable {nom} absente de .env")
    return valeur


def verifier_qdrant() -> str:
    from qdrant_client import QdrantClient

    client = QdrantClient(host=env("QDRANT_HOST", "127.0.0.1"), port=int(env("QDRANT_PORT", "6333")), timeout=5)
    version = client.info().version
    collections = [c.name for c in client.get_collections().collections]
    return f"version {version}, collections : {collections or 'aucune'}"


def verifier_postgres() -> str:
    import psycopg

    with psycopg.connect(
        host=env("POSTGRES_HOST", "127.0.0.1"),
        port=int(env("POSTGRES_PORT", "5432")),
        dbname=env("POSTGRES_DB", "maintidoc"),
        user=env("POSTGRES_USER", "maintidoc"),
        password=env("POSTGRES_PASSWORD"),
        connect_timeout=5,
    ) as conn:
        version = conn.execute("select version()").fetchone()[0]
    return version.split(" on ")[0]


def verifier_minio() -> str:
    from minio import Minio

    client = Minio(
        env("MINIO_ENDPOINT", "127.0.0.1:9000"),
        access_key=env("MINIO_ROOT_USER"),
        secret_key=env("MINIO_ROOT_PASSWORD"),
        secure=env("MINIO_SECURE", "false").lower() == "true",
    )
    bucket = env("MINIO_BUCKET", "maintidoc")
    if client.bucket_exists(bucket):
        etat = "existant"
    else:
        client.make_bucket(bucket)
        etat = "créé"
    return f"bucket '{bucket}' {etat}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # accents corrects dans la console Windows
    verifications = {"Qdrant": verifier_qdrant, "PostgreSQL": verifier_postgres, "MinIO": verifier_minio}
    echecs = 0
    for nom, fonction in verifications.items():
        try:
            print(f"[OK] {nom:<11} {fonction()}")
        except Exception as erreur:  # on veut voir toutes les erreurs, pas seulement la première
            echecs += 1
            print(f"[KO] {nom:<11} {type(erreur).__name__} : {erreur}")
    print("Infrastructure prête." if echecs == 0 else f"{echecs} service(s) en échec.")
    return 1 if echecs else 0


if __name__ == "__main__":
    sys.exit(main())
