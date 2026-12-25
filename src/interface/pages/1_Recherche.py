"""Page de test Streamlit de MaintiDoc (livrable 2).

Lancement (l'API doit tourner sur le port 8000) :
    python -m streamlit run src/interface/app.py   (Python du .venv), page « Recherche »

La page appelle UNIQUEMENT l'API (jamais Qdrant, PostgreSQL ou MinIO directement) :
les miniatures et les pages passent par /fichiers et /documents/.../pages, donc par le
contrôle d'accès de l'API. Elle permet :
  - de choisir un utilisateur fictif ;
  - de poser une question, avec ou sans photo, dans l'une des deux configurations ;
  - d'afficher les 5 meilleurs résultats (document, page, type, extrait ou miniature, score) ;
  - d'essayer d'ouvrir une page quelconque, pour montrer le refus d'accès (403).
"""
from __future__ import annotations

import os

import httpx
import streamlit as st

API = os.getenv("API_URL", "http://127.0.0.1:8000")
DELAI = 300          # secondes : le premier appel charge les modèles (plusieurs minutes sur CPU)

st.set_page_config(page_title="MaintiDoc - recherche", layout="wide")
st.title("MaintiDoc : recherche multimodale")
st.caption("Livrable 2 : recherche seule dans le corpus autorisé, sans réponse générée")


@st.cache_data(ttl=60)
def utilisateurs():
    return httpx.get(f"{API}/utilisateurs", timeout=10).json()


def entete(uid: str) -> dict:
    return {"X-Utilisateur": uid}


try:
    liste = utilisateurs()
except httpx.HTTPError:
    st.error(f"API injoignable sur {API}. Lancer : python -m uvicorn src.api.main:app --port 8000")
    st.stop()

# --- Barre latérale : utilisateur et configuration ---
with st.sidebar:
    choix = st.selectbox("Utilisateur", liste, format_func=lambda u: f"{u['id']} ({', '.join(u['groupes'])})")
    configuration = st.radio("Configuration", ["texte+images", "texte"],
                             help="texte : recherche textuelle seule ; texte+images : fusion RRF texte, image et photo")

# --- Recherche ---
question = st.text_input("Question", placeholder="Que signifie le voyant orange de la pompe PC-80 ?")
photo = st.file_uploader("Photo (facultative)", type=["jpg", "jpeg", "png"])
if photo is not None:
    st.image(photo, caption="Photo de la question", width=260)

if st.button("Rechercher", type="primary"):
    fichiers = {"photo": (photo.name, photo.getvalue(), photo.type)} if photo is not None else None
    with st.spinner("Recherche…"):
        r = httpx.post(f"{API}/search", headers=entete(choix["id"]), timeout=DELAI,
                       data={"question": question, "configuration": configuration}, files=fichiers)
    if r.status_code != 200:
        st.error(f"Erreur {r.status_code} : {r.json().get('detail')}")
    else:
        resultats = r.json()["resultats"]
        st.subheader(f"{len(resultats)} meilleurs résultats pour {choix['id']}")
        if not resultats:
            st.info("Aucun élément autorisé ne correspond.")
        for i, res in enumerate(resultats, start=1):
            col_texte, col_image = st.columns([3, 1])
            with col_texte:
                page = f"p.{res['page']}" if res["page"] else "photo"
                st.markdown(f"**{i}. {res['document_id']}** ({res['version']}) · {page} · "
                            f"`{res['type_element']}` {res['label'] or ''} · score {res['score']}")
                st.caption(f"Section : {res['section'] or '-'} · rangs : {res['sources']}")
                st.text(res["extrait"][:400])
            with col_image:
                if res["image_key"]:
                    img = httpx.get(f"{API}/fichiers/{res['image_key']}", headers=entete(choix["id"]), timeout=30)
                    if img.status_code == 200:
                        st.image(img.content, width="stretch")
            st.divider()

# --- Ouverture d'une page : démontre le contrôle d'accès à l'ouverture ---
st.subheader("Ouvrir une page")
c1, c2, c3 = st.columns([3, 1, 1])
doc = c1.text_input("document_id", value="manuel_compresseur_v")
num = c2.number_input("page", min_value=1, value=5)
if c3.button("Ouvrir"):
    r = httpx.get(f"{API}/documents/{doc}/pages/{int(num)}", headers=entete(choix["id"]), timeout=30)
    if r.status_code == 200:
        st.image(r.content, caption=f"{doc} p.{int(num)}", width=600)
    else:
        st.error(f"{r.status_code} : {r.json().get('detail')}")
