"""Extraction brute d'une page PDF avec PyMuPDF.

Pour chaque page, on produit une suite de blocs dans l'ordre de lecture :
titres, paragraphes, légendes, images et tableaux. Les en-têtes et pieds de
page répétés sont retirés, et le texte situé dans un tableau n'est pas repris
dans les paragraphes (il est porté par l'élément « tableau »).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf

# Bandeaux répétés sur chaque page du corpus (en-tête y≈17, pied de page y≈807 sur 842)
MARGE_HAUT = 40
MARGE_BAS = 40
# Titre de section : police d'au moins 11 pt en gras (14 pt pour les chapitres, 11 pt pour « Sommaire »)
TAILLE_TITRE = 11.0
# Légende : « Figure 6.1 - … », « Tableau 3.1 - … », « Table 1.1 - … » (documents en anglais)
RE_LEGENDE = re.compile(r"^(Figure|Fig\.|Tableau|Table)\s*(\d+(?:\.\d+)*)\s*[-–—:]\s*(.*)$")
# Distance maximale (en points) entre un élément et sa légende placée juste en dessous
ECART_LEGENDE = 30
# Chevauchement toléré : la zone d'un tableau détectée par PyMuPDF peut déborder de
# quelques points sur la légende (cas de note_vibrations_pompes_en p.3 : tableau
# jusqu'à y=145, légende à partir de y=139).
CHEVAUCHEMENT_LEGENDE = 10


@dataclass
class Bloc:
    kind: str                      # titre | paragraphe | legende | image | tableau
    bbox: tuple[float, float, float, float]
    texte: str = ""
    # légende
    categorie: str | None = None   # figure | tableau
    label: str | None = None       # « Figure 6.1 »
    # tableau
    markdown: str | None = None
    legende: "Bloc | None" = field(default=None, repr=False)


def _dans(bbox, zone, marge=2.0) -> bool:
    """Le centre de bbox est-il dans zone ?"""
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return zone[0] - marge <= cx <= zone[2] + marge and zone[1] - marge <= cy <= zone[3] + marge


def _texte_cellule(mots, cellule) -> str:
    """Mots dont le centre est dans la cellule, dans l'ordre de lecture, séparés par une espace."""
    if cellule is None:          # cellule fusionnée
        return ""
    dedans = [m for m in mots if _dans(m[:4], cellule, marge=0.5)]
    dedans.sort(key=lambda m: (m[5], m[6], m[7]))   # bloc, ligne, mot
    return " ".join(m[4] for m in dedans)


# Écart horizontal (points) au-delà duquel deux mots sont dans deux colonnes différentes
ECART_COLONNE = 12


def _lignes_par_colonnes(mots, zone) -> list[list[str]]:
    """Reconstitue un tableau sans traits à partir des mots d'une zone : une ligne par
    ordonnée, une nouvelle cellule dès que l'espace entre deux mots dépasse ECART_COLONNE.
    Utilisé seulement en repli (tableau non détecté par find_tables)."""
    lignes: dict[int, list] = {}
    for m in mots:
        if _dans(m[:4], zone):
            lignes.setdefault(round(m[1]), []).append(m)
    resultat = []
    for y in sorted(lignes):
        cellules, courant, fin_precedente = [], [], None
        for m in sorted(lignes[y], key=lambda m: m[0]):
            if fin_precedente is not None and m[0] - fin_precedente > ECART_COLONNE:
                cellules.append(" ".join(courant)); courant = []
            courant.append(m[4]); fin_precedente = m[2]
        cellules.append(" ".join(courant))
        resultat.append(cellules)
    return resultat


def tableau_markdown(lignes: list[list[str | None]]) -> str:
    """Tableau -> Markdown. Un retour à la ligne dans une cellule devient une espace
    (sinon « Cause\\nprobable » donnerait « Causeprobable »)."""
    def cellule(c):
        return re.sub(r"\s+", " ", c or "").replace("|", "/").strip()
    lignes = [[cellule(c) for c in l] for l in lignes if any(c for c in l)]
    if not lignes:
        return ""
    entete, corps = lignes[0], lignes[1:]
    sortie = ["| " + " | ".join(entete) + " |", "|" + "---|" * len(entete)]
    sortie += ["| " + " | ".join(l) + " |" for l in corps]
    return "\n".join(sortie)


def _categorie(mot: str) -> str:
    return "figure" if mot.lower().startswith("fig") else "tableau"


def extraire_page(page: pymupdf.Page) -> list[Bloc]:
    hauteur = page.rect.height
    blocs: list[Bloc] = []

    # 1. Tableaux (détection native PyMuPDF). Le texte des cellules est reconstruit à partir
    #    des mots de la page : t.extract() colle parfois les mots (« Débitinsuffisant »).
    mots = page.get_text("words")
    tableaux = []
    for t in page.find_tables().tables:
        bb = tuple(t.bbox)
        tableaux.append(bb)
        lignes = [[_texte_cellule(mots, c) for c in rangee.cells] for rangee in t.rows]
        # Une légende incluse par erreur dans la zone du tableau n'est pas une ligne de
        # données : elle est déjà portée par le bloc « legende » rattaché au tableau.
        lignes = [l for l in lignes if not any(c and RE_LEGENDE.match(c) for c in l)]
        blocs.append(Bloc("tableau", bb, markdown=tableau_markdown(lignes)))

    # 2. Texte et images
    for b in page.get_text("dict")["blocks"]:
        bb = tuple(b["bbox"])
        if b["type"] == 1:
            blocs.append(Bloc("image", bb))
            continue
        lignes_para = []
        for ligne in b["lines"]:
            lb = tuple(ligne["bbox"])
            if lb[3] < MARGE_HAUT or lb[1] > hauteur - MARGE_BAS:
                continue                                   # en-tête / pied de page
            texte = "".join(s["text"] for s in ligne["spans"]).strip()
            if not texte:
                continue
            s0 = ligne["spans"][0]
            # La légende est reconnue AVANT d'écarter le texte des tableaux : elle peut
            # se trouver dans la zone (légèrement trop grande) d'un tableau détecté.
            m = RE_LEGENDE.match(texte)
            if not m and any(_dans(lb, z) for z in tableaux):
                continue                                   # texte d'une cellule de tableau
            if m:
                cat = _categorie(m.group(1))
                label = f"{'Figure' if cat == 'figure' else 'Tableau'} {m.group(2)}"
                blocs.append(Bloc("legende", lb, texte=texte, categorie=cat, label=label))
            elif s0["size"] >= TAILLE_TITRE and s0["flags"] & 16:
                blocs.append(Bloc("titre", lb, texte=texte))
            else:
                lignes_para.append((lb, texte))
        if lignes_para:
            x0 = min(l[0][0] for l in lignes_para); y0 = min(l[0][1] for l in lignes_para)
            x1 = max(l[0][2] for l in lignes_para); y1 = max(l[0][3] for l in lignes_para)
            texte = " ".join(t for _, t in lignes_para)
            blocs.append(Bloc("paragraphe", (x0, y0, x1, y1), texte=re.sub(r"\s+", " ", texte)))

    # 3. Rattacher chaque légende à l'image ou au tableau situé juste au-dessus
    for leg in [b for b in blocs if b.kind == "legende"]:
        cibles = [b for b in blocs
                  if b.kind == ("image" if leg.categorie == "figure" else "tableau")
                  and b.legende is None
                  # écart vertical entre le bas de l'élément et le haut de la légende
                  and -CHEVAUCHEMENT_LEGENDE <= leg.bbox[1] - b.bbox[3] <= ECART_LEGENDE]
        if cibles:
            # s'il y a plusieurs candidats, on prend le plus proche de la légende
            min(cibles, key=lambda b: abs(leg.bbox[1] - b.bbox[3])).legende = leg

    # 4. Repli pour les tableaux non détectés par find_tables. Cas réel : formulaire vide
    #    (proc_vidange_pompe_a_v2 p.3, « Tableau 3.1 - Fiche de relevé ») dont seule la
    #    ligne d'en-tête contient du texte et dont les lignes de saisie sont trop fines.
    #    Le paragraphe situé juste au-dessus de la légende est alors converti en tableau.
    for leg in [b for b in blocs if b.kind == "legende" and b.categorie == "tableau"]:
        if any(b.legende is leg for b in blocs):
            continue                                    # légende déjà rattachée
        candidats = [b for b in blocs if b.kind == "paragraphe"
                     and 0 <= leg.bbox[1] - b.bbox[3] <= ECART_LEGENDE + 10]
        if candidats:
            para = min(candidats, key=lambda b: leg.bbox[1] - b.bbox[3])
            para.kind = "tableau"
            para.markdown = tableau_markdown(_lignes_par_colonnes(mots, para.bbox))
            para.legende = leg

    # Ordre de lecture : de haut en bas, puis de gauche à droite
    blocs.sort(key=lambda b: (round(b.bbox[1]), b.bbox[0]))
    return blocs


def rendre_png(page: pymupdf.Page, dpi: int, clip=None) -> bytes:
    return page.get_pixmap(dpi=dpi, clip=clip).tobytes("png")
