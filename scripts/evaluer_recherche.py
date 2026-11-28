"""Première évaluation de la recherche MaintiDoc (livrable 2, partie 2.5, avec le bonus).

    python scripts/evaluer_recherche.py                       # eval/questions_test.csv
    python scripts/evaluer_recherche.py --questions autre.csv

Pour chacune des 20 questions et pour les deux configurations :
  - "texte"        : recherche textuelle seule (BGE-M3) ; la photo éventuelle est ignorée ;
  - "texte+images" : recherche textuelle + visuelle (+ par photo) fusionnées par RRF ;
on récupère les 10 premiers résultats de l'utilisateur de la question, puis :
  - rang du premier élément attendu (document ET page) ;
  - présence d'un élément attendu dans les 5 premiers (oui / non).

Questions d'accès (elements_attendus = « aucun (accès refusé) ») : il n'y a pas d'élément
attendu ; on vérifie qu'AUCUN résultat n'est interdit à l'utilisateur (contrôle indépendant
dans PostgreSQL). Elles sont exclues du calcul des métriques et comptées à part.

Métriques (bonus), calculées pour chaque configuration sur les questions avec attendus :
  - Recall@5 : part des questions dont un élément attendu est dans les 5 premiers ;
  - MRR@10   : moyenne de 1 / rang du premier bon résultat (0 s'il est absent du top 10).

Format d'un élément attendu : « document_id p.N », ou « document_id » seul pour une photo.

Sorties : eval/resultats_evaluation.csv (une ligne par question et configuration) et
eval/resultats_metriques.csv (une ligne par configuration).
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from src.acces.controle import peut_voir, utilisateur  # noqa: E402
from src.ingestion import stockage  # noqa: E402
from src.recherche.moteur import CONFIGURATIONS, rechercher  # noqa: E402

RE_ATTENDU = re.compile(r"^(?P<doc>[\w-]+)(?:\s+p\.(?P<page>\d+))?$")


def lire_attendus(champ: str) -> list[tuple[str, int | None]] | None:
    """« doc p.6 ; doc2 » -> [("doc", 6), ("doc2", None)] ; None pour une question d'accès."""
    if champ.strip().lower().startswith("aucun"):
        return None
    attendus = []
    for morceau in champ.split(";"):
        m = RE_ATTENDU.match(morceau.strip())
        if not m:
            raise ValueError(f"élément attendu illisible : {morceau!r}")
        attendus.append((m["doc"], int(m["page"]) if m["page"] else None))
    return attendus


def correspond(resultat, attendus) -> bool:
    return any(resultat.document_id == doc and (page is None or resultat.page == page) for doc, page in attendus)


def rang_premier(resultats, attendus) -> int | None:
    for rang, r in enumerate(resultats[:10], start=1):
        if correspond(r, attendus):
            return rang
    return None


def citer(r) -> str:
    return f"{r.document_id} p.{r.page}" if r.page else r.document_id


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--questions", type=Path, default=RACINE / "eval" / "questions_test.csv")
    args = p.parse_args()

    with open(args.questions, encoding="utf-8") as f:
        questions = list(csv.DictReader(f))
    conn = stockage.connexion_postgres()

    lignes, rangs = [], {c: [] for c in CONFIGURATIONS}
    acces_ok = {c: [] for c in CONFIGURATIONS}
    for q in questions:
        u = utilisateur(q["utilisateur"])
        attendus = lire_attendus(q["elements_attendus"])
        photo = (args.questions.parent / q["photo"]).read_bytes() if q["photo"] else None
        for configuration in CONFIGURATIONS:
            t0 = time.perf_counter()
            resultats = rechercher(q["question"], u, photo=photo, configuration=configuration, top=10)
            duree = time.perf_counter() - t0
            # Contrôle d'accès vérifié indépendamment, pour TOUTES les questions
            interdits = [r.element_id for r in resultats if not peut_voir(u, conn.execute(
                "SELECT groupes_acces FROM elements WHERE element_id = %s", (r.element_id,)).fetchone()[0])]
            if attendus is None:
                rang, top5 = None, ""
                acces_ok[configuration].append(not interdits)
            else:
                rang = rang_premier(resultats, attendus)
                top5 = "oui" if rang is not None and rang <= 5 else "non"
                rangs[configuration].append(rang)
            lignes.append({
                "question_id": q["question_id"], "type_question": q["type_question"],
                "utilisateur": q["utilisateur"], "configuration": configuration,
                "attendu_dans_top5": top5 if attendus is not None else "sans objet (accès)",
                "rang_premier_attendu": rang or "",
                "acces_respecte": "oui" if not interdits else f"NON : {interdits}",
                "top5_obtenu": " ; ".join(citer(r) for r in resultats[:5]),
                "duree_s": round(duree, 2),
            })
            print(f"{q['question_id']} [{configuration:12}] rang={rang or '-':>2} "
                  f"{'accès OK' if not interdits else 'ACCÈS VIOLÉ'} | {' ; '.join(citer(r) for r in resultats[:3])}")

    with open(RACINE / "eval" / "resultats_evaluation.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(lignes[0].keys()))
        w.writeheader(); w.writerows(lignes)

    metriques = []
    print()
    for c in CONFIGURATIONS:
        n = len(rangs[c])
        recall5 = sum(1 for r in rangs[c] if r is not None and r <= 5) / n
        mrr10 = sum(1 / r for r in rangs[c] if r is not None) / n
        metriques.append({"configuration": c, "questions_evaluees": n,
                          "trouvees_top5": sum(1 for r in rangs[c] if r is not None and r <= 5),
                          "recall_at_5": round(recall5, 3), "mrr_at_10": round(mrr10, 3),
                          "questions_acces_respectees": f"{sum(acces_ok[c])}/{len(acces_ok[c])}"})
        print(f"{c:12} : Recall@5 = {recall5:.2f} ({metriques[-1]['trouvees_top5']}/{n}) | MRR@10 = {mrr10:.3f} | "
              f"accès respecté : {metriques[-1]['questions_acces_respectees']}")
    with open(RACINE / "eval" / "resultats_metriques.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(metriques[0].keys()))
        w.writeheader(); w.writerows(metriques)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
