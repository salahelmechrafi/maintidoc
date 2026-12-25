"""Budgets par demande (config/budgets.yaml), appliqués par le code et non par le prompt."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from src.config import RACINE


class BudgetDepasse(Exception):
    """Une limite d'appels ou de temps est atteinte : le traitement automatique s'arrête."""


@dataclass(frozen=True)
class Limites:
    appels_mcp_max: int
    appels_modele_max: int
    duree_max_s: float
    corrections_max: int
    sources_max: int
    figures_max: int
    caracteres_par_source: int


@lru_cache(maxsize=1)
def limites() -> Limites:
    return Limites(**yaml.safe_load((RACINE / "config" / "budgets.yaml").read_text(encoding="utf-8")))


@dataclass
class Budget:
    """Compteurs d'une demande. Reconstruit depuis l'état à chaque étape : le temps passé à attendre
    l'approbation humaine n'est donc jamais compté."""
    appels_mcp: int = 0
    appels_modele: int = 0
    corrections: int = 0
    duree_s: float = 0.0
    limites: Limites = field(default_factory=limites, repr=False)
    _debut: float = field(default_factory=time.monotonic, repr=False)

    @classmethod
    def depuis(cls, etat: dict) -> Budget:
        return cls(**etat.get("budget", {}))

    def en_dict(self) -> dict:
        return {"appels_mcp": self.appels_mcp, "appels_modele": self.appels_modele,
                "corrections": self.corrections, "duree_s": round(self.duree_s + time.monotonic() - self._debut, 3)}

    def temps_restant(self) -> float:
        reste = self.limites.duree_max_s - self.duree_s - (time.monotonic() - self._debut)
        if reste <= 0:
            raise BudgetDepasse("durée")
        return reste

    def compter_modele(self, usage: str) -> None:
        self.temps_restant()
        if self.appels_modele >= self.limites.appels_modele_max:
            raise BudgetDepasse("appels au modèle")
        self.appels_modele += 1

    def compter_mcp(self) -> None:
        self.temps_restant()
        if self.appels_mcp >= self.limites.appels_mcp_max:
            raise BudgetDepasse("appels MCP")
        self.appels_mcp += 1

    def mcp_disponible(self) -> bool:
        return self.appels_mcp < self.limites.appels_mcp_max

    def reserver_correction(self) -> bool:
        if self.corrections >= self.limites.corrections_max or self.appels_modele >= self.limites.appels_modele_max:
            return False
        self.corrections += 1
        return True
