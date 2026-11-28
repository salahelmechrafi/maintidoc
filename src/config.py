"""Configuration commune : lit le fichier .env à la racine du dépôt.

Les mêmes variables servent en local (hôtes = 127.0.0.1) et en conteneur
(hôtes = noms des services Docker), sans changer le code.

Pourquoi 127.0.0.1 et pas « localhost » : sous Windows, « localhost » est d'abord
résolu en IPv6 (::1), alors que les ports Docker ne sont publiés que sur
127.0.0.1 (IPv4). Chaque connexion attendait alors environ 2 s avant de
basculer en IPv4 (mesuré : 2,0 s contre 0,0 s), ce qui ralentissait fortement
l'envoi des fichiers vers MinIO.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

RACINE = Path(__file__).resolve().parents[1]
load_dotenv(RACINE / ".env")


def env(nom: str, defaut: str | None = None) -> str:
    valeur = os.getenv(nom, defaut)
    if valeur is None or valeur == "":
        raise RuntimeError(f"variable {nom} absente de .env (voir .env.example)")
    return valeur


# --- Qdrant ---
QDRANT_HOST = env("QDRANT_HOST", "127.0.0.1")
QDRANT_PORT = int(env("QDRANT_PORT", "6333"))

# --- PostgreSQL ---
def postgres_dsn() -> str:
    return (
        f"host={env('POSTGRES_HOST', '127.0.0.1')} port={env('POSTGRES_PORT', '5432')} "
        f"dbname={env('POSTGRES_DB', 'maintidoc')} user={env('POSTGRES_USER', 'maintidoc')} "
        f"password={env('POSTGRES_PASSWORD')}"
    )

# --- MinIO ---
MINIO_ENDPOINT = env("MINIO_ENDPOINT", "127.0.0.1:9000")
MINIO_BUCKET = env("MINIO_BUCKET", "maintidoc")
MINIO_SECURE = env("MINIO_SECURE", "false").lower() == "true"


def minio_identifiants() -> tuple[str, str]:
    return env("MINIO_ROOT_USER"), env("MINIO_ROOT_PASSWORD")


# --- Dossiers ---
DOSSIER_DATA = RACINE / "data"
