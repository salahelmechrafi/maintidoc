"""Chargement de inventaire.csv : source unique des métadonnées des documents."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

COLONNES_REQUISES = [
    "document_id", "fichier", "titre", "famille_equipement", "equipement_id",
    "type_document", "version", "nb_pages", "langue", "format",
    "elements_visuels", "groupe_acces", "usage_test", "remarques",
]


def liste(valeur) -> list[str]:
    """'a ; b ; c' -> ['a', 'b', 'c'] (cellule vide -> [])."""
    if valeur is None or (isinstance(valeur, float) and pd.isna(valeur)):
        return []
    return [x.strip() for x in str(valeur).split(";") if x.strip()]


@dataclass
class Document:
    document_id: str
    fichier: str            # chemin relatif au dossier du corpus
    titre: str
    famille: str
    equipement_ids: list[str]
    type_document: str
    version: str
    nb_pages: int | None
    langue: str
    format: str             # pdf_texte | pdf_scanne | image
    elements_visuels: list[str]
    groupes_acces: list[str]
    usage_test: str
    remarques: str

    def metadonnees(self) -> dict:
        """Métadonnées recopiées dans chaque élément (charge utile Qdrant)."""
        return {
            "document_id": self.document_id,
            "titre_document": self.titre,
            "type_document": self.type_document,
            "version": self.version,
            "langue": self.langue,
            "famille": self.famille,
            "equipement_id": self.equipement_ids,
            "groupes_acces": self.groupes_acces,
            "usage_test": self.usage_test,
        }


def charger_inventaire(chemin: Path) -> list[Document]:
    df = pd.read_csv(chemin, dtype=str, keep_default_na=False)
    manquantes = [c for c in COLONNES_REQUISES if c not in df.columns]
    if manquantes:
        raise ValueError(f"colonnes absentes de {chemin.name} : {manquantes}")
    if df["document_id"].duplicated().any():
        raise ValueError(f"document_id en double : {df.loc[df.document_id.duplicated(), 'document_id'].tolist()}")

    documents = []
    for r in df.itertuples(index=False):
        groupes = liste(r.groupe_acces)
        if not groupes:
            # sans groupe, le document serait invisible ou, pire, visible de tous : on refuse
            raise ValueError(f"{r.document_id} : groupe_acces vide dans l'inventaire")
        documents.append(Document(
            document_id=r.document_id.strip(),
            fichier=r.fichier.strip(),
            titre=r.titre.strip(),
            famille=r.famille_equipement.strip(),
            equipement_ids=liste(r.equipement_id),
            type_document=r.type_document.strip(),
            version=r.version.strip(),
            nb_pages=int(r.nb_pages) if r.nb_pages.strip().isdigit() else None,
            langue=r.langue.strip(),
            format=r.format.strip(),
            elements_visuels=liste(r.elements_visuels),
            groupes_acces=groupes,
            usage_test=r.usage_test.strip(),
            remarques=r.remarques.strip(),
        ))
    return documents
