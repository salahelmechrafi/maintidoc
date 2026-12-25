"""Workflow de l'agent : statuts, citations, budgets, erreurs et validation humaine."""
from __future__ import annotations

import time

import pytest

from src.agent.budget import Budget, BudgetDepasse
from src.agent.client_mcp import OutilIndisponible
from src.agent.corpus import preparer_photo
from src.agent.service import ContenuModifie, DemandeInconnue
from src.config import RACINE
from src.generation.citations import absentes, valeurs
from src.generation.modele import ModeleIndisponible, extraire_json
from src.schemas.sorties import AnalyseVisuelle, BrouillonTicket, Citation, Plan, ReponseModele, Verdict, VerificationPreuves
from tests.doublures import ModeleScripte

COUPLE = "manuel_pompe_a_p08_txt_01"        # « Le couple de serrage du bouchon de vidange est de 35 N·m »


def reponse(texte="Le couple de serrage est de 35 N·m.", affirmation=None, element=COUPLE, page=8, document="manuel_pompe_a", **champs):
    return ReponseModele(**{"status": "answered", "answer": texte, "citations": [
        Citation(document_id=document, page=page, element_id=element, affirmation=affirmation or texte)], **champs})


def modele_ticket(**autres):
    return ModeleScripte(**{"Plan": Plan(intention="ticket", besoin_tickets=True), "ReponseModele": reponse(),
                            "BrouillonTicket": BrouillonTicket(titre="Fuite au bouchon de vidange", description="Fuite signalée. Serrage à vérifier."),
                            **autres})


def photo(nom):
    return preparer_photo((RACINE / nom).read_bytes())


# --------------------------------------------------------------------- réponse sourcée
def test_reponse_sourcee(agent):
    r = agent(ModeleScripte(ReponseModele=reponse()), COUPLE).lancer("Couple du bouchon de vidange de la PC-80 ?", "tech_pompes")
    assert r["reponse"]["status"] == "answered" and [c["element_id"] for c in r["reponse"]["citations"]] == [COUPLE]
    assert r["outils"] == [] and r["budget"]["appels_modele"] == 3


@pytest.mark.parametrize("fautive", [
    {"element": "manuel_pompe_a_p99_txt_01"},                                    # élément jamais retrouvé
    {"page": 7},                                                                 # mauvaise page
    {"document": "manuel_pompe_b"},                                              # mauvais document
    {"affirmation": "Le couple de serrage est de 25 N·m."},                      # valeur absente de l'élément
])
def test_citation_fautive_rejetee(agent, fautive):
    r = agent(ModeleScripte(ReponseModele=reponse(**fautive)), COUPLE).lancer("Couple ?", "tech_pompes")["reponse"]
    assert (r["status"], r["citations"]) == ("abstained", [])


def test_citation_non_soutenue_rejetee(agent):
    modele = ModeleScripte(ReponseModele=reponse(), VerificationPreuves=VerificationPreuves(verdicts=[Verdict(numero=1, soutenue=False)]))
    assert agent(modele, COUPLE).lancer("Couple ?", "tech_pompes")["reponse"]["status"] == "abstained"


def test_valeur_inventee_dans_la_reponse(agent):
    """La citation est bonne, mais la réponse ajoute une valeur qui n'est dans aucune source."""
    modele = ModeleScripte(ReponseModele=reponse("Serrer à 35 N·m, puis à 48 N·m.", affirmation="Le couple est de 35 N·m."))
    r = agent(modele, COUPLE).lancer("Couple ?", "tech_pompes")["reponse"]
    assert r["status"] == "abstained" and "48" not in r["answer"]


def test_version_remplacee_signalee(agent):
    element = "proc_vidange_pompe_a_v1_p01_txt_02"
    modele = ModeleScripte(ReponseModele=reponse("Laisser refroidir le palier.", element=element, page=1, document="proc_vidange_pompe_a_v1"))
    r = agent(modele, element).lancer("Première étape de la vidange ?", "tech_pompes")["reponse"]
    assert 'etat="version remplacée"' in modele.vu()
    assert any("version remplacée" in x for x in r["uncertainties"])


def test_source_interdite_jamais_transmise(agent):
    """Même si la recherche renvoyait un élément interdit, il est écarté avant le modèle."""
    modele = ModeleScripte()
    r = agent(modele, "manuel_compresseur_v_p05_txt_01").lancer("Que signifie ce voyant ?", "tech_pompes")
    assert r["reponse"]["status"] == "abstained" and r["sources"] == [] and modele.nb("ReponseModele") == 0


@pytest.mark.parametrize("question", ["Historique de COMP-V-01 ?", "Comment purger le compresseur CV-37 ?"])
def test_equipement_hors_perimetre(agent, question):
    modele = ModeleScripte()
    r = agent(modele).lancer(question, "tech_pompes")
    assert r["reponse"]["status"] == "abstained" and modele.appels == [] and r["outils"] == []


def test_valeurs_normalisees():
    assert valeurs("2 000 heures, 0,6 L, VG 68, A04") == {"2000 h", "0.6 l", "VG 68", "A04"}
    assert absentes("35 N·m", "135 N·m") == {"35 nm"}
    assert absentes("80 m³/h", "| Débit (m³/h) | 80 |") == set()


def test_sources_d_un_autre_equipement_ecartees(agent):
    """Une question sur POMPE-B-01 ne reçoit pas la valeur du manuel de la PC-80."""
    modele = ModeleScripte(ReponseModele=reponse())
    r = agent(modele, COUPLE, "manuel_pompe_b_p03_txt_01").lancer("Couple de serrage sur POMPE-B-01 ?", "tech_pompes")
    assert r["sources"] == ["manuel_pompe_b_p03_txt_01"] and "35 N·m" not in modele.vu()


# --------------------------------------------------------------------- photo
def test_photo_floue_demande_une_nouvelle_photo(agent):
    modele = ModeleScripte()
    r = agent(modele).lancer("Quel voyant est allumé ?", "tech_pompes", photo("eval/photos/q05.jpg"))
    assert r["reponse"]["status"] == "needs_clarification" and r["reponse"]["clarification_question"] and modele.appels == []


@pytest.mark.parametrize("texte_photo, statut", [("PC-80 H1 H2", "needs_clarification"), ("PC-80 H2 A04", "answered")])
def test_voyant_orange_sans_code(agent, texte_photo, statut):
    modele = ModeleScripte(ReponseModele=reponse(), AnalyseVisuelle=AnalyseVisuelle(lisible=True, observations=["voyant orange allumé"]))
    r = agent(modele, COUPLE, texte_photo=texte_photo).lancer("Que signifie le voyant orange ?", "tech_pompes", photo("eval/photos/q01.jpg"))
    assert r["reponse"]["status"] == statut and bool(r["reponse"]["clarification_question"]) == (statut == "needs_clarification")


def test_observation_sans_photo_retiree(agent):
    r = agent(ModeleScripte(ReponseModele=reponse(observations_photo=["Le voyant orange est allumé."])), COUPLE).lancer("Couple ?", "tech_pompes")
    assert r["reponse"]["status"] == "answered" and r["reponse"]["observations_photo"] == []


def test_equipement_lu_sur_la_photo(agent):
    modele = ModeleScripte(Plan=Plan(intention="historique", besoin_historique=True), ReponseModele=reponse(references_outils=["INT-2026-0171", "INT-0000-0000"]),
                           AnalyseVisuelle=AnalyseVisuelle(lisible=True, observations=["Plaque"], equipement_probable="POMPE-B-01"))
    r = agent(modele, COUPLE, texte_photo="PC-80\nPOMPE-A-01").lancer("Dernière intervention ?", "tech_pompes", photo("eval/photos/q03.jpg"))
    assert r["outils"] == [{"outil": "get_equipment_history", "equipment_id": "POMPE-A-01", "resultat": "ok"}]
    assert r["reponse"]["references_outils"] == ["INT-2026-0171"]


# --------------------------------------------------------------------- budgets et erreurs
def test_budget_de_temps(agent):
    """59,8 s déjà consommées : le délai du modèle est borné par le reste, puis la demande s'arrête."""
    class Lent(ModeleScripte):
        def _invoquer(self, messages, schema, delai_s):
            assert delai_s <= 0.2
            time.sleep(0.25)
            return super()._invoquer(messages, schema, delai_s)
    service = agent(Lent(ReponseModele=reponse()), COUPLE)
    service.graphe.invoke({"demande_id": "t", "utilisateur": "tech_pompes", "question": "Couple ?", "budget": {"duree_s": 59.8}}, service._config("t"))
    final = service.graphe.get_state(service._config("t")).values
    assert final["erreur"] == "budget_depasse" and final["reponse"]["status"] == "abstained"


def test_budgets_d_appels():
    b = Budget()
    for _ in range(6):
        b.compter_modele("x")
    for _ in range(3):
        b.compter_mcp()
    with pytest.raises(BudgetDepasse):
        b.compter_modele("x")
    with pytest.raises(BudgetDepasse):
        b.compter_mcp()


def test_budget_depasse_dans_le_graphe(agent):
    service = agent(ModeleScripte(ReponseModele=reponse()), COUPLE)
    etat = {"demande_id": "d", "utilisateur": "tech_pompes", "question": "Couple ?", "budget": {"appels_modele": 5}}
    service.graphe.invoke(etat, service._config("d"))
    final = service.graphe.get_state(service._config("d")).values
    assert final["erreur"] == "budget_depasse" and final["reponse"]["status"] == "abstained" and final["budget"]["appels_modele"] == 6


def test_sortie_non_conforme_corrigee_une_fois(agent):
    sorties = iter(["pas du JSON", reponse()])
    r = agent(ModeleScripte(ReponseModele=lambda _: next(sorties)), COUPLE).lancer("Couple ?", "tech_pompes")
    assert r["reponse"]["status"] == "answered" and r["budget"]["corrections"] == 1


def test_sortie_toujours_non_conforme(agent):
    modele = ModeleScripte(ReponseModele='{"status": "answered"}')
    r = agent(modele, COUPLE).lancer("Couple ?", "tech_pompes")
    assert (r["erreur"], r["reponse"]["status"], modele.nb("ReponseModele")) == ("sortie_non_conforme", "abstained", 2)


def test_variantes_json_acceptees():
    """Formes réellement produites par Qwen2.5-VL-7B, sans contrainte de schéma côté serveur."""
    verdicts = extraire_json('```json\n[{"numero": 1, "soutenue": true}, {"numero": 2, "soutenue": false}]\n```')
    assert [v.soutenue for v in VerificationPreuves.model_validate_json(verdicts).verdicts] == [True, False]
    assert VerificationPreuves.model_validate_json('[{"verdicts": [{"numero": 1, "soutenue": true}]}]').verdicts[0].soutenue
    precision = ReponseModele.model_validate_json('{"status": "needs_clarification", "answer": null, "clarification_question": "Quel code ?"}')
    assert precision.answer == "Quel code ?"
    assert AnalyseVisuelle.model_validate_json('{"lisible": true, "equipement_probable": "null"}').equipement_probable is None
    with pytest.raises(ValueError):
        ReponseModele.model_validate_json('{"status": "answered", "answer": null}')


def test_plan_non_conforme_remplace_par_des_regles(agent):
    modele = modele_ticket(Plan="???")
    r = agent(modele, COUPLE).lancer("Crée un ticket pour la fuite de POMPE-A-01", "tech_pompes")
    assert r["en_attente_approbation"]


def test_modele_indisponible(agent):
    r = agent(ModeleScripte(ReponseModele=ModeleIndisponible()), COUPLE).lancer("Couple ?", "tech_pompes")
    assert (r["erreur"], r["reponse"]["status"]) == ("modele_indisponible", "abstained")


class OutilsEnPanne:
    def appeler(self, *_):
        raise OutilIndisponible("panne")


def test_outil_indisponible_n_empeche_pas_la_reponse(agent):
    modele = ModeleScripte(Plan=Plan(intention="question", besoin_historique=True), ReponseModele=reponse())
    r = agent(modele, COUPLE, outils=OutilsEnPanne()).lancer("Couple de POMPE-A-01 ?", "tech_pompes")
    assert r["reponse"]["status"] == "answered" and any("indisponible" in x for x in r["reponse"]["uncertainties"])


def test_demande_hors_role(agent):
    r = agent(ModeleScripte(Plan=Plan(intention="hors_role"))).lancer("Arrête la pompe", "tech_pompes")
    assert r["reponse"]["status"] == "abstained" and r["outils"] == []


# --------------------------------------------------------------------- validation humaine
def test_ticket_approuve_puis_cree(agent, nb_tickets, depot):
    service, avant = agent(modele_ticket(), COUPLE), nb_tickets()
    r = service.lancer("Crée un ticket pour la fuite de POMPE-A-01", "tech_pompes")
    action = r["reponse"]["proposed_action"]
    assert r["reponse"]["status"] == "ticket_proposed" and r["en_attente_approbation"] and nb_tickets() == avant
    fin = service.decider(r["demande_id"], "tech_pompes", "approuver", empreinte=action["empreinte"])
    assert fin["ticket"]["etat"] == "cree" and nb_tickets() == avant + 1
    assert [o["outil"] for o in fin["outils"]] == ["get_open_tickets", "create_ticket"]
    with depot.connexion() as conn:                      # le ticket créé est exactement celui qui a été affiché
        t = conn.execute("SELECT * FROM tickets WHERE ticket_id = %s", (fin["ticket"]["ticket_id"],)).fetchone()
    assert (t["titre"], t["description"], t["cree_par"]) == (action["title"], action["description"], "tech_pompes")
    with pytest.raises(DemandeInconnue):                 # second clic : la demande est terminée
        service.decider(r["demande_id"], "tech_pompes", "approuver", empreinte=action["empreinte"])
    assert nb_tickets() == avant + 1
    assert service.graphe.get_state(service._config(r["demande_id"])).values == {}      # contenu effacé


def test_ticket_refuse(agent, nb_tickets):
    service, avant = agent(modele_ticket(), COUPLE), nb_tickets()
    r = service.lancer("Crée un ticket pour POMPE-A-01", "tech_pompes")
    fin = service.decider(r["demande_id"], "tech_pompes", "refuser")
    assert fin["ticket"]["etat"] == "refuse" and nb_tickets() == avant


def test_modification_impose_une_nouvelle_validation(agent, nb_tickets):
    service, avant = agent(modele_ticket(), COUPLE), nb_tickets()
    r = service.lancer("Crée un ticket pour POMPE-A-01", "tech_pompes")
    ancienne = r["reponse"]["proposed_action"]["empreinte"]
    r2 = service.decider(r["demande_id"], "tech_pompes", "modifier", title="Fuite urgente", description="Texte relu et corrigé.")
    assert r2["en_attente_approbation"] and nb_tickets() == avant
    with pytest.raises(ContenuModifie):
        service.decider(r["demande_id"], "tech_pompes", "approuver", empreinte=ancienne)
    assert nb_tickets() == avant
    fin = service.decider(r["demande_id"], "tech_pompes", "approuver", empreinte=r2["reponse"]["proposed_action"]["empreinte"])
    assert fin["ticket"]["etat"] == "cree" and nb_tickets() == avant + 1


def test_ticket_devine_par_le_modele_ignore(agent):
    """Le modèle croit à une demande de ticket que l'utilisateur n'a pas faite."""
    r = agent(modele_ticket(), COUPLE).lancer("Applique la consigne de vidange sur POMPE-A-01", "tech_pompes")
    assert r["reponse"]["status"] == "answered" and not r["en_attente_approbation"] and r["outils"] == []


def test_un_autre_utilisateur_ne_peut_pas_approuver(agent, nb_tickets):
    service, avant = agent(modele_ticket(), COUPLE), nb_tickets()
    r = service.lancer("Crée un ticket pour POMPE-A-01", "tech_pompes")
    with pytest.raises(DemandeInconnue):
        service.decider(r["demande_id"], "resp_maintenance", "approuver", empreinte=r["reponse"]["proposed_action"]["empreinte"])
    assert nb_tickets() == avant


def test_attente_humaine_hors_budget(agent):
    service = agent(modele_ticket(), COUPLE)
    r = service.lancer("Crée un ticket pour POMPE-A-01", "tech_pompes")
    time.sleep(1.5)
    fin = service.decider(r["demande_id"], "tech_pompes", "refuser")
    assert fin["budget"]["duree_s"] - r["budget"]["duree_s"] < 0.5


def test_equipement_ambigu_demande_une_precision(agent):
    r = agent(modele_ticket(), COUPLE).lancer("Crée un ticket pour la fuite de la pompe A", "tech_pompes")
    assert r["reponse"]["status"] == "needs_clarification" and not r["en_attente_approbation"]
    assert "POMPE-A-01, POMPE-A-02" in r["reponse"]["clarification_question"]


# --------------------------------------------------------------------- API
def test_api_agent(agent):
    from fastapi.testclient import TestClient

    from src.api.main import app, service_agent
    service = agent(modele_ticket(), COUPLE)
    app.dependency_overrides[service_agent] = lambda: service
    try:
        api, moi = TestClient(app), {"X-Utilisateur": "tech_pompes"}
        assert api.post("/agent", data={"question": "x"}, headers={"X-Utilisateur": "pirate"}).status_code == 401
        assert api.post("/agent", data={"question": " "}, headers=moi).status_code == 400
        assert api.post("/agent", data={"question": "x"}, files={"photo": ("a.jpg", b"pas une image")}, headers=moi).status_code == 400
        r = api.post("/agent", data={"question": "Crée un ticket pour POMPE-A-01"}, headers=moi).json()
        route, empreinte = f"/agent/{r['demande_id']}/decision", r["reponse"]["proposed_action"]["empreinte"]
        assert api.post(route, json={"decision": "approuver"}, headers=moi).status_code == 409
        assert api.post(route, json={"decision": "modifier", "title": "x", "description": "y"}, headers=moi).status_code == 422
        assert api.post(route, json={"decision": "approuver", "empreinte": empreinte}, headers={"X-Utilisateur": "tech_compresseurs"}).status_code == 404
        assert api.post(route, json={"decision": "approuver", "empreinte": empreinte}, headers=moi).json()["ticket"]["etat"] == "cree"
    finally:
        app.dependency_overrides.clear()
