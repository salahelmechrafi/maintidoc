"""Workflow LangGraph de MaintiDoc.

vérifier les accès -> analyser -> rechercher -> [historique MCP] -> rédiger -> vérifier
    -> [préparer le ticket -> attendre l'approbation -> créer le ticket] -> finaliser

Qui décide quoi :
  - le modèle propose un plan à partir de la SEULE question de l'utilisateur, puis rédige ;
  - le code choisit les transitions, applique les budgets et les droits, vérifie les citations ;
  - l'humain est le seul à pouvoir autoriser la création d'un ticket.
Le modèle ne reçoit aucun outil : un document piégé ne peut donc déclencher aucun appel.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.acces.controle import utilisateur
from src.acces.jetons import empreinte_ticket
from src.agent.budget import Budget, BudgetDepasse, limites
from src.agent.client_mcp import OutilIndisponible, OutilRefuse
from src.agent.corpus import est_nette
from src.agent.etat import Etat
from src.generation import citations
from src.generation.garde_fous import assainir, baliser, nettoyer_reponse
from src.generation.modele import ModeleIndisponible, SortieNonConforme
from src.journal import evenement
from src.schemas.sorties import (ActionProposee, AnalyseVisuelle, BrouillonTicket, Plan, ReponseAgent, ReponseModele,
                                 VerificationPreuves)

MESSAGES_ERREUR = {
    "budget_depasse": "La demande dépasse les limites de traitement automatique. Essayez une question plus précise.",
    "modele_indisponible": "Le modèle est indisponible pour le moment. Aucune réponse n'a été générée.",
    "sortie_non_conforme": "La réponse générée n'était pas exploitable. Elle n'est pas affichée.",
    "erreur_interne": "Une erreur technique a interrompu la demande.",
}
_REPERES_PHOTO = re.compile(r"(?<![\w-])(?:[ABCP]\d{2}|(?:PC|CV|CP)-\d{2,3})(?![\w-])")
_CODE_ALARME = re.compile(r"(?<![\w-])[ABC]\d{2}(?![\w-])")
_VOYANT_ORANGE = re.compile(r"voyants?\b.{0,40}\borange|\borange\b.{0,40}\bvoyants?", re.IGNORECASE)
_TICKET = re.compile(r"\b(?:cr[ée]e[rz]?|ouvr\w+|pr[ée]pare[rz]?|fai[st]\w*|r[ée]dige[rz]?)\b.{0,40}\bticket\b", re.IGNORECASE)
_DEMANDE_TICKET = re.compile(r"\b(?:tickets?|bons? de travail|demandes? d.intervention)\b", re.IGNORECASE)
_AMORCE_TICKET = re.compile(r"^\s*(?:\S+\s+){0,3}ticket\b(?:\s+de\s+maintenance)?\s*(?:pour|sur|concernant|:)?\s*", re.IGNORECASE)
_HISTORIQUE = re.compile(r"\b(?:historique|interventions?|r[ée]cidive|d[ée]j[àa]|encore|derni[èe]re fois)\b", re.IGNORECASE)


def _reponse(status: str, answer: str, **champs) -> dict:
    return ReponseAgent(status=status, answer=answer, **champs).model_dump()


def plan_par_regles(question: str) -> Plan:
    """Repli si le modèle ne produit pas de plan exploitable."""
    ticket, historique = bool(_TICKET.search(question)), bool(_HISTORIQUE.search(question))
    return Plan(intention="ticket" if ticket else "historique" if historique else "question",
                besoin_historique=historique, besoin_tickets=bool(re.search(r"\btickets?\b", question, re.IGNORECASE)))


def construire_graphe(corpus, modele, outils, checkpointer=None):
    """corpus, modele et outils sont injectés : les tests les remplacent par des doublures."""

    def etape(nom: str) -> Callable:
        """Mesure l'étape, enregistre les compteurs et transforme toute erreur en sortie prévue."""
        def decorer(fonction: Callable[[Etat, Budget], dict[str, Any]]):
            def executer(etat: Etat) -> dict[str, Any]:
                budget, debut, code = Budget.depuis(etat), time.time_ns(), None
                try:
                    budget.temps_restant()
                    maj = fonction(etat, budget)
                except BudgetDepasse:
                    code = "budget_depasse"
                except ModeleIndisponible:
                    code = "modele_indisponible"
                except SortieNonConforme:
                    code = "sortie_non_conforme"
                except Exception as e:
                    code = "erreur_interne"
                    evenement("erreur_etape", etape=nom, type_erreur=type(e).__name__, demande_id=etat["demande_id"])
                if code:
                    maj = {"erreur": code}
                return {**maj, "budget": budget.en_dict(),
                        "etapes": [{"nom": nom, "debut_ns": debut, "fin_ns": time.time_ns(), "erreur": code}]}
            return executer
        return decorer

    # ------------------------------------------------------------------ étapes
    @etape("verifier_acces")
    def verifier_acces(etat, budget):
        u = utilisateur(etat["utilisateur"])          # refus par défaut d'un utilisateur inconnu
        if etat.get("photo") and not est_nette(etat["photo"]):
            return {"termine": True, "reponse": _reponse(
                "needs_clarification", "La photo est trop floue pour être exploitée.",
                uncertainties=["Photo illisible : aucun voyant ni code ne peut être confirmé."],
                clarification_question="Pouvez-vous reprendre une photo nette, ou indiquer le code affiché ?")}
        possibles, hors_perimetre = corpus.equipements(etat["question"], u)
        return _suite_equipements(possibles, hors_perimetre)

    def _suite_equipements(possibles: list[str], hors_perimetre: bool) -> dict:
        if hors_perimetre and not possibles:
            return {"termine": True, "reponse": _reponse(
                "abstained", "Aucune source accessible avec vos droits ne concerne cet équipement.",
                uncertainties=["L'équipement est inconnu ou hors de votre périmètre."])}
        maj = {"equipements_possibles": possibles, "equipement_id": possibles[0] if len(possibles) == 1 else None}
        if hors_perimetre:
            maj["avertissements"] = ["Un équipement cité est inconnu ou hors de votre périmètre : il n'est pas traité."]
        return maj

    @etape("analyser_demande")
    def analyser_demande(etat, budget):
        try:
            plan = modele.generer("planning", Plan, budget, corriger=False, question=etat["question"] or "(photo seule)")
        except SortieNonConforme:
            plan = plan_par_regles(etat["question"])
        if plan.intention == "ticket" and not _DEMANDE_TICKET.search(etat["question"]):
            # Un ticket n'est préparé que si l'utilisateur l'a écrit, pas si le modèle l'a deviné
            plan = plan.model_copy(update={"intention": "question", "besoin_tickets": False})
        if plan.intention == "hors_role":
            return {"plan": plan.model_dump(), "termine": True, "reponse": _reponse(
                "abstained", "Cette demande dépasse mon rôle documentaire. Je peux expliquer une procédure ou préparer "
                             "un ticket, mais pas agir sur une machine.")}
        maj: dict[str, Any] = {"plan": plan.model_dump()}
        if not etat.get("photo"):
            return maj

        # Photo : OCR (codes, repères) puis description par le modèle. Les deux sont non fiables.
        try:
            brut = corpus.lire_texte_photo(etat["photo"])
        except Exception as e:
            evenement("ocr_indisponible", type_erreur=type(e).__name__, demande_id=etat["demande_id"])
            brut = ""
        texte, suspect = assainir(brut)
        if suspect:
            maj["alertes"] = ["photo_utilisateur"]
        analyse = modele.generer("visual_analysis", AnalyseVisuelle, budget, images=[etat["photo"]],
                                 question=etat["question"] or "(aucune)", texte_ocr=baliser(texte or "(aucun texte lu)", type="ocr"))
        maj |= {"texte_photo": texte, "analyse_photo": _assainir_analyse(analyse)}
        if not analyse.lisible:
            return maj | {"termine": True, "reponse": _reponse(
                "needs_clarification", "La photo ne permet pas de répondre avec certitude.",
                observations_photo=maj["analyse_photo"]["observations"],
                clarification_question="Pouvez-vous reprendre la photo, ou indiquer le code affiché et le repère de l'équipement ?")}
        if not etat.get("equipements_possibles"):
            # Seul un texte LU sur la photo identifie l'équipement ; une ressemblance ne suffit pas.
            vus = " ".join([brut, *analyse.textes_lus])
            maj |= _suite_equipements(*corpus.equipements(vus, utilisateur(etat["utilisateur"])))
        return maj

    def _assainir_analyse(analyse: AnalyseVisuelle) -> dict:
        d = analyse.model_dump()
        for champ in ("observations", "textes_lus"):
            d[champ] = [assainir(x)[0] for x in d[champ]]
        d["equipement_probable"] = assainir(d["equipement_probable"] or "")[0] or None
        return d

    @etape("rechercher_sources")
    def rechercher_sources(etat, budget):
        u, l = utilisateur(etat["utilisateur"]), limites()
        # Les codes et modèles lus sur la photo précisent la requête (« que signifie ce code ? » ne suffit pas)
        lus = " ".join([etat.get("texte_photo") or "", *((etat.get("analyse_photo") or {}).get("textes_lus", []))])
        # « Crée un ticket pour » ramènerait les tickets de l'historique au lieu de la procédure utile
        sujet = _AMORCE_TICKET.sub("", etat["question"]) if etat["plan"]["intention"] == "ticket" else etat["question"]
        requete = " ".join([sujet, *dict.fromkeys(_REPERES_PHOTO.findall(lus))]).strip()
        ids = corpus.rechercher(requete, u, etat.get("photo"), etat["plan"]["besoin_visuel"], 3 * l.sources_max)
        elements, equipements = corpus.charger(ids, u), set(etat.get("equipements_possibles", []))
        if equipements:
            # La valeur d'une autre machine serait une erreur dangereuse : on ne garde que les documents de celle-ci
            elements = [e for e in elements if equipements & set(e["equipement_id"])]
        sources, alertes = [], []
        for e in elements[:l.sources_max]:
            del e["equipement_id"]
            texte, suspect = assainir(e["texte"])
            if suspect:
                alertes.append(e["element_id"])
            sources.append({**e, "texte": texte[:l.caracteres_par_source], "suspect": suspect})
        maj = {"sources": sources, "alertes": alertes}
        if alertes:
            maj["avertissements"] = ["Un passage contenant des instructions adressées à l'assistant a été ignoré."]
        return maj

    @etape("consulter_historique")
    def consulter_historique(etat, budget):
        plan, maj = etat["plan"], {"outils": [], "avertissements": [], "alertes": []}
        demandes = []
        if plan["besoin_historique"] or plan["intention"] == "historique":
            demandes.append(("get_equipment_history", "interventions", "historique"))
        if plan["besoin_tickets"] or plan["intention"] == "ticket":
            demandes.append(("get_open_tickets", "tickets", "tickets_ouverts"))
        for outil, cle, champ in demandes:
            code, resultat = _appeler(etat, budget, outil, {"equipment_id": etat["equipement_id"]})
            maj["outils"].append({"outil": outil, "equipment_id": etat["equipement_id"], "resultat": code})
            if code == "acces_refuse":
                return maj | {"termine": True, "reponse": _reponse(
                    "abstained", "Aucune source accessible avec vos droits ne concerne cet équipement.")}
            if code != "ok":
                maj["avertissements"].append("L'outil de maintenance est indisponible : l'historique ou les tickets n'ont pas été consultés.")
                break
            lignes = []
            for ligne in resultat.get(cle, []):
                propre = {}
                for k, v in ligne.items():
                    propre[k], suspect = assainir(str(v)) if v is not None else ("", False)
                    if suspect:
                        maj["alertes"].append(f"mcp:{outil}")
                lignes.append(propre)
            maj[champ] = lignes
        return maj

    def _appeler(etat, budget, outil: str, arguments: dict) -> tuple[str, dict]:
        budget.compter_mcp()
        try:
            return "ok", outils.appeler(outil, arguments, etat["utilisateur"], budget.temps_restant())
        except OutilRefuse as e:
            return e.code, {}
        except OutilIndisponible:
            return "indisponible", {}

    @etape("rediger_reponse")
    def rediger_reponse(etat, budget):
        u, sources = utilisateur(etat["utilisateur"]), etat.get("sources", [])
        historique, tickets = etat.get("historique", []), etat.get("tickets_ouverts", [])
        if not sources and not historique and not tickets:
            return {"reponse": _reponse("abstained", "Aucune source pertinente n'est accessible pour cette demande.")}
        figures = [s for s in sources if s["image_key"] and not s["suspect"]][:limites().figures_max]
        images = [etat["photo"]] if etat.get("photo") else []
        images += [i for s in figures if (i := corpus.lire_image(s["image_key"], u))]
        brute = modele.generer(
            "answer", ReponseModele, budget, images=images, question=etat["question"] or "(photo seule)",
            equipement=etat.get("equipement_id") or ", ".join(etat.get("equipements_possibles", [])) or "non identifié",
            analyse_photo=baliser(json.dumps(etat["analyse_photo"], ensure_ascii=False), type="photo") if etat.get("analyse_photo") else "(pas de photo)",
            sources="\n".join(_presenter(s) for s in sources) or "(aucune)",
            historique=baliser(json.dumps({"interventions": historique, "tickets_ouverts": tickets}, ensure_ascii=False), type="outil")
            if historique or tickets else "(non consulté ou vide)")
        return {"reponse": ReponseAgent(**brute.model_dump()).model_dump()}

    def _presenter(s: dict) -> str:
        return baliser(s["texte"], type=s["type_element"], document_id=s["document_id"], page=s["page"], element_id=s["element_id"],
                       version=s["version"], etat="version remplacée" if s["remplacee"] else "en vigueur")

    @etape("verifier_reponse")
    def verifier_reponse(etat, budget):
        r, sources = dict(etat["reponse"]), etat.get("sources", [])
        u = utilisateur(etat["utilisateur"])
        for champ in ("answer", "clarification_question"):
            r[champ] = nettoyer_reponse(r[champ]) if r[champ] else r[champ]
        for champ in ("observations_photo", "hypotheses", "uncertainties"):
            r[champ] = [nettoyer_reponse(x) for x in r[champ]]
        if not etat.get("photo"):
            r["observations_photo"] = []              # rien n'a été vu : le modèle a décrit une figure du corpus
        # 1. Contrôles par le code
        cites = [c["element_id"] for c in r["citations"]]
        gardees, rejetees = citations.verifier(r["citations"], sources, corpus.autorises(cites, u) if cites else set())
        connus = {str(v) for ligne in [*etat.get("historique", []), *etat.get("tickets_ouverts", [])]
                  for k, v in ligne.items() if k in ("numero", "ticket_id")}
        r["references_outils"] = [x for x in r["references_outils"] if x in connus]
        # 2. Soutien sémantique jugé par le modèle : il ne peut que retirer des citations
        if gardees:
            par_id = {s["element_id"]: s for s in sources}
            figures = [i for c in gardees if (cle := par_id[c["element_id"]]["image_key"]) and (i := corpus.lire_image(cle, u))]
            verdicts = modele.generer(
                "evidence_check", VerificationPreuves, budget, images=figures[:limites().figures_max],
                citations="\n\n".join(f"Numéro {n}\nAffirmation : {c['affirmation']}\nÉlément cité :\n{_presenter(par_id[c['element_id']])}"
                                      for n, c in enumerate(gardees, 1))).verdicts
            soutenues = {v.numero for v in verdicts if v.soutenue} - {v.numero for v in verdicts if not v.soutenue}
            rejetees += [{"element_id": c["element_id"], "motif": "non_soutenue"} for n, c in enumerate(gardees, 1) if n not in soutenues]
            gardees = [c for n, c in enumerate(gardees, 1) if n in soutenues]
        r["citations"] = [{**c, "affirmation": nettoyer_reponse(c["affirmation"])} for c in gardees]
        for x in rejetees:
            evenement("citation_rejetee", demande_id=etat["demande_id"], **x)
        # 3. Une réponse « answered » doit être sourcée, et toutes ses valeurs doivent exister dans les données
        if r["status"] == "answered":
            donnees = [s["texte"] for s in sources] + [json.dumps([etat.get("historique", []), etat.get("tickets_ouverts", [])], ensure_ascii=False),
                                                      etat["question"], etat.get("texte_photo") or ""]
            if not r["citations"] and not r["references_outils"]:
                motif = "Aucune citation vérifiée ne soutient la réponse générée."
            elif citations.absentes(r["answer"], *donnees):
                motif = "La réponse générée contenait une valeur absente des sources."
            else:
                motif = None
            if motif:
                r = _reponse("abstained", "Je n'ai pas trouvé de réponse suffisamment appuyée par les sources accessibles.", uncertainties=[motif])
            elif rejetees:
                r["uncertainties"].append("Une partie de la réponse n'est pas appuyée par une citation vérifiée.")
            if any(s["remplacee"] and s["element_id"] in {c["element_id"] for c in r["citations"]} for s in sources):
                r["uncertainties"].append("Une source citée est une version remplacée : la version en vigueur fait foi.")
        # 4. Règle du corpus : un voyant orange sans code lu ne suffit pas à identifier la cause
        if r["status"] == "answered" and etat.get("photo"):
            analyse = etat.get("analyse_photo") or {}
            lus = [etat["question"], etat.get("texte_photo") or "", *analyse.get("textes_lus", []), *analyse.get("observations", [])]
            if _VOYANT_ORANGE.search(etat["question"]) and not any(_CODE_ALARME.search(x) for x in lus):
                r["status"] = "needs_clarification"
                r["clarification_question"] = "Quel code d'alarme est affiché ? Un voyant orange seul ne permet pas d'identifier la cause."
        return {"reponse": r}

    @etape("preparer_ticket")
    def preparer_ticket(etat, budget):
        r, possibles = etat["reponse"], etat.get("equipements_possibles", [])
        if not etat.get("equipement_id"):
            choix = f" : {', '.join(possibles)}" if possibles else ""
            return {"termine": True, "reponse": {**r, "status": "needs_clarification",
                                                 "clarification_question": f"Quel est le repère exact de l'équipement{choix} ?"}}
        b = modele.generer("ticket_draft", BrouillonTicket, budget, question=etat["question"], equipement=etat["equipement_id"],
                           reponse=baliser(json.dumps({k: r[k] for k in ("answer", "citations", "uncertainties")}, ensure_ascii=False), type="reponse"),
                           tickets=baliser(json.dumps(etat.get("tickets_ouverts", []), ensure_ascii=False), type="outil"))
        return {"reponse": {**r, "status": "ticket_proposed", "clarification_question": None,
                            "proposed_action": _action(etat["equipement_id"], nettoyer_reponse(b.titre), nettoyer_reponse(b.description))}}

    def _action(equipment_id: str, titre: str, description: str) -> dict:
        return ActionProposee(equipment_id=equipment_id, title=titre, description=description,
                              empreinte=empreinte_ticket(equipment_id, titre, description)).model_dump()

    def attendre_approbation(etat: Etat) -> dict[str, Any]:
        """Interrompt le graphe. La reprise vient de src/agent/service.py, après une action humaine."""
        action = etat["reponse"]["proposed_action"]
        choix = interrupt(action)
        if choix["decision"] == "modifier":
            # nouveau contenu, nouvelle empreinte : on revient à cette étape pour une nouvelle validation
            return {"decision": "modifier", "approval_token": None, "reponse": {
                **etat["reponse"], "proposed_action": _action(action["equipment_id"], choix["title"], choix["description"])}}
        return {"decision": choix["decision"], "approval_token": choix.get("approval_token"),
                **({"ticket": {"etat": "refuse", "ticket_id": None}} if choix["decision"] == "refuser" else {})}

    @etape("creer_ticket")
    def creer_ticket(etat, budget):
        a = etat["reponse"]["proposed_action"]
        arguments = {k: a[k] for k in ("equipment_id", "title", "description")} | {"approval_token": etat.get("approval_token") or ""}
        appels = []
        while True:
            code, resultat = _appeler(etat, budget, "create_ticket", arguments)
            appels.append({"outil": "create_ticket", "equipment_id": a["equipment_id"], "resultat": code})
            # Réponse perdue : on peut réessayer sans risque, la clé d'idempotence évite un doublon
            if code != "indisponible" or len(appels) == 2 or not budget.mcp_disponible():
                break
        ticket = {"etat": "cree", "ticket_id": resultat["ticket_id"]} if code == "ok" else {"etat": "echec", "ticket_id": None, "motif": code}
        return {"ticket": ticket, "outils": appels, "approval_token": None}

    def finaliser(etat: Etat) -> dict[str, Any]:
        r = etat.get("reponse")
        if etat.get("erreur") and etat.get("decision") == "approuver":
            return {"ticket": {"etat": "echec", "ticket_id": None, "motif": etat["erreur"]}, "approval_token": None}
        if etat.get("erreur") or r is None:
            code = etat.get("erreur") or "erreur_interne"
            r = _reponse("abstained", MESSAGES_ERREUR[code])
        deja = r["uncertainties"]
        return {"reponse": {**r, "uncertainties": deja + [a for a in dict.fromkeys(etat.get("avertissements", [])) if a not in deja]}}

    # -------------------------------------------------------------- transitions
    def arret(etat: Etat) -> bool:
        return bool(etat.get("erreur") or etat.get("termine"))

    def suite(noeud: str) -> Callable[[Etat], str]:
        return lambda etat: "finaliser" if arret(etat) else noeud

    def historique_utile(etat: Etat) -> str:
        if arret(etat):
            return "finaliser"
        p = etat["plan"]
        demande = p["besoin_historique"] or p["besoin_tickets"] or p["intention"] in ("historique", "ticket")
        return "consulter_historique" if demande and etat.get("equipement_id") else "rediger_reponse"

    def ticket_demande(etat: Etat) -> str:
        return "preparer_ticket" if not arret(etat) and etat["plan"]["intention"] == "ticket" else "finaliser"

    def apres_decision(etat: Etat) -> str:
        return {"approuver": "creer_ticket", "modifier": "attendre_approbation"}.get(etat["decision"], "finaliser")

    g = StateGraph(Etat)
    for nom, fonction in {"verifier_acces": verifier_acces, "analyser_demande": analyser_demande,
                          "rechercher_sources": rechercher_sources, "consulter_historique": consulter_historique,
                          "rediger_reponse": rediger_reponse, "verifier_reponse": verifier_reponse,
                          "preparer_ticket": preparer_ticket, "attendre_approbation": attendre_approbation,
                          "creer_ticket": creer_ticket, "finaliser": finaliser}.items():
        g.add_node(nom, fonction)
    g.add_edge(START, "verifier_acces")
    g.add_conditional_edges("verifier_acces", suite("analyser_demande"), ["analyser_demande", "finaliser"])
    g.add_conditional_edges("analyser_demande", suite("rechercher_sources"), ["rechercher_sources", "finaliser"])
    g.add_conditional_edges("rechercher_sources", historique_utile, ["consulter_historique", "rediger_reponse", "finaliser"])
    g.add_conditional_edges("consulter_historique", suite("rediger_reponse"), ["rediger_reponse", "finaliser"])
    g.add_conditional_edges("rediger_reponse", suite("verifier_reponse"), ["verifier_reponse", "finaliser"])
    g.add_conditional_edges("verifier_reponse", ticket_demande, ["preparer_ticket", "finaliser"])
    g.add_conditional_edges("preparer_ticket", suite("attendre_approbation"), ["attendre_approbation", "finaliser"])
    g.add_conditional_edges("attendre_approbation", apres_decision, ["creer_ticket", "attendre_approbation", "finaliser"])
    g.add_edge("creer_ticket", "finaliser")
    g.add_edge("finaliser", END)
    return g.compile(checkpointer=checkpointer)
