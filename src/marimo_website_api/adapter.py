"""`marimo_website_api.api` on top of released marimo.

A snapshot is stored in marimo's own formats, in `export_dir(notebook)`:
`session.json` (marimo's session schema), `models.json` (marimo's widget
model `open` messages) and `files/`, which outputs and widgets refer to as
`./@file/<name>`. Files are named by content hash.

`run` gets the same data from `marimo export html`, whose page embeds the
session, the widget models and every file as a `data:` URL. A snapshot can
also come from elsewhere, such as a session running on a remote server,
as long as it is written in this layout.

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
from collections.abc import Callable, Mapping, Sequence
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

FILE_PREFIX = "./@file/"
ERROR_MIMETYPE = "application/vnd.marimo+error"
MIMEBUNDLE_MIMETYPE = "application/vnd.marimo+mimebundle"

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
_FILE_REF = re.compile(r"\./@file/([A-Za-z0-9_.\-]+)")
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


def run(
    notebook: Path,
    policy: CapturePolicy | None = None,
    args: Sequence[str] = (),
) -> Snapshot:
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
                "--",
                *args,
            ],
            check=True,
        )
        return _parse_page(page.read_text(encoding="utf-8"))


def export_dir(notebook: Path) -> Path:
    """Where `save` writes the snapshot of `notebook`, and `load` reads it.

    `__marimo__/export/<notebook name without .py>/`, next to the notebook.
    """
    notebook = notebook.resolve()
    return notebook.parent / "__marimo__" / "export" / notebook.stem


def save(snapshot: Snapshot, notebook: Path) -> None:
    directory = export_dir(notebook)
    # Assets may be read from the current `files/`: replace it at the end.
    files = directory / "files.new"
    if files.exists():
        shutil.rmtree(files)
    files.mkdir(parents=True)

    def keep(asset: Asset) -> str:
        data = asset.read()
        key = Asset.of(data, asset.mimetype).key
        (files / key).write_bytes(data)
        return FILE_PREFIX + key

    def formats(o: Output) -> dict[str, Json]:
        renamed = {key: keep(asset) for key, asset in o.assets.items()}

        def rename(m: re.Match[str]) -> str:
            return renamed.get(m[1], m[0])

        return {
            mimetype: keep(d)
            if isinstance(d, Asset)
            else _FILE_REF.sub(rename, d)
            if isinstance(d, str)
            else d
            for mimetype, d in o.formats.items()
        }

    def output(o: Output) -> Json:
        data = formats(o)
        error = data.get(ERROR_MIMETYPE)
        if isinstance(error, dict):
            return {"type": "error", **error}
        return {"type": "data", "data": data}

    session = {
        "version": "1",
        "metadata": {"marimo_version": _marimo_version()},
        "cells": [
            {
                "id": c.id,
                "code_hash": _hash_code(c.code),
                "outputs": [output(o) for o in c.outputs],
                "console": [
                    {"type": "stream", "name": o.stream, "text": text, "mimetype": m}
                    for o in c.console
                    for m, text in formats(o).items()
                ],
            }
            for c in snapshot.cells
            if not c.stale
        ],
    }
    models = []
    for model_id, m in snapshot.widget_models.items():
        esm_spec = None
        if isinstance(m.module, Asset):
            url = keep(m.module)
            esm_spec = {"url": url, "hash": Path(url).stem}
        elif m.module is not None:
            esm_spec = {"url": m.module, "hash": m.module}
        message = {
            "method": "open",
            "state": m.state,
            "buffer_paths": m.buffer_paths,
            "buffers": [base64.b64encode(b.read()).decode() for b in m.buffers],
            "esm_spec": esm_spec,
        }
        models.append({"model_id": model_id, "message": message})
    (directory / "session.json").write_text(json.dumps(session, indent=1))
    (directory / "models.json").write_text(json.dumps(models))
    if (directory / "files").exists():
        shutil.rmtree(directory / "files")
    files.rename(directory / "files")


def load(notebook: Path) -> Snapshot:
    directory = export_dir(notebook)
    if not (directory / "session.json").exists():
        raise FileNotFoundError(f"No snapshot for {notebook} in {directory}")
    session = json.loads((directory / "session.json").read_text())
    models_path = directory / "models.json"
    notifications = json.loads(models_path.read_text()) if models_path.exists() else []

    def file(name: str) -> Asset:
        path = directory / "files" / name
        assert path.exists(), f"{path} is missing"
        mimetype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        return Asset(mimetype, name, _path=path)

    saved: dict[str, list[dict]] = {}
    for c in session["cells"]:
        saved.setdefault(c["code_hash"], []).append(c)
    current = _current_cells(notebook)
    defines = {i: d for i, (_, _, _, d, _) in current.items()}
    cells = []
    for cell_id, (name, code, config, defs, refs) in current.items():
        matches = saved.get(_hash_code(code))
        match = matches.pop(0) if matches else None
        others = set().union(*(d for j, d in defines.items() if j != cell_id))
        outputs, console = _session_outputs(match or {}, file)
        cells.append(
            Cell(
                id=match["id"] if match else cell_id,
                name=name,
                code=code,
                config=config,
                defines=sorted(defs),
                reads=sorted(refs & others),
                stale=match is None,
                outputs=outputs,
                console=console,
            )
        )
    stale = any(c.stale for c in cells) or any(saved.values())
    models = _widget_models(notifications, file)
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
    replacements: Mapping[str, ElementFallback] | None = None,
) -> HTML:
    formats = {m: d for m, d in output.formats.items() if d != ""}
    if isinstance(bundle := formats.pop(MIMEBUNDLE_MIMETYPE, None), str):
        formats |= {m: d for m, d in json.loads(bundle).items() if m != "__metadata__"}
    if not formats:
        return ""
    vega = next((m for m in formats if m.startswith("application/vnd.vegalite")), None)
    if "text/html" in formats:
        body = str(formats["text/html"])
    elif "text/markdown" in formats:
        # marimo stores markdown already rendered to HTML.
        body = str(formats["text/markdown"])
    elif vega is not None:
        spec = formats[vega]
        spec = json.loads(spec) if isinstance(spec, str) else spec
        attributes = {
            "initial-value": {},
            "label": None,
            "spec": spec,
            "chart-selection": False,
            "field-selection": False,
            "embed-options": {},
        }
        body = (
            "<marimo-vega"
            + "".join(
                f' data-{k}="{html.escape(json.dumps(v))}"'
                for k, v in attributes.items()
            )
            + "></marimo-vega>"
        )
    elif ERROR_MIMETYPE in formats:
        error = formats[ERROR_MIMETYPE]
        assert isinstance(error, dict)
        message = html.escape(f"{error['ename']}: {error['evalue']}")
        body = f'<pre class="error">{message}</pre>'
    elif image := next((d for m, d in formats.items() if m.startswith("image/")), None):
        src = store.add(image) if isinstance(image, Asset) else str(image)
        body = f'<img src="{html.escape(src)}">'
    else:
        body = f"<pre>{html.escape(str(next(iter(formats.values()), '')))}</pre>"

    def url(m: re.Match[str]) -> str:
        asset = output.assets.get(m[1])
        return store.add(asset) if asset else m[0]

    body = _FILE_REF.sub(url, body)
    if fallbacks or replacements:
        body = _insert_fallbacks(body, fallbacks or {}, replacements or {}, output, store)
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


def _hash_code(code: str) -> str:
    from marimo._utils.code import hash_code

    return hash_code(code)


def _marimo_version() -> str:
    import marimo

    return marimo.__version__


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


def _whole_asset(data: str) -> Asset | None:
    m = _DATA_URL.fullmatch(data)
    return Asset.of(base64.b64decode(m[2]), m[1]) if m else None


def _output(
    formats: Mapping[str, Json],
    stream: Literal["stdout", "stderr"] | None,
    file: Callable[[str], Asset],
) -> Output:
    """An output whose `data:` URLs and `./@file/` links become assets."""
    assets: dict[str, Asset] = {}

    def extract(m: re.Match[str]) -> str:
        asset = Asset.of(base64.b64decode(m[2]), m[1])
        assets[asset.key] = asset
        return FILE_PREFIX + asset.key

    converted: dict[str, OutputData] = {}
    for mimetype, data in formats.items():
        if not isinstance(data, str):
            converted[mimetype] = data
        elif asset := _whole_asset(data):
            converted[mimetype] = asset
        elif (m := _FILE_REF.fullmatch(data)) and not mimetype.startswith("text/"):
            converted[mimetype] = file(m[1])
        else:
            text = _DATA_URL.sub(extract, data)
            for name in _FILE_REF.findall(text):
                if name not in assets:
                    assets[name] = file(name)
            converted[mimetype] = text
    text = "".join(d for d in converted.values() if isinstance(d, str))
    return Output(converted, bool(_KERNEL_TAGS.search(text)), stream, assets)


def _session_outputs(
    cell: Mapping[str, Json], file: Callable[[str], Asset]
) -> tuple[list[Output], list[Output]]:
    """A session cell's outputs and console, in marimo's session schema."""
    outputs = [
        _output(o["data"], None, file)
        if o["type"] == "data"
        else _output(
            {ERROR_MIMETYPE: {k: o[k] for k in ("ename", "evalue", "traceback")}},
            None,
            file,
        )
        for o in cell.get("outputs", [])  # type: ignore[union-attr]
    ]
    console = [
        _output(
            {o.get("mimetype") or "text/plain": o.get("text", o.get("data"))},
            o["name"] if o.get("name") in ("stdout", "stderr") else None,
            file,
        )
        for o in cell.get("console", [])  # type: ignore[union-attr]
    ]
    return outputs, console


def _widget_models(
    notifications: list[dict], file: Callable[[str], Asset]
) -> dict[str, WidgetModel]:
    """Widget models from marimo's model lifecycle messages, in order."""

    def module(url: str) -> Asset | URL:
        if url.startswith(FILE_PREFIX):
            return file(url.removeprefix(FILE_PREFIX))
        return _whole_asset(url) or url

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
                module=module(esm["url"]) if esm else None,
            )
        elif message["method"] == "update" and n["model_id"] in models:
            m = models[n["model_id"]]
            state = {**m.state, **message["state"]}  # type: ignore[dict-item]
            models[n["model_id"]] = WidgetModel(
                state, _references(state), m.buffer_paths, m.buffers, m.module
            )
    return models


def _mount_value(page: str, global_name: str, key: str) -> Json:
    """The JSON literal frozen as `key` (or the value) of `window.<global_name>`."""
    start = page.index(f'"{global_name}"')
    if key:
        start = page.index(f"{key}:", start) + len(key) + 1
    start = page.index("Object.freeze(", start) + len("Object.freeze(")
    while page[start] in " \n'":
        start += 1
    return json.JSONDecoder().raw_decode(page, start)[0]


def _parse_page(page: str) -> Snapshot:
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

    def file(name: str) -> Asset:
        asset = _whole_asset(files.get(FILE_PREFIX + name, ""))
        assert asset is not None, f"{name} is not inlined in the page"
        return asset

    by_id = {c["id"]: c for c in session["cells"]}
    cells = []
    for c in code_cells:
        outputs, console = _session_outputs(by_id.get(c["id"], {}), file)
        cells.append(
            Cell(
                id=c["id"],
                name=c["name"] or "_",
                code=c["code"] or "",
                config=c["config"],
                defines=[],
                reads=[],
                stale=False,
                outputs=outputs,
                console=console,
            )
        )
    models = _widget_models(notifications, file)
    return Snapshot(stale=False, cells=cells, widget_models=models)


class _FallbackInserter(HTMLParser):
    def __init__(self, fallbacks, replacements, output, store) -> None:
        super().__init__(convert_charrefs=False)
        self.fallbacks, self.replacements = fallbacks, replacements
        self.output, self.store = output, store
        self.parts: list[str] = []
        # The replaced element being skipped, and how deep it is nested in itself.
        self.skipped: str | None = None
        self.depth = 0

    def _fallback(self, fallback, tag, attrs) -> str:
        element = Element(tag, {k: v or "" for k, v in attrs})
        return fallback.fallback_html(element, self.output, self.store) or ""

    def _emit(self, text: str) -> None:
        if self.skipped is None:
            self.parts.append(text)

    def handle_starttag(self, tag, attrs):
        if self.skipped is not None:
            self.depth += tag == self.skipped
        elif replacement := self.replacements.get(tag):
            self.parts.append(self._fallback(replacement, tag, attrs))
            self.skipped, self.depth = tag, 1
        else:
            self.parts.append(self.get_starttag_text() or "")
            if fallback := self.fallbacks.get(tag):
                self.parts.append(self._fallback(fallback, tag, attrs))

    def handle_startendtag(self, tag, attrs):
        if self.skipped is None and (replacement := self.replacements.get(tag)):
            self.parts.append(self._fallback(replacement, tag, attrs))
        else:
            self._emit(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if self.skipped is None:
            self.parts.append(f"</{tag}>")
        elif tag == self.skipped:
            self.depth -= 1
            if self.depth == 0:
                self.skipped = None

    def handle_data(self, data):
        self._emit(data)

    def handle_entityref(self, name):
        self._emit(f"&{name};")

    def handle_charref(self, name):
        self._emit(f"&#{name};")

    def handle_comment(self, data):
        self._emit(f"<!--{data}-->")

    def handle_decl(self, decl):
        self._emit(f"<!{decl}>")


def _insert_fallbacks(body, fallbacks, replacements, output, store) -> HTML:
    parser = _FallbackInserter(fallbacks, replacements, output, store)
    parser.feed(body)
    parser.close()
    return "".join(parser.parts)
