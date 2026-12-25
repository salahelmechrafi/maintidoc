"""Point d'entrée de l'agent pour l'API et l'évaluation : lancer une demande, puis décider du ticket.

C'est ici, et seulement ici, qu'un approval_token est émis : après une action explicite de
l'utilisateur qui a fait la demande, sur le contenu exact qui lui a été affiché.
"""
from __future__ import annotations

import threading
import uuid

from langgraph.types import Command

from src.acces.controle import AccesRefuse, utilisateur
from src.acces.jetons import emettre_approbation
from src.agent.graphe import construire_graphe
from src.agent.suivi import Suivi
from src.journal import evenement
from src.schemas.sorties import BrouillonTicket


class DemandeInconnue(Exception):
    """Demande inexistante, déjà terminée, ou faite par un autre utilisateur."""


class ContenuModifie(Exception):
    """Le ticket approuvé n'est pas celui qui est en attente : une nouvelle validation est nécessaire."""


class ServiceAgent:
    def __init__(self, corpus, modele, outils, checkpointer, suivi: Suivi | None = None):
        self.graphe = construire_graphe(corpus, modele, outils, checkpointer)
        self._memoire = checkpointer
        self._suivi = suivi or Suivi(modele)
        self._verrou = threading.Lock()       # deux clics simultanés ne reprennent pas le graphe deux fois

    def lancer(self, question: str, uid: str, photo: bytes | None = None) -> dict:
        """photo : JPEG déjà préparé par src.agent.corpus.preparer_photo."""
        utilisateur(uid)
        demande_id = uuid.uuid4().hex
        entree = {"demande_id": demande_id, "utilisateur": uid, "question": question.strip(),
                  "photo": photo, "budget": {}}
        evenement("demande", demande_id=demande_id, utilisateur=uid, avec_photo=bool(photo))
        return self._executer(entree, demande_id)

    def decider(self, demande_id: str, uid: str, decision: str, empreinte: str = "",
                title: str = "", description: str = "") -> dict:
        with self._verrou:
            action = self._en_attente(demande_id, uid)
            if decision == "approuver":
                if empreinte != action["empreinte"]:
                    raise ContenuModifie("Le ticket affiché n'est plus à jour : relisez-le avant d'approuver.")
                reprise = {"decision": decision, "approval_token": emettre_approbation(uid, empreinte)}
            elif decision == "modifier":
                b = BrouillonTicket(titre=title, description=description)
                reprise = {"decision": decision, "title": b.titre, "description": b.description}
            elif decision == "refuser":
                reprise = {"decision": decision}
            else:
                raise ValueError(f"décision inconnue : {decision}")
            evenement("decision_ticket", demande_id=demande_id, utilisateur=uid, decision=decision)
            return self._executer(Command(resume=reprise), demande_id)

    def _en_attente(self, demande_id: str, uid: str) -> dict:
        etat = self.graphe.get_state(self._config(demande_id))
        if not etat.next or etat.values.get("utilisateur") != uid:
            raise DemandeInconnue("Aucun ticket en attente pour cette demande.")
        return etat.values["reponse"]["proposed_action"]

    @staticmethod
    def _config(demande_id: str) -> dict:
        return {"configurable": {"thread_id": demande_id}}

    def _executer(self, entree, demande_id: str) -> dict:
        config = self._config(demande_id)
        self.graphe.invoke(entree, config)
        instantane = self.graphe.get_state(config)
        etat, en_attente = instantane.values, bool(instantane.next)
        self._suivi.enregistrer(etat, en_attente)
        if not en_attente:
            # Demande terminée : question, photo et jeton ne sont pas conservés
            self._memoire.delete_thread(demande_id)
        images = {s["element_id"]: s["image_key"] or s["page_key"] for s in etat.get("sources", [])}
        return {"demande_id": demande_id, "reponse": etat["reponse"], "en_attente_approbation": en_attente,
                "ticket": etat.get("ticket"), "outils": etat.get("outils", []), "budget": etat.get("budget", {}),
                "erreur": etat.get("erreur"), "alertes": etat.get("alertes", []),
                "sources": [s["element_id"] for s in etat.get("sources", [])],
                "images_citees": {c["element_id"]: images.get(c["element_id"]) for c in etat["reponse"]["citations"]}}


__all__ = ["AccesRefuse", "ContenuModifie", "DemandeInconnue", "ServiceAgent"]
