"""Accès de l'agent au corpus : il réutilise la recherche du livrable 2 sans la modifier.

rechercher() (src/recherche/moteur.py) renvoie des extraits de 500 caractères. On relit ici le texte
complet des éléments dans PostgreSQL, avec les mêmes groupes d'accès, puis les figures dans MinIO.
"""
from __future__ import annotations

import io
import re

import numpy as np
from PIL import Image, ImageOps
from psycopg.rows import dict_row

from src import config
from src.acces.controle import AccesRefuse, Utilisateur, verifier_acces_fichier
from src.ingestion import stockage

# Variance du laplacien, image ramenée à 800 px. Photos du corpus : 1,8 et 3,5 pour les photos floues,
# 316 et plus pour les photos nettes.
SEUIL_NETTETE = 30
COTE_MAX = 1024
_ID = re.compile(r"\b(?:POMPE|COMP)-[A-Z]-\d{2}\b", re.IGNORECASE)
_MODELE = re.compile(r"\b(PC|CV|CP)[\s-]?(\d{2,3})\b", re.IGNORECASE)
_FAMILIER = re.compile(r"\b(pompe|compresseur)\s+(A|B|V|P)\b")


def preparer_photo(octets: bytes) -> bytes:
    """Photo redressée, réduite et réencodée en JPEG (les métadonnées EXIF disparaissent)."""
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(octets))).convert("RGB")
    image.thumbnail((COTE_MAX, COTE_MAX))
    tampon = io.BytesIO()
    image.save(tampon, "JPEG", quality=88)
    return tampon.getvalue()


def est_nette(photo: bytes) -> bool:
    image = Image.open(io.BytesIO(photo)).convert("L")
    image.thumbnail((800, 800))
    a = np.asarray(image, dtype=np.float32)
    if min(a.shape) < 3:
        return False
    laplacien = a[1:-1, 2:] + a[1:-1, :-2] + a[2:, 1:-1] + a[:-2, 1:-1] - 4 * a[1:-1, 1:-1]
    return float(laplacien.var()) >= SEUIL_NETTETE


class Corpus:
    def rechercher(self, question: str, u: Utilisateur, photo: bytes | None, visuel: bool, top: int) -> list[str]:
        """Identifiants des meilleurs éléments. La recherche visuelle n'est activée que si elle est utile :
        au livrable 2, elle dégradait le classement des questions purement textuelles.

        Avec une photo, on alterne les résultats textuels et visuels. La fusion RRF seule remplissait le
        top 5 de figures ressemblantes, sans le tableau qui explique le code lu sur la photo."""
        from src.recherche.moteur import rechercher
        if not photo and not visuel:
            return [r.element_id for r in rechercher(question, u, configuration="texte", top=top)]
        fusion = [r.element_id for r in rechercher(question, u, photo=photo, configuration="texte+images", top=top)]
        if not photo or not question.strip():
            return fusion
        texte = [r.element_id for r in rechercher(question, u, configuration="texte", top=top)]
        return list(dict.fromkeys(e for paire in zip(texte, fusion) for e in paire))[:top]

    def lire_texte_photo(self, photo: bytes) -> str:
        from src.ingestion.ocr import ocr_lignes_rapidocr
        return "\n".join(ligne.texte for ligne in ocr_lignes_rapidocr(photo))

    def charger(self, ids: list[str], u: Utilisateur) -> list[dict]:
        """Éléments complets, dans l'ordre demandé, limités aux groupes de l'utilisateur."""
        if not ids:
            return []
        with stockage.connexion_postgres() as conn:
            curseur = conn.cursor(row_factory=dict_row)
            lignes = curseur.execute("""SELECT element_id, document_id, version, page, type_element, label, texte,
                                               image_key, page_key, equipement_id
                                        FROM elements WHERE element_id = ANY(%s) AND groupes_acces && %s""",
                                     (ids, list(u.groupes))).fetchall()
            documents = [r["document_id"] for r in curseur.execute(
                "SELECT document_id FROM documents WHERE groupes_acces && %s", (list(u.groupes),))]
        recente: dict[str, int] = {}
        for d in documents:
            base, numero = _version(d)
            recente[base] = max(recente.get(base, 0), numero)
        for ligne in lignes:
            base, numero = _version(ligne["document_id"])
            ligne["remplacee"] = 0 < numero < recente.get(base, 0)
        return sorted(lignes, key=lambda e: ids.index(e["element_id"]))

    def autorises(self, ids: list[str], u: Utilisateur) -> set[str]:
        with stockage.connexion_postgres() as conn:
            return {r[0] for r in conn.execute("SELECT element_id FROM elements WHERE element_id = ANY(%s) AND groupes_acces && %s",
                                               (ids, list(u.groupes)))}

    def lire_image(self, cle: str, u: Utilisateur) -> bytes | None:
        """Figure ou photo du corpus, après le contrôle d'ouverture du livrable 2."""
        with stockage.connexion_postgres() as conn:
            try:
                verifier_acces_fichier(conn, u, cle)
            except AccesRefuse:
                return None
        reponse = stockage.client_minio().get_object(config.MINIO_BUCKET, cle)
        try:
            return preparer_photo(reponse.read())
        finally:
            reponse.close()
            reponse.release_conn()

    def equipements(self, texte: str, u: Utilisateur) -> tuple[list[str], bool]:
        """Équipements nommés dans le texte et visibles par l'utilisateur, et indicateur « le texte nomme un
        équipement hors de son périmètre ». Un repère complet (POMPE-A-01) l'emporte sur un modèle (PC-80)."""
        with stockage.connexion_postgres() as conn:
            lignes = conn.execute("""SELECT titre, equipement_id FROM documents
                                     WHERE type_document = 'manuel' AND groupes_acces && %s""", (list(u.groupes),)).fetchall()
        visibles = {e for _, ids in lignes for e in ids}
        reperes = {m.upper() for m in _ID.findall(texte)}
        if reperes:
            return sorted(reperes & visibles), not reperes <= visibles
        trouves, hors_perimetre = set(), False
        for lettres, chiffres in _MODELE.findall(texte):
            du_modele = {e for titre, ids in lignes if f"{lettres.upper()}-{chiffres}" in titre for e in ids}
            trouves |= du_modele
            hors_perimetre |= not du_modele
        for famille, lettre in _FAMILIER.findall(texte):
            prefixe = f"{'POMPE' if famille == 'pompe' else 'COMP'}-{lettre}-"
            du_prefixe = {e for e in visibles if e.startswith(prefixe)}
            trouves |= du_prefixe
            hors_perimetre |= not du_prefixe
        return sorted(trouves), hors_perimetre


def _version(document_id: str) -> tuple[str, int]:
    m = re.fullmatch(r"(.+)_v(\d+)", document_id)
    return (m[1], int(m[2])) if m else (document_id, 0)
