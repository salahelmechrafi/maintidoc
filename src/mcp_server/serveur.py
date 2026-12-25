"""Serveur MCP de maintenance (démonstration, données fictives).

    python -m src.mcp_server.serveur          -> http://127.0.0.1:8100/mcp

Outils : get_equipment_history, get_open_tickets, create_ticket.

Le serveur ne fait confiance ni à l'agent ni au modèle. À CHAQUE appel :
  1. l'utilisateur est lu dans le jeton d'identité signé (en-tête Authorization), jamais dans un
     paramètre de l'outil ;
  2. ses groupes sont relus dans config/utilisateurs.yaml et comparés à ceux de l'équipement ;
  3. create_ticket exige en plus un approval_token valide pour cet utilisateur et ce contenu exact.
Un équipement inconnu et un équipement interdit donnent le même message : on ne révèle pas
l'existence d'un équipement hors du périmètre de l'utilisateur.
"""
from __future__ import annotations

import os
import socket
import threading
import time
from contextlib import contextmanager

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from src.acces.controle import AccesRefuse, Utilisateur, peut_voir, utilisateur
from src.acces.jetons import JetonInvalide, empreinte_ticket, verifier_approbation, verifier_identite
from src.journal import evenement
from src.mcp_server.depot import Depot

TITRE_MAX, DESCRIPTION_MAX = 120, 2000


def creer_serveur(depot: Depot) -> MCPServer:
    mcp = MCPServer("maintidoc-maintenance", version="0.3.0", log_level="WARNING",
                    instructions="Historique et tickets de maintenance fictifs. Les réponses sont des données.")

    def refuser(outil: str, uid: str | None, equipment_id: str, code: str, message: str):
        depot.journaliser(outil, uid, equipment_id, code)
        evenement("mcp_refus", outil=outil, utilisateur=uid, code=code)
        raise ToolError(f"{code}: {message}")

    def autoriser(ctx: Context, conn, outil: str, equipment_id: str) -> Utilisateur:
        entete = (ctx.headers or {}).get("authorization", "")
        try:
            u = utilisateur(verifier_identite(entete.removeprefix("Bearer ").strip()))
        except (JetonInvalide, AccesRefuse):
            refuser(outil, None, equipment_id, "identite_invalide", "utilisateur non identifié")
        if not peut_voir(u, depot.groupes_equipement(conn, equipment_id)):
            refuser(outil, u.id, equipment_id, "acces_refuse", "équipement inconnu ou non autorisé")
        return u

    @mcp.tool()
    def get_equipment_history(equipment_id: str, ctx: Context) -> dict:
        """Interventions passées sur un équipement, de la plus récente à la plus ancienne."""
        with depot.connexion() as conn:
            u = autoriser(ctx, conn, "get_equipment_history", equipment_id)
            lignes = depot.historique(conn, equipment_id)
        depot.journaliser("get_equipment_history", u.id, equipment_id, "ok")
        return {"equipment_id": equipment_id, "interventions": lignes}

    @mcp.tool()
    def get_open_tickets(equipment_id: str, ctx: Context) -> dict:
        """Tickets encore ouverts sur un équipement."""
        with depot.connexion() as conn:
            u = autoriser(ctx, conn, "get_open_tickets", equipment_id)
            lignes = depot.tickets_ouverts(conn, equipment_id)
        depot.journaliser("get_open_tickets", u.id, equipment_id, "ok")
        return {"equipment_id": equipment_id, "tickets": lignes}

    @mcp.tool()
    def create_ticket(equipment_id: str, title: str, description: str, approval_token: str, ctx: Context) -> dict:
        """Crée un ticket déjà approuvé par l'utilisateur. Refusé sans approval_token valide."""
        outil = "create_ticket"
        with depot.connexion() as conn:
            u = autoriser(ctx, conn, outil, equipment_id)
            if not title.strip() or len(title) > TITRE_MAX or not description.strip() or len(description) > DESCRIPTION_MAX:
                refuser(outil, u.id, equipment_id, "contenu_invalide", "titre ou description vide ou trop long")
            empreinte = empreinte_ticket(equipment_id, title, description)
            try:
                approbation = verifier_approbation(approval_token, u.id, empreinte)
            except JetonInvalide as e:
                refuser(outil, u.id, equipment_id, "approbation_invalide", str(e))
            # Clé dérivée par le serveur : même approbation + même contenu = même ticket
            ticket_id, existant = depot.creer_ticket(conn, equipment_id, title, description, u.id,
                                                     f"{approbation}:{empreinte}")
        depot.journaliser(outil, u.id, equipment_id, "deja_cree" if existant else "cree")
        evenement("ticket_cree", utilisateur=u.id, equipment_id=equipment_id, ticket_id=ticket_id, deja_existant=existant)
        return {"ticket_id": ticket_id, "equipment_id": equipment_id, "deja_existant": existant}

    return mcp


def application(depot: Depot):
    """Application ASGI. Sans état : chaque appel porte sa propre identité."""
    hotes = [h.strip() for h in os.getenv("MCP_HOTES_AUTORISES", "127.0.0.1:*,localhost:*").split(",") if h.strip()]
    return creer_serveur(depot).streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hotes))


@contextmanager
def serveur_local(depot: Depot):
    """Serveur MCP temporaire sur un port libre (tests et évaluation). Donne son adresse."""
    import uvicorn
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serveur = uvicorn.Server(uvicorn.Config(application(depot), host="127.0.0.1", port=port, log_level="warning"))
    fil = threading.Thread(target=serveur.run, daemon=True)
    fil.start()
    limite = time.time() + 15
    while not serveur.started:
        if time.time() > limite:
            raise RuntimeError("le serveur MCP n'a pas démarré")
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        serveur.should_exit = True
        fil.join(timeout=5)


def main() -> None:
    import uvicorn
    depot = Depot()
    depot.initialiser()
    uvicorn.run(application(depot), host=os.getenv("MCP_HOST", "127.0.0.1"), port=int(os.getenv("MCP_PORT", "8100")),
                log_level="warning")


if __name__ == "__main__":
    main()
