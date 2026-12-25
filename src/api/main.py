"""API FastAPI de MaintiDoc (livrables 2 et 3).

Lancement (depuis la racine du dépôt, services Docker démarrés) :
    python -m uvicorn src.api.main:app --port 8000   (Python du .venv)

Points d'entrée :
  GET  /sante                                   état de l'API
  GET  /utilisateurs                            utilisateurs fictifs (config/utilisateurs.yaml)
  POST /search                                  recherche multimodale (question + photo facultative)
  GET  /fichiers/{cle}                          ouverture d'une figure, photo, page ou PDF
  GET  /documents/{document_id}/pages/{page}    ouverture d'une page (image PNG)
  POST /agent                                   demande à l'agent (question + photo facultative)
  POST /agent/{demande_id}/decision             approuver, modifier ou refuser le ticket proposé

Identification : l'identifiant de l'utilisateur fictif est passé dans l'en-tête
« X-Utilisateur » (pas d'authentification réelle à ce stade du projet). Un utilisateur
inconnu est refusé (401) ; une ressource interdite renvoie 403, et rien n'est transmis.
"""
from __future__ import annotations

import threading
from contextlib import asynccontextmanager, contextmanager
from functools import lru_cache
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response
from PIL import UnidentifiedImageError
from pydantic import BaseModel, ValidationError

from src import config
from src.acces.controle import AccesRefuse, Utilisateur, lister_utilisateurs, utilisateur, verifier_acces_fichier
from src.agent.corpus import preparer_photo
from src.agent.service import ContenuModifie, DemandeInconnue, ServiceAgent
from src.ingestion import stockage
from src.journal import evenement
from src.recherche.moteur import CONFIGURATIONS, rechercher

PHOTO_MAX_OCTETS = 10 * 1024 * 1024


@lru_cache(maxsize=1)
def service_agent() -> ServiceAgent:
    """Agent branché sur les vrais services. L'état des tickets en attente est dans PostgreSQL : une
    approbation reste possible après un redémarrage de l'API."""
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    from src.agent.client_mcp import ClientMCP
    from src.agent.corpus import Corpus
    from src.generation.modele import ModeleVL
    pool = ConnectionPool(config.postgres_dsn(), min_size=1, max_size=5, open=True,
                          kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
    memoire = PostgresSaver(pool)
    memoire.setup()
    return ServiceAgent(Corpus(), ModeleVL(), ClientMCP(), memoire)


def _precharger() -> None:
    """Charge les encodeurs au démarrage : leur chargement (1 à 2 minutes sur CPU) ne doit pas
    consommer le budget de 60 s de la première demande."""
    from src.indexation import encodeur_image, encodeur_texte
    try:
        encodeur_texte.encoder_requete("préchargement")
        encodeur_image.encoder_textes(["préchargement"])
        evenement("encodeurs_prets")
    except Exception as e:
        evenement("prechargement_impossible", type_erreur=type(e).__name__)


@asynccontextmanager
async def cycle_de_vie(_: FastAPI):
    threading.Thread(target=_precharger, daemon=True).start()
    yield


app = FastAPI(title="MaintiDoc API", version="0.3-L3", lifespan=cycle_de_vie,
              description="Recherche multimodale et agent de maintenance, avec contrôle d'accès")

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


# -----------------------------------------------------------------------------
# Agent (livrable 3)
# -----------------------------------------------------------------------------
class Decision(BaseModel):
    decision: Literal["approuver", "modifier", "refuser"]
    empreinte: str = ""          # version du ticket affichée à l'écran, exigée pour approuver
    title: str = ""
    description: str = ""


# Fonctions « def » : FastAPI les exécute dans un fil séparé, l'API reste disponible pendant l'appel au modèle.
@app.post("/agent")
def demander(question: str = Form(""), photo: UploadFile | None = File(None),
             u: Utilisateur = Depends(utilisateur_courant), agent: ServiceAgent = Depends(service_agent)):
    contenu = photo.file.read(PHOTO_MAX_OCTETS + 1) if photo is not None else None
    if contenu and len(contenu) > PHOTO_MAX_OCTETS:
        raise HTTPException(413, "photo trop volumineuse (10 Mo maximum)")
    if not question.strip() and not contenu:
        raise HTTPException(400, "question ou photo requise")
    if len(question) > 2000:
        raise HTTPException(400, "question trop longue (2 000 caractères maximum)")
    try:
        photo_prete = preparer_photo(contenu) if contenu else None
    except (UnidentifiedImageError, OSError, ValueError):
        raise HTTPException(400, "photo illisible : format non reconnu") from None
    return agent.lancer(question, u.id, photo_prete)


@app.post("/agent/{demande_id}/decision")
def decider(demande_id: str, d: Decision, u: Utilisateur = Depends(utilisateur_courant),
            agent: ServiceAgent = Depends(service_agent)):
    try:
        return agent.decider(demande_id, u.id, d.decision, d.empreinte, d.title, d.description)
    except DemandeInconnue as e:
        raise HTTPException(404, str(e)) from None
    except ContenuModifie as e:
        raise HTTPException(409, str(e)) from None
    except ValidationError:
        raise HTTPException(422, "titre (3 à 120 caractères) ou description (10 à 2 000 caractères) invalide") from None
