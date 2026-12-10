# LithoLab: Discovery and Annotation

LithoLab is a local Flask application for inspecting a geological source archive.
The first milestone catalogs files, not inferred boreholes or reports. It does
not modify, move, rename, or convert the archive. Run it only on a trusted local
machine; there is no authentication or protection against untrusted network users.

## Run locally

Python 3.10+ is required. From this directory:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
flask --app app:create_app run --host 127.0.0.1 --port 5000
```

Open http://127.0.0.1:5000 and select **Scan archive**. The first scan reads
and hashes every file, so it may take a while; rescanning repeats this work.
The default archive is `../boreholes/`. Set `LITHOLAB_ARCHIVE` to use another
directory, and `LITHOLAB_DATABASE` to select a separate SQLite catalog.
The default catalog is `instance/catalog.sqlite3`. The database must be outside
the archive, and each catalog is bound to one archive path. Back up this database
to preserve review decisions, statuses, palettes and masks. Also back up the
adjacent `catalog.sqlite3.artifacts/` directory, which holds working image tiles.
Neither contains the source files.
Do not run concurrent scans or multiple application instances against the same
catalog. Run on a local filesystem with a stable, read-only archive.

### Backup and restore

Save annotations in the editor first; browser-only unsaved changes cannot be
backed up. Stop training jobs before backup. The backup uses SQLite's online
backup API and copies the working tiles referenced by that catalog snapshot,
plus the contents of the model directory. It verifies database integrity and
SHA-256 checksums before publishing a uniquely named backup. It does **not**
copy the original archive. Keep a separate backup of the source archive and
copy LithoLab backups to another disk or machine for protection against disk
failure.

After setting the Docker environment variables below for the catalog in use:

```sh
mkdir -p backups instance/training-runs
docker compose --profile backup run --build --rm --no-deps backup create
docker compose --profile backup run --rm --no-deps backup verify /backups/BACKUP_NAME
```

By default the model directory is `instance/training-runs`; set
`LITHOLAB_MODELS_DIR` if it is elsewhere. Backups are stored under `backups/`,
outside Git. To restore, first verify the backup as above, stop the app and
copy its `catalog.sqlite3`, `catalog.sqlite3.artifacts/` and `training-runs/`
into a **new empty directory**, without overwriting existing state. Set
`LITHOLAB_STATE_DIR` to that directory, `LITHOLAB_DB_NAME=catalog.sqlite3`,
and `LITHOLAB_MODELS_DIR` to its `training-runs` directory before restarting.
The original archive must be available at the same absolute path recorded in
the catalog. The backup manifest records that path and every file checksum.

### Docker

The web image uses one Gunicorn worker, with the original archive mounted
read-only and the catalog and working tiles in a separate writable directory.
The port is bound to loopback; the app has no authentication.

```sh
export LITHOLAB_ARCHIVE_PATH="$(realpath ../boreholes)"
export LITHOLAB_UID="$(id -u)" LITHOLAB_GID="$(id -g)"
mkdir -p instance/training-runs
docker compose up --build -d app worker
```

Open http://127.0.0.1:5879. Set `LITHOLAB_PORT` to choose another host port.
To use an existing catalog, set `LITHOLAB_STATE_DIR` to its absolute parent
directory and `LITHOLAB_DB_NAME` to its filename. The archive path must match
the absolute path recorded when that catalog was created. Its adjacent
`.artifacts` directory must be present. Stop any other app using that catalog
before starting the container; do not remove the original state without a
verified backup. Shut down with `docker compose down`.

Run the focused tests:

```sh
python -m unittest discover -s tests -v
```

### Experimental web training and predictions

Open **Training & models** from the archive, assign saved annotated pages to
training and validation, and start a run. The offline Docker worker processes
one job at a time; the page shows its status and validation metrics. If the
worker is unavailable, start it with `docker compose up -d worker`. Interrupted
running jobs are marked failed on worker restart; queued jobs remain queued.

The web workflow treats every unmarked source pixel as background. This can
incorrectly label unannotated geology as background, especially on partially
annotated pages. Label all five lithologies in the training split, and check
the results carefully. Legacy pixel masks are not supported for training.
Do not edit training annotations after queueing: their revisions are checked
when the worker starts the job.

To predict, open an editor page, select a completed background-capable model,
and choose **Predict page**. Select a completed prediction in the overlay
control. Background is transparent; colored pixels represent the predicted
lithologies, with opacity affected by model confidence and the editor's
overlay slider. Confidence is not calibrated. Predictions are experimental,
stored separately from annotations, and never automatically accepted as
geological interpretation. Full-page CPU inference may take a long time and
requires disk space for prediction tiles.

Choose at least one annotated page for each split. All pages from the same
file, and byte-identical files, must stay in the same split. Identical content
checks do not detect related scans or confirm borehole/report identity;
manually keep all related documents together to prevent leakage. With a single
validation source, scores are exploratory and may not generalize. Metrics count
overlapping validation patches and should not be read as independent examples
or full-page accuracy. Runs record source paths, checksums, page numbers,
revisions, geometry, splits, metrics and a model checkpoint. Only load models
from trusted sources.

### Experimental command-line training

The optional Docker training image runs independently of the web process. It
trains a small CPU U-Net on grayscale patches from saved quadrilateral areas:
pixels inside each area receive its class, and all other pixels are ignored,
not treated as background. Overlapping areas follow editor drawing order.
This is weak supervision, not a pixel-accurate segmentation dataset. Legacy
pixel masks are not yet supported. Models trained with this default five-class
policy cannot be used for page-wide predictions in the UI; the web workflow
uses the six-class automatic-background policy described above.

Choose at least one annotated working-image ID for each split. All pages from
the same file, and byte-identical files, must stay in the same split. Identical
content checks do not detect related scans or confirm borehole/report identity;
manually keep all related documents together to prevent leakage. With a single
validation source, scores are exploratory and may not generalize. The manifest
records source paths, checksums, page numbers, revisions, geometry and splits.
Metrics count overlapping validation patches and should not be read as
independent examples or full-page accuracy.

```sh
mkdir -p instance/training-runs
docker compose --profile training build train
docker compose --profile training run --rm train \
  --train TRAIN_WORK_ID [MORE_TRAIN_WORK_IDS] \
  --validation VALIDATION_WORK_ID \
  --output /runs/my-experiment
```

Working-image IDs are returned by `POST /api/annotations/prepare` for a file
and page. Runs do not overwrite existing output directories. Each contains a
manifest, epoch metrics (including a per-class confusion matrix and IoU), and
the final `model.pt`. These files are local artifacts, not source scans. The
training container has no network access and mounts the catalog, working tiles
and archive read-only. Only load model files from trusted sources.

## How discovery works

Each regular file is recorded with its original relative path, size, SHA-256,
format-specific metadata, and any read error. Image metadata comes from Pillow;
PDF page counts come from pypdf. Other formats are cataloged but not previewed.
Symlinks are skipped. A scan runs in the web request and replaces the current
inventory atomically only after directory traversal; inaccessible directories
abort the scan, while individual unreadable or corrupt files are flagged.
Missing files are hidden, not deleted from the catalog. If a file's contents
change, its import status resets and prior relationship reviews no longer apply.
Preview requests detect size or modification-time changes since the last scan.

SHA-256 matches suggest byte-identical duplicates. Files with the same filename
stem in the same folder and different supported extensions are suggested as
possible variants; this is **not** evidence that they depict the same page or
that a PNG is a reliable conversion. Adjacent numbered filenames in the same
folder and format suggest a possible page series, without asserting page order.
Accept, reject or reset each suggestion
after inspection. Decisions are bound to both checksums; they do not merge files
or assert a document, borehole, page order, or geological interpretation.
Suggestions are deliberately conservative and will miss related files with
different names. PDF rendering uses the browser's built-in PDF viewer; its
capabilities depend on the browser. Image previews are generated on demand in
memory and limited to 8,000 pixels on the longest side; multi-page TIFFs can be
browsed. The local limit is 350 million pixels (larger images are flagged);
this accommodates the observed long scans but decoding them may use substantial
memory. Corrupt or larger images are reported rather than silently converted.

Import statuses are manual file-level workflow markers, not annotations. The
annotation indicator counts pages with saved annotations for the current source
checksum. Documents, boreholes, scanned pages, derived images, extracted
regions and geological profiles are distinct concepts, but none are inferred or
created from paths in this milestone. Original TIFFs should be checked when
assessing image variants. Depths, elevations, coordinates, interval provenance
and class definitions are intentionally not invented.

## Painting a page

Select an image or PDF in the browser, choose the page, then click **Annotate
page**. Editor URLs use a catalog-assigned source-file name and page, such as
`/C-128-96/2`. Colliding names receive an ID suffix; these identifiers remain
reserved in the catalog even if a file disappears. They identify source files,
not confirmed boreholes. Old numeric editor URLs continue to redirect.
On first opening, LithoLab generates lossless full-resolution PNG
working tiles and a smaller overview in the artifacts directory. Original image
pages retain their pixel dimensions (after EXIF orientation); PDF pages are
rasterized at 200 dpi, which is recorded with the working image. PDF conversion
is on demand, not a bulk archive conversion. Preparation can take time and disk
space, and decoding very large scans may require substantial memory. Pages over
350 million pixels are refused.

Choose a lithology and drag on the image to create a labelled area. Select an
area to move it; drag its corners independently or drag the side arrows to
adjust its size. Side drags move perpendicular to the edge; use corners to
adjust tilt. Areas must remain convex and inside the image. Palette
selection sets the class for new areas without changing existing ones. To
reclassify an area, select it, choose a class, and use **Apply class to selected
area**; Delete removes it. Areas may
overlap and are drawn in creation order. They are saved as editable vector
quadrilaterals, not automatically converted to segmentation pixels.

Hold Space and drag, or drag with the middle mouse button, to navigate; scroll
to zoom, and use Fit to return to the whole page. 1–5 select classes.
Ctrl/⌘ Z and Ctrl/⌘ Shift Z (or Ctrl Y) undo and redo up to 20 changes in the
current session. Ctrl/⌘ S saves. Overlay
opacity and class colors are adjustable; colors are stored in the catalog.
Save before leaving or reloading. The editor warns about unsaved changes.
**Clear page** removes all areas and any older pixel masks from the current
page; undo or reset can restore them until the change is saved. Saving a clear
that includes older masks clears the undo/redo history.
**Reset page** discards unsaved area edits on the current page after
confirmation, restoring the latest saved annotations. Saved palette colors are
not reset, and reset clears the current undo/redo history.

The palette includes simplified lithology symbols based on the
[FGDC/USGS pattern chart](https://ngmdb.usgs.gov/fgdc_gds/geolsymstd/fgdc-geolsym-patternchart.pdf):
coal 658, conglomerate 601, sandstone 607 and siltstone 616. Claystone uses the
clay/clay-shale pattern 620 as an approximate proxy. Symbols are a visual
legend only; colors remain separately configurable. Hover over a palette entry
to see possible Czech names.

Areas and previously saved pixel masks are stored separately from source images
in SQLite. Areas retain their class and four source-pixel corner coordinates.
The area editor displays existing masks but cannot edit them individually. Masks
use 512-pixel PNG tiles, keyed to the source file's SHA-256, page and
working-image dimensions. The red channel stores stable class IDs: 0
unclassified, 1 coal, 2 conglomerate,
3 sandstone, 4 siltstone and 5 claystone. Green and blue are zero and alpha is
opaque. Edge tiles are padded with unclassified pixels. Display colors do not
change the saved class IDs. An optimistic revision check prevents silently
overwriting another editor's changes.

If the source changes, rescan it and create a new working image; masks for the
old checksum remain in the database but are not attached to the new source.
Restore both the database and artifacts if working files are missing. There is
currently no mask export, freeform polygon tool or annotation review workflow.

## Architecture and future work

`app/catalog.py` handles read-only discovery, metadata and relationship
suggestions; `app/routes.py` exposes catalog, review and preview endpoints;
`app/static/` contains the browser interface. A small SQLite database stores
inventory, review state and annotation masks separately from the source. This avoids requiring a
PostGIS service before spatial data exists, while allowing a future migration
to PostgreSQL/PostGIS for explicitly associated boreholes and profiles. Future
predictions and model artifacts must also live outside the
archive, with provenance connecting them to specific source content. A future
segmentation pipeline should run as background tasks and split datasets by
report or borehole to reduce leakage. Depth and elevation must remain separate.

The archive inspected for this milestone contains mixed TIFF, PNG, PDF, JPEG,
BMP and other files, including many flat files and folders with multiple
potential pages or variants. The design intentionally does not equate folders
with boreholes or filenames with reliable conversions.
