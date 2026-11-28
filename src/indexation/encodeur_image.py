"""Encodeur texte-image : OpenCLIP xlm-roberta-base-ViT-B-32 (LAION-5B), licence MIT.

Retenu après benchmark de 3 modèles (scripts/benchmark_encodeurs.py, eval/benchmark_outils.csv) :
meilleur Recall@5 pour une question en français vers une image (15/20) et sur les
panneaux de commande très proches visuellement (60 % contre 20 et 40 %).

Principe (type CLIP) : un encodeur d'images (ViT-B/32) et un encodeur de texte
multilingue (XLM-RoBERTa) projettent images et textes dans le MÊME espace de 512
dimensions. On peut donc comparer :
  - une question en français avec les figures (recherche visuelle) ;
  - une photo de terrain avec les figures (recherche par photo).

Les poids sont téléchargés à une révision figée du dépôt Hugging Face de LAION.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

NOM = "OpenCLIP xlm-roberta-base-ViT-B-32 (laion5b_s13b_b90k)"
ARCHITECTURE = "xlm-roberta-base-ViT-B-32"
DEPOT = "laion/CLIP-ViT-B-32-xlm-roberta-base-laion5B-s13B-b90k"
REVISION = "506d40eb551f4801a1c27fc20a31c7b8f590deda"
DIMENSION = 512
TAILLE_LOT = 8                # images encodées par lots de 8 (RAM limitée)


@lru_cache(maxsize=1)
def charger():
    """Charge le modèle une seule fois par processus. Renvoie (modèle, prétraitement, tokenizer)."""
    import open_clip
    from huggingface_hub import hf_hub_download

    poids = hf_hub_download(DEPOT, "open_clip_pytorch_model.bin", revision=REVISION)
    modele, _, pretraitement = open_clip.create_model_and_transforms(ARCHITECTURE, pretrained=poids)
    modele.eval()
    return modele, pretraitement, open_clip.get_tokenizer(ARCHITECTURE)


def _normaliser(x) -> np.ndarray:
    import torch
    return torch.nn.functional.normalize(x, dim=-1).cpu().numpy()


def encoder_images(images: list) -> np.ndarray:
    """Images PIL (RGB) -> vecteurs normalisés (n, 512)."""
    import torch

    modele, pretraitement, _ = charger()
    sorties = []
    for i in range(0, len(images), TAILLE_LOT):
        lot = torch.stack([pretraitement(im) for im in images[i:i + TAILLE_LOT]])
        with torch.no_grad():
            sorties.append(_normaliser(modele.encode_image(lot)))
    return np.vstack(sorties)


def encoder_textes(textes: list[str]) -> np.ndarray:
    """Textes (questions en français) -> vecteurs normalisés (n, 512), comparables aux images."""
    import torch

    modele, _, tokenizer = charger()
    with torch.no_grad():
        return _normaliser(modele.encode_text(tokenizer(textes)))
