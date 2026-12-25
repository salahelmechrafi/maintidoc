"""Interface Streamlit de l'agent MaintiDoc.

    python -m streamlit run src/interface/app.py      (l'API doit tourner)

La page appelle uniquement l'API. L'utilisateur voit le contenu exact du ticket avant de décider :
l'approbation envoie l'empreinte de la version affichée, et l'API refuse si le contenu a changé.
"""
from __future__ import annotations

import os

import httpx
import streamlit as st

API = os.getenv("API_URL", "http://127.0.0.1:8000")
DELAI = 180
STATUTS = {"answered": ("Réponse sourcée", st.success), "needs_clarification": ("Précision nécessaire", st.warning),
           "abstained": ("Pas de réponse", st.info), "ticket_proposed": ("Ticket proposé", st.warning)}

st.set_page_config(page_title="MaintiDoc", layout="wide")
st.title("MaintiDoc : assistant de maintenance")


@st.cache_data(ttl=60)
def utilisateurs() -> list[dict]:
    return httpx.get(f"{API}/utilisateurs", timeout=10).json()


def appeler(chemin: str, uid: str, **options) -> dict | None:
    """Appel de l'API. Affiche l'erreur et renvoie None en cas d'échec."""
    try:
        r = httpx.post(f"{API}{chemin}", headers={"X-Utilisateur": uid}, timeout=DELAI, **options)
    except httpx.HTTPError:
        st.error("L'API ne répond pas. Réessayez dans un instant.")
        return None
    if r.status_code == 200:
        return r.json()
    detail = r.json().get("detail") if "json" in r.headers.get("content-type", "") else None
    st.error(detail or f"Erreur {r.status_code}")
    return None


def liste(titre: str, elements: list[str]) -> None:
    if elements:
        st.markdown(f"**{titre}**")
        for e in elements:
            st.text(f"• {e}")


def afficher_reponse(resultat: dict, uid: str) -> None:
    r = resultat["reponse"]
    libelle, boite = STATUTS[r["status"]]
    boite(libelle)
    # st.text : le texte généré n'est pas interprété comme du Markdown (ni lien, ni image distante)
    st.text(r["answer"])
    if r["clarification_question"]:
        st.warning(r["clarification_question"])
    liste("Observé sur la photo", r["observations_photo"])
    liste("Hypothèses non confirmées", r["hypotheses"])
    liste("Incertitudes", r["uncertainties"])
    if r["references_outils"]:
        st.caption("Outil de maintenance : " + ", ".join(r["references_outils"]))
    if r["citations"]:
        st.markdown("**Sources vérifiées**")
    for c in r["citations"]:
        page = f"p. {c['page']}" if c["page"] else "photo"
        with st.expander(f"{c['document_id']}, {page} ({c['element_id']})"):
            st.text(c["affirmation"])
            if cle := resultat["images_citees"].get(c["element_id"]):
                image = httpx.get(f"{API}/fichiers/{cle}", headers={"X-Utilisateur": uid}, timeout=30)
                if image.status_code == 200:
                    st.image(image.content, width=520)


def decider(resultat: dict, uid: str, **corps) -> None:
    with st.spinner("Traitement…"):
        nouveau = appeler(f"/agent/{resultat['demande_id']}/decision", uid, json=corps)
    if nouveau:
        st.session_state.resultat = nouveau
        st.rerun()


def afficher_ticket(resultat: dict, uid: str) -> None:
    a = resultat["reponse"]["proposed_action"]
    st.subheader("Ticket à valider")
    st.caption("Rien n'est créé tant que vous n'avez pas approuvé ce contenu exact.")
    with st.container(border=True):
        st.text(f"Équipement : {a['equipment_id']}")
        st.text(f"Titre : {a['title']}")
        st.text(a["description"])
    gauche, droite = st.columns(2)
    if gauche.button("Approuver et créer le ticket", type="primary", width="stretch"):
        decider(resultat, uid, decision="approuver", empreinte=a["empreinte"])
    if droite.button("Refuser", width="stretch"):
        decider(resultat, uid, decision="refuser")
    with st.expander("Modifier le ticket"), st.form("modification"):
        titre = st.text_input("Titre", a["title"], max_chars=120, key=f"titre-{a['empreinte']}")
        description = st.text_area("Description", a["description"], max_chars=2000, height=160, key=f"desc-{a['empreinte']}")
        if st.form_submit_button("Enregistrer, puis relire avant d'approuver"):
            decider(resultat, uid, decision="modifier", title=titre, description=description)


try:
    comptes = utilisateurs()
except (httpx.HTTPError, ValueError):
    st.error("L'API ne répond pas encore. Au premier lancement, attendez une à deux minutes puis rechargez la page.")
    st.stop()

with st.sidebar:
    compte = st.selectbox("Utilisateur", comptes, format_func=lambda u: f"{u['id']} ({', '.join(u['groupes'])})")
uid = compte["id"]
if st.session_state.get("uid") != uid:          # changer d'utilisateur efface la réponse affichée
    st.session_state.uid = uid
    st.session_state.pop("resultat", None)

with st.form("demande"):
    question = st.text_area("Question", placeholder="Que signifie l'alarme A04 sur POMPE-A-01 ?", max_chars=2000)
    photo = st.file_uploader("Photo (facultative)", type=["jpg", "jpeg", "png"])
    envoyer = st.form_submit_button("Envoyer", type="primary")
if envoyer:
    st.session_state.pop("resultat", None)
    with st.spinner("Recherche, rédaction et vérification des sources…"):
        fichiers = {"photo": (photo.name, photo.getvalue(), photo.type)} if photo else None
        if reponse := appeler("/agent", uid, data={"question": question}, files=fichiers):
            st.session_state.resultat = reponse

if resultat := st.session_state.get("resultat"):
    afficher_reponse(resultat, uid)
    ticket = resultat["ticket"]
    if resultat["en_attente_approbation"]:
        afficher_ticket(resultat, uid)
    elif ticket and ticket["etat"] == "cree":
        st.success(f"Ticket {ticket['ticket_id']} créé.")
    elif ticket and ticket["etat"] == "refuse":
        st.info("Ticket refusé : rien n'a été créé.")
    elif ticket:
        st.error("Le ticket n'a pas pu être confirmé. Consultez les tickets ouverts avant de refaire la demande.")
    with st.expander("Détails techniques"):
        st.json({k: resultat[k] for k in ("demande_id", "budget", "outils", "erreur", "alertes", "sources")})
