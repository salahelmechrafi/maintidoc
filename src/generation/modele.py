"""Appel du modèle vision-langage, derrière une API compatible OpenAI.

Qwen2.5-VL-7B-Instruct tourne dans un serveur séparé (vLLM, ou Transformers avec
scripts/serveur_vlm.py), sur une machine avec GPU. L'agent ne connaît que son adresse : changer de
moteur ou de quantification ne change pas le code.

Variables : VLM_BASE_URL, VLM_MODELE, VLM_REVISION, VLM_CLE_API.
"""
from __future__ import annotations

import base64
import os
from typing import TypeVar

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from src.agent.budget import Budget
from src.generation import prompts

T = TypeVar("T", bound=BaseModel)
JETONS_MAX = 900


class ModeleIndisponible(Exception):
    """Serveur du modèle injoignable, en erreur ou trop lent."""


class SortieNonConforme(Exception):
    """La sortie du modèle ne respecte pas le schéma, même après correction."""


def extraire_json(texte: str) -> str:
    """Retire le texte autour de l'objet ou de la liste JSON (ex. bloc de code Markdown)."""
    debuts = [i for i in (texte.find("{"), texte.find("[")) if i >= 0]
    if not debuts:
        return texte
    debut = min(debuts)
    fin = texte.rfind("}" if texte[debut] == "{" else "]")
    return texte[debut:fin + 1] if debut < fin else texte


class ModeleVL:
    def __init__(self):
        self.nom = os.getenv("VLM_MODELE") or "Qwen/Qwen2.5-VL-7B-Instruct"
        self.revision = os.getenv("VLM_REVISION") or "non précisée"
        self._url = os.getenv("VLM_BASE_URL") or "http://127.0.0.1:8200/v1"
        self._cle = os.getenv("VLM_CLE_API") or "sans-cle"

    def _invoquer(self, messages: list, schema: type[BaseModel], delai_s: float) -> str:
        from langchain_openai import ChatOpenAI
        try:
            llm = ChatOpenAI(model=self.nom, base_url=self._url, api_key=self._cle, temperature=0,
                             timeout=delai_s, max_retries=0, max_completion_tokens=JETONS_MAX)
            format_sortie = {"type": "json_schema",
                             "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()}}
            return llm.bind(response_format=format_sortie).invoke(messages).text
        except Exception as e:
            # le message d'origine peut contenir l'adresse ou la requête : on ne garde que son type
            raise ModeleIndisponible(type(e).__name__) from e

    def generer(self, usage: str, schema: type[T], budget: Budget, images: list[bytes] = (),
                corriger: bool = True, **valeurs: str) -> T:
        """Remplit le prompt, appelle le modèle et valide la sortie. En cas de sortie non conforme,
        une correction est demandée si le budget le permet."""
        systeme, utilisateur = prompts.charger(usage).remplir(schema, **valeurs)
        contenu = [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(i).decode()}"}}
                   for i in images] + [{"type": "text", "text": utilisateur}]
        messages = [SystemMessage(systeme), HumanMessage(contenu)]
        while True:
            budget.compter_modele(usage)
            brut = self._invoquer(messages, schema, budget.temps_restant())
            try:
                return schema.model_validate_json(extraire_json(brut))
            except ValidationError as e:
                if not corriger or not budget.reserver_correction():
                    raise SortieNonConforme(usage) from e
                problemes = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'JSON'} : {x['msg']}" for x in e.errors()[:5])
                messages += [AIMessage(brut), HumanMessage(f"JSON non conforme ({problemes}). Renvoie seulement le JSON corrigé.")]
