"""Single offline worker for training and tiled page predictions."""

import fcntl
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from app.annotation import TILE_SIZE, checksum_file, get_working
from app.catalog import connect, initialize
from train import BACKGROUND_CLASSES, PATCH, SmallUNet

DATABASE = Path(os.environ["LITHOLAB_DATABASE"])
ARCHIVE = Path(os.environ["LITHOLAB_ARCHIVE"]).resolve()
RUNS = Path(os.environ["LITHOLAB_RUNS"])
ARTIFACTS = Path(str(DATABASE) + ".artifacts")
logging.basicConfig(level=logging.INFO)


def update(job_id, status, error=None, progress=None):
    with connect(DATABASE) as db:
        db.execute("""UPDATE ml_jobs SET status=?,error=?,progress=?,updated_at=datetime('now')
                      WHERE id=?""", (status, error, progress, job_id))


def claim():
    with connect(DATABASE) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM ml_jobs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE ml_jobs SET status='running',updated_at=datetime('now') WHERE id=?", (row["id"],))
        return dict(row) if row else None


def train(job_id, payload):
    output = RUNS / f"run-{job_id}"
    log = RUNS / f".train-{job_id}.log"
    command = [sys.executable, "train.py", "--train", *payload["train"], "--validation", *payload["validation"],
               "--output", str(output), "--epochs", str(payload["epochs"]), "--threads", "2",
               "--background", "auto", "--expected-revisions", json.dumps(payload["revisions"])]
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        raise RuntimeError(f"Training failed (exit {result.returncode}):\n{log.read_text(encoding='utf-8')[-4000:]}")


def predict(job_id, payload):
    with connect(DATABASE) as db:
        work = get_working(db, payload["work_id"])
    if not work or not work["present"] or work["checksum"] != work["current_checksum"] or work["checksum"] != payload["checksum"]:
        raise ValueError("The source changed or is no longer available.")
    source = ARCHIVE / work["path"]
    if source.is_symlink() or ARCHIVE not in source.resolve().parents or checksum_file(source) != work["checksum"]:
        raise ValueError("The original source changed since discovery.")
    checkpoint = torch.load(RUNS / payload["model"] / "model.pt", map_location="cpu", weights_only=True)
    if checkpoint["architecture"] != "SmallUNet" or tuple(checkpoint["classes"]) != BACKGROUND_CLASSES:
        raise ValueError("The selected model does not support background predictions.")
    torch.set_num_threads(2)
    model = SmallUNet(len(BACKGROUND_CLASSES))
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    predictions = RUNS / "predictions"
    predictions.mkdir(exist_ok=True)
    total_x = (work["width"] + TILE_SIZE - 1) // TILE_SIZE
    total_y = (work["height"] + TILE_SIZE - 1) // TILE_SIZE
    total = total_x * total_y
    scale = min(1.0, 2048 / max(work["width"], work["height"]))
    size = (max(1, round(work["width"] * scale)), max(1, round(work["height"] * scale)))
    overview = Image.new("L", size)
    overview_confidence = Image.new("L", size)
    with tempfile.TemporaryDirectory(prefix=f".{job_id}-", dir=predictions) as temp, torch.no_grad():
        root = Path(temp)
        done = 0
        for y in range(total_y):
            for x in range(total_x):
                with Image.open(ARTIFACTS / work["id"] / f"{x}-{y}.png") as tile:
                    image = np.array(tile.convert("L"), dtype=np.uint8)
                height, width = image.shape
                classes = np.zeros((height, width), dtype=np.uint8)
                confidence = np.zeros((height, width), dtype=np.uint8)
                patches, positions = [], []
                for py in range(0, height, PATCH):
                    for px in range(0, width, PATCH):
                        patch = np.full((PATCH, PATCH), 255, dtype=np.uint8)
                        part = image[py:py + PATCH, px:px + PATCH]
                        patch[:part.shape[0], :part.shape[1]] = part
                        patches.append(patch)
                        positions.append((px, py, part.shape[1], part.shape[0]))
                for start in range(0, len(patches), 8):
                    batch = np.stack(patches[start:start + 8]).astype(np.float32)[:, None] / 255
                    probability = model(torch.from_numpy(batch)).softmax(dim=1)
                    conf, label = probability.max(dim=1)
                    for index, (px, py, w, h) in enumerate(positions[start:start + 8]):
                        classes[py:py + h, px:px + w] = label[index, :h, :w].numpy()
                        confidence[py:py + h, px:px + w] = (conf[index, :h, :w].numpy() * 255).astype(np.uint8)
                Image.fromarray(classes).save(root / f"{x}-{y}.png")
                Image.fromarray(confidence).save(root / f"{x}-{y}-confidence.png")
                left, top = round(x * TILE_SIZE * scale), round(y * TILE_SIZE * scale)
                right, bottom = round((x * TILE_SIZE + width) * scale), round((y * TILE_SIZE + height) * scale)
                if right > left and bottom > top:
                    overview.paste(Image.fromarray(classes).resize((right - left, bottom - top), Image.Resampling.NEAREST), (left, top))
                    overview_confidence.paste(Image.fromarray(confidence).resize((right - left, bottom - top), Image.Resampling.NEAREST), (left, top))
                done += 1
                update(job_id, "running", progress=f"{done}/{total} tiles")
        overview.save(root / "overview.png")
        overview_confidence.save(root / "overview-confidence.png")
        (root / "metadata.json").write_text(json.dumps(payload), encoding="utf-8")
        os.rename(root, predictions / job_id)


def heartbeat():
    while True:
        try:
            (RUNS / ".worker-heartbeat").touch()
        except OSError:
            logging.exception("Cannot update worker heartbeat")
        time.sleep(5)


def main():
    RUNS.mkdir(parents=True, exist_ok=True)
    with (RUNS / ".worker.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        initialize(DATABASE, ARCHIVE)
        with connect(DATABASE) as db:
            db.execute("""UPDATE ml_jobs SET status='failed',error='Worker stopped while this job was running.',
                          updated_at=datetime('now') WHERE status='running'""")
        threading.Thread(target=heartbeat, daemon=True).start()
        while True:
            job = claim()
            if not job:
                time.sleep(2)
                continue
            try:
                payload = json.loads(job["payload"])
                if job["kind"] == "train":
                    train(job["id"], payload)
                elif job["kind"] == "predict":
                    predict(job["id"], payload)
                else:
                    raise ValueError("Unknown job type.")
                update(job["id"], "succeeded", progress="Complete")
            except Exception as exc:
                logging.exception("Job %s failed", job["id"])
                update(job["id"], "failed", error=str(exc))


if __name__ == "__main__":
    main()
