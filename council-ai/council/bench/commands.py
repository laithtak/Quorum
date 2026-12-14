"""Typer interface for local experiments."""

import asyncio
import json
from pathlib import Path
from typing import Annotated, get_args

import typer

from .data import Adapter, Experiment, Strategy
from .report import load, paired, report
from .runner import execute, manifest, plan

DEFAULT_DATA = Path("benchmarks/fixtures")
app = typer.Typer(help="Reproduce offline experiments or authorize bounded live runs.")


@app.command("list")
def catalog():
    typer.echo(json.dumps({"adapters": get_args(Adapter), "strategies": get_args(Strategy)}))


def read(config):
    try:
        return Experiment.model_validate_json(config.read_text())
    except ValueError:
        raise typer.BadParameter("Invalid experiment config. See benchmarks/README.md") from None


@app.command("validate")
def validate(
    config: Annotated[Path, typer.Option()], data: Annotated[Path, typer.Option()] = DEFAULT_DATA
):
    cfg = read(config)
    typer.echo(json.dumps(manifest(cfg, *plan(cfg, data)), indent=2))


@app.command("run")
def launch(
    out: Annotated[Path, typer.Option()],
    config: Annotated[Path, typer.Option()],
    data: Annotated[Path, typer.Option()] = DEFAULT_DATA,
    resume: bool = False,
    authorize_live: str | None = None,
):
    cfg = read(config)
    if cfg.live:
        validate(config, data)

    def progress(i, n):
        if i == n or i % 20 == 0:
            typer.echo(f"{i}/{n} predictions")

    info = asyncio.run(
        execute(cfg, data, out, resume=resume, authorize=authorize_live, progress=progress)
    )
    typer.echo(f"{info['label']} · {out}/report.md")


@app.command("report")
def render(out: Path):
    typer.echo(json.dumps(report(out)["invariants"]))


@app.command("compare")
def compare(out: Path, left: str, right: str):
    info, rows = load(out)
    if (
        left not in info["config"]["strategies"]
        or right not in info["config"]["strategies"]
        or left == right
    ):
        raise typer.BadParameter("Choose two distinct quality strategies")
    typer.echo(
        json.dumps(
            paired(
                [r for r in rows if r.strategy == left],
                [r for r in rows if r.strategy == right],
                info["config"]["seed"],
                info["config"]["bootstrap"],
            )
        )
    )
