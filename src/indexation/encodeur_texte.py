"""Encodeur texte : BGE-M3 (imposé par le cahier des charges).

BGE-M3 (BAAI) est un modèle d'embeddings multilingue (100+ langues, dont le français et
l'anglais du corpus) qui produit des vecteurs denses de 1 024 dimensions. On utilise ici
uniquement les vecteurs denses (via sentence-transformers) ; la partie lexicale
« sparse » de BGE-M3 pourra servir à une recherche hybride (décision de la veille).

Particularités :
- pas de préfixe d'instruction à ajouter aux requêtes (contrairement à BGE v1.5 ou E5) ;
- vecteurs normalisés : le produit scalaire est le cosinus, distance utilisée dans Qdrant ;
- longueur maximale fixée à 1 024 jetons : nos passages font au plus ~850 caractères,
  mais certains tableaux sont plus longs ; inutile d'aller jusqu'à 8 192 (coût CPU).
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

MODELE = "BAAI/bge-m3"
REVISION = "5617a9f61b028005a4858fdac845db406aefb181"   # révision figée (Hugging Face)
DIMENSION = 1024
LONGUEUR_MAX = 1024


@lru_cache(maxsize=1)
def charger():
    """Charge le modèle une seule fois par processus (environ 2,3 Go en RAM sur CPU)."""
    from sentence_transformers import SentenceTransformer

    modele = SentenceTransformer(MODELE, revision=REVISION, device="cpu")
    modele.max_seq_length = LONGUEUR_MAX
    return modele


def encoder_textes(textes: list[str], taille_lot: int = 8) -> np.ndarray:
    """Passages, tableaux, légendes -> vecteurs normalisés (n, 1024). Lots de 8 : RAM limitée."""
    return charger().encode(textes, batch_size=taille_lot, normalize_embeddings=True,
                            convert_to_numpy=True, show_progress_bar=False)


def encoder_requete(question: str) -> np.ndarray:
    """Une question -> un vecteur normalisé (1024,), dans le même espace que les passages."""
    return encoder_textes([question])[0]
