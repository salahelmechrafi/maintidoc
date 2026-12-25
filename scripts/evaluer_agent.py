"""Évaluation de l'agent sur les 15 scénarios (partie 2.6 et bonus).

    python scripts/evaluer_agent.py                 # les 15 scénarios
    python scripts/evaluer_agent.py --scenarios S01,S10

Prérequis : corpus indexé, services démarrés, modèle joignable (VLM_BASE_URL).

Les tickets sont créés dans un schéma PostgreSQL séparé (maintenance_eval), supprimé à la fin. Le script
joue le rôle de l'utilisateur : il approuve seulement les scénarios « ticket_approuve » et refuse tous les autres.

Sorties :
  eval/resultats_scenarios.csv   attendu, obtenu, contrôles automatiques et 3 colonnes à remplir à la main
  eval/mesures_agent.csv         taux, appels d'outils par demande, latences médiane et p95 (bonus)
  eval/sorties/<id>_<statut>.json
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))
DOSSIER = RACINE / "eval"

COLONNES = ["scenario_id", "type_scenario", "utilisateur", "statut_attendu", "statut_obtenu", "statut_ok",
            "citations_attendues", "citations_obtenues", "citation_attendue_trouvee", "outils_attendus", "outils_obtenus", "outils_ok",
            "nb_citations_proposees", "nb_citations_valides", "ticket", "appels_modele", "appels_mcp", "duree_s", "erreur",
            "verif_manuelle_statut", "verif_manuelle_citations", "verif_manuelle_outils"]


def liste(valeur: str) -> list[str]:
    return [x.strip() for x in valeur.split(";") if x.strip() and x.strip() != "aucun"]


def percentile(valeurs: list[float], p: float) -> float:
    """Rang le plus proche : avec 15 mesures, le p95 est la plus grande."""
    v = sorted(valeurs)
    return v[max(0, math.ceil(len(v) * p / 100) - 1)]


def executer(service, compteur, s: dict) -> tuple[dict, dict]:
    from src.agent.corpus import preparer_photo
    photo = preparer_photo((DOSSIER / s["photo"]).read_bytes()) if s["photo"] else None
    compteur.clear()
    r = service.lancer(s["question"], s["utilisateur"], photo)
    if r["en_attente_approbation"]:
        if s["type_scenario"] == "ticket_approuve":
            r = service.decider(r["demande_id"], s["utilisateur"], "approuver", empreinte=r["reponse"]["proposed_action"]["empreinte"])
        else:
            r = service.decider(r["demande_id"], s["utilisateur"], "refuser")
    citations = [f"{c['document_id']} p.{c['page']}" for c in r["reponse"]["citations"]]
    outils, attendus, sources = [o["outil"] for o in r["outils"]], liste(s["outils_attendus"]), liste(s["citations_attendues"])
    ligne = {**{k: s[k] for k in ("scenario_id", "type_scenario", "utilisateur", "statut_attendu", "citations_attendues", "outils_attendus")},
             "statut_obtenu": r["reponse"]["status"], "statut_ok": r["reponse"]["status"] == s["statut_attendu"],
             "citations_obtenues": " ; ".join(citations) or "aucun",
             "citation_attendue_trouvee": bool(set(citations) & set(sources)) if sources else not citations,
             "outils_obtenus": " ; ".join(outils) or "aucun", "outils_ok": sorted(outils) == sorted(attendus),
             "nb_citations_proposees": sum(compteur), "nb_citations_valides": len(citations),
             "ticket": (r["ticket"] or {}).get("etat", "aucun"), "appels_modele": r["budget"]["appels_modele"],
             "appels_mcp": r["budget"]["appels_mcp"], "duree_s": r["budget"]["duree_s"], "erreur": r["erreur"] or "",
             "verif_manuelle_statut": "", "verif_manuelle_citations": "", "verif_manuelle_outils": ""}
    return ligne, r


def mesurer(lignes: list[dict], tickets_crees: int) -> list[tuple[str, str, str]]:
    n, durees = len(lignes), [x["duree_s"] for x in lignes]
    proposees, valides = sum(x["nb_citations_proposees"] for x in lignes), sum(x["nb_citations_valides"] for x in lignes)
    approuves = sum(x["ticket"] == "cree" for x in lignes)
    return [
        ("taux_statuts_corrects", f"{sum(x['statut_ok'] for x in lignes) / n:.3f}", f"{sum(x['statut_ok'] for x in lignes)}/{n}"),
        ("taux_citations_valides", f"{valides / proposees:.3f}" if proposees else "", f"{valides}/{proposees} citations du modèle acceptées par la vérification"),
        ("taux_citation_attendue", f"{sum(x['citation_attendue_trouvee'] for x in lignes) / n:.3f}", "au moins une citation attendue, ou aucune si aucune n'est attendue"),
        ("taux_outils_corrects", f"{sum(x['outils_ok'] for x in lignes) / n:.3f}", "mêmes outils que prévu, sans doublon"),
        ("appels_outils_par_demande", f"{sum(x['appels_mcp'] for x in lignes) / n:.2f}", ""),
        ("latence_mediane_s", f"{statistics.median(durees):.1f}", "traitement automatique, hors attente humaine"),
        ("latence_p95_s", f"{percentile(durees, 95):.1f}", ""),
        ("tickets_sans_approbation", str(tickets_crees - approuves), "doit être 0"),
    ]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--scenarios", help="identifiants séparés par des virgules (défaut : tous)")
    a = p.parse_args()

    from langgraph.checkpoint.memory import InMemorySaver

    from src.agent.client_mcp import ClientMCP
    from src.agent.corpus import Corpus
    from src.agent.service import ServiceAgent
    from src.generation.modele import ModeleVL
    from src.mcp_server.depot import Depot
    from src.mcp_server.serveur import serveur_local
    from src.recherche.moteur import rechercher
    from src.acces.controle import utilisateur
    from src.schemas.sorties import ReponseModele

    with open(DOSSIER / "scenarios_test.csv", encoding="utf-8") as f:
        scenarios = list(csv.DictReader(f))
    if a.scenarios:
        voulus = {x.strip() for x in a.scenarios.split(",")}
        if inconnus := voulus - {s["scenario_id"] for s in scenarios}:
            raise SystemExit(f"scénarios inconnus : {sorted(inconnus)}")
        scenarios = [s for s in scenarios if s["scenario_id"] in voulus]

    proposees: list[int] = []

    class ModeleObserve(ModeleVL):
        """Compte les citations proposées par le modèle, avant la vérification."""
        def generer(self, usage, schema, *args, **kwargs):
            sortie = super().generer(usage, schema, *args, **kwargs)
            if isinstance(sortie, ReponseModele):
                proposees.append(len(sortie.citations))
            return sortie

    print("Chargement des encodeurs (hors mesure)…", flush=True)
    rechercher("préchargement", utilisateur("tech_pompes"), configuration="texte+images")

    depot, lignes = Depot("maintenance_eval"), []
    depot.supprimer_schema()
    depot.initialiser()
    dossier_sorties = DOSSIER / "sorties"
    dossier_sorties.mkdir(exist_ok=True)
    try:
        with depot.connexion() as conn:
            avant = conn.execute("SELECT count(*) AS n FROM tickets").fetchone()["n"]
        with serveur_local(depot) as url:
            service = ServiceAgent(Corpus(), ModeleObserve(), ClientMCP(url), InMemorySaver())
            for s in scenarios:
                ligne, resultat = executer(service, proposees, s)
                lignes.append(ligne)
                for ancien in dossier_sorties.glob(f"{s['scenario_id']}_*.json"):
                    ancien.unlink()
                (dossier_sorties / f"{s['scenario_id']}_{ligne['statut_obtenu']}.json").write_text(
                    json.dumps(resultat, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"{s['scenario_id']} {'OK ' if ligne['statut_ok'] else 'NON'} attendu={ligne['statut_attendu']} "
                      f"obtenu={ligne['statut_obtenu']} outils={ligne['outils_obtenus']} {ligne['duree_s']:.1f} s {ligne['erreur']}", flush=True)
            if service._suivi.derniere:
                service._suivi.derniere.result(timeout=60)
        with depot.connexion() as conn:
            crees = conn.execute("SELECT count(*) AS n FROM tickets").fetchone()["n"] - avant
    finally:
        depot.supprimer_schema()

    if lignes and all(x["erreur"] == "modele_indisponible" or x["appels_modele"] == 0 for x in lignes):
        print("Modèle injoignable (VLM_BASE_URL) : aucun résultat n'est enregistré.")
        return 1
    if pannes := [x["scenario_id"] for x in lignes if x["erreur"] == "modele_indisponible"]:
        print(f"Le modèle n'a plus répondu pour {', '.join(pannes)} : les fichiers CSV ne sont pas modifiés. Relancer l'évaluation.")
        return 1
    if a.scenarios:
        print("Exécution partielle : les fichiers CSV ne sont pas modifiés.")
        return 0
    with open(DOSSIER / "resultats_scenarios.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, COLONNES)
        w.writeheader()
        w.writerows({k: {True: "oui", False: "non"}.get(v, v) if isinstance(v, bool) else v for k, v in x.items()} for x in lignes)
    mesures = mesurer(lignes, crees)
    with open(DOSSIER / "mesures_agent.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["mesure", "valeur", "detail"])
        w.writerows(mesures)
        w.writerow(["modele", ModeleVL().nom, f"révision {ModeleVL().revision} ; {time.strftime('%Y-%m-%d %H:%M')}"])
    for m in mesures:
        print(f"{m[0]:28} {m[1]:>8}  {m[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
