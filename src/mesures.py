"""Outils de mesure communs aux benchmarks (OCR, encodeurs texte-image).

Les deux benchmarks mesurent la mémoire de la même façon, pour que les chiffres du
rapport soient comparables.
"""
from __future__ import annotations

import csv
import threading
import time
from pathlib import Path

ENTETES_BENCHMARK = ["composant", "option", "version", "qualite", "temps", "memoire", "licence", "decision", "commentaire"]


def mettre_a_jour_benchmark(chemin: Path, composant: str, lignes: list[dict]) -> None:
    """Remplace dans eval/benchmark_outils.csv les lignes d'un composant (ex. « OCR »,
    « Encodeur texte-image ») sans toucher aux lignes des autres composants."""
    existantes = []
    if chemin.exists() and chemin.stat().st_size > 0:
        with open(chemin, encoding="utf-8") as f:
            existantes = [l for l in csv.DictReader(f) if l["composant"] != composant]
    with open(chemin, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ENTETES_BENCHMARK)
        w.writeheader()
        w.writerows(existantes + [{"composant": composant, **l} for l in lignes])


class PicMemoire:
    """Échantillonne toutes les 20 ms la RAM (RSS) du processus courant et de ses
    sous-processus, et garde le maximum. Nécessaire pour Tesseract, qui s'exécute
    dans tesseract.exe : la mémoire du seul processus Python le sous-estimerait."""

    def __init__(self):
        import psutil
        self._proc = psutil.Process()
        self.pic = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._boucle, daemon=True)

    def _rss_total(self) -> int:
        total = self._proc.memory_info().rss
        for enfant in self._proc.children(recursive=True):
            try:
                total += enfant.memory_info().rss
            except Exception:       # sous-processus terminé entre-temps
                pass
        return total

    def _boucle(self):
        while not self._stop.is_set():
            self.pic = max(self.pic, self._rss_total())
            time.sleep(0.02)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
