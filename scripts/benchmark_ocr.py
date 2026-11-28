"""Benchmark de 3 outils d'OCR locaux sur les documents scannés du corpus MaintiDoc.

    python scripts/benchmark_ocr.py                 # lance tout le benchmark
    python scripts/benchmark_ocr.py --outil docTR   # (interne) un seul outil, dans son propre processus

Outils comparés (mêmes pages, même machine, mêmes conditions) :
  - Tesseract 5 (moteur LSTM, modèle « fra ») via pytesseract ;
  - docTR (Mindee) : détection db_resnet50 + reconnaissance crnn_vgg16_bn, sur PyTorch CPU ;
  - RapidOCR : modèles PP-OCRv5 convertis en ONNX, reconnaissance « latin ».

Pages testées : toutes les pages des documents dont format = pdf_scanne dans l'inventaire
(3 documents, 7 pages). Chaque outil reçoit exactement la même image : celle intégrée dans
la page scannée, à sa résolution d'origine (140 dpi, niveaux de gris, JPEG).

Vérité terrain : build.py (génération du corpus) conserve la version propre, avant
numérisation simulée, de chaque document scanné dans scripts/corpus/build_tmp/. Le texte de
ces PDF propres sert de référence.

Quatre critères (consignes du livrable 2) :
  - qualité : CER et WER (jiwer), rappel des mots indépendant de l'ordre, et rappel des
    « valeurs critiques » (codes d'alarme, valeurs avec unité, références de documents) ;
  - temps : chargement du modèle et traitement des pages, mesurés séparément ;
  - mémoire : pic de RAM du processus ET de ses sous-processus (Tesseract tourne dans un
    exécutable séparé), échantillonné toutes les 20 ms ;
  - licence : relevée dans la documentation officielle de chaque outil.

Chaque outil tourne dans un processus Python séparé : la mémoire d'un outil ne fausse pas
la mesure du suivant, et le premier ne « préchauffe » pas les bibliothèques du second.

Sorties :
  - eval/ocr/<outil>/<document>_p<n>.txt : texte brut produit (vérification à la main) ;
  - eval/ocr/reference/<document>_p<n>.txt : texte de référence ;
  - eval/ocr/resultats_ocr_par_page.csv : métriques détaillées par page et par outil ;
  - eval/benchmark_outils.csv : synthèse au format des consignes (une ligne par outil).
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

DOSSIER_SORTIE = RACINE / "eval" / "ocr"
DOSSIER_REFERENCE_PDF = RACINE / "scripts" / "corpus" / "build_tmp"
OUTILS = ["Tesseract", "docTR", "RapidOCR"]

# Licences relevées dans la documentation officielle de chaque projet
LICENCES = {
    "Tesseract": "Apache 2.0 (moteur) ; modèle fra Apache 2.0",
    "docTR": "Apache 2.0 (code et modèles pré-entraînés)",
    "RapidOCR": "Apache 2.0 (code) ; modèles PaddleOCR Apache 2.0",
}
# Décision de l'équipe au vu des résultats du benchmark (27/11/2026), reportée dans
# eval/benchmark_outils.csv à chaque exécution
DECISIONS = {
    "Tesseract": ("Écarté", "Le plus rapide et le plus léger, mais qualité la plus faible et erreurs sur des "
                            "valeurs techniques (« 1,9 mm/s » lu « 19 mms ») ; nécessite un programme système "
                            "en plus de pip"),
    "docTR": ("Écarté", "Bonne qualité mais inférieure à RapidOCR, 2 fois plus lent et 2 fois plus gourmand "
                        "en mémoire ; confusions v1/vl dans les références"),
    "RapidOCR": ("Retenu", "Meilleure qualité sur tous les critères (dont 33/34 valeurs critiques) ; "
                           "installation par pip uniquement ; temps et mémoire acceptables pour 7 pages "
                           "traitées une seule fois à l'ingestion"),
}
VERSIONS = {
    "Tesseract": "Tesseract 5.4.0 + pytesseract 0.3.13, modèle fra (tessdata 4.1.0)",
    "docTR": "python-doctr 1.1.0, db_resnet50 + crnn_vgg16_bn",
    "RapidOCR": "rapidocr 3.10.0, det PP-OCRv6 small + rec latin PP-OCRv5 mobile (ONNX Runtime)",
}


# =============================================================================
# 1. Données : pages scannées et texte de référence
# =============================================================================
def pages_scannees() -> list[dict]:
    """Renvoie, pour chaque page scannée, l'image intégrée (octets) et le texte de référence."""
    import pymupdf

    from src.ingestion.inventaire import charger_inventaire

    from src.ingestion.ocr import image_corps_de_page, zone_corps_de_page

    pages = []
    for doc in charger_inventaire(RACINE / "corpus" / "inventaire.csv"):
        if doc.format != "pdf_scanne":
            continue
        scan = pymupdf.open(RACINE / "corpus" / doc.fichier)
        propre = pymupdf.open(DOSSIER_REFERENCE_PDF / f"{doc.document_id}.pdf")
        if len(scan) != len(propre):
            raise RuntimeError(f"{doc.document_id} : nombre de pages différent entre scan et référence")
        for i, page in enumerate(scan):
            pages.append({
                "document_id": doc.document_id,
                "page": i + 1,
                # Image intégrée au scan, recadrée sur le corps de page (sans en-tête ni pied
                # de page), exactement comme dans l'ingestion : on évalue le contenu utile.
                "image": image_corps_de_page(page),
                # Référence extraite sur la même zone ; sort=True : ordre de lecture
                # haut -> bas, gauche -> droite, comme un OCR
                "reference": propre[i].get_text("text", sort=True, clip=zone_corps_de_page(propre[i])),
            })
    return pages


# =============================================================================
# 2. Normalisation et métriques de qualité
# =============================================================================
def normaliser(texte: str) -> str:
    """Normalisation appliquée de la même façon à la référence et à la sortie OCR.
    On ne retire NI la casse NI les accents : en français, « a » et « à » ne sont pas
    équivalents, et un OCR qui perd les accents doit être pénalisé."""
    texte = unicodedata.normalize("NFC", texte)
    # Variantes typographiques sans valeur pour la recherche
    for avant, apres in {"’": "'", "‘": "'", "«": '"', "»": '"', "–": "-", "—": "-",
                         " ": " ", " ": " ", "ﬁ": "fi", "ﬂ": "fl",
                         "∆": "Δ"}.items():    # U+2206 (incrément) et U+0394 (delta) : même signe
        texte = texte.replace(avant, apres)
    # Écritures équivalentes du newton-mètre : « 25 N-m », « 25 Nm », « 25 N.m » -> « 25 N·m ».
    # Sans cela, une valeur de couple correctement lue serait comptée comme manquée.
    texte = re.sub(r"(\d)\s*N\s*[·.\-]?\s*m\b", r"\1 N·m", texte)
    return re.sub(r"\s+", " ", texte).strip()


# Valeurs critiques pour la maintenance : une erreur sur ces chaînes change le sens
# (code d'alarme, couple de serrage, quantité d'huile, référence de procédure…)
RE_VALEUR_CRITIQUE = re.compile(
    r"\b[A-Z]{1,4}-[A-Z0-9-]*\d[A-Z0-9-]*\b"            # références : PROC-VID-PC80, POMPE-A-01
    r"|\b[A-Z]\d{2}\b"                                  # codes d'alarme : A04, B06, C06
    r"|\d+(?:[.,]\d+)?\s?(?:N·m|Nm|bar|°C|mm/s|tr/min|kW|L|h|min|s|%|mm)(?![\w])"  # valeurs + unité
)


def valeurs_critiques(texte: str) -> list[str]:
    return [re.sub(r"\s", "", m.group(0)) for m in RE_VALEUR_CRITIQUE.finditer(normaliser(texte))]


def mesurer_qualite(reference: str, hypothese: str) -> dict:
    import jiwer

    ref, hyp = normaliser(reference), normaliser(hypothese)
    # Rappel des mots, indépendant de l'ordre : neutralise les différences d'ordre de lecture
    # dans les tableaux (ligne par ligne vs cellule par cellule), qui gonflent le WER.
    mots_ref = collections.Counter(ref.split())
    mots_hyp = collections.Counter(hyp.split())
    communs = sum((mots_ref & mots_hyp).values())
    # Valeurs critiques : présentes à l'identique dans la sortie (espaces ignorés)
    hyp_compacte = re.sub(r"\s", "", hyp)
    critiques = valeurs_critiques(reference)
    trouvees = [v for v in critiques if v in hyp_compacte]
    return {
        "cer": jiwer.cer(ref, hyp) if hyp else 1.0,
        "wer": jiwer.wer(ref, hyp) if hyp else 1.0,
        "rappel_mots": communs / max(1, sum(mots_ref.values())),
        "valeurs_critiques": len(critiques),
        "valeurs_trouvees": len(trouvees),
        "valeurs_manquees": " ; ".join(v for v in critiques if v not in trouvees),
    }


# =============================================================================
# 3. Mesure de la mémoire (processus + sous-processus)
# =============================================================================
class PicMemoire:
    """Échantillonne toutes les 20 ms la RAM (RSS) du processus courant et de ses
    sous-processus, et garde le maximum. Nécessaire pour Tesseract, qui s'exécute
    dans tesseract.exe : la mémoire du seul processus Python le sous-estimerait."""

    def __init__(self):
        import psutil
        self._proc = psutil.Process()
        self.pic = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._boucle, daemon=True)

    def _rss_total(self) -> int:
        total = self._proc.memory_info().rss
        for enfant in self._proc.children(recursive=True):
            try:
                total += enfant.memory_info().rss
            except Exception:       # sous-processus terminé entre-temps
                pass
        return total

    def _boucle(self):
        while not self._stop.is_set():
            self.pic = max(self.pic, self._rss_total())
            time.sleep(0.02)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()


# =============================================================================
# 4. Les trois outils : chargement du modèle + fonction image -> texte
# =============================================================================
def charger_outil(nom: str):
    """Renvoie une fonction ocr(image_bytes) -> str, modèle déjà chargé."""
    if nom == "Tesseract":
        import io

        import pytesseract
        from PIL import Image

        from src.ingestion.ocr import configurer_tesseract
        configurer_tesseract()
        # --oem 1 : moteur LSTM seul ; --psm 3 : segmentation automatique de la page
        return lambda image: pytesseract.image_to_string(
            Image.open(io.BytesIO(image)), lang="fra", config="--oem 1 --psm 3")

    if nom == "docTR":
        from doctr.io import DocumentFile
        from doctr.models import ocr_predictor

        # Architectures par défaut de docTR ; vocabulaire « french » (accents inclus)
        modele = ocr_predictor(det_arch="db_resnet50", reco_arch="crnn_vgg16_bn", pretrained=True)
        return lambda image: modele(DocumentFile.from_images([image])).render()

    if nom == "RapidOCR":
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        # Reconnaissance : modèle « latin » (accents français), qui n'existe qu'en PP-OCRv5
        # « mobile » (la configuration par défaut de RapidOCR 3.10 est PP-OCRv6 « small »,
        # chinois/anglais). La détection garde le modèle par défaut, indépendant de la langue.
        moteur = RapidOCR(params={"Rec.lang_type": LangRec.LATIN, "Rec.ocr_version": OCRVersion.PPOCRV5,
                                  "Rec.model_type": ModelType.MOBILE})

        def ocr(image):
            resultat = moteur(image)
            return "\n".join(resultat.txts or [])   # une ligne détectée par ligne de texte
        return ocr

    raise ValueError(nom)


def executer_un_outil(nom: str) -> dict:
    """Exécuté dans un processus dédié : charge le modèle, traite les 7 pages, écrit les textes."""
    pages = pages_scannees()
    with PicMemoire() as memoire:
        t0 = time.perf_counter()
        ocr = charger_outil(nom)
        duree_chargement = time.perf_counter() - t0
        resultats = []
        for p in pages:
            t1 = time.perf_counter()
            texte = ocr(p["image"])
            duree = time.perf_counter() - t1
            sortie = DOSSIER_SORTIE / nom / f"{p['document_id']}_p{p['page']}.txt"
            sortie.parent.mkdir(parents=True, exist_ok=True)
            sortie.write_text(texte, encoding="utf-8")
            resultats.append({"document_id": p["document_id"], "page": p["page"], "duree_s": duree, "texte": texte})
    return {"outil": nom, "chargement_s": duree_chargement, "pic_memoire_mo": memoire.pic / 2**20, "pages": resultats}


# =============================================================================
# 5. Orchestration et rapports
# =============================================================================
def lancer_benchmark() -> None:
    pages = pages_scannees()
    print(f"{len(pages)} pages scannées : {sorted({p['document_id'] for p in pages})}")

    # Textes de référence, enregistrés pour pouvoir comparer à la main
    for p in pages:
        f = DOSSIER_SORTIE / "reference" / f"{p['document_id']}_p{p['page']}.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(p["reference"], encoding="utf-8")
    references = {(p["document_id"], p["page"]): p["reference"] for p in pages}

    # Préchauffage : le premier chargement télécharge les modèles (docTR, RapidOCR).
    # On le fait une fois à part pour que le temps de téléchargement ne compte pas.
    print("Préchauffage (téléchargement éventuel des modèles)…")
    for nom in OUTILS:
        subprocess.run([sys.executable, __file__, "--prechauffer", nom], check=True)

    detail, synthese = [], []
    for nom in OUTILS:
        print(f"→ {nom}…", flush=True)
        sortie = subprocess.run([sys.executable, __file__, "--outil", nom],
                                check=True, capture_output=True, text=True, encoding="utf-8")
        res = json.loads(sortie.stdout.strip().splitlines()[-1])
        cumul = collections.Counter()
        for p in res["pages"]:
            q = mesurer_qualite(references[(p["document_id"], p["page"])], p["texte"])
            detail.append({"outil": nom, "document_id": p["document_id"], "page": p["page"],
                           "cer": round(q["cer"], 4), "wer": round(q["wer"], 4),
                           "rappel_mots": round(q["rappel_mots"], 4),
                           "valeurs_trouvees": f"{q['valeurs_trouvees']}/{q['valeurs_critiques']}",
                           "valeurs_manquees": q["valeurs_manquees"], "duree_s": round(p["duree_s"], 2)})
            # Moyennes pondérées par la longueur des pages (une page courte ne pèse pas autant)
            n = len(normaliser(references[(p["document_id"], p["page"])]))
            cumul.update(car=n, cer=q["cer"] * n, wer=q["wer"] * n, rappel=q["rappel_mots"] * n,
                         vc=q["valeurs_critiques"], vt=q["valeurs_trouvees"], duree=p["duree_s"])
        resume = {
            "outil": nom,
            "cer": cumul["cer"] / cumul["car"], "wer": cumul["wer"] / cumul["car"],
            "rappel_mots": cumul["rappel"] / cumul["car"],
            "valeurs": f"{cumul['vt']}/{cumul['vc']}",
            "duree_pages_s": cumul["duree"], "chargement_s": res["chargement_s"],
            "pic_memoire_mo": res["pic_memoire_mo"],
        }
        synthese.append(resume)
        print(f"   CER={resume['cer']:.1%}  WER={resume['wer']:.1%}  rappel mots={resume['rappel_mots']:.1%}  "
              f"valeurs critiques={resume['valeurs']}  pages={resume['duree_pages_s']:.1f} s  "
              f"chargement={resume['chargement_s']:.1f} s  RAM={resume['pic_memoire_mo']:.0f} Mo")

    # Détail par page
    with open(DOSSIER_SORTIE / "resultats_ocr_par_page.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0].keys()))
        w.writeheader(); w.writerows(detail)

    # Synthèse au format des consignes, avec la décision de l'équipe (dictionnaire DECISIONS)
    ecrire_benchmark_outils(synthese, len(pages))
    print(f"Résultats : {DOSSIER_SORTIE / 'resultats_ocr_par_page.csv'} et eval/benchmark_outils.csv")


def ecrire_benchmark_outils(synthese: list[dict], nb_pages: int) -> None:
    """Met à jour les lignes « OCR » de eval/benchmark_outils.csv sans toucher aux autres
    composants (l'encodeur texte-image y sera ajouté à l'étape d'indexation)."""
    chemin = RACINE / "eval" / "benchmark_outils.csv"
    entetes = ["composant", "option", "version", "qualite", "temps", "memoire", "licence", "decision", "commentaire"]
    lignes = []
    if chemin.exists() and chemin.stat().st_size > 0:
        with open(chemin, encoding="utf-8") as f:
            lignes = [l for l in csv.DictReader(f) if l["composant"] != "OCR"]
    for s in synthese:
        lignes.append({
            "composant": "OCR",
            "option": s["outil"],
            "version": VERSIONS[s["outil"]],
            "qualite": (f"CER {s['cer']:.1%} ; WER {s['wer']:.1%} ; rappel des mots {s['rappel_mots']:.1%} ; "
                        f"valeurs critiques {s['valeurs']} (3 scans, {nb_pages} pages)"),
            "temps": f"{s['duree_pages_s']:.1f} s pour {nb_pages} pages + {s['chargement_s']:.1f} s de chargement",
            "memoire": f"{s['pic_memoire_mo']:.0f} Mo (pic)",
            "licence": LICENCES[s["outil"]],
            "decision": DECISIONS.get(s["outil"], ("à valider", ""))[0],
            "commentaire": DECISIONS.get(s["outil"], ("à valider", ""))[1],
        })
    with open(chemin, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=entetes)
        w.writeheader(); w.writerows(lignes)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--outil", choices=OUTILS, help="(interne) exécute un seul outil et affiche le résultat en JSON")
    p.add_argument("--prechauffer", choices=OUTILS, help="(interne) charge le modèle une fois (téléchargement)")
    args = p.parse_args()
    if args.prechauffer:
        charger_outil(args.prechauffer)
    elif args.outil:
        print(json.dumps(executer_un_outil(args.outil), ensure_ascii=False))
    else:
        lancer_benchmark()
    return 0


if __name__ == "__main__":
    sys.exit(main())
