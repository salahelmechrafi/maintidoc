# -*- coding: utf-8 -*-
"""Emplacement des polices DejaVu utilisées pour générer le corpus.

Au livrable 1, le corpus a été généré sous Linux, avec les polices du système
(/usr/share/fonts/truetype/dejavu/). Ce chemin n'existe pas sous Windows.
matplotlib embarque exactement les mêmes fichiers DejaVu (mpl-data/fonts/ttf) :
on les utilise en repli, ce qui donne un rendu identique sur les deux systèmes.
"""
import os

_LINUX = "/usr/share/fonts/truetype/dejavu/"

if os.path.exists(_LINUX + "DejaVuSans.ttf"):
    DOSSIER_DEJAVU = _LINUX
else:
    import matplotlib
    DOSSIER_DEJAVU = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf") + os.sep
