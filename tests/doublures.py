"""Doublures des tests : modèle scripté et recherche lexicale.

Elles remplacent SEULEMENT les réseaux de neurones. PostgreSQL, les droits, le serveur MCP, les jetons
et le graphe sont les vrais. Le modèle scripté peut jouer un modèle qui obéit à une injection : on
vérifie alors que le code l'arrête, sans supposer que le vrai modèle résiste.
"""
from __future__ import annotations

from src.agent.corpus import Corpus
from src.generation.modele import ModeleVL
from src.schemas.sorties import Plan


class ModeleScripte(ModeleVL):
    """Répond par usage. Une réponse peut être un objet, un texte brut ou une fonction(messages)."""

    def __init__(self, **reponses):
        super().__init__()
        self.reponses = {"Plan": Plan(intention="question"), "VerificationPreuves": tout_soutenu, **reponses}
        self.appels: list[tuple[str, str]] = []       # (schéma, texte envoyé)

    def _invoquer(self, messages, schema, delai_s):
        texte = "\n".join(m.content if isinstance(m.content, str) else m.content[-1]["text"] for m in messages)
        self.appels.append((schema.__name__, texte))
        reponse = self.reponses[schema.__name__]
        if callable(reponse):
            reponse = reponse(texte)
        if isinstance(reponse, Exception):
            raise reponse
        return reponse if isinstance(reponse, str) else reponse.model_dump_json()

    def nb(self, schema: str) -> int:
        return sum(s == schema for s, _ in self.appels)

    def vu(self) -> str:
        return "\n".join(t for _, t in self.appels)


def tout_soutenu(texte: str):
    from src.schemas.sorties import Verdict, VerificationPreuves
    return VerificationPreuves(verdicts=[Verdict(numero=n, soutenue=True) for n in range(1, texte.count("\nAffirmation : ") + 1)])


class CorpusTest(Corpus):
    """Vrai corpus (PostgreSQL, MinIO, droits), avec des éléments imposés à la place de la recherche."""

    def __init__(self, *elements: str, texte_photo: str = ""):
        self.elements, self.texte_photo = list(elements), texte_photo

    def rechercher(self, question, u, photo, visuel, top):
        return self.elements[:top]

    def lire_texte_photo(self, photo):
        return self.texte_photo
