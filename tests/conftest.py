"""Fixtures communes du livrable 3 : serveur MCP réel, sur un schéma PostgreSQL jetable."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("SIGNATURE_SECRET", "secret-de-test-sans-valeur-0123456789abcdef")
os.environ.setdefault("MLFLOW_ACTIF", "false")


@pytest.fixture(scope="session")
def depot():
    from src.mcp_server.depot import Depot
    d = Depot("maintenance_test")
    try:
        d.supprimer_schema()
        d.initialiser()
    except Exception as e:
        pytest.skip(f"PostgreSQL injoignable (docker compose up -d postgres ?) : {type(e).__name__}")
    yield d
    d.supprimer_schema()


@pytest.fixture(scope="session")
def client_mcp(depot):
    """Le vrai serveur, joint par HTTP : les tests passent par les mêmes contrôles que l'agent."""
    from src.agent.client_mcp import ClientMCP
    from src.mcp_server.serveur import serveur_local
    with serveur_local(depot) as url:
        yield ClientMCP(url)


@pytest.fixture
def nb_tickets(depot):
    """Fonction qui compte les tickets réellement présents dans la base."""
    def compter() -> int:
        with depot.connexion() as conn:
            return conn.execute("SELECT count(*) AS n FROM tickets").fetchone()["n"]
    return compter


@pytest.fixture(scope="session")
def corpus_ingere():
    """Le corpus doit être dans PostgreSQL (les index Qdrant ne sont pas nécessaires)."""
    from src.ingestion import stockage
    try:
        with stockage.connexion_postgres() as conn:
            n = conn.execute("SELECT count(*) FROM elements").fetchone()[0]
    except Exception as e:
        pytest.skip(f"corpus non ingéré (python scripts/ingest.py --corpus corpus/) : {type(e).__name__}")
    assert n, "corpus vide : lancer scripts/ingest.py"


@pytest.fixture
def agent(client_mcp, corpus_ingere):
    """Construit un agent : agent(modele, "element_id", ..., outils=...)."""
    from langgraph.checkpoint.memory import InMemorySaver

    from src.agent.service import ServiceAgent
    from tests.doublures import CorpusTest

    def construire(modele, *elements, texte_photo="", outils=None):
        return ServiceAgent(CorpusTest(*elements, texte_photo=texte_photo), modele, outils or client_mcp, InMemorySaver())
    return construire
