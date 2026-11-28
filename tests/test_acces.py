"""Tests automatiques du contrôle d'accès (livrable 2, partie 2.4).

Ils démontrent qu'un utilisateur ne voit jamais un document d'un autre groupe, même si
sa question le cible directement, ni dans la recherche, ni à l'ouverture d'un fichier.

Prérequis : services Docker démarrés et corpus ingéré et indexé
    docker compose up -d
    python scripts/ingest.py --corpus corpus/
puis :
    pytest tests/ -v
Les tests qui interrogent la recherche chargent BGE-M3 et OpenCLIP (1 à 3 minutes sur CPU,
une seule fois pour toute la session de tests).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.acces.controle import (AccesRefuse, filtre_qdrant, peut_voir, utilisateur, verifier_acces_fichier)

RACINE = Path(__file__).resolve().parents[1]
GROUPES = {"techniciens_pompes", "techniciens_compresseurs", "responsables"}


# -----------------------------------------------------------------------------
# Fixtures : connexions aux services (une seule fois pour toute la session)
# -----------------------------------------------------------------------------
@pytest.fixture(scope="session")
def conn():
    from src.ingestion import stockage
    try:
        c = stockage.connexion_postgres()
    except Exception as e:
        pytest.skip(f"PostgreSQL injoignable (docker compose up -d ?) : {e}")
    yield c
    c.close()


@pytest.fixture(scope="session")
def qdrant():
    from src.indexation.index_qdrant import client
    q = client()
    try:
        q.get_collections()
    except Exception as e:
        pytest.skip(f"Qdrant injoignable : {e}")
    return q


@pytest.fixture(scope="session")
def api():
    from fastapi.testclient import TestClient

    from src.api.main import app
    return TestClient(app)


def _toutes_visibles(resultats, uid: str, conn) -> list[str]:
    """Renvoie les éléments renvoyés à uid qu'il n'aurait PAS le droit de voir
    (vérification indépendante, à partir de PostgreSQL)."""
    u = utilisateur(uid)
    interdits = []
    for r in resultats:
        groupes = conn.execute("SELECT groupes_acces FROM elements WHERE element_id = %s", (r.element_id,)).fetchone()[0]
        if not peut_voir(u, groupes):
            interdits.append(r.element_id)
    return interdits


# -----------------------------------------------------------------------------
# 1. Règles de base (sans service)
# -----------------------------------------------------------------------------
def test_utilisateur_inconnu_refuse():
    with pytest.raises(AccesRefuse):
        utilisateur("pirate")


def test_au_moins_deux_utilisateurs_de_groupes_differents():
    from src.acces.controle import lister_utilisateurs
    utilisateurs = lister_utilisateurs()
    assert len(utilisateurs) >= 2
    assert len({u.groupes for u in utilisateurs}) >= 2
    for u in utilisateurs:                                   # groupes connus de l'inventaire
        assert set(u.groupes) <= GROUPES


def test_groupes_vides_refuses():
    assert not peut_voir(utilisateur("tech_pompes"), [])
    assert not peut_voir(utilisateur("tech_pompes"), None)


# -----------------------------------------------------------------------------
# 2. Filtrage AVANT la recherche : appliqué par Qdrant à tout l'index
# -----------------------------------------------------------------------------
@pytest.mark.parametrize("uid", ["tech_pompes", "tech_compresseurs", "resp_maintenance"])
@pytest.mark.parametrize("collection", ["maintidoc_texte", "maintidoc_images"])
def test_filtre_qdrant_exhaustif(qdrant, conn, uid, collection):
    """Le filtre de l'utilisateur, appliqué par Qdrant sur TOUTE la collection, laisse
    passer exactement les éléments autorisés (comptage croisé avec PostgreSQL)."""
    u = utilisateur(uid)
    points, _ = qdrant.scroll(collection, scroll_filter=filtre_qdrant(u), limit=10_000, with_payload=True)
    assert points, "collection vide : lancer scripts/ingest.py"
    assert all(peut_voir(u, p.payload["groupes_acces"]) for p in points)
    types = ("texte", "tableau", "figure", "photo") if collection == "maintidoc_texte" else ("figure", "photo")
    attendus = conn.execute("SELECT count(*) FROM elements WHERE type_element = ANY(%s) AND groupes_acces && %s",
                            (list(types), list(u.groupes))).fetchone()[0]
    assert len(points) == attendus


# -----------------------------------------------------------------------------
# 3. Une question qui CIBLE un document interdit ne le fait jamais apparaître
# -----------------------------------------------------------------------------
def test_technicien_pompes_ne_voit_pas_le_compresseur(conn):
    from src.recherche.moteur import rechercher
    question = "Comment remplacer la cartouche du séparateur du compresseur CV-37 COMP-V-01 ?"
    for configuration in ("texte", "texte+images"):
        resultats = rechercher(question, utilisateur("tech_pompes"), configuration=configuration, top=20)
        assert _toutes_visibles(resultats, "tech_pompes", conn) == []
        assert all(r.document_id != "proc_separateur_compresseur_v" for r in resultats)
    # Contrôle positif : le document existe et l'utilisateur autorisé le trouve
    autorise = rechercher(question, utilisateur("tech_compresseurs"), top=5)
    assert any(r.document_id == "proc_separateur_compresseur_v" for r in autorise)


def test_technicien_compresseurs_ne_voit_pas_la_pompe_meme_avec_photo(conn):
    from src.recherche.moteur import rechercher
    photo = (RACINE / "corpus" / "images" / "photo_panneau_pompe_a.jpg").read_bytes()
    question = "Que signifie le voyant orange H2 sur le panneau de la pompe PC-80 POMPE-A-01 ?"
    resultats = rechercher(question, utilisateur("tech_compresseurs"), photo=photo, top=20)
    assert _toutes_visibles(resultats, "tech_compresseurs", conn) == []
    assert all(not r.document_id.startswith(("manuel_pompe", "codes_alarme_pompe", "photo_panneau_pompe"))
               for r in resultats)


def test_document_reserve_aux_responsables(conn):
    """plan_preventif_pompes est réservé au groupe « responsables »."""
    from src.recherche.moteur import rechercher
    question = "Quel est le plan de maintenance préventive des pompes ?"
    for uid in ("tech_pompes", "tech_compresseurs"):
        resultats = rechercher(question, utilisateur(uid), top=20)
        assert all(r.document_id not in ("plan_preventif_pompes", "plan_preventif_compresseurs") for r in resultats)
        assert _toutes_visibles(resultats, uid, conn) == []
    responsable = rechercher(question, utilisateur("resp_maintenance"), top=5)
    assert any(r.document_id == "plan_preventif_pompes" for r in responsable)


# -----------------------------------------------------------------------------
# 4. L'ouverture d'une page, d'une figure ou d'un PDF est aussi protégée
# -----------------------------------------------------------------------------
@pytest.mark.parametrize("cle", [
    "pages/manuel_compresseur_v/p05.png",                   # page
    "figures/manuel_compresseur_v/p05_fig_5.1.png",         # figure
    "photos/photo_ecran_alarme_compresseur_v.jpg",          # photo
    "documents/manuel_compresseur_v.pdf",                   # PDF d'origine
])
def test_ouverture_fichier_interdit_refusee(conn, cle):
    with pytest.raises(AccesRefuse):
        verifier_acces_fichier(conn, utilisateur("tech_pompes"), cle)
    verifier_acces_fichier(conn, utilisateur("tech_compresseurs"), cle)   # contrôle positif


def test_fichier_inconnu_refuse(conn):
    with pytest.raises(AccesRefuse):
        verifier_acces_fichier(conn, utilisateur("resp_maintenance"), "pages/inexistant/p01.png")


def test_api_refuse_page_et_image_interdites(api, conn):
    entete = {"X-Utilisateur": "tech_pompes"}
    assert api.get("/documents/manuel_compresseur_v/pages/5", headers=entete).status_code == 403
    assert api.get("/fichiers/figures/manuel_compresseur_v/p05_fig_5.1.png", headers=entete).status_code == 403
    assert api.get("/documents/manuel_pompe_a/pages/6", headers=entete).status_code == 200
    # Utilisateur inconnu : refusé avant toute lecture
    assert api.get("/documents/manuel_pompe_a/pages/6", headers={"X-Utilisateur": "pirate"}).status_code == 401
