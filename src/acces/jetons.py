"""Jetons signés (HMAC-SHA256) échangés entre l'API et le serveur MCP.

Deux usages, séparés par le champ « typ » (un jeton d'un type n'est jamais accepté pour l'autre) :

- identité : l'API atteste au serveur MCP qui est l'utilisateur. Le jeton voyage dans l'en-tête
  HTTP « Authorization », pas dans les paramètres de l'outil : le modèle ne peut ni le voir ni
  choisir au nom de qui il agit.
- approbation (approval_token) : émis seulement quand un humain approuve un ticket. Il lie
  l'utilisateur, l'empreinte SHA-256 du contenu exact (équipement, titre, description), un
  identifiant d'approbation et une expiration.

Le secret (SIGNATURE_SECRET) est lu dans l'environnement. Il n'entre ni dans Git, ni dans les
prompts, ni dans l'état de l'agent, ni dans les journaux.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid

from src.config import env

DUREE_IDENTITE_S = 120
DUREE_APPROBATION_S = 600
LONGUEUR_MIN_SECRET = 32


class JetonInvalide(Exception):
    """Jeton absent, falsifié, expiré ou d'un autre type."""


def _secret() -> bytes:
    secret = env("SIGNATURE_SECRET")
    if len(secret) < LONGUEUR_MIN_SECRET:
        raise RuntimeError(f"SIGNATURE_SECRET trop court ({LONGUEUR_MIN_SECRET} caractères minimum)")
    return secret.encode()


def _b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).decode().rstrip("=")


def _debase64(texte: str) -> bytes:
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


def _signer(charge: dict) -> str:
    corps = _b64(json.dumps(charge, sort_keys=True, separators=(",", ":")).encode())
    return f"{corps}.{_b64(hmac.new(_secret(), corps.encode(), hashlib.sha256).digest())}"


def _verifier(jeton: str, type_attendu: str) -> dict:
    try:
        corps, signature = jeton.split(".")
        attendue = hmac.new(_secret(), corps.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(attendue, _debase64(signature)):
            raise JetonInvalide("signature incorrecte")
        charge = json.loads(_debase64(corps))
    except (ValueError, AttributeError, TypeError) as e:
        raise JetonInvalide("jeton illisible") from e
    if charge.get("typ") != type_attendu:
        raise JetonInvalide("type de jeton incorrect")
    if charge.get("exp", 0) < time.time():
        raise JetonInvalide("jeton expiré")
    return charge


def empreinte_ticket(equipment_id: str, title: str, description: str) -> str:
    """Empreinte du contenu EXACT : un seul caractère modifié change l'empreinte. Le format JSON
    évite qu'un déplacement de texte entre deux champs donne la même empreinte."""
    contenu = json.dumps([equipment_id, title, description], ensure_ascii=False)
    return hashlib.sha256(contenu.encode()).hexdigest()


def emettre_identite(utilisateur_id: str) -> str:
    return _signer({"typ": "identite", "sub": utilisateur_id, "exp": time.time() + DUREE_IDENTITE_S})


def verifier_identite(jeton: str) -> str:
    return _verifier(jeton, "identite")["sub"]


def emettre_approbation(utilisateur_id: str, empreinte: str, duree_s: float = DUREE_APPROBATION_S) -> str:
    return _signer({"typ": "approbation", "sub": utilisateur_id, "emp": empreinte,
                    "jti": uuid.uuid4().hex, "exp": time.time() + duree_s})


def verifier_approbation(jeton: str, utilisateur_id: str, empreinte: str) -> str:
    """Vérifie que le jeton couvre cet utilisateur ET ce contenu. Renvoie l'identifiant d'approbation."""
    charge = _verifier(jeton, "approbation")
    if charge["sub"] != utilisateur_id:
        raise JetonInvalide("jeton émis pour un autre utilisateur")
    if not hmac.compare_digest(charge["emp"], empreinte):
        raise JetonInvalide("le contenu du ticket a changé depuis l'approbation")
    return charge["jti"]
