"""Experimental, source-separated training from saved area annotations."""

import argparse
import json
import os
import random
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageDraw
from torch import nn
from torch.utils.data import DataLoader, Dataset

from app.annotation import TILE_SIZE, checksum_file, validate_shapes
from app.catalog import connect

PATCH = 128
STRIDE = 64
IGNORE = 255
CLASSES = ("Coal", "Conglomerate", "Sandstone", "Siltstone", "Claystone")
BACKGROUND_CLASSES = ("Background",) + CLASSES


class SmallUNet(nn.Module):
    def __init__(self, num_classes=len(CLASSES)):
        super().__init__()

        def block(inputs, outputs):
            return nn.Sequential(
                nn.Conv2d(inputs, outputs, 3, padding=1), nn.ReLU(),
                nn.Conv2d(outputs, outputs, 3, padding=1), nn.ReLU(),
            )

        self.encoder1 = block(1, 16)
        self.encoder2 = block(16, 32)
        self.bridge = block(32, 64)
        self.pool = nn.MaxPool2d(2)
        self.up2 = nn.ConvTranspose2d(64, 32, 2, stride=2)
        self.decoder2 = block(64, 32)
        self.up1 = nn.ConvTranspose2d(32, 16, 2, stride=2)
        self.decoder1 = block(32, 16)
        self.output = nn.Conv2d(16, num_classes, 1)

    def forward(self, image):
        first = self.encoder1(image)
        second = self.encoder2(self.pool(first))
        bridge = self.bridge(self.pool(second))
        decoded = self.decoder2(torch.cat((self.up2(bridge), second), dim=1))
        return self.output(self.decoder1(torch.cat((self.up1(decoded), first), dim=1)))


def load_sources(database, archive, train_ids, validation_ids, expected_revisions=None):
    if not train_ids or not validation_ids:
        raise ValueError("Both training and validation need at least one source.")
    all_ids = train_ids + validation_ids
    if len(set(all_ids)) != len(all_ids):
        raise ValueError("A working image cannot occur more than once or in both splits.")
    with connect(database) as db:
        db.execute("BEGIN")
        saved = db.execute("SELECT value FROM settings WHERE key='archive'").fetchone()
        if not saved or saved["value"] != str(archive):
            raise ValueError("The selected catalog is bound to a different archive path.")
        sources = []
        for work_id in all_ids:
            row = db.execute("""
                SELECT w.id, w.file_id, w.checksum, w.page, w.width, w.height, w.dpi, w.revision,
                       f.path, f.checksum AS current_checksum, f.present, s.data,
                       (SELECT COUNT(*) FROM mask_tiles m WHERE m.working_id=w.id) AS legacy_mask_tiles
                FROM working_images w JOIN files f ON f.id=w.file_id
                LEFT JOIN annotation_shapes s ON s.working_id=w.id WHERE w.id=?
            """, (work_id,)).fetchone()
            if not row:
                raise ValueError(f"Unknown working image: {work_id}")
            source = dict(row)
            if not source["present"] or source["checksum"] != source["current_checksum"]:
                raise ValueError(f"Source is missing or changed in the catalog: {source['path']}")
            if expected_revisions is not None and expected_revisions.get(work_id) != source["revision"]:
                raise ValueError(f"Annotations changed since the job was queued: {source['path']}")
            if source["legacy_mask_tiles"]:
                raise ValueError(f"Legacy pixel masks are not supported for training: {source['path']}")
            source["shapes"] = validate_shapes(json.loads(source.pop("data") or "[]"), source)
            if not source["shapes"]:
                raise ValueError(f"No saved areas for {source['path']} page {source['page']}.")
            source["split"] = "train" if work_id in train_ids else "validation"
            sources.append(source)
    train_sources = [source for source in sources if source["split"] == "train"]
    val_sources = [source for source in sources if source["split"] == "validation"]
    if ({s["file_id"] for s in train_sources} & {s["file_id"] for s in val_sources} or
            {s["checksum"] for s in train_sources} & {s["checksum"] for s in val_sources}):
        raise ValueError("The same source or byte-identical file occurs in both splits.")
    for source in sources:
        path = archive / source["path"]
        if path.is_symlink() or archive not in path.resolve().parents:
            raise ValueError(f"Unsafe source path: {source['path']}")
        if checksum_file(path) != source["checksum"]:
            raise ValueError(f"Source content changed: {source['path']}")
    return sources


def patch_origins(source):
    origins = set()
    for shape in source["shapes"]:
        xs = [point[0] for point in shape["points"]]
        ys = [point[1] for point in shape["points"]]
        for y in range(int(min(ys)) // STRIDE * STRIDE, int(max(ys)) + 1, STRIDE):
            for x in range(int(min(xs)) // STRIDE * STRIDE, int(max(xs)) + 1, STRIDE):
                origins.add((min(x, max(0, source["width"] - PATCH)),
                             min(y, max(0, source["height"] - PATCH))))
    return sorted(origins, key=lambda origin: (origin[1], origin[0]))


def read_patch(source, artifacts, x, y, background=False):
    image = Image.new("L", (PATCH, PATCH), 255)
    right, bottom = min(x + PATCH, source["width"]), min(y + PATCH, source["height"])
    for ty in range(y // TILE_SIZE, (bottom - 1) // TILE_SIZE + 1):
        for tx in range(x // TILE_SIZE, (right - 1) // TILE_SIZE + 1):
            tile_path = artifacts / source["id"] / f"{tx}-{ty}.png"
            with Image.open(tile_path) as tile:
                left, top = max(x, tx * TILE_SIZE), max(y, ty * TILE_SIZE)
                end_x, end_y = min(right, (tx + 1) * TILE_SIZE), min(bottom, (ty + 1) * TILE_SIZE)
                region = tile.crop((left - tx * TILE_SIZE, top - ty * TILE_SIZE,
                                    end_x - tx * TILE_SIZE, end_y - ty * TILE_SIZE)).convert("L")
                image.paste(region, (left - x, top - y))
    mask = Image.new("L", (PATCH, PATCH), 0 if background else IGNORE)
    draw = ImageDraw.Draw(mask)
    for shape in source["shapes"]:
        draw.polygon([(point[0] - x, point[1] - y) for point in shape["points"]],
                     fill=shape["class_id"] if background else shape["class_id"] - 1)
    if background:
        draw.rectangle((right - x, 0, PATCH, PATCH), fill=IGNORE)
        draw.rectangle((0, bottom - y, PATCH, PATCH), fill=IGNORE)
    return np.array(image, dtype=np.uint8), np.array(mask, dtype=np.uint8)


class Patches(Dataset):
    def __init__(self, sources, artifacts, background=False, seed=42):
        self.samples = []
        self.artifacts = artifacts
        self.background = background
        self.counts = np.zeros(len(BACKGROUND_CLASSES if background else CLASSES), dtype=np.int64)
        rng = random.Random(seed)
        for source in sources:
            origins = set(patch_origins(source))
            if background:
                for _ in range(32):
                    origins.add((rng.randint(0, max(0, source["width"] - PATCH)),
                                 rng.randint(0, max(0, source["height"] - PATCH))))
            for x, y in sorted(origins, key=lambda origin: (origin[1], origin[0])):
                _, mask = read_patch(source, artifacts, x, y, background)
                valid = mask != IGNORE
                if not valid.any():
                    continue
                self.samples.append((source, x, y))
                self.counts += np.bincount(mask[valid], minlength=len(self.counts))
        if not self.samples:
            raise ValueError("No labeled training patches could be generated.")

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, index):
        source, x, y = self.samples[index]
        image, mask = read_patch(source, self.artifacts, x, y, self.background)
        return torch.from_numpy(image.astype(np.float32)[None] / 255), torch.from_numpy(mask.astype(np.int64))


def evaluate(model, loader, classes=CLASSES):
    confusion = torch.zeros((len(classes), len(classes)), dtype=torch.int64)
    model.eval()
    with torch.no_grad():
        for images, labels in loader:
            predictions = model(images).argmax(dim=1)
            valid = labels != IGNORE
            indices = labels[valid] * len(classes) + predictions[valid]
            confusion += torch.bincount(indices, minlength=len(classes) ** 2).reshape(len(classes), len(classes))
    values = confusion.tolist()
    per_class = {}
    for i, name in enumerate(classes):
        support = int(confusion[i].sum())
        union = int(confusion[i].sum() + confusion[:, i].sum() - confusion[i, i])
        per_class[name] = {"labeled_pixels": support,
                           "iou": float(confusion[i, i] / union) if union else None}
    return {"confusion_matrix": values, "classes": per_class}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", nargs="+", required=True, metavar="WORK_ID")
    parser.add_argument("--validation", nargs="+", required=True, metavar="WORK_ID")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--background", choices=("ignore", "auto"), default="ignore")
    parser.add_argument("--expected-revisions", type=json.loads)
    args = parser.parse_args()
    if args.epochs < 1 or args.threads < 1:
        parser.error("epochs and threads must be positive")
    archive = Path(os.environ["LITHOLAB_ARCHIVE"]).resolve()
    database = Path(os.environ["LITHOLAB_DATABASE"]).resolve()
    output = args.output.resolve()
    if output == archive or archive in output.parents:
        raise ValueError("Training output must be outside the source archive.")
    sources = load_sources(database, archive, args.train, args.validation, args.expected_revisions)
    artifacts = Path(str(database) + ".artifacts")
    background = args.background == "auto"
    classes = BACKGROUND_CLASSES if background else CLASSES
    train = Patches([s for s in sources if s["split"] == "train"], artifacts, background, args.seed)
    validation = Patches([s for s in sources if s["split"] == "validation"], artifacts, background, args.seed + 1)
    if np.any(train.counts == 0):
        missing = [classes[i] for i, count in enumerate(train.counts) if not count]
        raise ValueError(f"Training has no labeled pixels for: {', '.join(missing)}")
    output.mkdir(parents=True, exist_ok=False)
    manifest = {"sources": sources, "classes": classes, "patch_size": PATCH, "stride": STRIDE,
                "ignored_label": IGNORE, "epochs": args.epochs, "seed": args.seed,
                "background_policy": "unmarked" if background else "ignore",
                "train_patches": len(train), "validation_patches": len(validation),
                "train_labeled_pixels": train.counts.tolist(),
                "validation_labeled_pixels": validation.counts.tolist(),
                "notes": ("Unmarked pixels are assumed background, including potentially unannotated geology."
                          if background else "Areas are weak pixel labels; all other pixels are ignored.")}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.set_num_threads(args.threads)
    model = SmallUNet(len(classes))
    weights = 1 / np.sqrt(train.counts.astype(np.float64))
    weights /= weights.mean()
    loss_fn = nn.CrossEntropyLoss(weight=torch.tensor(weights, dtype=torch.float32), ignore_index=IGNORE)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001)
    train_loader = DataLoader(train, batch_size=8, shuffle=True)
    validation_loader = DataLoader(validation, batch_size=8, shuffle=False)
    history = []
    for epoch in range(1, args.epochs + 1):
        model.train()
        total_loss = 0.0
        for images, labels in train_loader:
            optimizer.zero_grad()
            loss = loss_fn(model(images), labels)
            loss.backward()
            optimizer.step()
            total_loss += loss.item() * len(images)
        metrics = {"epoch": epoch, "train_loss": total_loss / len(train),
                   "validation": evaluate(model, validation_loader, classes)}
        history.append(metrics)
        print(json.dumps(metrics), flush=True)
        temp_metrics = output / ".metrics.tmp"
        temp_metrics.write_text(json.dumps(history, indent=2), encoding="utf-8")
        os.replace(temp_metrics, output / "metrics.json")
        temp_model = output / ".model.tmp"
        torch.save({"architecture": "SmallUNet", "classes": classes, "state_dict": model.state_dict()},
                   temp_model)
        os.replace(temp_model, output / "model.pt")
    print(f"Finished. Results: {output}", flush=True)


if __name__ == "__main__":
    main()
