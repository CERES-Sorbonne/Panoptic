"""Bake a 3D image space from a folder of images.

Stages (each cached on disk, rerun skips finished ones):
  1. scan    -> meta.json (paths, style label per image)
  2. embed   -> emb.npy (SigLIP2 image embeddings) + thumbs/<i>.jpg (256px) + atlas tiles
  3. umap    -> pos3d.f32 (3D UMAP coordinates, normalised to [-1, 1])

Then tree.py bakes the cluster tree for dendro.html.

Usage: python bake.py <image_root> <out_dir>
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image

SRC = Path(sys.argv[1])
OUT = Path(sys.argv[2])
THUMB = 256
TILE = 32
ATLAS = 2048
PER_ATLAS = (ATLAS // TILE) ** 2  # 4096 tiles per atlas page
EXTS = {".jpg", ".jpeg", ".png", ".webp"}

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "thumbs").mkdir(exist_ok=True)
(OUT / "atlas").mkdir(exist_ok=True)


def scan():
    meta_path = OUT / "meta.json"
    if meta_path.exists():
        return json.loads(meta_path.read_text())
    files = sorted(p for p in SRC.rglob("*") if p.suffix.lower() in EXTS and not p.name.startswith("."))
    styles = sorted({p.parent.name for p in files})
    meta = {
        "styles": styles,
        "names": [p.stem for p in files],
        "style": [styles.index(p.parent.name) for p in files],
        "paths": [str(p.relative_to(SRC)) for p in files],
        "tile": TILE, "atlas": ATLAS, "perAtlas": PER_ATLAS, "thumb": THUMB,
    }
    meta_path.write_text(json.dumps(meta))
    return meta


def collate(batch):
    import torch
    idx, px, tiles, asp = zip(*batch)
    return list(idx), torch.stack(px), tiles, asp


class Images:
    """Torch dataset: decodes once, returns model input + thumb bytes + atlas tile."""

    def __init__(self, paths, processor):
        self.paths = paths
        self.processor = processor

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        try:
            img = Image.open(SRC / self.paths[i])
            img.draft("RGB", (THUMB * 2, THUMB * 2))
            img = img.convert("RGB")
        except Exception:
            img = Image.new("RGB", (THUMB, THUMB), (40, 40, 40))
        thumb = img.copy()
        thumb.thumbnail((THUMB, THUMB), Image.LANCZOS)
        thumb.save(OUT / "thumbs" / f"{i}.jpg", quality=82)
        # square-cropped tile for the far-away atlas
        w, h = img.size
        s = min(w, h)
        tile = img.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s)).resize((TILE, TILE), Image.LANCZOS)
        px = self.processor(images=img, return_tensors="pt")["pixel_values"][0]
        return i, px, np.asarray(tile), img.size[0] / img.size[1]


def embed(meta):
    emb_path = OUT / "emb.npy"
    if emb_path.exists():
        return np.load(emb_path)
    import torch
    from torch.utils.data import DataLoader
    from transformers import AutoModel, AutoProcessor

    name = "google/siglip2-base-patch16-224"
    model = AutoModel.from_pretrained(name).to("mps").eval().half()
    proc = AutoProcessor.from_pretrained(name).image_processor
    n = len(meta["paths"])
    emb = np.zeros((n, model.config.vision_config.hidden_size), np.float32)
    aspect = np.ones(n, np.float32)
    pages = [np.zeros((ATLAS, ATLAS, 3), np.uint8) for _ in range((n + PER_ATLAS - 1) // PER_ATLAS)]
    cols = ATLAS // TILE

    dl = DataLoader(Images(meta["paths"], proc), batch_size=64, num_workers=12, collate_fn=collate)
    done = 0
    with torch.no_grad():
        for idx, px, tiles, asp in dl:
            out = model.get_image_features(pixel_values=px.to("mps").half())
            if not torch.is_tensor(out):
                out = out.pooler_output
            out = torch.nn.functional.normalize(out.float(), dim=-1).cpu().numpy()
            for k, i in enumerate(idx):
                emb[i] = out[k]
                aspect[i] = asp[k]
                p, r = divmod(i, PER_ATLAS)
                y, x = divmod(r, cols)
                pages[p][y * TILE:(y + 1) * TILE, x * TILE:(x + 1) * TILE] = tiles[k]
            done += len(idx)
            if done % 3200 < 64:
                print(f"embed {done}/{n}", flush=True)
    for p, page in enumerate(pages):
        Image.fromarray(page).save(OUT / "atlas" / f"{p}.jpg", quality=88)
    aspect.tofile(OUT / "aspect.f32")
    np.save(emb_path, emb)
    return emb


def reduce3d(emb):
    out = OUT / "pos3d.f32"
    if out.exists():
        return
    import umap
    print("umap 3D...", flush=True)
    pos = umap.UMAP(n_components=3, n_neighbors=30, min_dist=0.1, metric="cosine", verbose=True).fit_transform(emb)
    pos -= pos.mean(0)
    pos /= np.abs(pos).max()
    pos.astype(np.float32).tofile(out)


if __name__ == "__main__":
    m = scan()
    print(len(m["paths"]), "images,", len(m["styles"]), "styles", flush=True)
    e = embed(m)
    reduce3d(e)
    print("done", flush=True)
