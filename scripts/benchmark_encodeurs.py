"""Benchmark de 3 encodeurs texte-image multilingues pour l'index visuel de MaintiDoc.

    python scripts/benchmark_encodeurs.py                    # lance tout le benchmark
    python scripts/benchmark_encodeurs.py --modele SigLIP2   # (interne) un seul modèle

Question posée : quel encodeur permet le mieux à une question EN FRANÇAIS (ou à une
photo prise sur le terrain) de retrouver la bonne figure du corpus ?

Modèles comparés (révisions Hugging Face figées pour la reproductibilité) :
  - CLIP-multilingue : sentence-transformers/clip-ViT-B-32-multilingual-v1 (texte, 50+
    langues, distillé) + clip-ViT-B-32 (image) ;
  - SigLIP2 : google/siglip2-base-patch16-256 (texte multilingue, 2025) ;
  - XLM-R-CLIP : OpenCLIP xlm-roberta-base-ViT-B-32 entraîné sur LAION-5B.

Index de test : les 30 images de l'index visuel (24 figures et 6 photos), lues dans MinIO
et encodées À PARTIR DE L'IMAGE SEULE (sans légende) : on mesure la compréhension visuelle.

Requêtes : eval/benchmark_encodeurs_requetes.csv, validé par l'équipe ; il est DISTINCT
du jeu de 20 questions de l'évaluation (partie 2.5), pour ne pas régler le système sur ses
propres questions de test.
  - 20 requêtes texte en français (description de ce qu'on voit, pas la légende) ;
  - 4 requêtes photo (photo de terrain -> figure) ; la photo requête est exclue des résultats.
Une requête est réussie si L'UN des éléments attendus apparaît (plusieurs figures du
corpus sont des doublons visuels, ex. le circuit air/huile présent dans 3 documents).

Critères (consignes) : qualité (Recall@5, MRR@10), temps (chargement, encodage des 30
images, encodage des requêtes), mémoire (pic de RAM) et licence. Chaque modèle tourne dans
un processus séparé, après un préchauffage qui télécharge les modèles (non chronométré).

Sorties :
  - eval/encodeurs/resultats_par_requete.csv : rang du premier bon résultat et top 5, par
    requête et par modèle (pour l'analyse des échecs) ;
  - eval/benchmark_outils.csv : lignes « Encodeur texte-image » au format des consignes.
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from src.mesures import PicMemoire, mettre_a_jour_benchmark  # noqa: E402

DOSSIER_IMAGES = RACINE / "data" / "bench_encodeurs"           # copie locale des images (ignorée par git)
FICHIER_REQUETES = RACINE / "eval" / "benchmark_encodeurs_requetes.csv"
DOSSIER_SORTIE = RACINE / "eval" / "encodeurs"

MODELES = {
    "CLIP-multilingue": {
        "texte": ("sentence-transformers/clip-ViT-B-32-multilingual-v1", "58edf8cada9e398793dca955574a48cbb7f18be2"),
        "image": ("sentence-transformers/clip-ViT-B-32", "327ab6726d33c0e22f920c83f2ff9e4bd38ca37f"),
        "version": "clip-ViT-B-32-multilingual-v1 (texte) + clip-ViT-B-32 (image), sentence-transformers 6.3.0",
        "licence": "Apache 2.0 (encodeur texte) ; MIT (CLIP image, OpenAI)",
    },
    "SigLIP2": {
        "modele": ("google/siglip2-base-patch16-256", "3f9f96cb90da5dbc758b01813f2f6f1aee24c1ab"),
        "version": "google/siglip2-base-patch16-256, transformers 5.22.2",
        "licence": "Apache 2.0",
    },
    "XLM-R-CLIP": {
        "modele": ("laion/CLIP-ViT-B-32-xlm-roberta-base-laion5B-s13B-b90k", "506d40eb551f4801a1c27fc20a31c7b8f590deda"),
        "version": "OpenCLIP xlm-roberta-base-ViT-B-32 (laion5b_s13b_b90k), open-clip-torch 4.2.2",
        "licence": "MIT",
    },
}

# Décision prise après lecture des résultats (28/11/2026). Critère principal : Recall@5
# (métrique des consignes), en particulier sur les requêtes difficiles (panneaux de
# commande très proches visuellement : risque majeur de confusion pompe / compresseur).
DECISIONS: dict[str, tuple[str, str]] = {
    "XLM-R-CLIP": ("Retenu", "Meilleur Recall@5 en texte FR -> image (15/20) et sur les requêtes difficiles "
                             "(60 %), licence MIT ; pic de RAM le plus élevé (pendant le chargement des poids) : "
                             "les modèles sont chargés l'un après l'autre à l'indexation"),
    "SigLIP2": ("Écarté", "Meilleur MRR@10 en texte (0,56) mais Recall@5 plus faible (12/20) et seulement 20 % "
                          "sur les panneaux ; encodage des images 3 à 5 fois plus lent"),
    "CLIP-multilingue": ("Écarté", "Le plus léger et 4/4 en photo -> figure, mais classement texte peu précis "
                                   "(MRR@10 0,35) et 40 % sur les panneaux"),
}


# =============================================================================
# 1. Chargement des encodeurs : chacun expose encoder_textes() et encoder_images(),
#    qui renvoient des vecteurs normalisés (le produit scalaire est alors le cosinus)
# =============================================================================
def _normaliser(x):
    import torch
    if not isinstance(x, torch.Tensor):        # transformers 5 peut renvoyer un objet de sortie
        x = x.pooler_output
    return torch.nn.functional.normalize(x, dim=-1).cpu().numpy()


def charger_encodeur(nom: str):
    import torch
    from PIL import Image  # noqa: F401  (les images arrivent déjà ouvertes)

    cfg = MODELES[nom]
    if nom == "CLIP-multilingue":
        from sentence_transformers import SentenceTransformer

        # Deux modèles alignés : l'encodeur texte multilingue a été distillé pour produire
        # les mêmes vecteurs que le texte anglais de CLIP ; les images passent par CLIP.
        texte = SentenceTransformer(cfg["texte"][0], revision=cfg["texte"][1], device="cpu")
        image = SentenceTransformer(cfg["image"][0], revision=cfg["image"][1], device="cpu")
        return (lambda xs: texte.encode(xs, normalize_embeddings=True),
                lambda ims: image.encode(ims, normalize_embeddings=True, batch_size=8))

    if nom == "SigLIP2":
        from transformers import AutoModel, AutoProcessor

        identifiant, revision = cfg["modele"]
        modele = AutoModel.from_pretrained(identifiant, revision=revision).eval()
        proc = AutoProcessor.from_pretrained(identifiant, revision=revision)

        def textes(xs):
            # SigLIP a été entraîné avec un remplissage fixe à 64 jetons : à respecter
            entree = proc(text=xs, padding="max_length", max_length=64, truncation=True, return_tensors="pt")
            with torch.no_grad():
                return _normaliser(modele.get_text_features(**entree))

        def images(ims):
            sorties = []
            for i in range(0, len(ims), 8):                       # lots de 8 : RAM limitée
                entree = proc(images=ims[i:i + 8], return_tensors="pt")
                with torch.no_grad():
                    sorties.append(_normaliser(modele.get_image_features(**entree)))
            import numpy as np
            return np.vstack(sorties)
        return textes, images

    if nom == "XLM-R-CLIP":
        import numpy as np
        import open_clip
        from huggingface_hub import hf_hub_download

        identifiant, revision = cfg["modele"]
        # Poids téléchargés à une révision figée, puis passés à OpenCLIP
        poids = hf_hub_download(identifiant, "open_clip_pytorch_model.bin", revision=revision)
        modele, _, pretraitement = open_clip.create_model_and_transforms("xlm-roberta-base-ViT-B-32", pretrained=poids)
        modele.eval()
        tokenizer = open_clip.get_tokenizer("xlm-roberta-base-ViT-B-32")

        def textes(xs):
            with torch.no_grad():
                return _normaliser(modele.encode_text(tokenizer(xs)))

        def images(ims):
            sorties = []
            for i in range(0, len(ims), 8):
                lot = torch.stack([pretraitement(im) for im in ims[i:i + 8]])
                with torch.no_grad():
                    sorties.append(_normaliser(modele.encode_image(lot)))
            return np.vstack(sorties)
        return textes, images

    raise ValueError(nom)


# =============================================================================
# 2. Données : images de l'index (depuis MinIO) et requêtes
# =============================================================================
def preparer_images() -> list[dict]:
    """Copie locale des 24 figures et 6 photos (une seule lecture de MinIO, puis chaque
    processus de modèle lit les mêmes fichiers)."""
    from src import config
    from src.ingestion import stockage

    conn, minio = stockage.connexion_postgres(), stockage.client_minio()
    lignes = conn.execute("SELECT element_id, image_key FROM elements "
                          "WHERE type_element IN ('figure', 'photo') ORDER BY element_id").fetchall()
    DOSSIER_IMAGES.mkdir(parents=True, exist_ok=True)
    images = []
    for element_id, cle in lignes:
        chemin = DOSSIER_IMAGES / f"{element_id}{Path(cle).suffix}"
        minio.fget_object(config.MINIO_BUCKET, cle, str(chemin))
        images.append({"element_id": element_id, "chemin": str(chemin)})
    (DOSSIER_IMAGES / "index.json").write_text(json.dumps(images, indent=1), encoding="utf-8")
    return images


def charger_requetes() -> list[dict]:
    with open(FICHIER_REQUETES, encoding="utf-8") as f:
        requetes = list(csv.DictReader(f))
    for r in requetes:
        r["attendus"] = [x.strip() for x in r["elements_attendus"].split(";") if x.strip()]
    return requetes


# =============================================================================
# 3. Exécution d'un modèle (processus dédié)
# =============================================================================
def executer_un_modele(nom: str) -> dict:
    import numpy as np
    from PIL import Image

    index = json.loads((DOSSIER_IMAGES / "index.json").read_text(encoding="utf-8"))
    requetes = charger_requetes()
    ids = [x["element_id"] for x in index]

    with PicMemoire() as memoire:
        t0 = time.perf_counter()
        encoder_textes, encoder_images = charger_encodeur(nom)
        t_chargement = time.perf_counter() - t0

        # Images du corpus en RGB (les scans et certaines photos sont en niveaux de gris)
        images = [Image.open(x["chemin"]).convert("RGB") for x in index]
        t1 = time.perf_counter()
        vecteurs_images = np.asarray(encoder_images(images))
        t_images = time.perf_counter() - t1

        t2 = time.perf_counter()
        textes = [r for r in requetes if r["type"] == "texte"]
        photos = [r for r in requetes if r["type"] == "photo"]
        vecteurs_textes = np.asarray(encoder_textes([r["requete"] for r in textes]))
        vecteurs_photos = np.asarray(encoder_images([Image.open(RACINE / r["photo"]).convert("RGB") for r in photos]))
        t_requetes = time.perf_counter() - t2

    classements = {}
    for r, v in list(zip(textes, vecteurs_textes)) + list(zip(photos, vecteurs_photos)):
        scores = vecteurs_images @ v                      # cosinus (vecteurs normalisés)
        ordre = [ids[i] for i in np.argsort(-scores)]
        if r["type"] == "photo":
            # La photo requête est elle-même dans l'index : on l'exclut des résultats
            soi_meme = f"{Path(r['photo']).stem}_photo"
            ordre = [e for e in ordre if e != soi_meme]
        classements[r["requete_id"]] = ordre[:10]
    return {"modele": nom, "chargement_s": t_chargement, "images_s": t_images, "requetes_s": t_requetes,
            "pic_memoire_mo": memoire.pic / 2**20, "classements": classements}


# =============================================================================
# 4. Métriques et rapports
# =============================================================================
def rang_premier_attendu(classement: list[str], attendus: list[str]) -> int | None:
    """Rang (1 = premier) du premier élément attendu dans les 10 premiers, sinon None."""
    for rang, element_id in enumerate(classement[:10], start=1):
        if element_id in attendus:
            return rang
    return None


def metriques(rangs: list[int | None]) -> tuple[float, float]:
    """Recall@5 : part des requêtes avec un bon élément dans le top 5.
    MRR@10 : moyenne de 1/rang du premier bon élément (0 s'il est absent du top 10)."""
    recall5 = sum(1 for r in rangs if r is not None and r <= 5) / len(rangs)
    mrr10 = sum(1 / r for r in rangs if r is not None) / len(rangs)
    return recall5, mrr10


def lancer_benchmark() -> None:
    images = preparer_images()
    requetes = charger_requetes()
    print(f"{len(images)} images dans l'index de test ; {len(requetes)} requêtes "
          f"({sum(r['type'] == 'texte' for r in requetes)} texte, {sum(r['type'] == 'photo' for r in requetes)} photo)")

    print("Préchauffage (téléchargement des modèles, non chronométré)…", flush=True)
    for nom in MODELES:
        subprocess.run([sys.executable, __file__, "--prechauffer", nom], check=True)

    detail, lignes_benchmark = [], []
    for nom in MODELES:
        print(f"→ {nom}…", flush=True)
        sortie = subprocess.run([sys.executable, __file__, "--modele", nom], check=True,
                                capture_output=True, text=True, encoding="utf-8")
        res = json.loads(sortie.stdout.strip().splitlines()[-1])

        rangs = {"texte": [], "photo": [], "difficile": []}
        for r in requetes:
            classement = res["classements"][r["requete_id"]]
            rang = rang_premier_attendu(classement, r["attendus"])
            rangs[r["type"]].append(rang)
            if r["difficulte"].startswith("difficile"):
                rangs["difficile"].append(rang)
            detail.append({"modele": nom, "requete_id": r["requete_id"], "type": r["type"],
                           "difficulte": r["difficulte"], "rang_premier_attendu": rang or "",
                           "top5": " ; ".join(classement[:5])})
        r5_t, mrr_t = metriques(rangs["texte"])
        r5_p, mrr_p = metriques(rangs["photo"])
        r5_a, mrr_a = metriques(rangs["texte"] + rangs["photo"])
        r5_d, _ = metriques(rangs["difficile"])
        n_t, n_p = len(rangs["texte"]), len(rangs["photo"])
        print(f"   texte : R@5={r5_t:.0%} MRR@10={mrr_t:.2f} | photo : R@5={r5_p:.0%} MRR@10={mrr_p:.2f} | "
              f"global : R@5={r5_a:.0%} MRR@10={mrr_a:.2f} | difficiles : R@5={r5_d:.0%} | "
              f"chargement {res['chargement_s']:.1f} s, 30 images {res['images_s']:.1f} s, "
              f"requêtes {res['requetes_s']:.1f} s, RAM {res['pic_memoire_mo']:.0f} Mo")
        decision = DECISIONS.get(nom, ("à valider", ""))
        lignes_benchmark.append({
            "option": nom, "version": MODELES[nom]["version"],
            "qualite": (f"texte FR -> image : {round(r5_t * n_t)}/{n_t} attendus dans le top 5 (R@5 {r5_t:.0%}, "
                        f"MRR@10 {mrr_t:.2f}) ; photo -> figure : {round(r5_p * n_p)}/{n_p} (MRR@10 {mrr_p:.2f}) ; "
                        f"requêtes difficiles R@5 {r5_d:.0%}"),
            "temps": (f"{res['images_s']:.1f} s pour les 30 images + {res['chargement_s']:.1f} s de chargement ; "
                      f"{res['requetes_s']:.1f} s pour 24 requêtes"),
            "memoire": f"{res['pic_memoire_mo']:.0f} Mo (pic)",
            "licence": MODELES[nom]["licence"],
            "decision": decision[0], "commentaire": decision[1],
        })

    DOSSIER_SORTIE.mkdir(parents=True, exist_ok=True)
    with open(DOSSIER_SORTIE / "resultats_par_requete.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0].keys()))
        w.writeheader(); w.writerows(detail)
    mettre_a_jour_benchmark(RACINE / "eval" / "benchmark_outils.csv", "Encodeur texte-image", lignes_benchmark)
    print("Résultats : eval/encodeurs/resultats_par_requete.csv et eval/benchmark_outils.csv")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--modele", choices=list(MODELES), help="(interne) exécute un seul modèle, résultat en JSON")
    p.add_argument("--prechauffer", choices=list(MODELES), help="(interne) télécharge et charge le modèle une fois")
    args = p.parse_args()
    if args.prechauffer:
        charger_encodeur(args.prechauffer)
    elif args.modele:
        print(json.dumps(executer_un_modele(args.modele), ensure_ascii=False))
    else:
        lancer_benchmark()
    return 0


if __name__ == "__main__":
    sys.exit(main())
