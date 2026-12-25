"""Suivi MLflow : versions (modèle, prompts, index), compteurs, durées et trace des étapes.

Aucun contenu brut n'est envoyé. L'envoi se fait en arrière-plan : une panne de MLflow ne ralentit
pas et ne bloque pas l'agent.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import Future, ThreadPoolExecutor

from src.config import DOSSIER_DATA
from src.generation.prompts import VERSIONS
from src.journal import evenement

EXPERIENCE = "maintidoc-agent"


def version_index() -> str:
    """Date et révisions de l'index, écrites par scripts/ingest.py."""
    try:
        d = json.loads((DOSSIER_DATA / "index_info.json").read_text(encoding="utf-8"))
        return f"{d['date']} texte={d['texte']['revision'][:8]} images={d['images']['revision'][:8]}"
    except (OSError, KeyError, ValueError):
        return "inconnue"


class Suivi:
    def __init__(self, modele):
        self._modele = modele
        self.actif = (os.getenv("MLFLOW_ACTIF") or "true").lower() == "true"
        self._fil = ThreadPoolExecutor(1, thread_name_prefix="mlflow")
        self._experience = None
        self.derniere: Future | None = None

    def enregistrer(self, etat: dict, en_attente: bool) -> None:
        if not self.actif:
            return
        # copie des seules métadonnées : le contenu ne quitte pas ce fil
        r = etat["reponse"]
        donnees = {
            "tags": {"demande_id": etat["demande_id"], "statut": r["status"], "utilisateur": etat["utilisateur"],
                     "en_attente_approbation": str(en_attente), "erreur": etat.get("erreur") or "aucune",
                     "ticket": (etat.get("ticket") or {}).get("etat", "aucun")},
            "params": {"modele": self._modele.nom, "modele_revision": self._modele.revision, "index": version_index(),
                       **{f"prompt_{k}": v for k, v in VERSIONS.items()}},
            "metrics": {**{k: float(v) for k, v in etat.get("budget", {}).items()}, "citations": float(len(r["citations"])),
                        "sources": float(len(etat.get("sources", []))), "alertes_injection": float(len(etat.get("alertes", [])))},
            "etapes": list(etat.get("etapes", [])),
        }
        self.derniere = self._fil.submit(self._envoyer, donnees)

    def _envoyer(self, d: dict) -> None:
        os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "1")
        os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "5")
        os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")       # aucune donnée d'usage vers l'extérieur
        os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
        try:
            import mlflow
            if self._experience is None:
                mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI") or "http://127.0.0.1:5000")
                self._experience = mlflow.set_experiment(EXPERIENCE).experiment_id
            with mlflow.start_run(experiment_id=self._experience, run_name=d["tags"]["demande_id"][:8]):
                mlflow.set_tags(d["tags"])
                mlflow.log_params(d["params"])
                mlflow.log_metrics(d["metrics"])
            etapes = d["etapes"]
            if etapes:
                racine = mlflow.start_span_no_context("demande", span_type="AGENT", experiment_id=self._experience,
                                                      start_time_ns=etapes[0]["debut_ns"], tags=d["tags"], attributes=d["params"])
                for e in etapes:
                    s = mlflow.start_span_no_context(e["nom"], span_type="CHAIN", parent_span=racine, start_time_ns=e["debut_ns"])
                    s.end(status="ERROR" if e["erreur"] else "OK", end_time_ns=e["fin_ns"])
                racine.end(end_time_ns=etapes[-1]["fin_ns"])
        except Exception as e:
            evenement("mlflow_indisponible", type_erreur=type(e).__name__)
