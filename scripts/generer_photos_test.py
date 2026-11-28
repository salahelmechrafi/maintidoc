"""Génère les photos des questions de test (eval/photos/qXX.jpg) à partir des photos du corpus.

    python scripts/generer_photos_test.py

Le corpus étant synthétique, il n'existe pas de « vraies » photos de terrain en plus des
6 photos de l'inventaire. On simule donc une NOUVELLE prise de vue de chaque équipement :
recadrage, légère rotation (appareil tenu à la main), changement de luminosité et de
contraste, nouvelle compression JPEG. Les transformations sont fixes (pas de hasard) :
le script produit toujours les mêmes images.

Limite assumée (à signaler dans l'analyse) : ces photos restent proches des photos déjà
indexées ; la recherche par photo est donc plus facile ici que sur le terrain.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageEnhance

RACINE = Path(__file__).resolve().parents[1]
SOURCE = RACINE / "corpus" / "images"
SORTIE = RACINE / "eval" / "photos"

# question -> (photo du corpus, recadrage en fractions (gauche, haut, droite, bas),
#              rotation en degrés, luminosité, contraste)
PHOTOS = {
    "q01.jpg": ("photo_panneau_pompe_a.jpg",            (0.06, 0.04, 0.95, 0.92), 3.5, 0.85, 1.10),
    "q02.jpg": ("photo_ecran_alarme_compresseur_v.jpg", (0.10, 0.08, 0.98, 0.96), -2.5, 1.10, 0.95),
    "q03.jpg": ("photo_plaque_pompe_a.jpg",             (0.05, 0.05, 0.92, 0.95), 5.0, 0.90, 1.15),
    "q04.jpg": ("photo_panneau_compresseur_v.jpg",      (0.02, 0.10, 0.90, 0.98), -4.0, 0.80, 1.05),
    "q05.jpg": ("photo_panneau_pompe_b_flou.jpg",       (0.08, 0.06, 0.96, 0.90), 2.0, 1.05, 1.00),
    "q06.jpg": ("photo_ecran_alarme_compresseur_v.jpg", (0.00, 0.00, 0.85, 0.88), 4.5, 0.90, 1.10),
}


def transformer(source: Path, recadrage, rotation, luminosite, contraste) -> Image.Image:
    image = Image.open(source).convert("RGB")
    l, h = image.size
    image = image.crop((int(recadrage[0] * l), int(recadrage[1] * h), int(recadrage[2] * l), int(recadrage[3] * h)))
    image = image.rotate(rotation, resample=Image.BICUBIC, expand=False, fillcolor=(70, 70, 70))
    image = ImageEnhance.Brightness(image).enhance(luminosite)
    return ImageEnhance.Contrast(image).enhance(contraste)


def main() -> None:
    SORTIE.mkdir(parents=True, exist_ok=True)
    for nom, (source, recadrage, rotation, luminosite, contraste) in PHOTOS.items():
        image = transformer(SOURCE / source, recadrage, rotation, luminosite, contraste)
        image.save(SORTIE / nom, "JPEG", quality=80)
        print(f"{nom} <- {source}")


if __name__ == "__main__":
    main()
