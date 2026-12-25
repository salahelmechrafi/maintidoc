"""État partagé du graphe. Uniquement des types simples : il est enregistré par le checkpointer
pendant l'attente de l'approbation. Il ne contient ni secret, ni droits accordés."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict


class Source(TypedDict):
    element_id: str
    document_id: str
    version: str
    page: int | None
    type_element: str
    label: str | None
    texte: str
    image_key: str | None
    page_key: str | None
    remplacee: bool            # une version plus récente du même document existe
    suspect: bool              # passage retiré : il contient des instructions


class AppelOutil(TypedDict):
    outil: str
    equipment_id: str
    resultat: str              # ok | acces_refuse | indisponible | ...


class Etape(TypedDict):
    """Trace technique d'une étape, sans contenu."""
    nom: str
    debut_ns: int
    fin_ns: int
    erreur: str | None


class Etat(TypedDict, total=False):
    # demande
    demande_id: str
    utilisateur: str
    question: str
    photo: bytes | None
    # analyse
    plan: dict
    analyse_photo: dict | None
    texte_photo: str
    equipement_id: str | None
    equipements_possibles: list[str]
    # données retrouvées
    sources: list[Source]
    historique: list[dict]
    tickets_ouverts: list[dict]
    # résultat
    reponse: dict
    ticket: dict | None        # {"etat": "cree" | "refuse" | "echec", "ticket_id": ...}
    decision: Literal["approuver", "refuser", "modifier"] | None
    approval_token: str | None # effacé dès l'appel à create_ticket
    termine: bool              # réponse définitive : aller directement à la fin
    erreur: str | None
    # suivi
    budget: dict
    outils: Annotated[list[AppelOutil], operator.add]
    avertissements: Annotated[list[str], operator.add]
    alertes: Annotated[list[str], operator.add]     # éléments où une injection a été détectée
    etapes: Annotated[list[Etape], operator.add]
