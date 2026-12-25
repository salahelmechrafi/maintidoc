"""Journalisation technique : métadonnées et événements d'accès, jamais de contenu brut.

Les champs dont le nom désigne du contenu (question, réponse, texte, jeton…) sont retirés avant
l'écriture : une erreur d'appel ne peut donc pas faire entrer un document ou un secret dans les
journaux.
"""
from __future__ import annotations

import json
import logging
import sys

CHAMPS_INTERDITS = {"question", "reponse", "answer", "texte", "extrait", "titre", "title", "description",
                    "photo", "jeton", "approval_token", "secret", "mot_de_passe", "prompt", "contenu"}

_journal = logging.getLogger("maintidoc")
if not _journal.handlers:
    _sortie = logging.StreamHandler(sys.stderr)
    _sortie.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _journal.addHandler(_sortie)
    _journal.setLevel(logging.INFO)


def evenement(nom: str, **champs) -> None:
    """Écrit un événement sur une ligne JSON, sans les champs de contenu."""
    propres = {k: v for k, v in champs.items() if k not in CHAMPS_INTERDITS and v is not None}
    _journal.info(json.dumps({"evenement": nom, **propres}, ensure_ascii=False, default=str))
