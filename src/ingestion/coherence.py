"""Contrôle de cohérence entre l'inventaire (livrable 1) et ce que l'ingestion a produit.

Pour chaque document de l'inventaire, on compare :
  1. le nombre de pages déclaré (colonne nb_pages) et le nombre de pages réellement ingérées ;
  2. les figures et tableaux déclarés (colonne elements_visuels, ex. « fig 6.1 p.6 ;
     tableau 6.1 p.6 ») et les éléments détectés avec leur légende dans PostgreSQL ;
  3. les groupes d'accès recopiés dans chaque élément et ceux de l'inventaire
     (un écart ici serait une faille de contrôle d'accès) ;
  4. la présence dans MinIO de chaque fichier référencé (image de figure, page, photo).

Le résultat est écrit dans data/rapport_coherence.csv : une ligne par document,
avec un statut OK / ECART / ERREUR. Ce contrôle répond au critère de la grille
« métadonnées complètes et cohérentes avec l'inventaire ».
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

import psycopg
from minio import Minio
from psycopg.rows import dict_row

from src import config

from .inventaire import Document

# « fig 6.1 p.6 » ou « tableau 3.1 p.3 » dans la colonne elements_visuels de l'inventaire
RE_VISUEL_INVENTAIRE = re.compile(r"^(fig|tableau)\s+(\d+(?:\.\d+)*)\s+p\.(\d+)$", re.IGNORECASE)


def _visuels_inventaire(doc: Document) -> set[tuple[str, str, int]]:
    """Ensemble {(type, numéro, page)} déclaré dans l'inventaire, ex. ('figure', '6.1', 6)."""
    attendus = set()
    for v in doc.elements_visuels:
        m = RE_VISUEL_INVENTAIRE.match(v)
        if m:   # les photos ont une description libre (« voyant orange allumé… ») : ignorée
            type_el = "figure" if m.group(1).lower() == "fig" else "tableau"
            attendus.add((type_el, m.group(2), int(m.group(3))))
    return attendus


def _format_visuels(ensemble) -> str:
    """('figure', '6.1', 6) -> 'fig 6.1 p.6', dans le format de l'inventaire."""
    abrev = {"figure": "fig", "tableau": "tableau"}
    return " ; ".join(f"{abrev[t]} {n} p.{p}" for t, n, p in sorted(ensemble, key=lambda x: (x[2], x[0], x[1])))


def verifier(conn: psycopg.Connection, minio: Minio, documents: list[Document]) -> list[dict]:
    # Liste des fichiers présents dans MinIO (une seule requête pour tout le bucket)
    cles_minio = {o.object_name for o in minio.list_objects(config.MINIO_BUCKET, recursive=True)}

    lignes = []
    for doc in documents:
        elements = conn.cursor(row_factory=dict_row).execute(
            "SELECT * FROM elements WHERE document_id = %s", (doc.document_id,)).fetchall()
        remarques, erreurs = [], []

        # --- 1. Pages ---
        pages_detectees = sum(1 for e in elements if e["type_element"] == "page")
        if doc.format == "image":
            pages_detectees = None       # une photo n'a pas de pages
        elif doc.nb_pages != pages_detectees:
            remarques.append(f"pages : inventaire={doc.nb_pages}, détectées={pages_detectees}")

        # --- 2. Figures et tableaux ---
        attendus = _visuels_inventaire(doc)
        detectes = {(e["type_element"], e["label"].split()[-1], e["page"])
                    for e in elements if e["type_element"] in ("figure", "tableau") and e["label"]}
        sans_legende = [e["element_id"] for e in elements
                        if e["type_element"] in ("figure", "tableau") and not e["label"]]
        manquants, en_plus = attendus - detectes, detectes - attendus
        if manquants:
            remarques.append(f"absents de l'ingestion : {_format_visuels(manquants)}")
        if en_plus:
            remarques.append(f"absents de l'inventaire : {_format_visuels(en_plus)}")
        if sans_legende:
            remarques.append(f"détectés sans légende : {', '.join(sans_legende)}")

        # --- 3. Groupes d'accès (doivent être strictement ceux de l'inventaire) ---
        mauvais_groupes = [e["element_id"] for e in elements if sorted(e["groupes_acces"]) != sorted(doc.groupes_acces)]
        if mauvais_groupes:
            erreurs.append(f"groupes d'accès différents de l'inventaire : {mauvais_groupes}")

        # --- 4. Fichiers MinIO référencés ---
        cles = {e[c] for e in elements for c in ("image_key", "page_key") if e[c]}
        absentes = sorted(cles - cles_minio)
        if absentes:
            erreurs.append(f"fichiers absents de MinIO : {absentes}")

        if not elements:
            erreurs.append("aucun élément ingéré")
        if doc.format == "pdf_scanne" and not any(e["type_element"] == "texte" for e in elements):
            remarques.append("scan : pas encore de texte (OCR à l'étape 5)")

        lignes.append({
            "document_id": doc.document_id,
            "format": doc.format,
            "pages_inventaire": doc.nb_pages if doc.format != "image" else "",
            "pages_detectees": "" if pages_detectees is None else pages_detectees,
            "visuels_inventaire": len(attendus),
            "visuels_detectes": len(detectes),
            "nb_elements": len(elements),
            "statut": "ERREUR" if erreurs else ("ECART" if remarques else "OK"),
            "remarques": " | ".join(erreurs + remarques),
        })
    return lignes


def ecrire_csv(lignes: list[dict], chemin: Path) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with open(chemin, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(lignes[0].keys()))
        w.writeheader()
        w.writerows(lignes)
