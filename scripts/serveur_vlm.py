"""Serveur Transformers compatible OpenAI pour Qwen2.5-VL (machine avec GPU, ex. Colab T4).

    pip install "transformers==5.22.2" accelerate bitsandbytes pillow fastapi uvicorn
    VLM_CLE_API=... python scripts/serveur_vlm.py --quantification 4bit

C'est l'alternative à vLLM quand la configuration n'est pas prise en charge. Seule la partie de l'API
utilisée par l'agent est fournie : POST /v1/chat/completions, sans flux. Transformers ne contraint pas
la sortie au schéma JSON : le schéma est dans le prompt et l'agent valide la réponse avec Pydantic.
"""
from __future__ import annotations

import argparse
import base64
import hmac
import io
import os
import threading
import time


def charger(modele: str, revision: str | None, quantification: str):
    import torch
    from transformers import AutoProcessor, BitsAndBytesConfig, Qwen2_5_VLForConditionalGeneration
    options = {"revision": revision, "device_map": "auto", "dtype": torch.float16 if torch.cuda.is_available() else torch.bfloat16}
    if quantification == "4bit":
        options["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.float16)
    elif quantification == "8bit":
        options["quantization_config"] = BitsAndBytesConfig(load_in_8bit=True)
    # max_pixels borne le nombre de jetons par image (environ 1 000), donc la mémoire
    processeur = AutoProcessor.from_pretrained(modele, revision=revision, max_pixels=1024 * 28 * 28)
    return Qwen2_5_VLForConditionalGeneration.from_pretrained(modele, **options).eval(), processeur


def convertir(messages: list[dict]) -> tuple[list[dict], list]:
    """Messages OpenAI -> messages Qwen + images. Seules les images « data: » sont acceptées : le serveur
    ne télécharge jamais une adresse."""
    from PIL import Image
    sortie, images = [], []
    for m in messages:
        parties = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
        contenu = []
        for p in parties:
            if p["type"] == "text":
                contenu.append({"type": "text", "text": p["text"]})
            else:
                url = p["image_url"]["url"]
                if not url.startswith("data:image/"):
                    raise ValueError("seules les images encodées en base64 sont acceptées")
                images.append(Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB"))
                contenu.append({"type": "image"})
        sortie.append({"role": m["role"], "content": contenu})
    return sortie, images


def creer_application(modele, processeur, nom: str, cle: str):
    import torch
    from fastapi import Body, FastAPI, Header, HTTPException
    app, verrou = FastAPI(title="Serveur VLM MaintiDoc"), threading.Lock()

    @app.post("/v1/chat/completions")
    def completer(corps: dict = Body(...), authorization: str = Header("")):
        if not hmac.compare_digest(authorization.encode(), f"Bearer {cle}".encode()):
            raise HTTPException(401, "clé invalide")
        try:
            messages, images = convertir(corps["messages"])
        except (KeyError, ValueError, TypeError) as e:
            raise HTTPException(400, f"requête invalide : {type(e).__name__}") from None
        texte = processeur.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        entrees = processeur(text=[texte], images=images or None, return_tensors="pt").to(modele.device)
        n = entrees["input_ids"].shape[1]
        with verrou, torch.inference_mode():         # une génération à la fois : mémoire GPU limitée
            sortie = modele.generate(**entrees, do_sample=False,
                                     max_new_tokens=int(corps.get("max_completion_tokens") or corps.get("max_tokens") or 512))
        jetons = sortie[0, n:]
        return {"id": f"chatcmpl-{time.time_ns()}", "object": "chat.completion", "created": int(time.time()), "model": nom,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": processeur.decode(jetons, skip_special_tokens=True)}}],
                "usage": {"prompt_tokens": n, "completion_tokens": len(jetons), "total_tokens": n + len(jetons)}}
    return app


def main() -> None:
    import uvicorn
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--modele", default="Qwen/Qwen2.5-VL-7B-Instruct")
    p.add_argument("--revision")
    p.add_argument("--quantification", choices=["aucune", "8bit", "4bit"], default="4bit")
    p.add_argument("--port", type=int, default=8200)
    a = p.parse_args()
    cle = os.environ.get("VLM_CLE_API", "")
    if len(cle) < 16:
        raise SystemExit("VLM_CLE_API est obligatoire (16 caractères minimum) : le serveur sera joignable par un tunnel.")
    modele, processeur = charger(a.modele, a.revision, a.quantification)
    uvicorn.run(creer_application(modele, processeur, a.modele, cle), host="127.0.0.1", port=a.port)


if __name__ == "__main__":
    main()
