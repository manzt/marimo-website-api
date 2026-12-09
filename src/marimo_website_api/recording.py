"""Adapt a settled marimo-export 0.3 recording to the site's existing renderer."""

from __future__ import annotations

import base64
import json
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from functools import cache
from typing import Any, cast

from marimo_export import State, is_text
from marimo_export.wire import portable_json

from . import adapter as site


def from_recording(state: State) -> site.Snapshot:
    """Read a point-in-time snapshot. The notebook and its kernel can be absent."""
    snapshot = state.snapshot()

    def records(kind: str) -> Iterator[Mapping[str, Any]]:
        for event in snapshot.events:
            if event.kind == kind:
                yield cast(Mapping[str, Any], event.data[kind])

    @cache
    def virtual_file(name: str) -> site.Asset:
        media = state.file(f"@file/{name}")
        return site.Asset.of(media.bytes, media.mimetype)

    # Outputs, console entries and variables belong to an execution, which names its cell.
    outputs: defaultdict[str, list[site.Output]] = defaultdict(list)
    console: defaultdict[str, list[site.Output]] = defaultdict(list)
    defines: defaultdict[str, list[str]] = defaultdict(list)
    for row in records("output"):
        if row["media"] is not None:
            outputs[row["execution_id"]].append(
                _display_output(row["media"], virtual_file)
            )
    for row in sorted(records("console"), key=lambda item: item["seq"]):
        content = row["content"]
        item = (
            _display_output(content["media"], virtual_file)
            if content["kind"] == "media"
            else site.Output(
                {"text/plain": content["text"]}, False, content["stream"], {}
            )
        )
        console[row["execution_id"]].append(item)
    for row in records("variable"):
        defines[row["execution_id"]].append(row["name"])

    cells = {cell["id"]: cell for cell in records("cell")}
    executions = {row["cell_id"]: row for row in records("execution")}
    ordered_cells = []
    for cell_id in next(records("document"))["order"]:
        cell = cells[cell_id]
        execution = executions.get(cell_id)
        execution_id = execution["id"] if execution else None
        cell_outputs = outputs.get(execution_id, [])
        reads = []
        if execution:
            finished = execution["state"]
            reads = [
                name for name, revision in finished["depends_on"].items() if revision
            ]
            if finished["outcome"]["kind"] == "failed":
                error = finished["outcome"]["error"]
                traceback = error["traceback"]
                exception = {
                    "ename": error["name"] or error["kind"],
                    "evalue": error["message"],
                    "traceback": [traceback["data"]] if traceback else [],
                }
                cell_outputs.append(
                    site.Output({site.ERROR_MIMETYPE: exception}, False, None, {})
                )
        ordered_cells.append(
            site.Cell(
                id=cell_id,
                name=cell["name"],
                code=cell["code"] or "",
                config=dict(cell["config"]),
                defines=defines.get(execution_id, []),
                reads=reads,
                stale=False,
                outputs=cell_outputs,
                console=console.get(execution_id, []),
            )
        )

    model_records = snapshot.widgets.models if snapshot.widgets else ()
    models = site._widget_models(
        cast(list[dict], portable_json(model_records)), virtual_file
    )
    values = {
        name: state.read(name).json()
        for name in state.read_names
        if (info := state.read_meta(name)) and info.accepted == "application/json"
    }
    return site.Snapshot(
        stale=False,
        cells=ordered_cells,
        widget_models=models,
        saved_values=values,
    )


def _display_output(
    media: Mapping[str, str], virtual_file: Callable[[str], site.Asset]
) -> site.Output:
    mime, data = media["mimetype"], media["data"]
    formats: dict[str, object] = (
        json.loads(data) if mime == site.MIMEBUNDLE_MIMETYPE else {mime: data}
    )
    formats.pop("__metadata__", None)
    for kind, value in formats.items():
        if not isinstance(value, str) or value.startswith(("data:", site.FILE_PREFIX)):
            continue
        if kind == "image/svg+xml":
            formats[kind] = site.Asset.of(value.encode(), kind)
        elif not is_text(kind):
            formats[kind] = site.Asset.of(base64.b64decode(value, validate=True), kind)
    return site._output(formats, None, virtual_file)
