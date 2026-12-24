"""Prediksi XGBoost tanpa library xgboost/pandas (supaya muat di Vercel).

Model yang sama persis (price_model.json dari train_model.py), hanya dihitung dengan Python biasa:
hasil = base_score + jumlah nilai daun dari 800 pohon. Pohon dibaca dari model/trees.json,
yaitu versi ringkas price_model.json yang dibuat oleh compact_model().
"""
import json
import math
import struct
from pathlib import Path


def f32(v):
    """Bulatkan ke float32, seperti yang dilakukan xgboost sebelum membandingkan dengan ambang split."""
    return struct.unpack("f", struct.pack("f", v))[0]


def compact_model(src, dst):
    """price_model.json (43 MB) -> trees.json: hanya kolom yang dipakai untuk memprediksi."""
    learner = json.loads(Path(src).read_text(encoding="utf-8"))["learner"]
    trees = []
    for t in learner["gradient_booster"]["model"]["trees"]:
        cats = {}
        for node, seg, size in zip(t["categories_nodes"], t["categories_segments"], t["categories_sizes"]):
            cats[str(node)] = t["categories"][seg:seg + size]
        trees.append(dict(left=t["left_children"], right=t["right_children"], feat=t["split_indices"],
                          cond=t["split_conditions"], dleft=t["default_left"], ctype=t["split_type"], cats=cats))
    base = float(learner["learner_model_param"]["base_score"].strip("[]"))
    out = dict(base_score=base, feature_names=learner["feature_names"], trees=trees)
    Path(dst).write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")


class TreeModel:
    def __init__(self, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.base = data["base_score"]
        self.trees = [(t["left"], t["right"], t["feat"], [f32(c) for c in t["cond"]], t["dleft"], t["ctype"],
                       {int(k): set(v) for k, v in t["cats"].items()}) for t in data["trees"]]

    def predict_one(self, x):
        """x: list nilai fitur sesuai urutan FEATURES. Kategori = indeks (int), tidak dikenal = None."""
        x = [None if v is None else f32(float(v)) for v in x]  # indeks kategori 3 -> 3.0, tetap cocok dengan {3}
        total = self.base
        for left, right, feat, cond, dleft, ctype, cats in self.trees:
            n = 0
            while left[n] != -1:
                v = x[feat[n]]
                if v is None or (isinstance(v, float) and math.isnan(v)):
                    n = left[n] if dleft[n] else right[n]
                elif ctype[n] == 1:  # split kategori: kategori yang tercatat pergi ke kanan
                    n = right[n] if v in cats[n] else left[n]
                else:
                    n = left[n] if v < cond[n] else right[n]
            total += cond[n]  # di daun, split_conditions berisi nilai daun
        return total
