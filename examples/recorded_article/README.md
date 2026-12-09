# One notebook, two published pages

Record [the notebook](article.py) once, then use [the publisher](publish.py) to turn the saved outputs into two pages you can open offline.

- **`site/index.html`** shows the recorded 7 × 7 square and a PDF download, with no JavaScript.
- **`site/interactive.html`** starts with the same figure. Drag **Side length** or press **Play** to animate the saved squares in your browser. This widget works without a Python kernel because it uses only recorded data.

From the repository root, run

```sh
cd examples/recorded_article
uv run marimo-export record article.py --plan article.plan.yaml --output recording
uv run publish.py recording site
```

Open `site/index.html` and follow **Interactive widget** to try the second page.

## Use the recording in Python

```python
from marimo_export import open_recording
from marimo_website_api.recording import from_recording

state = open_recording("recording").state()
snapshot = from_recording(state)
print(snapshot.saved_values["squares"])  # [1, 4, 9, 16, 25, 36, 49]
```
