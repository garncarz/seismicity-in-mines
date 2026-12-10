import os
from pathlib import Path

from flask import Flask


def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        ARCHIVE=os.environ.get(
            "LITHOLAB_ARCHIVE", str(Path(__file__).resolve().parents[2] / "boreholes")
        ),
        DATABASE=os.environ.get(
            "LITHOLAB_DATABASE", str(Path(app.instance_path) / "catalog.sqlite3")
        ),
        RUNS=os.environ.get(
            "LITHOLAB_RUNS", str(Path(app.instance_path) / "training-runs")
        ),
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,
    )
    if config:
        app.config.update(config)
    archive = Path(app.config["ARCHIVE"]).resolve()
    database = Path(app.config["DATABASE"]).resolve()
    if database == archive or archive in database.parents:
        raise ValueError("The LithoLab database must be outside the source archive.")
    app.config["ARCHIVE"] = str(archive)
    app.config["DATABASE"] = str(database)
    artifacts = Path(str(database) + ".artifacts").resolve()
    if artifacts == archive or archive in artifacts.parents:
        raise ValueError("LithoLab artifacts must be outside the source archive.")
    app.config["ARTIFACTS"] = str(artifacts)
    runs = Path(app.config["RUNS"]).resolve()
    if runs == archive or archive in runs.parents:
        raise ValueError("LithoLab model artifacts must be outside the source archive.")
    app.config["RUNS"] = str(runs)
    database.parent.mkdir(parents=True, exist_ok=True)

    from .catalog import initialize
    from .routes import api

    initialize(database, archive)
    app.register_blueprint(api)
    return app
