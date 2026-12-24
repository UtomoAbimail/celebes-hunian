"""Definisi fitur yang dipakai bersama oleh train_model.py dan app.py."""
import re

FEATURES = ["land_area", "building_area", "bedrooms", "bathrooms", "floors",
            "subsidy", "city", "province"]
CATEGORICAL = ["city", "province"]


def normalize_name(name):
    """'Kab. Maros' -> 'KAB MAROS', 'Sulawesi Selatan' -> 'SULAWESI SELATAN'.

    Dataset menulis kota seperti 'KAB BREBES', sedangkan DB kita 'Kab. Maros',
    jadi keduanya disamakan dulu: huruf besar, tanpa titik, spasi tunggal.
    """
    name = str(name).upper().replace(".", " ")
    return re.sub(r"\s+", " ", name).strip()
