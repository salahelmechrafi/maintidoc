"""OCR des documents scannés (format = pdf_scanne dans l'inventaire).

Outil retenu : RapidOCR (benchmark de l'étape 5, scripts/benchmark_ocr.py et
eval/benchmark_outils.csv) : meilleure qualité des 3 outils comparés (CER 4,6 %,
33/34 valeurs critiques) et installation par pip uniquement.

Chaîne appliquée à chaque page scannée :
  1. image intégrée au scan, recadrée sur le corps de page (sans en-tête ni pied de
     page, comme pour les PDF texte) : image_corps_de_page() ;
  2. RapidOCR : détection des lignes de texte puis reconnaissance (modèle « latin ») ;
  3. regroupement des boîtes détectées en lignes positionnées (LigneOCR) : les cellules
     d'une même rangée de tableau sont réunies et séparées par « | ».
La structuration (titres, légendes, tableaux, figures, passages) est faite ensuite
dans decoupage.py, comme pour les PDF texte.

La configuration de Tesseract est conservée : elle sert au benchmark.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.config import RACINE

# Espace horizontal (en hauteurs de ligne) au-delà duquel deux boîtes d'une même rangée
# sont deux cellules distinctes (séparées par « | ») et non deux morceaux d'une phrase.
ECART_CELLULES = 1.5


@dataclass
class LigneOCR:
    """Une ligne de texte lue par l'OCR, en pixels de l'image recadrée."""
    gauche: float
    haut: float
    droite: float
    bas: float
    texte: str

    @property
    def hauteur(self) -> float:
        return self.bas - self.haut


@lru_cache(maxsize=1)
def _moteur_rapidocr():
    """Charge RapidOCR une seule fois par processus (environ 2 s). Au premier
    lancement sur une machine, les modèles ONNX sont téléchargés (quelques dizaines de Mo)."""
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

    # Mêmes réglages que dans le benchmark : reconnaissance « latin » (accents français),
    # disponible uniquement en PP-OCRv5 « mobile » ; détection par défaut.
    moteur = RapidOCR(params={"Rec.lang_type": LangRec.LATIN, "Rec.ocr_version": OCRVersion.PPOCRV5,
                              "Rec.model_type": ModelType.MOBILE,
                              "Global.log_level": "warning"})   # pas de journal INFO à chaque page
    return moteur


def ocr_lignes_rapidocr(image: bytes) -> list[LigneOCR]:
    """Image (PNG/JPEG) -> lignes positionnées, de haut en bas.

    RapidOCR détecte des boîtes de texte. Dans un tableau, chaque cellule est une boîte
    séparée : les boîtes dont le centre vertical tombe dans la même rangée sont réunies
    en une ligne, lue de gauche à droite, avec « | » entre deux cellules éloignées.
    """
    resultat = _moteur_rapidocr()(image)
    if not resultat.txts:
        return []
    # Chaque boîte est un quadrilatère [[x, y] x 4] -> rectangle englobant
    boites = []
    for boite, texte in zip(resultat.boxes, resultat.txts):
        # float() : RapidOCR renvoie des numpy.float32, refusés tels quels par PostgreSQL
        xs, ys = [float(p[0]) for p in boite], [float(p[1]) for p in boite]
        boites.append(LigneOCR(min(xs), min(ys), max(xs), max(ys), texte.strip()))
    boites.sort(key=lambda b: b.haut)

    rangees: list[list[LigneOCR]] = []
    for b in boites:
        centre = (b.haut + b.bas) / 2
        if rangees and min(x.haut for x in rangees[-1]) <= centre <= max(x.bas for x in rangees[-1]):
            rangees[-1].append(b)
        else:
            rangees.append([b])

    lignes = []
    for r in rangees:
        r.sort(key=lambda b: b.gauche)
        hauteur = max(b.hauteur for b in r)
        texte = r[0].texte
        for prec, b in zip(r, r[1:]):
            separateur = " | " if b.gauche - prec.droite > ECART_CELLULES * hauteur else " "
            texte += separateur + b.texte
        lignes.append(LigneOCR(min(b.gauche for b in r), min(b.haut for b in r),
                               max(b.droite for b in r), max(b.bas for b in r), texte))
    return lignes


def ocr_rapidocr(image: bytes) -> str:
    """Image -> texte brut (une ligne par rangée). Utile pour un usage simple, par
    exemple lire le texte d'une photo."""
    return "\n".join(l.texte for l in ocr_lignes_rapidocr(image))

# Emplacement par défaut de Tesseract installé par
#   winget install UB-Mannheim.TesseractOCR
TESSERACT_CMD_DEFAUT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
# Modèles Tesseract du projet (fra, eng, osd) : models/ est ignoré par git, le README
# explique comment télécharger fra.traineddata (tessdata 4.1.0).
TESSDATA_DEFAUT = RACINE / "models" / "tessdata"


def zone_corps_de_page(page):
    """Zone de la page sans l'en-tête ni le pied de page répétés (mêmes marges que
    l'extraction des PDF texte, cf. extraction_pdf.MARGE_HAUT / MARGE_BAS)."""
    import pymupdf

    from .extraction_pdf import MARGE_BAS, MARGE_HAUT
    r = page.rect
    return pymupdf.Rect(r.x0, r.y0 + MARGE_HAUT, r.x1, r.y1 - MARGE_BAS)


def image_corps_de_page(page) -> bytes:
    """Image scannée d'une page, recadrée sur le corps de page, en PNG.

    On recadre l'image intégrée au scan (et non un nouveau rendu de la page) pour garder
    sa résolution d'origine : l'OCR voit exactement les pixels du scan.
    """
    import io

    from PIL import Image

    doc = page.parent
    xref = page.get_images()[0][0]                   # un scan = une image pleine page
    image = Image.open(io.BytesIO(doc.extract_image(xref)["image"]))
    zone = zone_corps_de_page(page)
    # Conversion points PDF -> pixels de l'image (l'image couvre toute la page)
    fx, fy = image.width / page.rect.width, image.height / page.rect.height
    image = image.crop((0, round(zone.y0 * fy), image.width, round(zone.y1 * fy)))
    tampon = io.BytesIO()
    image.save(tampon, "PNG")                        # PNG : pas de nouvelle perte JPEG
    return tampon.getvalue()


def configurer_tesseract() -> None:
    """Indique à pytesseract où trouver tesseract.exe et les modèles de langue.

    Variables .env (facultatives) : TESSERACT_CMD et TESSDATA_PREFIX. Sous Linux, si
    Tesseract est dans le PATH, laisser TESSERACT_CMD vide suffit.
    """
    import pytesseract

    cmd = os.getenv("TESSERACT_CMD") or (TESSERACT_CMD_DEFAUT if Path(TESSERACT_CMD_DEFAUT).exists() else "tesseract")
    pytesseract.pytesseract.tesseract_cmd = cmd
    # TESSDATA_PREFIX est lu par tesseract.exe lui-même : il doit être dans l'environnement
    tessdata = os.getenv("TESSDATA_PREFIX") or str(TESSDATA_DEFAUT)
    os.environ["TESSDATA_PREFIX"] = tessdata
    if not (Path(tessdata) / "fra.traineddata").exists():
        raise RuntimeError(f"modèle français absent : {Path(tessdata) / 'fra.traineddata'} (voir README)")
