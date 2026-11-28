"""Transforme un document de l'inventaire en éléments recherchables.

Types d'éléments : texte, tableau, figure, photo, page.

Règles de découpage des passages de texte :
- l'unité de base est la section (coupure à chaque titre) ;
- un passage ne traverse jamais une page (chaque citation renvoie à une seule page) ;
- une section de plus de MAX_CARACTERES est recoupée entre deux paragraphes,
  avec un chevauchement d'une phrase ;
- le titre du document et de la section sont ajoutés en tête du texte indexé
  (texte_indexe), pour qu'un passage reste compréhensible seul.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pymupdf

from .extraction_pdf import RE_LEGENDE, Bloc, extraire_page, rendre_png, tableau_markdown
from .inventaire import Document

MAX_CARACTERES = 1000        # environ 250 tokens
MAX_CHEVAUCHEMENT = 250      # une phrase de recouvrement, sans dépasser cette longueur
DPI_PAGE = 150
DPI_FIGURE = 200
TAILLE_MIN_FIGURE = 40       # points : en dessous, l'image est décorative (logo, puce)
ECART_PARA_FIGURE = 80       # points : paragraphe d'introduction placé au-dessus d'une figure

RE_PHRASES = re.compile(r"(?<=[.!?;:])\s+(?=[A-ZÀ-Ý0-9«(])")

# Fonction d'OCR : image -> lignes positionnées (ocr.ocr_lignes_rapidocr, retenue au benchmark)
FonctionOCR = Callable[[bytes], list]

# Structuration des pages scannées (lignes OCR -> blocs)
# Titre : caractères au moins 1,3 fois plus larges que la médiane de la page. La hauteur des
# boîtes OCR n'est pas fiable (marges variables : « Préparation » 1,03 x la médiane contre
# 1,10 pour une ligne de corps) ; la largeur par caractère l'est (mesuré sur
# proc_vidange_pompe_a_v1 p.1 : titres 13,7 à 16 px/car., corps 9 à 10 px/car.).
RATIO_TITRE_OCR = 1.3
LONGUEUR_MIN_CORPS = 50      # au-dessus d'une légende « Figure », une ligne de corps de texte est
                             # longue ; les étiquettes d'un schéma sont courtes
MAX_RANGEES_SANS_CELLULE = 2 # rangées de tableau tolérées sans « | » (cellules vides, ex. case OK
                             # non cochée) entre deux rangées à plusieurs cellules


@dataclass
class Fichier:
    cle: str            # chemin dans le bucket MinIO
    contenu: bytes
    type_mime: str


@dataclass
class ResultatDocument:
    document: Document
    elements: list[dict] = field(default_factory=list)
    fichiers: list[Fichier] = field(default_factory=list)
    avertissements: list[str] = field(default_factory=list)
    nb_pages_reel: int | None = None


# ----------------------------------------------------------------------------
# Découpage du texte
# ----------------------------------------------------------------------------
def phrases(texte: str) -> list[str]:
    return [p.strip() for p in RE_PHRASES.split(texte) if p.strip()]


def decouper_passages(paragraphes: list[str], max_car: int = MAX_CARACTERES) -> list[str]:
    """Regroupe des paragraphes en passages de max_car caractères au plus
    (sauf phrase isolée plus longue), avec une phrase de chevauchement."""
    unites: list[str] = []
    for p in paragraphes:
        unites.extend(phrases(p) if len(p) > max_car else [p])

    passages: list[str] = []
    courant: list[str] = []
    for u in unites:
        if courant and len(" ".join(courant + [u])) > max_car:
            passages.append(" ".join(courant))
            derniere = phrases(passages[-1])[-1]
            courant = [derniere] if len(derniere) <= MAX_CHEVAUCHEMENT else []
        courant.append(u)
    if courant:
        passages.append(" ".join(courant))
    return passages


def _prefixe(doc: Document, section: str | None) -> str:
    return f"{doc.titre} › {section}" if section else doc.titre


def _base(doc: Document, element_id: str, type_element: str, page: int | None) -> dict:
    return {
        "element_id": element_id,
        "type_element": type_element,
        "page": page,
        **doc.metadonnees(),
        "label": None,
        "section": None,
        "texte": "",
        "texte_indexe": "",
        "bbox": None,
        "image_key": None,
        "page_key": None,
        "source_texte": "pdf",   # pdf | ocr | inventaire
    }


# ----------------------------------------------------------------------------
# PDF texte
# ----------------------------------------------------------------------------
def _traiter_page_texte(doc: Document, page: pymupdf.Page, blocs: list[Bloc], numero: int,
                        section: str | None, res: ResultatDocument, page_key: str) -> str | None:
    """Produit les éléments texte / tableau / figure d'une page. Renvoie la section courante
    en fin de page (une section peut continuer sur la page suivante)."""
    prefixe_id = f"{doc.document_id}_p{numero:02d}"

    groupes: list[tuple[str | None, list[str]]] = [(section, [])]   # (section, paragraphes)
    dernier_para: Bloc | None = None
    n_fig = n_tab = 0

    for b in blocs:
        if b.kind == "titre":
            section = b.texte
            groupes.append((section, []))
            dernier_para = None
        elif b.kind == "paragraphe":
            groupes[-1][1].append(b.texte)
            dernier_para = b
        elif b.kind == "tableau":
            n_tab += 1
            label = b.legende.label if b.legende else None
            suffixe = f"tab_{label.split()[-1]}" if label else f"tab_n{n_tab}"
            el = _base(doc, f"{prefixe_id}_{suffixe}", "tableau", numero)
            legende = b.legende.texte if b.legende else ""
            el.update(label=label, section=section, bbox=[round(x, 1) for x in b.bbox], page_key=page_key,
                      texte=f"{legende}\n{b.markdown}".strip())
            el["texte_indexe"] = f"{_prefixe(doc, section)}\n{el['texte']}"
            res.elements.append(el)
        elif b.kind == "image":
            largeur, hauteur = b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]
            if min(largeur, hauteur) < TAILLE_MIN_FIGURE:
                continue
            n_fig += 1
            label = b.legende.label if b.legende else None
            suffixe = f"fig_{label.split()[-1]}" if label else f"fig_n{n_fig}"
            if not b.legende:
                res.avertissements.append(f"p.{numero} : figure sans légende ({suffixe})")
            image_key = f"figures/{doc.document_id}/p{numero:02d}_{suffixe}.png"
            res.fichiers.append(Fichier(image_key, rendre_png(page, DPI_FIGURE, clip=pymupdf.Rect(b.bbox)), "image/png"))
            # Paragraphe d'introduction juste au-dessus de la figure (même section)
            intro = ""
            if dernier_para and 0 <= b.bbox[1] - dernier_para.bbox[3] <= ECART_PARA_FIGURE:
                intro = dernier_para.texte
            legende = b.legende.texte if b.legende else ""
            el = _base(doc, f"{prefixe_id}_{suffixe}", "figure", numero)
            # b.texte : étiquettes lues DANS la figure (scans uniquement, vide pour les PDF texte)
            el.update(label=label, section=section, bbox=[round(x, 1) for x in b.bbox],
                      image_key=image_key, page_key=page_key,
                      texte=" ".join(x for x in (legende, b.texte, intro) if x))
            el["texte_indexe"] = f"{_prefixe(doc, section)}\n{el['texte']}"
            res.elements.append(el)

    # Légendes orphelines (ni image ni tableau détecté au-dessus) : signalées
    rattachees = {id(b.legende) for b in blocs if b.legende is not None}
    for b in blocs:
        if b.kind == "legende" and id(b) not in rattachees:
            res.avertissements.append(f"p.{numero} : légende sans élément détecté « {b.texte[:60]} »")

    # Passages de texte, section par section, sans traverser la page
    n_txt = 0
    for sec, paras in groupes:
        for passage in decouper_passages(paras):
            n_txt += 1
            el = _base(doc, f"{prefixe_id}_txt_{n_txt:02d}", "texte", numero)
            el.update(section=sec, texte=passage, page_key=page_key,
                      texte_indexe=f"{_prefixe(doc, sec)}\n{passage}")
            res.elements.append(el)
    return section


# ----------------------------------------------------------------------------
# PDF scanné : lignes OCR -> blocs, puis même traitement que les PDF texte
# ----------------------------------------------------------------------------
def structurer_ocr(lignes: list, page: pymupdf.Page) -> list[Bloc]:
    """Convertit les lignes OCR d'une page scannée en blocs (titre, paragraphe, légende,
    tableau, image), en coordonnées PDF, pour réutiliser _traiter_page_texte.

    Sans police ni structure dans un scan, on s'appuie sur :
      - la hauteur des lignes pour les titres (14 pt contre 9,5 pt pour le corps) ;
      - les légendes « Figure / Tableau X.Y - » (même expression que pour les PDF texte) ;
      - pour un tableau : les lignes à plusieurs cellules (« | ») juste au-dessus de sa légende ;
      - pour une figure : la zone entre la dernière ligne de corps de texte (longue) et sa
        légende ; les lignes courtes de cette zone sont les étiquettes du schéma.
    """
    import statistics

    from .ocr import zone_corps_de_page

    if not lignes:
        return []
    # Conversion pixels de l'image recadrée -> points PDF
    _, _, largeur_img, hauteur_img = page.get_images(full=True)[0][:4]
    fx, fy = largeur_img / page.rect.width, hauteur_img / page.rect.height
    y0 = zone_corps_de_page(page).y0

    def bbox(l):
        return (l.gauche / fx, l.haut / fy + y0, l.droite / fx, l.bas / fy + y0)

    def largeur_caractere(l):
        return (l.droite - l.gauche) / max(1, len(l.texte))

    # Médiane calculée sur les lignes de texte ordinaires (les rangées de tableau, avec des
    # espaces entre cellules, fausseraient la largeur par caractère)
    reference = [largeur_caractere(l) for l in lignes if " | " not in l.texte and len(l.texte) >= 10]
    largeur_mediane = statistics.median(reference) if reference else 1
    blocs: list[Bloc] = []
    for l in lignes:
        m = RE_LEGENDE.match(l.texte)
        if m:
            cat = "figure" if m.group(1).lower().startswith("fig") else "tableau"
            label = f"{'Figure' if cat == 'figure' else 'Tableau'} {m.group(2)}"
            blocs.append(Bloc("legende", bbox(l), texte=l.texte, categorie=cat, label=label))
        elif (" | " not in l.texte and len(l.texte) < 80
              and largeur_caractere(l) >= RATIO_TITRE_OCR * largeur_mediane):
            blocs.append(Bloc("titre", bbox(l), texte=l.texte))
        else:
            # Une ligne OCR = un paragraphe : decouper_passages les regroupe ensuite par
            # section jusqu'à MAX_CARACTERES, comme pour les PDF texte.
            blocs.append(Bloc("paragraphe", bbox(l), texte=l.texte))

    resultat: list[Bloc] = []
    for b in blocs:
        if b.kind == "legende" and b.categorie == "tableau":
            # On remonte depuis la légende : les rangées à plusieurs cellules (« | ») font partie
            # du tableau ; une rangée sans « | » (cellules vides) est mise en attente et n'est
            # gardée que si une rangée à cellules apparaît encore au-dessus. On s'arrête après
            # MAX_RANGEES_SANS_CELLULE rangées sans cellule ou sur un titre / une légende.
            rangees, en_attente, i = [], [], len(resultat) - 1
            while i >= 0 and resultat[i].kind == "paragraphe":
                if " | " in resultat[i].texte:
                    rangees = [resultat[i]] + en_attente + rangees
                    en_attente = []
                else:
                    en_attente.insert(0, resultat[i])
                    if len(en_attente) > MAX_RANGEES_SANS_CELLULE:
                        break
                i -= 1
            if rangees:
                # Les rangées forment la fin de la liste : on les retire des paragraphes. Les
                # lignes restées en attente sont au-dessus du tableau et restent des paragraphes.
                del resultat[resultat.index(rangees[0]):]
            if rangees:
                zone = (min(r.bbox[0] for r in rangees), rangees[0].bbox[1],
                        max(r.bbox[2] for r in rangees), rangees[-1].bbox[3])
                md = tableau_markdown([r.texte.split(" | ") for r in rangees])
                resultat.append(Bloc("tableau", zone, markdown=md, legende=b))
        elif b.kind == "legende" and b.categorie == "figure":
            # Étiquettes du schéma : lignes courtes juste au-dessus de la légende
            etiquettes = []
            while resultat and resultat[-1].kind == "paragraphe" and len(resultat[-1].texte) < LONGUEUR_MIN_CORPS:
                etiquettes.insert(0, resultat.pop())
            haut = resultat[-1].bbox[3] + 2 if resultat else zone_corps_de_page(page).y0
            zone = (page.rect.x0 + 30, haut, page.rect.x1 - 30, b.bbox[1] - 1)
            resultat.append(Bloc("image", zone, texte=" ".join(e.texte for e in etiquettes), legende=b))
        resultat.append(b)
    return resultat


def _texte_page(blocs: list[Bloc]) -> str:
    """Texte de la page entière, sans en-tête ni pied de page."""
    morceaux = [b.texte for b in blocs if b.kind in ("titre", "paragraphe", "legende")]
    morceaux += [b.markdown for b in blocs if b.kind == "tableau"]
    return "\n".join(morceaux)


# ----------------------------------------------------------------------------
# Point d'entrée
# ----------------------------------------------------------------------------
def traiter_document(doc: Document, dossier_corpus: Path, ocr: FonctionOCR | None = None) -> ResultatDocument:
    chemin = dossier_corpus / doc.fichier
    res = ResultatDocument(doc)
    if not chemin.exists():
        res.avertissements.append(f"fichier introuvable : {doc.fichier}")
        return res

    # --- Photo de l'inventaire ---
    if doc.format == "image":
        extension = chemin.suffix.lower()
        mime = "image/png" if extension == ".png" else "image/jpeg"
        image_key = f"photos/{doc.document_id}{extension}"
        res.fichiers.append(Fichier(image_key, chemin.read_bytes(), mime))
        el = _base(doc, f"{doc.document_id}_photo", "photo", None)
        el.update(image_key=image_key, texte=doc.titre, texte_indexe=doc.titre, source_texte="inventaire")
        res.elements.append(el)
        return res

    # --- PDF (texte ou scanné) ---
    res.fichiers.append(Fichier(f"documents/{doc.document_id}.pdf", chemin.read_bytes(), "application/pdf"))
    pdf = pymupdf.open(chemin)
    res.nb_pages_reel = len(pdf)
    section = None
    for i, page in enumerate(pdf):
        numero = i + 1
        page_key = f"pages/{doc.document_id}/p{numero:02d}.png"
        png = rendre_png(page, DPI_PAGE)
        res.fichiers.append(Fichier(page_key, png, "image/png"))

        if doc.format == "pdf_scanne":
            texte_page = ""
            if ocr:
                from .ocr import image_corps_de_page
                # OCR du corps de page (sans bandeaux), puis même découpage que les PDF texte
                blocs = structurer_ocr(ocr(image_corps_de_page(page)), page)
                debut = len(res.elements)
                section = _traiter_page_texte(doc, page, blocs, numero, section, res, page_key)
                for el in res.elements[debut:]:
                    el["source_texte"] = "ocr"       # traçabilité : texte issu de l'OCR
                texte_page = _texte_page(blocs)
        else:
            blocs = extraire_page(page)   # une seule extraction par page (find_tables est coûteux)
            section = _traiter_page_texte(doc, page, blocs, numero, section, res, page_key)
            texte_page = _texte_page(blocs)

        el = _base(doc, f"{doc.document_id}_p{numero:02d}_page", "page", numero)
        el.update(texte=texte_page, texte_indexe=f"{doc.titre}\n{texte_page}", image_key=page_key, page_key=page_key,
                  source_texte="ocr" if doc.format == "pdf_scanne" else "pdf")
        res.elements.append(el)

    if doc.format == "pdf_scanne" and ocr is None:
        res.avertissements.append("document scanné : OCR non configuré, seules les pages sont enregistrées")
    pdf.close()
    return res
