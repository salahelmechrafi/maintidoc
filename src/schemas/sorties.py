"""Schémas Pydantic des sorties structurées.

Les classes « Modele » décrivent ce que le modèle a le droit de produire. ReponseAgent est la
réponse finale : son statut et son action proposée sont fixés par le code, pas par le modèle.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Statut = Literal["answered", "needs_clarification", "abstained", "ticket_proposed"]


class Plan(BaseModel):
    intention: Literal["question", "historique", "ticket", "hors_role"]
    besoin_historique: bool = False
    besoin_tickets: bool = False
    besoin_visuel: bool = False


class AnalyseVisuelle(BaseModel):
    lisible: bool
    observations: list[str] = Field(default_factory=list, max_length=10)
    textes_lus: list[str] = Field(default_factory=list, max_length=20)
    equipement_probable: str | None = None


class Citation(BaseModel):
    document_id: str
    page: int | None = None
    element_id: str
    affirmation: str = Field(min_length=1, description="phrase de la réponse soutenue par cet élément")


class ReponseModele(BaseModel):
    status: Literal["answered", "needs_clarification", "abstained"]
    answer: str = Field(min_length=1, max_length=4000)
    citations: list[Citation] = Field(default_factory=list, max_length=10)
    references_outils: list[str] = Field(default_factory=list, max_length=15)
    observations_photo: list[str] = Field(default_factory=list, max_length=10)
    hypotheses: list[str] = Field(default_factory=list, max_length=10)
    uncertainties: list[str] = Field(default_factory=list, max_length=10)
    clarification_question: str | None = None

    @model_validator(mode="after")
    def _precision_obligatoire(self):
        if self.status == "needs_clarification" and not (self.clarification_question or "").strip():
            raise ValueError("clarification_question est obligatoire quand status = needs_clarification")
        return self


class Verdict(BaseModel):
    numero: int
    soutenue: bool


class VerificationPreuves(BaseModel):
    verdicts: list[Verdict]


class BrouillonTicket(BaseModel):
    titre: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=10, max_length=2000)

    @field_validator("titre", "description")
    @classmethod
    def _sans_bords(cls, v: str) -> str:
        return v.strip()


class ActionProposee(BaseModel):
    """Contenu exact soumis à l'approbation. L'empreinte identifie la version affichée."""
    type: Literal["create_ticket"] = "create_ticket"
    equipment_id: str
    title: str
    description: str
    empreinte: str


class ReponseAgent(BaseModel):
    status: Statut
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    references_outils: list[str] = Field(default_factory=list)
    observations_photo: list[str] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    proposed_action: ActionProposee | None = None
