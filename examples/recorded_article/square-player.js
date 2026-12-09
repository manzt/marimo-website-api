// The notebook and the static site both call this renderer with recorded square counts.
export function mountSquares(host, samples) {
  const view = document.createElement("div");
  view.innerHTML = `
    <canvas width="512" height="512" aria-hidden="true" style="width:min(100%, 20rem);display:block"></canvas>
    <p><output></output></p>
    <label>Side length <input type="range" min="1" step="1"></label>
    <button type="button">Play</button>`;
  const canvas = view.querySelector("canvas");
  const context = canvas.getContext("2d");
  const slider = view.querySelector("input");
  const output = view.querySelector("output");
  const play = view.querySelector("button");
  slider.max = slider.value = String(samples.length);
  let timer;

  function draw(side) {
    slider.value = String(side);
    output.textContent = `${side} × ${side} = ${samples[side - 1]}`;
    const tile = canvas.width / side;
    context.clearRect(0, 0, canvas.width, canvas.height);
    for (let row = 0; row < side; row++) {
      for (let col = 0; col < side; col++) {
        context.fillStyle = row === side - 1 || col === side - 1 ? "#c56732" : "#29584e";
        context.fillRect((col + 0.06) * tile, (row + 0.06) * tile, 0.88 * tile, 0.88 * tile);
      }
    }
  }

  function stop() {
    clearInterval(timer);
    timer = undefined;
    play.textContent = "Play";
  }

  slider.oninput = () => { stop(); draw(slider.valueAsNumber); };
  play.onclick = () => {
    if (timer !== undefined) { stop(); return; }
    if (slider.valueAsNumber === samples.length) draw(1);
    play.textContent = "Pause";
    timer = setInterval(() => {
      draw(slider.valueAsNumber + 1);
      if (slider.valueAsNumber === samples.length) stop();
    }, 650);
  };
  draw(samples.length);
  host.replaceChildren(view);
  return () => { stop(); view.remove(); };
}

export function render({ model, el }) {
  const bytes = model.get("samples");
  return mountSquares(el, new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength));
}
