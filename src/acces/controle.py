"""Contrôle d'accès de MaintiDoc (partie 2.4).

Deux points de contrôle, indépendants :

1. AVANT la recherche : filtre_qdrant() construit un filtre sur la charge utile
   « groupes_acces », passé à Qdrant avec chaque requête vectorielle. Qdrant n'explore
   alors que les points autorisés (recherche filtrée dans le graphe HNSW, grâce à
   l'index de charge utile créé dans src/indexation/index_qdrant.py). Un document
   interdit n'est donc jamais candidat : il ne peut pas apparaître, même si la question
   le cible directement, et il ne « prend » pas de place dans le top 5.

2. À l'OUVERTURE d'un fichier (page, figure, photo, PDF) : verifier_acces_fichier()
   retrouve dans PostgreSQL les groupes de l'élément ou du document qui porte ce
   fichier et refuse si l'utilisateur n'en fait pas partie. Un lien deviné ou recopié
   ne contourne donc pas le filtre de la recherche.

Principe de refus par défaut : utilisateur inconnu, fichier inconnu ou groupes vides
-> accès refusé.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from qdrant_client import models

from src.config import RACINE

FICHIER_UTILISATEURS = RACINE / "config" / "utilisateurs.yaml"


class AccesRefuse(Exception):
    """Levée quand un utilisateur n'a pas le droit de voir ou d'ouvrir une ressource."""


@dataclass(frozen=True)
class Utilisateur:
    id: str
    nom: str
    groupes: tuple[str, ...]


@lru_cache(maxsize=1)
def _charger(chemin: Path = FICHIER_UTILISATEURS) -> dict[str, Utilisateur]:
    donnees = yaml.safe_load(chemin.read_text(encoding="utf-8"))
    utilisateurs = {}
    for u in donnees["utilisateurs"]:
        if not u.get("groupes"):
            raise ValueError(f"utilisateur {u['id']} sans groupe dans {chemin.name}")
        utilisateurs[u["id"]] = Utilisateur(u["id"], u["nom"], tuple(u["groupes"]))
    return utilisateurs


def lister_utilisateurs() -> list[Utilisateur]:
    return list(_charger().values())


def utilisateur(identifiant: str) -> Utilisateur:
    """Utilisateur connu de la configuration, sinon AccesRefuse (refus par défaut)."""
    try:
        return _charger()[identifiant]
    except KeyError:
        raise AccesRefuse(f"utilisateur inconnu : {identifiant!r}") from None


def filtre_qdrant(u: Utilisateur) -> models.Filter:
    """Filtre appliqué PENDANT la recherche : au moins un groupe en commun entre
    l'utilisateur et l'élément (« groupes_acces » est une liste dans la charge utile)."""
    return models.Filter(must=[
        models.FieldCondition(key="groupes_acces", match=models.MatchAny(any=list(u.groupes)))
    ])


def peut_voir(u: Utilisateur, groupes_acces: list[str] | None) -> bool:
    return bool(groupes_acces) and bool(set(u.groupes) & set(groupes_acces))


def verifier_acces_fichier(conn, u: Utilisateur, cle: str) -> None:
    """Vérifie qu'un fichier MinIO (page, figure, photo ou PDF) peut être ouvert par u.

    Les groupes viennent de PostgreSQL : de l'élément qui référence ce fichier
    (image_key ou page_key), ou du document pour un PDF d'origine (pdf_key).
    Lève AccesRefuse sinon, y compris si la clé n'est connue d'aucun élément.
    """
    ligne = conn.execute(
        "SELECT groupes_acces FROM elements WHERE image_key = %s OR page_key = %s LIMIT 1", (cle, cle)).fetchone()
    if ligne is None:
        ligne = conn.execute("SELECT groupes_acces FROM documents WHERE pdf_key = %s", (cle,)).fetchone()
    if ligne is None:
        raise AccesRefuse(f"fichier inconnu : {cle}")
    if not peut_voir(u, ligne[0]):
        raise AccesRefuse(f"{u.id} n'a pas accès à {cle}")
