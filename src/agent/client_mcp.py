"""Client MCP de l'agent. Chaque appel ouvre une connexion et porte l'identité de l'utilisateur."""
from __future__ import annotations

import asyncio
import json
import os
import re

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from src.acces.jetons import emettre_identite

REFUS = re.compile(r"\b(identite_invalide|acces_refuse|approbation_invalide|contenu_invalide): (.*)", re.DOTALL)


class OutilIndisponible(Exception):
    """Serveur MCP injoignable, délai dépassé ou erreur interne."""


class OutilRefuse(Exception):
    """Refus volontaire du serveur MCP (droits, approbation, contenu)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ClientMCP:
    def __init__(self, url: str | None = None):
        self.url = url or os.getenv("MCP_URL") or "http://127.0.0.1:8100/mcp"

    def appeler(self, outil: str, arguments: dict, utilisateur_id: str, delai_s: float) -> dict:
        try:
            resultat = asyncio.run(asyncio.wait_for(self._appeler(outil, arguments, utilisateur_id), delai_s))
        except Exception as e:      # réseau, délai ou protocole : même conséquence pour l'agent
            raise OutilIndisponible(f"{outil} : {type(e).__name__}") from e
        if resultat.is_error:
            message = " ".join(getattr(c, "text", "") for c in resultat.content)
            refus = REFUS.search(message)       # le SDK place son propre préfixe devant le message
            if refus:
                raise OutilRefuse(refus[1], refus[2])
            raise OutilIndisponible(f"{outil} : erreur du serveur")
        if resultat.structured_content is not None:
            return resultat.structured_content
        return json.loads(resultat.content[0].text)

    async def _appeler(self, outil: str, arguments: dict, utilisateur_id: str):
        entetes = {"Authorization": f"Bearer {emettre_identite(utilisateur_id)}"}
        async with httpx2.AsyncClient(headers=entetes, timeout=30) as http:
            async with Client(streamable_http_client(self.url, http_client=http)) as client:
                return await client.call_tool(outil, arguments)
