"""Chargement des prompts versionnés (prompts/<usage>_<version>.yaml)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from string import Template

import yaml
from pydantic import BaseModel

from src.config import RACINE

VERSIONS = {"planning": "v1", "visual_analysis": "v1", "answer": "v1", "evidence_check": "v1", "ticket_draft": "v1"}


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    systeme: str
    utilisateur: str

    def remplir(self, schema: type[BaseModel], **valeurs: str) -> tuple[str, str]:
        """Remplace les variables. Une variable oubliée lève une erreur ; le texte d'un document qui
        contiendrait « $question » n'est pas réinterprété."""
        s = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        return Template(self.systeme).substitute(schema=s), Template(self.utilisateur).substitute(valeurs)


@cache
def charger(usage: str) -> Prompt:
    version = VERSIONS[usage]
    d = yaml.safe_load((RACINE / "prompts" / f"{usage}_{version}.yaml").read_text(encoding="utf-8"))
    if (d["id"], d["version"]) != (usage, version):
        raise ValueError(f"en-tête incohérent dans prompts/{usage}_{version}.yaml")
    return Prompt(d["id"], d["version"], d["systeme"], d["utilisateur"])
