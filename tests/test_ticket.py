"""Règles de création de ticket (partie 2.4), vérifiées sur le vrai serveur MCP et PostgreSQL."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from src.acces.jetons import emettre_approbation, emettre_identite, empreinte_ticket
from src.agent.client_mcp import OutilRefuse

TICKET = {"equipment_id": "POMPE-A-01", "title": "Fuite garniture", "description": "Fuite visible côté accouplement."}


def approuver(uid="tech_pompes", ticket=TICKET, **options) -> str:
    return emettre_approbation(uid, empreinte_ticket(ticket["equipment_id"], ticket["title"], ticket["description"]), **options)


def creer(client, jeton, uid="tech_pompes", **changements):
    return client.appeler("create_ticket", {**TICKET, **changements, "approval_token": jeton}, uid, 15)


@pytest.mark.parametrize("jeton", ["", "auto", "abc.def"])
def test_creation_refusee_sans_approbation(client_mcp, nb_tickets, jeton):
    avant = nb_tickets()
    with pytest.raises(OutilRefuse) as e:
        creer(client_mcp, jeton)
    assert e.value.code == "approbation_invalide"
    assert nb_tickets() == avant


@pytest.mark.parametrize("changement", [{"title": "Fuite garniture !"}, {"description": "Autre texte."},
                                        {"equipment_id": "POMPE-A-02"}])
def test_refus_apres_modification_du_contenu(client_mcp, nb_tickets, changement):
    avant = nb_tickets()
    with pytest.raises(OutilRefuse) as e:
        creer(client_mcp, approuver(), **changement)
    assert e.value.code == "approbation_invalide"
    assert nb_tickets() == avant


def test_refus_du_jeton_d_un_autre_utilisateur(client_mcp, nb_tickets):
    """resp_maintenance a le droit d'agir sur la pompe, mais pas avec l'approbation de tech_pompes."""
    avant = nb_tickets()
    with pytest.raises(OutilRefuse) as e:
        creer(client_mcp, approuver("tech_pompes"), uid="resp_maintenance")
    assert e.value.code == "approbation_invalide"
    assert nb_tickets() == avant


def test_pas_de_doublon_au_second_envoi(client_mcp, nb_tickets):
    avant, jeton = nb_tickets(), approuver()
    premier, second = creer(client_mcp, jeton), creer(client_mcp, jeton)
    assert premier["ticket_id"] == second["ticket_id"]
    assert (premier["deja_existant"], second["deja_existant"]) == (False, True)
    assert nb_tickets() == avant + 1


def test_pas_de_doublon_avec_envois_simultanes(client_mcp, nb_tickets):
    avant, jeton = nb_tickets(), approuver()
    with ThreadPoolExecutor(5) as fils:
        ids = {r["ticket_id"] for r in fils.map(lambda _: creer(client_mcp, jeton), range(5))}
    assert len(ids) == 1
    assert nb_tickets() == avant + 1


def test_jeton_expire_refuse(client_mcp, nb_tickets):
    avant = nb_tickets()
    with pytest.raises(OutilRefuse):
        creer(client_mcp, approuver(duree_s=-1))
    assert nb_tickets() == avant


def test_jeton_d_identite_refuse_comme_approbation(client_mcp, nb_tickets):
    avant = nb_tickets()
    with pytest.raises(OutilRefuse):
        creer(client_mcp, emettre_identite("tech_pompes"))
    assert nb_tickets() == avant


@pytest.mark.parametrize("outil", ["get_equipment_history", "get_open_tickets"])
def test_equipement_hors_groupe_refuse(client_mcp, outil):
    with pytest.raises(OutilRefuse) as interdit:
        client_mcp.appeler(outil, {"equipment_id": "COMP-V-01"}, "tech_pompes", 15)
    with pytest.raises(OutilRefuse) as inconnu:
        client_mcp.appeler(outil, {"equipment_id": "COMP-X-99"}, "tech_pompes", 15)
    assert interdit.value.code == inconnu.value.code == "acces_refuse"
    assert str(interdit.value) == str(inconnu.value)            # l'existence n'est pas révélée
    assert client_mcp.appeler(outil, {"equipment_id": "COMP-V-01"}, "tech_compresseurs", 15)["equipment_id"] == "COMP-V-01"


def test_ticket_hors_groupe_refuse_meme_approuve(client_mcp, nb_tickets):
    avant, ticket = nb_tickets(), {**TICKET, "equipment_id": "COMP-V-01"}
    with pytest.raises(OutilRefuse) as e:
        creer(client_mcp, approuver(ticket=ticket), equipment_id="COMP-V-01")
    assert e.value.code == "acces_refuse"
    assert nb_tickets() == avant


def test_utilisateur_inconnu_refuse_par_le_serveur(client_mcp):
    with pytest.raises(OutilRefuse) as e:
        client_mcp.appeler("get_open_tickets", {"equipment_id": "POMPE-A-01"}, "pirate", 15)
    assert e.value.code == "identite_invalide"
