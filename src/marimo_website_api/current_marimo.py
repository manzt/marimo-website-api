"""`marimo_website_api.api` on top of released marimo.

`run` exports the notebook with `marimo export html`, whose page embeds the
notebook, the session (outputs, console), every virtual file as a `data:`
URL, and the widget models. The page is parsed, its `data:` URLs become
assets named by content hash, and `save` writes the lot next to the
notebook. `load` reads it back without running anything.

Not available from released marimo: `CapturePolicy` (extra formats, sizes,
values need code in the kernel) and `custom_renderers`.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import mimetypes
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from marimo_website_api.api import (
    HTML,
    URL,
    AssetStore,
    CapturePolicy,
    ElementFallback,
    Json,
    MimeType,
    OutputData,
)

ASSET_SCHEME = "marimo-asset:"
SNAPSHOT_DIR = Path("__marimo__") / "website"
FORMAT_VERSION = 1

BUNDLE_URL: URL | None = None
"""The elements bundle release this version downloads, as a `.tar.gz`."""
BUNDLE_SHA256: str | None = None

# Plugins that register Python functions with the kernel.
_KERNEL_TAGS = re.compile(
    r"(?:<|&lt;)marimo-(?:table|dataframe|lazy|file-browser|chatbot|panel)\b"
    r"|(?:<|&lt;)marimo-download\b[^>]*?data-lazy=(?:\"|&quot;|')true"
)
_DATA_URL = re.compile(
    r"data:([\w.+-]+/[\w.+-]+)(?:;[\w=.-]+)*;base64,([A-Za-z0-9+/=]+)"
)
_OBJECT_ID = re.compile(r"object-id=(?:\"|&quot;|')([^\"&']+)")
_WIDGET_REF = re.compile(r"^(?:anywidget:|IPY_MODEL_)(.+)$")


@dataclass(frozen=True)
class Asset:
    mimetype: MimeType
    key: str
    _data: bytes | None = None
    _path: Path | None = None

    @staticmethod
    def of(data: bytes, mimetype: MimeType) -> Asset:
        ext = mimetypes.guess_extension(mimetype) or ".bin"
        return Asset(mimetype, hashlib.sha256(data).hexdigest()[:32] + ext, data)

    def read(self) -> bytes:
        if self._data is not None:
            return self._data
        assert self._path is not None
        return self._path.read_bytes()


@dataclass(frozen=True)
class Output:
    formats: Mapping[MimeType, OutputData]
    needs_kernel: bool
    stream: Literal["stdout", "stderr"] | None
    assets: Mapping[str, Asset]


@dataclass(frozen=True)
class Cell:
    id: str
    name: str
    code: str
    config: Mapping[str, Json]
    defines: Sequence[str]
    reads: Sequence[str]
    stale: bool
    outputs: Sequence[Output]
    console: Sequence[Output]


@dataclass(frozen=True)
class WidgetModel:
    state: Json
    references: Sequence[str]
    buffer_paths: Sequence[Sequence[str | int]]
    buffers: Sequence[Asset]
    module: Asset | URL | None


@dataclass(frozen=True)
class Element:
    tag: str
    attributes: Mapping[str, str]


@dataclass(frozen=True)
class Snapshot:
    stale: bool
    cells: Sequence[Cell]
    widget_models: Mapping[str, WidgetModel]
    saved_values: Mapping[str, Json] = field(default_factory=dict)

    def cells_affected_by(self, element: Element) -> Sequence[Cell]:
        # Ids are `<cell id>-<n>`; marimo does not say which name an element
        # is bound to, so every cell downstream of its creator is affected.
        object_id = element.attributes.get("object-id")
        creator = next(
            (c for c in self.cells if object_id and object_id.startswith(c.id + "-")),
            None,
        )
        if creator is None:
            return []
        names = set(creator.defines)
        affected: list[Cell] = []
        changed = True
        while changed:
            changed = False
            for cell in self.cells:
                if cell not in affected and names & set(cell.reads):
                    affected.append(cell)
                    names |= set(cell.defines)
                    changed = True
        return [c for c in self.cells if c in affected]

    def cells_with_reactive_elements(self) -> Sequence[Cell]:
        return [
            cell
            for cell in self.cells
            if any(
                self.cells_affected_by(Element("marimo-ui-element", {"object-id": i}))
                for output in cell.outputs
                for i in _OBJECT_ID.findall(_text(output))
            )
        ]


def run(notebook: Path, policy: CapturePolicy | None = None) -> Snapshot:
    if policy is not None:
        raise NotImplementedError("released marimo cannot apply a capture policy")
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "marimo",
                "export",
                "html",
                "--no-sandbox",
                str(notebook),
                "-o",
                str(page),
            ],
            check=True,
        )
        return _parse_page(page.read_text(encoding="utf-8"), notebook)


def save(snapshot: Snapshot, notebook: Path) -> None:
    directory = _snapshot_dir(notebook)
    (directory / "assets").mkdir(parents=True, exist_ok=True)
    assets: dict[str, str] = {}

    def keep(asset: Asset) -> dict[str, str]:
        target = directory / "assets" / asset.key
        if not target.exists():
            target.write_bytes(asset.read())
        assets[asset.key] = asset.mimetype
        return {"$asset": asset.key}

    def output(o: Output) -> Json:
        for a in o.assets.values():
            keep(a)
        return {
            "formats": {
                m: keep(d) if isinstance(d, Asset) else d for m, d in o.formats.items()
            },
            "needs_kernel": o.needs_kernel,
            "stream": o.stream,
            "assets": sorted(o.assets),
        }

    data = {
        "version": FORMAT_VERSION,
        "cells": [
            {
                "id": c.id,
                "name": c.name,
                "code": c.code,
                "outputs": [output(o) for o in c.outputs],
                "console": [output(o) for o in c.console],
            }
            for c in snapshot.cells
        ],
        "widget_models": {
            i: {
                "state": m.state,
                "buffer_paths": m.buffer_paths,
                "buffers": [keep(b) for b in m.buffers],
                "module": keep(m.module) if isinstance(m.module, Asset) else m.module,
            }
            for i, m in snapshot.widget_models.items()
        },
        "assets": assets,
    }
    (directory / f"{notebook.name}.json").write_text(json.dumps(data, indent=1))


def load(notebook: Path) -> Snapshot:
    directory = _snapshot_dir(notebook)
    path = directory / f"{notebook.name}.json"
    if not path.exists():
        raise FileNotFoundError(f"No snapshot for {notebook}: call `run` and `save`")
    data = json.loads(path.read_text())
    assert data["version"] == FORMAT_VERSION, f"unsupported snapshot {path}"
    assets = {
        k: Asset(m, k, _path=directory / "assets" / k)
        for k, m in data["assets"].items()
    }

    def value(d: Json) -> Json:
        if isinstance(d, dict) and set(d) == {"$asset"}:
            return assets[d["$asset"]]
        return d

    def output(o: dict) -> Output:
        return Output(
            formats={m: value(d) for m, d in o["formats"].items()},
            needs_kernel=o["needs_kernel"],
            stream=o["stream"],
            assets={k: assets[k] for k in o["assets"]},
        )

    saved: dict[str, list[dict]] = {}
    for c in data["cells"]:
        saved.setdefault(c["code"], []).append(c)
    current = _current_cells(notebook)
    defines = {i: d for i, (_, _, _, d, _) in current.items()}
    cells = []
    for cell_id, (name, code, config, defs, refs) in current.items():
        match = saved.get(code, [None]).pop(0) if saved.get(code) else None
        others = set().union(*(d for j, d in defines.items() if j != cell_id))
        cells.append(
            Cell(
                id=match["id"] if match else cell_id,
                name=name,
                code=code,
                config=config,
                defines=sorted(defs),
                reads=sorted(refs & others),
                stale=match is None,
                outputs=[output(o) for o in match["outputs"]] if match else [],
                console=[output(o) for o in match["console"]] if match else [],
            )
        )
    models = {
        i: WidgetModel(
            state=m["state"],
            references=_references(m["state"]),
            buffer_paths=m["buffer_paths"],
            buffers=[value(b) for b in m["buffers"]],
            module=value(m["module"]),
        )
        for i, m in data["widget_models"].items()
    }
    stale = any(c.stale for c in cells) or any(saved.values())
    return Snapshot(stale=stale, cells=cells, widget_models=models)


def widget_models_used_by(
    snapshot: Snapshot, outputs: Sequence[Output]
) -> Mapping[str, WidgetModel]:
    text = "".join(_text(o) for o in outputs)
    pending = [i for i in snapshot.widget_models if i in text]
    used: dict[str, WidgetModel] = {}
    while pending:
        model_id = pending.pop()
        if model_id in used or model_id not in snapshot.widget_models:
            continue
        used[model_id] = snapshot.widget_models[model_id]
        pending += used[model_id].references
    return used


def output_html(
    output: Output,
    store: AssetStore,
    fallbacks: Mapping[str, ElementFallback] | None = None,
) -> HTML:
    formats = {m: d for m, d in output.formats.items() if d != ""}
    if not formats:
        return ""
    if "text/html" in formats:
        body = str(formats["text/html"])
    elif "application/vnd.marimo+error" in formats:
        body = f"<pre class=error>{html.escape(json.dumps(formats['application/vnd.marimo+error']))}</pre>"
    elif image := next((d for m, d in formats.items() if m.startswith("image/")), None):
        src = store.add(image) if isinstance(image, Asset) else str(image)
        body = f'<img src="{html.escape(src)}">'
    else:
        body = f"<pre>{html.escape(str(next(iter(formats.values()), '')))}</pre>"
    for key, asset in output.assets.items():
        body = body.replace(ASSET_SCHEME + key, store.add(asset))
    if fallbacks:
        body = _insert_fallbacks(body, fallbacks, output, store)
    return body


def widget_models_html(
    widget_models: Mapping[str, WidgetModel], store: AssetStore
) -> HTML:
    scripts = []
    for model_id, m in widget_models.items():
        module = m.module
        model = {
            "state": m.state,
            "buffer_paths": m.buffer_paths,
            "buffers": [store.add(b) for b in m.buffers],
            "esm_spec": None
            if module is None
            else {
                "url": store.add(module) if isinstance(module, Asset) else module,
                "hash": module.key if isinstance(module, Asset) else module,
            },
        }
        body = json.dumps(model).replace("</", "<\\/")
        scripts.append(
            '<script type="application/vnd.marimo.model+json" '
            f'data-model-id="{html.escape(model_id)}">{body}</script>'
        )
    return "\n".join(scripts)


def elements_bundle_html(
    store: AssetStore,
    bundle_dir: Path | None = None,
    custom_renderers: Mapping[MimeType, object] | None = None,
) -> HTML:
    if custom_renderers:
        raise NotImplementedError("custom renderers need marimo's frontend")
    url = store.add_directory(bundle_dir or download_bundle()).rstrip("/")
    return (
        f'<link rel="stylesheet" href="{url}/marimo-elements.css">\n'
        f'<script type="module" src="{url}/marimo-elements.js"></script>'
    )


def download_bundle(cache: Path | None = None) -> Path:
    """Download the elements bundle this version pins, once, and return it."""
    if BUNDLE_URL is None or BUNDLE_SHA256 is None:
        raise RuntimeError("no elements bundle is released yet: pass `bundle_dir`")
    cache = cache or Path.home() / ".cache" / "marimo-website-api"
    target = cache / BUNDLE_SHA256
    if (target / "marimo-elements.js").exists():
        return target
    with urllib.request.urlopen(BUNDLE_URL) as response:
        archive = response.read()
    assert hashlib.sha256(archive).hexdigest() == BUNDLE_SHA256, BUNDLE_URL
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        path = Path(tmp) / "bundle.tar.gz"
        path.write_bytes(archive)
        with tarfile.open(path) as tar:
            tar.extractall(Path(tmp) / "out", filter="data")
        shutil.move(Path(tmp) / "out", target)
    return target


@dataclass(frozen=True)
class FolderStore:
    """Writes assets under `root`, served at `url`."""

    root: Path
    url: URL

    def add(self, asset: Asset) -> URL:
        key = asset.key
        target = self.root / key
        if not target.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            target.write_bytes(asset.read())
        return f"{self.url.rstrip('/')}/{key}"

    def add_directory(self, directory: Path) -> URL:
        name = directory.resolve().name
        shutil.copytree(directory, self.root / name, dirs_exist_ok=True)
        return f"{self.url.rstrip('/')}/{name}"


def _snapshot_dir(notebook: Path) -> Path:
    return notebook.resolve().parent / SNAPSHOT_DIR


def _text(output: Output) -> str:
    return "".join(d for d in output.formats.values() if isinstance(d, str))


def _references(state: Json) -> list[str]:
    refs: list[str] = []

    def walk(v: Json) -> None:
        if isinstance(v, str) and (m := _WIDGET_REF.match(v)):
            refs.append(m[1])
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(state)
    return refs


def _current_cells(
    notebook: Path,
) -> dict[str, tuple[str, str, Mapping[str, Json], set[str], set[str]]]:
    from marimo._ast.compiler import compile_cell
    from marimo._session.notebook import load_notebook

    cells = {}
    for data in load_notebook(notebook).app.cell_manager.cell_data():
        try:
            impl = compile_cell(data.code, cell_id=data.cell_id)
            defs, refs = set(impl.defs), set(impl.refs)
        except SyntaxError:
            defs, refs = set(), set()
        cells[data.cell_id] = (data.name, data.code, data.config.asdict(), defs, refs)
    return cells


def _mount_value(page: str, global_name: str, key: str) -> Json:
    """The JSON literal frozen as `key` (or the value) of `window.<global_name>`."""
    start = page.index(f'"{global_name}"')
    if key:
        start = page.index(f"{key}:", start) + len(key) + 1
    start = page.index("Object.freeze(", start) + len("Object.freeze(")
    while page[start] in " \n'":
        start += 1
    return json.JSONDecoder().raw_decode(page, start)[0]


def _extract_assets(text: str, assets: dict[str, Asset]) -> str:
    def replace(m: re.Match[str]) -> str:
        asset = Asset.of(base64.b64decode(m[2]), m[1])
        assets[asset.key] = asset
        return ASSET_SCHEME + asset.key

    return _DATA_URL.sub(replace, text)


def _whole_asset(data: str) -> Asset | None:
    m = _DATA_URL.fullmatch(data)
    return Asset.of(base64.b64decode(m[2]), m[1]) if m else None


def _output(
    formats: Mapping[str, Json], stream: Literal["stdout", "stderr"] | None
) -> Output:
    assets: dict[str, Asset] = {}
    converted: dict[str, OutputData] = {}
    for mimetype, data in formats.items():
        if isinstance(data, str) and (asset := _whole_asset(data)):
            converted[mimetype] = asset
        elif isinstance(data, str):
            converted[mimetype] = _extract_assets(data, assets)
        else:
            converted[mimetype] = data
    text = "".join(d for d in converted.values() if isinstance(d, str))
    return Output(converted, bool(_KERNEL_TAGS.search(text)), stream, assets)


def _parse_page(page: str, notebook: Path) -> Snapshot:
    mount = _mount_value(page, "__MARIMO_MOUNT_CONFIG__", "")
    assert isinstance(mount, dict)
    session, code_cells = mount["session"], mount["notebook"]["cells"]
    files: dict[str, str] = {}
    notifications: list[dict] = []
    if "__MARIMO_STATIC__" in page:
        files = _mount_value(page, "__MARIMO_STATIC__", "files")  # type: ignore[assignment]
        if "modelNotifications" in page:
            notifications = _mount_value(
                page, "__MARIMO_STATIC__", "modelNotifications"
            )  # type: ignore[assignment]

    outputs = {c["id"]: c for c in session["cells"]}
    cells = []
    for c in code_cells:
        saved = outputs.get(c["id"], {"outputs": [], "console": []})
        cells.append(
            Cell(
                id=c["id"],
                name=c["name"] or "_",
                code=c["code"] or "",
                config=c["config"],
                defines=[],
                reads=[],
                stale=False,
                outputs=[
                    _output(o["data"], None)
                    if o["type"] == "data"
                    else _output({"application/vnd.marimo+error": o}, None)
                    for o in saved["outputs"]
                ],
                console=[
                    _output(
                        {
                            o.get("mimetype") or "text/plain": o.get(
                                "text", o.get("data")
                            )
                        },
                        o["name"] if o["name"] in ("stdout", "stderr") else None,
                    )
                    for o in saved["console"]
                ],
            )
        )

    def file(url: str) -> Asset | URL:
        key = url.removeprefix(".").removeprefix("/")
        data = files.get(url) or files.get("./" + key) or files.get("/" + key)
        if data is None and url.startswith("data:"):
            data = url
        return (_whole_asset(data) if data else None) or url

    models: dict[str, WidgetModel] = {}
    for n in notifications:
        message = n["message"]
        if message["method"] == "open":
            esm = message.get("esm_spec")
            models[n["model_id"]] = WidgetModel(
                state=message["state"],
                references=_references(message["state"]),
                buffer_paths=message["buffer_paths"],
                buffers=[
                    Asset.of(base64.b64decode(b), "application/octet-stream")
                    for b in message["buffers"]
                ],
                module=file(esm["url"]) if esm else None,
            )
        elif message["method"] == "update" and n["model_id"] in models:
            m = models[n["model_id"]]
            state = {**m.state, **message["state"]}  # type: ignore[dict-item]
            models[n["model_id"]] = WidgetModel(
                state, _references(state), m.buffer_paths, m.buffers, m.module
            )
    return Snapshot(stale=False, cells=cells, widget_models=models)


class _FallbackInserter(HTMLParser):
    def __init__(self, fallbacks, output, store) -> None:
        super().__init__(convert_charrefs=False)
        self.fallbacks, self.output, self.store = fallbacks, output, store
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.parts.append(self.get_starttag_text() or "")
        if fallback := self.fallbacks.get(tag):
            element = Element(tag, {k: v or "" for k, v in attrs})
            self.parts.append(
                fallback.fallback_html(element, self.output, self.store) or ""
            )

    def handle_startendtag(self, tag, attrs):
        self.parts.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(data)

    def handle_entityref(self, name):
        self.parts.append(f"&{name};")

    def handle_charref(self, name):
        self.parts.append(f"&#{name};")

    def handle_comment(self, data):
        self.parts.append(f"<!--{data}-->")

    def handle_decl(self, decl):
        self.parts.append(f"<!{decl}>")


def _insert_fallbacks(body, fallbacks, output, store) -> HTML:
    parser = _FallbackInserter(fallbacks, output, store)
    parser.feed(body)
    parser.close()
    return "".join(parser.parts)
