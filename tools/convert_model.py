"""Export the MMLW E5 encoder for offline CPU queries. Check ONNX against torch."""

import argparse
import os
from pathlib import Path

# Same limits as tools.vectors; must be set before numpy/onnxruntime/torch load.
os.environ.setdefault("RAYON_NUM_THREADS", "6")
os.environ.setdefault("OMP_NUM_THREADS", "4")
import numpy as np
import onnxruntime as ort
import torch

from tools.vectors import Encoder


class QueryModel(torch.nn.Module):
    def __init__(self, encoder):
        super().__init__()
        self.encoder = encoder

    def forward(self, input_ids, attention_mask):
        hidden = self.encoder(
            input_ids, attention_mask=attention_mask
        ).last_hidden_state
        return torch.nn.functional.normalize(hidden[:, 0].float(), dim=1)


def convert(folder):
    enc = Encoder(folder, "cpu")
    enc.m.set_attn_implementation("eager")
    model = QueryModel(enc.m).eval()
    x = enc.t("query: prawo pracy", return_tensors="pt")
    path = folder / "encoder.onnx"
    with torch.inference_mode():
        torch.onnx.export(
            model,
            (x["input_ids"], x["attention_mask"]),
            str(path),
            input_names=["input_ids", "attention_mask"],
            output_names=["vector"],
            dynamic_axes={"input_ids": {1: "length"}, "attention_mask": {1: "length"}},
            opset_version=17,
            dynamo=False,
        )
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    for q in [
        "mandat",
        "odszkodowanie za rozwiązanie umowy o pracę",
        "Czy mogę zwrócić rzecz kupioną w internecie?",
    ]:
        x = enc.t("query: " + q, return_tensors="np")
        y = session.run(None, {k: x[k] for k in ("input_ids", "attention_mask")})[0][0]
        np.testing.assert_allclose(y, enc.query(q), atol=1e-5)
    print("Verified", path)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    convert(p.parse_args().folder)
