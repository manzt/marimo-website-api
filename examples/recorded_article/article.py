import marimo

app = marimo.App()


@app.cell
def _():
    import anywidget
    import marimo as mo
    import matplotlib.pyplot as plt
    import traitlets

    return anywidget, mo, plt, traitlets


@app.cell
def intro(mo):
    mo.md(
        "# Growing squares\nEach square adds a row and a column to the one before it. The orange tiles show what changed."
    )
    return


@app.cell
def controls(mo):
    limit = mo.ui.slider(2, 12, value=7, label="Largest recorded side length")
    limit
    return (limit,)


@app.cell
def plot(limit, plt):
    side = limit.value
    squares = [n**2 for n in range(1, side + 1)]
    fig, ax = plt.subplots(figsize=(4, 4))
    for row in range(side):
        for col in range(side):
            color = "#c56732" if side - 1 in (row, col) else "#29584e"
            ax.add_patch(
                plt.Rectangle(
                    (col + 0.06, row + 0.06), 0.88, 0.88, color=color, linewidth=0
                )
            )
    ax.set(xlim=(0, side), ylim=(side, 0), aspect="equal")
    ax.set_axis_off()
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    fig
    return fig, squares


@app.cell
def player(anywidget, limit, squares, traitlets):
    from pathlib import Path

    class SquarePlayer(anywidget.AnyWidget):
        _esm = Path(__file__).with_name("square-player.js")
        caption = traitlets.Unicode().tag(sync=True)
        samples = traitlets.Bytes().tag(sync=True)

    print(f"Computed {len(squares)} squares.")
    SquarePlayer(
        caption=f"{limit.value} × {limit.value} = {squares[-1]}", samples=bytes(squares)
    )
    return


if __name__ == "__main__":
    app.run()
