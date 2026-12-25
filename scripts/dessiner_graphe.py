"""Dessine le graphe de l'agent avec LangGraph : docs/diagrammes/graphe_agent.png et .mmd.

    pip install pygraphviz      (demande aussi Graphviz sur la machine)
    python scripts/dessiner_graphe.py
"""
from __future__ import annotations

import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from src.agent.graphe import construire_graphe  # noqa: E402

if __name__ == "__main__":
    dossier = RACINE / "docs" / "diagrammes"
    dessin = construire_graphe(corpus=None, modele=None, outils=None).get_graph()
    (dossier / "graphe_agent.mmd").write_text(dessin.draw_mermaid(), encoding="utf-8")
    dessin.draw_png(str(dossier / "graphe_agent.png"))
    print(dossier / "graphe_agent.png")
