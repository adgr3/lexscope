"""GPU encoder for MMLW E5 chunk vectors; builds go through tools.vecstore (VECTORS.md).

data/embed-env/bin/python -m tools.vectors RELEASE --device cuda [--reuse OTHER_RELEASE]
"""

import argparse
import os
from pathlib import Path

# Thread limits must be set before numpy/torch/transformers are imported.
os.environ.setdefault("RAYON_NUM_THREADS", "6")
os.environ.setdefault("OMP_NUM_THREADS", "4")
import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer

MODEL = "sdadas/mmlw-e5-small"
REVISION = "2c03d4d83448f7c780ff13883eea63abfb897055"
BLOCK = 4096
DIM = 384
FORMAT = "cls-v1-416-32"


class Encoder:
    def __init__(self, path, device):
        self.device = device
        self.t = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.m = (
            AutoModel.from_pretrained(path, local_files_only=True, use_safetensors=True)
            .to(device)
            .eval()
        )
        if device == "cuda":
            self.m.bfloat16()
        self.cls = self.t.cls_token_id
        self.sep = self.t.sep_token_id
        self.pad = self.t.pad_token_id

    @torch.inference_mode()
    def embed(self, seqs):
        n = max(map(len, seqs))
        x = torch.tensor(
            [s + [self.pad] * (n - len(s)) for s in seqs], device=self.device
        )
        cls = (
            self.m(input_ids=x, attention_mask=(x != self.pad).long())
            .last_hidden_state[:, 0]
            .float()
        )
        y = torch.nn.functional.normalize(cls, dim=1).cpu().numpy()
        if not np.isfinite(y).all() or y.shape[1] != DIM:
            raise ValueError("Invalid vectors")
        return y

    def chunks(self, rows):
        prefixes = self.t(
            ["passage: " + title + " " + label + " " for _, title, label, _ in rows],
            max_length=88,
            truncation=True,
            add_special_tokens=False,
            return_attention_mask=False,
        )["input_ids"]
        bodies = self.t(
            [" ".join(body.split()) for *_, body in rows],
            add_special_tokens=False,
            return_attention_mask=False,
            verbose=False,
        )["input_ids"]
        for (rid, *_), prefix, body in zip(rows, prefixes, bodies, strict=True):
            for start in range(0, max(1, len(body)), 384):
                yield (
                    rid,
                    start,
                    [self.cls] + prefix + body[start : start + 416] + [self.sep],
                )
                if start + 416 >= len(body):
                    break

    def query(self, text):
        return self.embed(
            [self.t("query: " + text, truncation=True, max_length=512)["input_ids"]]
        )[0]


def build(root, model, device, batch, reuse=()):
    """Incremental build of vectors/<model space>/ (tools.vecstore): reuses every chunk
    whose key is known from this release, the reuse releases or an interrupted run."""
    from tools.vecstore import build as incremental
    from tools.verify_model import check_files, manifest_for

    manifest = manifest_for(model)
    if manifest["revision"] != REVISION or manifest["model"] != MODEL:
        raise ValueError("Encoder supports only the pinned MMLW model")
    problems = check_files(model, manifest, full=True, export=False)
    if problems:
        raise ValueError("Model files differ from the manifest: " + "; ".join(problems))
    enc = Encoder(model, device)
    return incremental(
        root, manifest, model / "tokenizer.json", enc.embed, reuse, batch=batch
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--model", type=Path, default=Path("data/models/mmlw"))
    p.add_argument("--device", choices=("cuda", "cpu"), default="cpu")
    p.add_argument("--batch", type=int, default=64)
    p.add_argument(
        "--reuse",
        type=Path,
        action="append",
        default=[],
        help="release whose keyed index (same model space) supplies known vectors",
    )
    args = p.parse_args()
    build(args.root, args.model, args.device, args.batch, args.reuse)
