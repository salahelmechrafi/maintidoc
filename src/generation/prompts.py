"""Chargement des prompts versionnés (prompts/<usage>_<version>.yaml)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from string import Template

import yaml
from pydantic import BaseModel

from src.config import RACINE

VERSIONS = {"planning": "v1", "visual_analysis": "v1", "answer": "v2", "evidence_check": "v1", "ticket_draft": "v1"}


def decrire(schema: type[BaseModel]) -> str:
    """Forme attendue du JSON, écrite comme un exemple. Le schéma JSON brut ne convient pas dans le
    prompt : Qwen2.5-VL-3B le recopiait et répondait {"properties": {...}}."""
    racine = schema.model_json_schema()
    definitions = racine.get("$defs", {})

    def forme(s: dict) -> str:
        if "$ref" in s:
            return forme(definitions[s["$ref"].rsplit("/", 1)[1]])
        if "anyOf" in s:
            return " ou ".join(forme(x) for x in s["anyOf"])
        if "enum" in s:
            return " | ".join(json.dumps(v, ensure_ascii=False) for v in s["enum"])
        if s.get("type") == "object":
            return "{" + ", ".join(f'"{k}": {forme(v)}' for k, v in s["properties"].items()) + "}"
        if s.get("type") == "array":
            return f"[{forme(s['items'])}, ...]"
        return {"string": '"texte"', "boolean": "true | false", "integer": "nombre", "null": "null"}[s["type"]]
    return forme(racine)


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    systeme: str
    utilisateur: str

    def remplir(self, schema: type[BaseModel], **valeurs: str) -> tuple[str, str]:
        """Remplace les variables. Une variable oubliée lève une erreur ; le texte d'un document qui
        contiendrait « $question » n'est pas réinterprété."""
        return Template(self.systeme).substitute(schema=decrire(schema)), Template(self.utilisateur).substitute(valeurs)


@cache
def charger(usage: str) -> Prompt:
    version = VERSIONS[usage]
    d = yaml.safe_load((RACINE / "prompts" / f"{usage}_{version}.yaml").read_text(encoding="utf-8"))
    if (d["id"], d["version"]) != (usage, version):
        raise ValueError(f"en-tête incohérent dans prompts/{usage}_{version}.yaml")
    return Prompt(d["id"], d["version"], d["systeme"], d["utilisateur"])
