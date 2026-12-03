"""The functions where marimo core and user code meet when exporting.

Not marimo's implementation: the signatures both sides agree on. Core
provides the module-level functions. User code provides `AssetStore`,
`CapturePolicy`, and the ES modules `OutputModule` and
`PageModule`; core calls them. A site builder, Studio, a Typst template and a
test suite all sit on the user side.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Literal, Protocol

URL = str
HTML = str
MimeType = str
Json = object


class CapturedAsset(Protocol):
    """Bytes produced by a run: an image, a widget buffer, an ES module."""

    mimetype: MimeType
    """What the bytes are.

    `image/png` for a figure, `text/javascript` for a widget's module.
    For a widget buffer, `application/octet-stream`
    """

    def read(self) -> bytes:
        """The asset's content."""


OutputData = str | Json | CapturedAsset


class CellOutput(Protocol):
    """One output of a cell, in every format the run saved."""

    formats: Mapping[MimeType, OutputData]
    """Each saved format and its data; the first is what marimo displays."""

    needs_kernel: bool
    """Whether part of the output stops working without a Python kernel.

    Note that it's `False` for a UI element like a slider.

    `True` when some interaction calls Python: searching, sorting or paging a
    table past what was sent, lazily loaded content, a button's `on_click`, a
    widget that sends messages to Python. The output still shows its state at
    the end of the run; those interactions do nothing. A UI element whose
    only effect is on other cells does not count: use
    `NotebookSnapshot.cells_affected_by` to tell the reader those cells will
    not update.
    """

    stream: Literal["stdout", "stderr"] | None
    """For console outputs, the stream it was written to; else `None`."""

    assets: Mapping[str, CapturedAsset]
    """Assets that textual formats refer to, by key.

    A format such as `text/html` refers to an asset as the URL
    `./@file/<key>`, as marimo's virtual files are; `output_nodes` replaces
    it with the asset's URL in the store. A format whose whole data is an asset (an `image/png` output)
    holds the asset itself instead.
    """


class SnapshotCell(Protocol):
    """A cell with the outputs of its last run."""

    defines: Sequence[str]
    """The global names the cell defines."""

    reads: Sequence[str]
    """The global names the cell uses that other cells define."""

    name: str
    """The cell's name, unique in the notebook."""

    code: str
    """The cell's source as it is now."""

    config: Mapping[str, Json]
    """The cell's configuration, such as `hide_code`."""

    stale: bool
    """Whether `code` changed since the run; a stale cell has no outputs."""

    outputs: Sequence[CellOutput]
    """The cell's displayed output, or its errors."""

    console: Sequence[CellOutput]
    """What the cell printed to stdout and stderr, in order."""


class WidgetModel(Protocol):
    """An anywidget model, as it was when the run finished."""

    state: Json
    """The synced traits.

    A trait holding another widget is a string reference to its model:
    `anywidget:<id>` since anywidget 0.11, or ipywidgets' legacy
    `IPY_MODEL_<id>`. See how marimo reads them:
    https://github.com/marimo-team/marimo/blob/main/frontend/src/plugins/impl/anywidget/widget-ref.ts
    """

    references: Sequence[str]
    """Ids of the widget models `state` refers to, such as a layout's children.

    The snapshot holds every one of them, so a page can embed them too.
    """

    buffer_paths: Sequence[Sequence[str | int]]
    """Paths into `state` of the traits whose values are in `buffers`."""

    buffers: Sequence[CapturedAsset]
    """Binary trait values, in the order of `buffer_paths`."""

    module: CapturedAsset | URL
    """The ES module that renders the widget."""


class NotebookSnapshot(Protocol):
    """A finished run. Nothing in it points at a running server."""

    stale: bool
    """Whether the notebook (code or script metadata) changed since the run."""

    cells: Sequence[SnapshotCell]
    """Every cell, in the notebook's current order."""

    widget_models: Mapping[str, WidgetModel]
    """Every widget model an output displays or references, by id."""

    saved_values: Mapping[str, Json]
    """The values the capture policy asked for, as JSON, by name."""

    def cells_affected_by(self, element: MarimoElement) -> Sequence[SnapshotCell]:
        """The cells that would run again if `element`'s value changed.

        Every cell that reads a name the element is bound to, and the cells
        that read theirs in turn, in notebook order. On a static page none of
        them update, so a page can say so next to the element. Empty for
        elements that are not UI elements or not bound to a name.

        `element` is the `marimo-ui-element` wrapper marimo puts around each
        UI element; its `object-id` attribute identifies the element. An
        implementation that cannot tell which name an element is bound to
        may return every cell downstream of the cell that created it.
        """

    def cells_with_reactive_elements(self) -> Sequence[SnapshotCell]:
        """The cells whose outputs hold an element other cells react to.

        Those whose `cells_affected_by` is not empty for some element in their
        outputs: in edit mode, using it would re-run other cells. A page can
        mark them, or offer to open the notebook there.
        """


class MarimoElement(Protocol):
    """A `marimo-*` tag in rendered HTML."""

    tag: str
    """The tag name, e.g. `marimo-table`."""

    attributes: Mapping[str, str]
    """The element's attributes, unescaped."""

    children: Sequence[Node]
    """What is between its start and end tags."""

    needs_kernel: bool
    """Whether using the element runs Python besides the cells that read it.

    `True` when, at the end of the run, the element has a Python handler:
    `on_change` or `on_click` for a `mo.ui` element; for an anywidget, a
    trait observer (`observe`, `@observe`) or a custom message handler,
    other than those marimo itself registers. On a static page that
    handler never runs, so a page can say the element will not respond.
    Cells that read the element are `NotebookSnapshot.cells_affected_by`.

    Only the kernel knows the handlers: a snapshot must record this during
    the run. False positives, such as a handler that does nothing, are fine.
    """


Node = HTML | MarimoElement
"""A piece of an output: raw HTML, whose tags may be unbalanced, or an element."""


class FigureSize(Protocol):
    """A figure's size in points."""

    width: float | None
    """The width, or `None` to let the figure choose."""

    height: float | None
    """The height, or `None` to let the figure choose."""


def run(
    notebook: Path,
    policy: CapturePolicy | None = None,
    args: Sequence[str] = (),
) -> NotebookSnapshot:
    """Run `notebook` and capture what `policy` asks for.

    Without a policy, every output is kept in the format marimo displays,
    with no saved values. Values are read while the kernel is alive, so this
    is the only place extra formats and sizes can come from.

    `args` are the notebook's command-line arguments, read with
    `mo.cli_args()`. A notebook can use one to behave differently when run
    for a page, for example to run without waiting for a `mo.ui.run_button`.
    """


def load(notebook: Path) -> NotebookSnapshot:
    """Read the snapshot saved for `notebook`, without running anything."""


def save(snapshot: NotebookSnapshot, notebook: Path) -> None:
    """Save `snapshot` where `load(notebook)` will find it.

    The snapshot is stored in formats marimo already has, so that other
    tools can write one, for example from a session running on a remote
    server: `session.json` in marimo's session schema, `models.json` with
    marimo's widget model `open` messages, and `files/` holding what
    outputs and widgets refer to as `./@file/<name>`.
    """


def widget_models_used_by(
    snapshot: NotebookSnapshot, outputs: Sequence[CellOutput]
) -> Mapping[str, WidgetModel]:
    """The widget models `outputs` display, and those they reference.

    A page that shows only some outputs embeds only these.
    """


def output_nodes(output: CellOutput, store: AssetStore) -> Sequence[Node]:
    """`output` as HTML, with its `marimo-*` elements parsed out.

    Assets are replaced by their URL in `store`, and formats marimo turns
    into elements (markdown, vega-lite, images) arrive as it displays them.
    What the page does with each element (keep it, add attributes, replace
    it with static HTML) is up to the caller. Joining the HTML and each
    element as its start tag, children and end tag gives the output back.
    """


def widget_models_html(
    widget_models: Mapping[str, WidgetModel], store: AssetStore
) -> HTML:
    """Scripts embedding `widget_models`, which the elements bundle opens.

    Only scripts present on page load are opened, so a script inside an
    output cannot inject a model.
    """


def elements_bundle_html(
    store: AssetStore,
    bundle_dir: Path | None = None,
    custom_renderers: Mapping[MimeType, CapturedAsset | URL] | None = None,
) -> HTML:
    """Store the elements bundle; return the tags that load it in a page.

    The bundle is the JavaScript and CSS that turn `marimo-*` tags into live
    outputs. It is the same for every notebook: what differs per notebook
    (widget code, data) is in the outputs and widget models. A page includes
    the returned tags once, in its `<head>`.

    `bundle_dir` is a directory holding a built bundle, such as one built
    from marimo's frontend. `None` uses the bundle the implementation ships
    or downloads.

    `custom_renderers` maps a mimetype marimo does not know to an ES module
    implementing `OutputModule`, so outputs of that type render in the page
    as they would in a notebook with that renderer installed.
    """


class AssetStore(Protocol):
    def add(self, asset: CapturedAsset) -> URL:
        """Keep `asset` somewhere a page can reach, and return its URL.

        A folder of hashed files, `data:` URLs for a single-file page, and a
        CDN upload are all asset stores. Called once per distinct asset.
        """

    def add_directory(self, directory: Path) -> URL:
        """Keep `directory`'s files with their relative paths; return its URL.

        For files that refer to each other by relative URL, such as the
        modules of the elements bundle.
        """


class CapturePolicy(Protocol):
    def extra_formats(self, cell: str) -> Sequence[MimeType]:
        """Formats to save for `cell` besides the one marimo displays.

        A Typst template asks for PDF, then SVG, then PNG; a site for PNG, to
        build fallbacks.
        """

    def figure_size(self, cell: str) -> FigureSize | None:
        """The size to draw `cell`'s figure at, so its text keeps its size.

        Only a consumer that lays out the page knows it; `None` keeps the
        figure's own size.
        """

    def values_to_save(self) -> Sequence[str]:
        """Names of values to save as JSON, for consumers that read data."""

    def on_unportable(
        self, cell: str, output: CellOutput
    ) -> Literal["keep", "drop", "error"]:
        """What to do with an output that `needs_kernel`.

        `keep` saves it for the page to replace, `drop` leaves it out,
        `error` stops the run.
        """


class OutputRenderContext(Protocol):
    """What `OutputModule.render` receives in the browser."""

    data: OutputData
    """The output's data, in the mimetype the module was registered for."""

    el: object
    """The `HTMLElement` to draw into."""

    theme: Literal["light", "dark"]
    """The page's current theme."""

    model: object | None
    """The widget's `AnyModel` when the output is a widget, else `None`."""

    signal: object
    """An `AbortSignal` aborted when the element is removed."""


class OutputModule(Protocol):
    """An ES module that renders one mimetype. An anywidget is one with a model."""

    def render(self, context: OutputRenderContext) -> Callable[[], None] | None:
        """Draw `context.data` into `context.el`; return a cleanup, if any."""

    def fallback(self, data: OutputData) -> HTML | None:
        """Optional: static HTML for `data`, run at export where possible."""


class PageModule(Protocol):
    """An ES module a page loads after the bundle, for page-wide behaviour."""

    def on_ready(
        self,
        elements: Sequence[MarimoElement],
        widget_models: Mapping[str, WidgetModel],
    ) -> None:
        """Called once every element on the page has upgraded."""
