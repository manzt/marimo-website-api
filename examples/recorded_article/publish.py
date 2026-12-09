"""Publish two views of one recording, each shareable as a single HTML file."""

import base64
import json
from html import escape
from pathlib import Path
from string import Template
from sys import argv

from marimo_export import open_recording

from marimo_website_api import adapter as site
from marimo_website_api.api import CapturedAsset
from marimo_website_api.recording import from_recording


class InlineFiles(site.FolderStore):
    def add(self, asset: site.Asset | CapturedAsset) -> str:
        data = base64.b64encode(asset.read()).decode("ascii")
        return f"data:{asset.mimetype};base64,{data}"


def publish(recording: Path, destination: Path) -> None:
    state = open_recording(recording).state()
    snapshot = from_recording(state)
    destination.mkdir(parents=True, exist_ok=True)
    store = InlineFiles(destination / "assets", "./assets")
    for path in state.file_paths:
        if path.startswith("public/"):
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(state.file(path).bytes)

    def asset_url(name: str) -> str:
        media = state.read(name)
        return store.add(site.Asset.of(media.bytes, media.mimetype))

    def render(node: site.Node) -> str:
        if isinstance(node, str):
            return node
        if node.tag == "marimo-ui-element":
            return "".join(map(render, node.children))
        if node.tag == "marimo-slider":
            value = escape(node.attributes["data-initial-value"])
            return f"<p>Recorded through side length {value}.</p>"
        if node.tag == "marimo-anywidget":
            model_id = json.loads(node.attributes["data-model-id"])
            caption = escape(str(snapshot.widget_models[model_id].state["caption"]))
            return (
                f'<figure data-player="{escape(model_id)}">'
                f'<img src="{asset_url("chart")}" alt="Square grid with the newest row and column in orange">'
                f"<figcaption>{caption}</figcaption></figure>"
            )
        raise ValueError(f"Article has no static renderer for {node.tag}")

    parts = []
    displayed = []
    for cell in snapshot.cells:
        # The named SVG from the plot cell is the player's static fallback above.
        outputs = (
            cell.console if cell.name == "plot" else (*cell.outputs, *cell.console)
        )
        for output in outputs:
            displayed.append(output)
            parts.extend(map(render, site.output_nodes(output, store)))
    parts.append(
        f'<a download="growing-squares.pdf" href="{asset_url("printable")}">Download recorded figure (PDF)</a>'
    )
    article = "\n".join(parts)

    models = site.widget_models_used_by(snapshot, displayed)
    widget_scripts = site.widget_models_html(models, store)
    loader = Path(__file__).with_name("mount-player.js").read_text(encoding="utf-8")
    template = Template(
        Path(__file__).with_name("page.html").read_text(encoding="utf-8")
    )
    for filename, mode, scripts in (
        ("index.html", "HTML only", ""),
        (
            "interactive.html",
            "Interactive widget",
            f'{widget_scripts}\n<script type="module">{loader}</script>',
        ),
    ):
        page = template.substitute(
            title=mode,
            article=article,
            scripts=scripts,
            static_current=' aria-current="page"' if not scripts else "",
            interactive_current=' aria-current="page"' if scripts else "",
        )
        (destination / filename).write_text(page, encoding="utf-8")


if __name__ == "__main__":
    publish(Path(argv[1]), Path(argv[2]))
