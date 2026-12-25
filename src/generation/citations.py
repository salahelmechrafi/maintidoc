"""Vérification des citations par le code, avant l'affichage.

Contrôles, dans cet ordre :
  1. l'élément cité a réellement été retrouvé pour CETTE demande ;
  2. document et page correspondent à cet élément ;
  3. l'utilisateur a toujours le droit de le consulter (relu dans PostgreSQL par l'appelant) ;
  4. chaque valeur (nombre + unité, code d'alarme, grade d'huile) de l'affirmation figure dans l'élément.
Le soutien sémantique est ensuite jugé par le modèle (prompt evidence_check), qui ne peut que retirer
des citations, jamais en ajouter.
"""
from __future__ import annotations

import re

_NOMBRE = r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)|\d+(?:[.,]\d+)?"
_UNITE = (r"n\s?[·.]?\s?m\b|°\s?c|mm/s|mm\b|cm\b|m³/h|m3/h|(?-i:m\b)|bars?\b|kpa\b|tr/min|rpm\b|kw\b|(?-i:V\b|A\b)|hz\b|"
          r"heures?\b|h\b|minutes?\b|min\b|jours?\b|mois\b|ans?\b|litres?\b|l\b|kg\b|g\b|%|db\b|€")   # A, V et m : casse exacte
_VALEUR = re.compile(rf"(?<![\w.,])({_NOMBRE})\s?({_UNITE})", re.IGNORECASE)
_CODE = re.compile(r"(?<![\w-])([ABCP]\d{2})(?![\w-])")
_GRADE = re.compile(r"\bVG\s?(\d{2,3})\b", re.IGNORECASE)
_SYNONYMES = {"heure": "h", "heures": "h", "litre": "l", "litres": "l", "minute": "min", "minutes": "min",
              "bars": "bar", "m3/h": "m³/h", "rpm": "tr/min", "an": "ans", "jour": "jours"}


def _nombre(texte: str) -> str:
    return f"{float(re.sub(r'[^0-9,.]', '', texte).replace(',', '.')):g}"


def valeurs(texte: str) -> set[str]:
    """Valeurs vérifiables d'un texte, sous une forme normalisée : « 2 000 heures » -> « 2000 h »."""
    trouvees = set()
    for nombre, unite in _VALEUR.findall(texte):
        unite = re.sub(r"[\s·.]", "", unite.lower())
        trouvees.add(f"{_nombre(nombre)} {_SYNONYMES.get(unite, unite)}")
    trouvees |= {c.upper() for c in _CODE.findall(texte)}
    return trouvees | {f"VG {g}" for g in _GRADE.findall(texte)}


def absentes(affirmation: str, *textes: str) -> set[str]:
    """Valeurs de l'affirmation introuvables dans les textes. Dans un tableau, l'unité peut être dans
    l'en-tête et le nombre dans la cellule : on accepte alors les deux séparément."""
    source = " ".join(textes)
    nombres = {_nombre(n) for n in re.findall(_NOMBRE, source)}
    unites = {v.split(" ", 1)[1] for v in valeurs(source) if " " in v} | {
        _SYNONYMES.get(u, u) for u in (re.sub(r"[\s·.]", "", x.lower()) for x in re.findall(rf"(?<!\w)(?:{_UNITE})", source, re.IGNORECASE))}
    manquantes = valeurs(affirmation) - valeurs(source)
    return {v for v in manquantes if " " not in v or v.startswith("VG")
            or not (v.split(" ", 1)[0] in nombres and v.split(" ", 1)[1] in unites)}


def verifier(citations: list[dict], sources: list[dict], autorises: set[str]) -> tuple[list[dict], list[dict]]:
    """Sépare les citations acceptées et rejetées (avec le motif)."""
    par_id = {s["element_id"]: s for s in sources}
    gardees, rejetees = [], []
    for c in citations:
        s = par_id.get(c["element_id"])
        if s is None:
            motif = "element_non_retrouve"
        elif s["document_id"] != c["document_id"] or s["page"] != c["page"]:
            motif = "document_ou_page_incorrects"
        elif c["element_id"] not in autorises:
            motif = "acces_refuse"
        elif s["suspect"]:
            motif = "passage_suspect"
        elif absentes(c["affirmation"], s["texte"]):
            motif = "valeur_absente_de_la_source"
        else:
            gardees.append(c)
            continue
        rejetees.append({"element_id": c["element_id"], "motif": motif})
    return gardees, rejetees
