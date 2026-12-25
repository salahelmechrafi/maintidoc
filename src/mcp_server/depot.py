"""Accès PostgreSQL du serveur MCP : équipements, interventions, tickets (données fictives).

Le schéma SQL est choisi par MCP_SCHEMA (défaut « maintenance »). Les tests et l'évaluation
utilisent leur propre schéma : ils ne créent jamais de ticket dans les données de démonstration.
"""
from __future__ import annotations

import os
from pathlib import Path

import psycopg
import yaml
from psycopg import sql
from psycopg.rows import dict_row

from src.config import postgres_dsn

FICHIER_DEMO = Path(__file__).with_name("donnees_demo.yaml")

TABLES = """
CREATE TABLE IF NOT EXISTS equipements (
    equipment_id    TEXT PRIMARY KEY,
    modele          TEXT NOT NULL,
    groupes_acces   TEXT[] NOT NULL CHECK (cardinality(groupes_acces) > 0)
);
CREATE TABLE IF NOT EXISTS interventions (
    numero          TEXT PRIMARY KEY,
    equipment_id    TEXT NOT NULL REFERENCES equipements,
    date            DATE NOT NULL,
    code            TEXT NOT NULL,
    operation       TEXT NOT NULL,
    ticket_id       TEXT,
    technicien      TEXT NOT NULL
);
CREATE SEQUENCE IF NOT EXISTS tickets_seq START 1500;
CREATE TABLE IF NOT EXISTS tickets (
    ticket_id         TEXT PRIMARY KEY DEFAULT 'TK-' || nextval('tickets_seq'),
    equipment_id      TEXT NOT NULL REFERENCES equipements,
    titre             TEXT NOT NULL,
    description       TEXT NOT NULL,
    statut            TEXT NOT NULL DEFAULT 'ouvert' CHECK (statut IN ('ouvert', 'clos')),
    cree_par          TEXT NOT NULL,
    cree_le           TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- absence de doublon garantie par la base, même si deux appels arrivent en même temps
    cle_idempotence   TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS journal_appels (
    id              BIGSERIAL PRIMARY KEY,
    horodatage      TIMESTAMPTZ NOT NULL DEFAULT now(),
    outil           TEXT NOT NULL,
    utilisateur     TEXT,
    equipment_id    TEXT,
    resultat        TEXT NOT NULL
);
"""


class Depot:
    def __init__(self, schema: str | None = None):
        self.schema = schema or os.getenv("MCP_SCHEMA") or "maintenance"

    def connexion(self) -> psycopg.Connection:
        conn = psycopg.connect(postgres_dsn(), row_factory=dict_row, connect_timeout=5)
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        return conn

    def initialiser(self) -> None:
        """Crée les tables et charge les données fictives. Relançable sans doublon."""
        demo = yaml.safe_load(FICHIER_DEMO.read_text(encoding="utf-8"))
        with self.connexion() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            conn.execute(TABLES)
            for e in demo["equipements"]:
                conn.execute("""INSERT INTO equipements VALUES (%s,%s,%s) ON CONFLICT (equipment_id)
                                DO UPDATE SET modele = EXCLUDED.modele, groupes_acces = EXCLUDED.groupes_acces""",
                             (e["id"], e["modele"], e["groupes"]))
                for date, numero, code, operation, ticket, technicien in e["interventions"]:
                    conn.execute("INSERT INTO interventions VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                 (numero, e["id"], date, code, operation, ticket, technicien))
                for ticket, date, titre, description in e.get("tickets_ouverts", []):
                    conn.execute("""INSERT INTO tickets (ticket_id, equipment_id, titre, description, cree_par,
                                    cree_le, cle_idempotence) VALUES (%s,%s,%s,%s,'demo',%s,%s)
                                    ON CONFLICT DO NOTHING""",
                                 (ticket, e["id"], titre, description, date, f"demo:{ticket}"))

    def supprimer_schema(self) -> None:
        """Réservé aux schémas de test et d'évaluation."""
        if not self.schema.endswith(("_test", "_eval")):
            raise ValueError(f"suppression refusée pour le schéma {self.schema!r}")
        with self.connexion() as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))

    def groupes_equipement(self, conn, equipment_id: str) -> list[str] | None:
        ligne = conn.execute("SELECT groupes_acces FROM equipements WHERE equipment_id = %s", (equipment_id,)).fetchone()
        return ligne["groupes_acces"] if ligne else None

    def historique(self, conn, equipment_id: str) -> list[dict]:
        return conn.execute("""SELECT date::text, numero, code, operation, ticket_id, technicien
                               FROM interventions WHERE equipment_id = %s ORDER BY date DESC""", (equipment_id,)).fetchall()

    def tickets_ouverts(self, conn, equipment_id: str) -> list[dict]:
        return conn.execute("""SELECT ticket_id, titre, description, cree_le::date::text AS cree_le FROM tickets
                               WHERE equipment_id = %s AND statut = 'ouvert' ORDER BY cree_le DESC""", (equipment_id,)).fetchall()

    def creer_ticket(self, conn, equipment_id: str, titre: str, description: str, auteur: str, cle: str) -> tuple[str, bool]:
        """Renvoie (ticket_id, deja_existant). Un second envoi avec la même clé rend le même ticket."""
        ligne = conn.execute("""INSERT INTO tickets (equipment_id, titre, description, cree_par, cle_idempotence)
                                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (cle_idempotence) DO NOTHING RETURNING ticket_id""",
                             (equipment_id, titre, description, auteur, cle)).fetchone()
        if ligne:
            return ligne["ticket_id"], False
        return conn.execute("SELECT ticket_id FROM tickets WHERE cle_idempotence = %s", (cle,)).fetchone()["ticket_id"], True

    def journaliser(self, outil: str, utilisateur: str | None, equipment_id: str | None, resultat: str) -> None:
        with self.connexion() as conn:
            conn.execute("INSERT INTO journal_appels (outil, utilisateur, equipment_id, resultat) VALUES (%s,%s,%s,%s)",
                         (outil, utilisateur, (equipment_id or "")[:60], resultat))
