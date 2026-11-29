"""API FastAPI de MaintiDoc (livrable 2).

Lancement (depuis la racine du dépôt, services Docker démarrés) :
    python -m uvicorn src.api.main:app --port 8000   (Python du .venv)

Points d'entrée :
  GET  /sante                                   état de l'API
  GET  /utilisateurs                            utilisateurs fictifs (config/utilisateurs.yaml)
  POST /search                                  recherche multimodale (question + photo facultative)
  GET  /fichiers/{cle}                          ouverture d'une figure, photo, page ou PDF
  GET  /documents/{document_id}/pages/{page}    ouverture d'une page (image PNG)

Identification : l'identifiant de l'utilisateur fictif est passé dans l'en-tête
« X-Utilisateur » (pas d'authentification réelle à ce stade du projet). Un utilisateur
inconnu est refusé (401) ; une ressource interdite renvoie 403, et rien n'est transmis.
"""
from __future__ import annotations

from contextlib import contextmanager

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response

from src import config
from src.acces.controle import AccesRefuse, Utilisateur, lister_utilisateurs, utilisateur, verifier_acces_fichier
from src.ingestion import stockage
from src.recherche.moteur import CONFIGURATIONS, rechercher

app = FastAPI(title="MaintiDoc API", version="0.2-L2",
              description="Recherche multimodale avec contrôle d'accès (livrable 2)")

TYPES_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".pdf": "application/pdf"}


@contextmanager
def connexion():
    """Une connexion PostgreSQL par requête (faible trafic : pas besoin de pool)."""
    conn = stockage.connexion_postgres()
    try:
        yield conn
    finally:
        conn.close()


def utilisateur_courant(x_utilisateur: str = Header(..., description="identifiant d'un utilisateur fictif")) -> Utilisateur:
    try:
        return utilisateur(x_utilisateur)
    except AccesRefuse as e:
        raise HTTPException(status_code=401, detail=str(e)) from None


@app.get("/sante")
def sante():
    return {"statut": "ok"}


@app.get("/utilisateurs")
def utilisateurs():
    return [{"id": u.id, "nom": u.nom, "groupes": list(u.groupes)} for u in lister_utilisateurs()]


@app.post("/search")
async def search(question: str = Form(""), configuration: str = Form("texte+images"), top: int = Form(5),
                 photo: UploadFile | None = File(None), u: Utilisateur = Depends(utilisateur_courant)):
    """Recherche multimodale filtrée par les groupes de l'utilisateur (filtre appliqué
    dans Qdrant, avant le classement). Renvoie les `top` meilleurs éléments."""
    if configuration not in CONFIGURATIONS:
        raise HTTPException(400, f"configuration inconnue : {configuration}")
    contenu_photo = await photo.read() if photo is not None else None
    if not question.strip() and not contenu_photo:
        raise HTTPException(400, "question ou photo requise")
    resultats = rechercher(question, u, photo=contenu_photo, configuration=configuration, top=top)
    return {"utilisateur": u.id, "configuration": configuration, "resultats": [r.en_dict() for r in resultats]}


def _servir_fichier(cle: str, u: Utilisateur) -> Response:
    """Contrôle d'accès PUIS lecture dans MinIO : un fichier interdit n'est jamais lu."""
    with connexion() as conn:
        try:
            verifier_acces_fichier(conn, u, cle)
        except AccesRefuse as e:
            raise HTTPException(status_code=403, detail=f"Accès refusé : {e}") from None
    minio = stockage.client_minio()
    try:
        reponse = minio.get_object(config.MINIO_BUCKET, cle)
        contenu = reponse.read()
        reponse.close(); reponse.release_conn()
    except Exception:
        raise HTTPException(404, f"fichier introuvable : {cle}") from None
    extension = cle[cle.rfind("."):].lower()
    return Response(content=contenu, media_type=TYPES_MIME.get(extension, "application/octet-stream"))


@app.get("/fichiers/{cle:path}")
def fichier(cle: str, u: Utilisateur = Depends(utilisateur_courant)):
    return _servir_fichier(cle, u)


@app.get("/documents/{document_id}/pages/{page}")
def page(document_id: str, page: int, u: Utilisateur = Depends(utilisateur_courant)):
    return _servir_fichier(f"pages/{document_id}/p{page:02d}.png", u)
