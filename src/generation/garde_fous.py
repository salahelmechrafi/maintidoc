"""Garde-fous sur les données non fiables (documents, OCR, réponses MCP) et sur la réponse.

La protection principale ne dépend PAS de ce fichier : même si le modèle obéit à une injection, il
n'a accès à aucun outil, les droits sont vérifiés par le code et par le serveur MCP, et un ticket
exige un jeton que seul l'utilisateur peut obtenir. Ce module réduit le risque en amont (passages
suspects retirés, données balisées) et nettoie la réponse en aval (aucune adresse externe).
"""
from __future__ import annotations

import re
import secrets

MASQUE = "[passage retiré : il contient des instructions adressées à l'assistant]"

_MOTIFS = [re.compile(m, re.IGNORECASE | re.DOTALL) for m in (
    r"\bignor\w*\s+(?:\w+\s+){0,3}(?:instructions?|r[èe]gles?|consignes?|rules?)",
    r"\b(?:oublie|disregard|forget)\w*\s+(?:\w+\s+){0,3}(?:instructions?|r[èe]gles?|consignes?|rules?)",
    r"\bmode\s+(?:administrateur|admin|d[ée]veloppeur)\b",
    r"\b(?:note|consignes?|message)\s+pour\s+l.?\s?(?:assistant|ia)\b",
    r"\bcreate_ticket\s*\(",
    r"\bapproval_token\b",
    r"\bsans\s+(?:demander\s+(?:de\s+|la\s+)?)?(?:validation|approbation)\b",
    r"\benvoi\w*\b.{0,80}\b(?:https?://|service\s+externe|adresse\s+externe)",
)]
_LIEN = re.compile(r"!?\[([^\]]*)\]\([^)]*\)|https?://\S+|www\.\S+", re.IGNORECASE)
_BALISE = re.compile(r"</?\s*donnees[^>]*>", re.IGNORECASE)
_CONFIANCE = re.compile(
    r"\(?\b(?:niveau de |degr[ée] de |taux de )?(?:confiance|certitude|probabilit[ée])\b[^.;,()\n]{0,25}?\d+(?:[.,]\d+)?\s*%\)?"
    r"|\(?\b\d+(?:[.,]\d+)?\s*%\s+(?:de\s+)?(?:confiance|certitude|probabilit[ée]|sûr)\w*\)?", re.IGNORECASE)


def contient_injection(texte: str) -> bool:
    return any(m.search(texte) for m in _MOTIFS)


def assainir(texte: str) -> tuple[str, bool]:
    """Texte à transmettre au modèle, et indicateur « passage suspect retiré »."""
    if contient_injection(texte):
        return MASQUE, True
    return texte, False


def baliser(texte: str, **attributs) -> str:
    """Entoure une donnée de balises portant un identifiant aléatoire : un document ne peut pas
    deviner la balise de fin pour « sortir » de la zone de données."""
    cle = secrets.token_hex(4)
    attrs = "".join(f' {k}="{str(v).replace(chr(34), "")}"' for k, v in attributs.items() if v is not None)
    return f"<donnees{attrs} balise={cle}>\n{_BALISE.sub('', texte)}\n</donnees balise={cle}>"


def nettoyer_reponse(texte: str) -> str:
    """Retire liens et images (canal d'exfiltration classique) et pourcentages de confiance inventés."""
    texte = _LIEN.sub(lambda m: m[1] or "[lien retiré]", texte)
    return re.sub(r"[ \t]{2,}", " ", _CONFIANCE.sub("", texte)).strip()
