// This page knows the SquarePlayer widget's module and synced "samples" trait.
const host = document.querySelector("[data-player]");
const script = document.querySelector(`script[data-model-id="${CSS.escape(host.dataset.player)}"]`);
const model = JSON.parse(script.textContent);
const index = model.buffer_paths.findIndex(path => path.length === 1 && path[0] === "samples");
const { mountSquares } = await import(model.esm_spec.url);
const response = await fetch(model.buffers[index]);
mountSquares(host, new Uint8Array(await response.arrayBuffer()));
