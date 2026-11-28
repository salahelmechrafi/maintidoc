"""Ingestion et indexation du corpus MaintiDoc : un seul script relance toute la chaîne.

    python scripts/ingest.py --corpus corpus/                  # ingestion + indexation complètes
    python scripts/ingest.py --corpus corpus/ --reset          # vide tout avant de relancer
    python scripts/ingest.py --corpus corpus/ --docs manuel_pompe_a,codes_alarme_pompe_b
    python scripts/ingest.py --corpus corpus/ --sans-index     # ingestion seule
    python scripts/ingest.py --index-seul                      # réindexation seule (base déjà remplie)
    python scripts/ingest.py --corpus corpus/ --sans-stockage  # extraction seule (data/elements.jsonl)

Étapes :
  1. ingestion : inventaire.csv -> extraction PyMuPDF (texte, tableaux, figures, pages)
     et OCR RapidOCR des scans -> découpage -> PostgreSQL (métadonnées) + MinIO (fichiers)
     + data/elements.jsonl + contrôle de cohérence avec l'inventaire ;
  2. indexation : index textuel BGE-M3 et index visuel OpenCLIP XLM-R dans Qdrant, à partir
     de TOUS les éléments présents dans PostgreSQL (même après --docs).
"""
from __future__ import annotations

import argparse
import collections
import gc
import json
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from src import config  # noqa: E402
from src.ingestion.decoupage import traiter_document  # noqa: E402
from src.ingestion.inventaire import charger_inventaire  # noqa: E402
from src.ingestion.ocr import ocr_lignes_rapidocr  # noqa: E402


def ingerer(args, conn, minio) -> None:
    """Étape 1 : ingestion des documents de l'inventaire (ou de ceux de --docs)."""
    from src.ingestion import stockage

    documents = charger_inventaire(args.corpus / "inventaire.csv")
    if args.docs:
        demandes = [d.strip() for d in args.docs.split(",") if d.strip()]
        inconnus = set(demandes) - {d.document_id for d in documents}
        if inconnus:
            raise SystemExit(f"document_id inconnus dans l'inventaire : {sorted(inconnus)}")
        documents = [d for d in documents if d.document_id in demandes]
    print(f"Inventaire : {len(documents)} document(s) à traiter depuis {args.corpus}")

    if conn is not None:
        if args.reset:
            print("--reset : suppression des tables et des fichiers générés")
            stockage.tout_effacer(conn, minio)
        stockage.initialiser_schema(conn)

    resultats = []
    total = collections.Counter()
    for doc in documents:
        # OCR des scans : RapidOCR, retenu au benchmark (étape 5). Le modèle n'est chargé
        # qu'au premier document scanné rencontré.
        res = traiter_document(doc, args.corpus, ocr=ocr_lignes_rapidocr)
        resultats.append(res)
        if conn is not None:
            stockage.enregistrer(conn, minio, res)
        compte = collections.Counter(e["type_element"] for e in res.elements)
        total.update(compte)
        detail = ", ".join(f"{k}={v}" for k, v in sorted(compte.items()))
        print(f"  {doc.document_id:36} {doc.format:10} {detail}")
        for a in res.avertissements:
            print(f"      ! {a}")
    print(f"Traités : {sum(total.values())} éléments ({', '.join(f'{k}={v}' for k, v in sorted(total.items()))})")

    if conn is None:
        # Mode --sans-stockage : seuls les éléments de ce lancement sont écrits
        n = stockage.ecrire_jsonl(args.sortie, resultats)
        print(f"Fichier local : {args.sortie} ({n} éléments)")
        return

    # Export complet depuis PostgreSQL (tous les documents déjà ingérés)
    n = stockage.exporter_jsonl(conn, args.sortie)
    print(f"Fichier local : {args.sortie} ({n} éléments dans la base)")

    # Contrôle de cohérence avec l'inventaire, sur tous les documents déjà ingérés
    from src.ingestion import coherence
    tous = charger_inventaire(args.corpus / "inventaire.csv")
    deja_ingeres = {r[0] for r in conn.execute("SELECT document_id FROM documents")}
    lignes = coherence.verifier(conn, minio, [d for d in tous if d.document_id in deja_ingeres])
    chemin_rapport = config.DOSSIER_DATA / "rapport_coherence.csv"
    coherence.ecrire_csv(lignes, chemin_rapport)
    statuts = collections.Counter(l["statut"] for l in lignes)
    print(f"Cohérence avec l'inventaire : {dict(statuts)} -> {chemin_rapport}")
    for l in lignes:
        if l["statut"] != "OK":
            print(f"  [{l['statut']}] {l['document_id']} : {l['remarques']}")


def indexer(conn, minio) -> None:
    """Étape 2 : (re)construction des deux index Qdrant à partir de PostgreSQL et MinIO."""
    import psutil

    from src.indexation import encodeur_texte, index_qdrant

    qdrant = index_qdrant.client()
    print("Indexation textuelle (BGE-M3)…", flush=True)
    info_texte = index_qdrant.indexer_texte(conn, qdrant)
    print(f"  {info_texte['points']} points dans {info_texte['collection']} : chargement "
          f"{info_texte['chargement_s']} s, encodage {info_texte['encodage_s']} s")

    # RAM limitée (8 Go) : on libère BGE-M3 (environ 2,3 Go) avant de charger l'encodeur image
    encodeur_texte.charger.cache_clear()
    gc.collect()

    print("Indexation visuelle (OpenCLIP XLM-R)…", flush=True)
    info_images = index_qdrant.indexer_images(conn, minio, qdrant)
    rss = psutil.Process().memory_info().rss / 2**20
    print(f"  {info_images['points']} points dans {info_images['collection']} : chargement "
          f"{info_images['chargement_s']} s, encodage {info_images['encodage_s']} s (RAM du processus : {rss:.0f} Mo)")

    # Trace des modèles et des temps d'indexation (repris dans le README)
    trace = {"date": time.strftime("%Y-%m-%d %H:%M"), "texte": info_texte, "images": info_images}
    (config.DOSSIER_DATA / "index_info.json").write_text(json.dumps(trace, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Ingestion et indexation du corpus MaintiDoc")
    p.add_argument("--corpus", type=Path, default=RACINE / "corpus", help="dossier contenant inventaire.csv")
    p.add_argument("--docs", help="liste de document_id séparés par des virgules (défaut : tous)")
    p.add_argument("--reset", action="store_true", help="vide PostgreSQL et MinIO avant l'ingestion")
    p.add_argument("--sans-stockage", action="store_true", help="extraction seule : ni base, ni fichiers, ni index")
    p.add_argument("--sans-index", action="store_true", help="ingestion sans (re)construire les index Qdrant")
    p.add_argument("--index-seul", action="store_true", help="reconstruit seulement les index Qdrant")
    p.add_argument("--sortie", type=Path, default=config.DOSSIER_DATA / "elements.jsonl")
    args = p.parse_args()

    debut = time.perf_counter()
    conn = minio = None
    if not args.sans_stockage:
        from src.ingestion import stockage
        conn, minio = stockage.connexion_postgres(), stockage.client_minio()

    if not args.index_seul:
        ingerer(args, conn, minio)
    if conn is not None and not args.sans_index:
        indexer(conn, minio)
    if conn is not None:
        conn.close()
    print(f"Durée totale : {time.perf_counter() - debut:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
