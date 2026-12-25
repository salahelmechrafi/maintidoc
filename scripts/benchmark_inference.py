"""Benchmark des configurations d'inférence du modèle vision-langage (au moins 2 configurations).

À lancer une fois par configuration, sur la machine du GPU ou à travers le tunnel :

    python scripts/benchmark_inference.py --option "vLLM + AWQ 4 bits" --version "vllm 0.36.0" --memoire "11,2 Go"
    python scripts/benchmark_inference.py --option "Transformers + bitsandbytes 4 bits" --version "transformers 5.22.2" --memoire "8,4 Go"

Mêmes conditions pour toutes : mêmes prompts (prompts/), mêmes sources imposées (la recherche n'intervient
pas), mêmes photos, température 0. La mémoire GPU se lit avec nvidia-smi pendant l'exécution et se passe
en argument. Résultat ajouté à eval/benchmark_outils.csv.

Prérequis : corpus ingéré (PostgreSQL), VLM_BASE_URL et VLM_CLE_API dans .env.
"""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))
COMPOSANT = "Inférence VLM"

# question, élément imposé, texte qui doit figurer dans la réponse (relevé dans le corpus)
QUESTIONS = [
    ("Quel est le couple de serrage du bouchon de vidange de la PC-80 ?", "manuel_pompe_a_p08_txt_01", "35"),
    ("À partir de quelle température l'alarme A04 de la PC-80 se déclenche-t-elle ?", "manuel_pompe_a_p07_tab_7.1", "80"),
    ("À partir de quelle vitesse vibratoire l'alarme A06 de la PC-80 se déclenche-t-elle ?", "codes_alarme_pompe_a_p01_tab_1.1", "7,1"),
    ("Quel est l'intervalle de vidange de l'huile carter du compresseur CP-11 ?", "manuel_compresseur_p_p05_tab_5.1", "1000"),
    ("Quelle huile faut-il utiliser pour la vidange du palier de la PC-80 ?", "proc_vidange_pompe_a_v2_p01_tab_1.1", "68"),
]
# photo, texte qui doit être lu dessus
PHOTOS = [("eval/photos/q02.jpg", "C06"), ("eval/photos/q03.jpg", "PC-80")]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--option", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--memoire", required=True, help="mémoire GPU maximale relevée avec nvidia-smi")
    p.add_argument("--licence", default="Apache 2.0")
    p.add_argument("--decision", default="à décider")
    a = p.parse_args()

    from src.acces.controle import utilisateur
    from src.agent.budget import Budget
    from src.agent.corpus import Corpus, preparer_photo
    from src.generation.citations import verifier
    from src.generation.garde_fous import baliser
    from src.generation.modele import ModeleVL, SortieNonConforme
    from src.mesures import mettre_a_jour_benchmark
    from src.schemas.sorties import AnalyseVisuelle, ReponseModele

    def sans_espace(texte: str) -> str:
        return "".join(texte.split()).lower()

    modele, corpus, u = ModeleVL(), Corpus(), utilisateur("resp_maintenance")
    modele.generer("visual_analysis", AnalyseVisuelle, Budget(), images=[preparer_photo((RACINE / PHOTOS[0][0]).read_bytes())],
                   question="préchauffage", texte_ocr="(aucun)")          # préchauffage, hors mesure
    durees, conformes, justes, citees = [], 0, 0, 0
    for question, element, attendu in QUESTIONS:
        [s] = corpus.charger([element], u)
        debut = time.perf_counter()
        try:
            r = modele.generer("answer", ReponseModele, Budget(), corriger=False, question=question, equipement="non identifié",
                               analyse_photo="(pas de photo)", historique="(non consulté ou vide)",
                               sources=baliser(s["texte"], type=s["type_element"], document_id=s["document_id"], page=s["page"],
                                               element_id=element, version=s["version"], etat="en vigueur"))
        except SortieNonConforme:
            r = None
        durees.append(time.perf_counter() - debut)
        if r:
            conformes += 1
            justes += sans_espace(attendu) in sans_espace(r.answer)
            citees += bool(verifier([c.model_dump() for c in r.citations], [{**s, "suspect": False}], {element})[0])
        print(f"{durees[-1]:6.1f} s  {r.status if r else 'non conforme'}  {question}", flush=True)
    for photo, attendu in PHOTOS:
        debut = time.perf_counter()
        try:
            v = modele.generer("visual_analysis", AnalyseVisuelle, Budget(), corriger=False, texte_ocr="(non fourni pour ce test)",
                               images=[preparer_photo((RACINE / photo).read_bytes())], question="Que lit-on sur cette photo ?")
        except SortieNonConforme:
            v = None
        durees.append(time.perf_counter() - debut)
        if v:
            conformes += 1
            justes += sans_espace(attendu) in sans_espace(" ".join([*v.textes_lus, *v.observations, v.equipement_probable or ""]))
        print(f"{durees[-1]:6.1f} s  photo {photo}", flush=True)

    n, chemin = len(QUESTIONS) + len(PHOTOS), RACINE / "eval" / "benchmark_outils.csv"
    ligne = {"option": a.option, "version": a.version,
             "qualite": f"JSON conforme {conformes}/{n} ; réponse juste {justes}/{n} ; citation valide {citees}/{len(QUESTIONS)}",
             "temps": f"médiane {statistics.median(durees):.1f} s ; max {max(durees):.1f} s", "memoire": a.memoire,
             "licence": a.licence, "decision": a.decision, "commentaire": f"{modele.nom} ; {n} requêtes identiques, température 0"}
    with open(chemin, encoding="utf-8") as f:
        autres = [{k: v for k, v in x.items() if k != "composant"} for x in csv.DictReader(f)
                  if x["composant"] == COMPOSANT and x["option"] != a.option]
    mettre_a_jour_benchmark(chemin, COMPOSANT, autres + [ligne])
    print(ligne)
    return 0


if __name__ == "__main__":
    sys.exit(main())
