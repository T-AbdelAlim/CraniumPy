"""figures for the Facial Anthropometrics export: one front view per mesh -
clean, with its measurements drawn on, or with its asymmetry heatmap (the
full one, or a measurement's region alone) - and overview sheets of up to
4x4 of them. every heatmap of a batch is drawn on one colour range (the
batch's own, or one set for the export), so the figures compare and an
overview sheet carries a single colour bar.

the mesh is drawn shaded (a light from the front, slightly above and to the
side) in the viewer's own mesh colour, triangles painted back to front by
depth (+z is anterior on the registered face). the measurement overlays are
the same geometry the review shows (a batch result's landmark points,
render paths and render faces), so a figure shows exactly what was
reviewed. no text on the single figures, apart from the heatmap's mm scale.
"""

from __future__ import annotations

import io
import math

import numpy as np
import trimesh
from matplotlib import colormaps
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.cm import ScalarMappable
from matplotlib.collections import PolyCollection
from matplotlib.colors import Normalize, TwoSlopeNorm, to_rgb
from matplotlib.figure import Figure
from matplotlib.image import imread
from PIL import Image

from api import figure_colors as fc

MESH_COLOR = np.array(to_rgb(fc.MESH))  # the viewer's own mesh colour (three/meshDisplay.js)
BACKGROUND = "white"
LIGHT = np.array([-0.35, 0.45, 1.0]) / np.linalg.norm([-0.35, 0.45, 1.0])
AMBIENT = 0.38
FILL_ALPHA = 0.32
FIGURE_SIZE_IN = (5.0, 6.0)
FIGURE_DPI = 200
OVERVIEW_GRID = 4  # at most 4 x 4 figures per overview sheet
OVERVIEW_TILE_DPI = 110


def _face_light(mesh: trimesh.Trimesh) -> np.ndarray:
    """(F,) how much of LIGHT each face gets (two-sided, so the winding of
    the faces doesn't matter)."""
    return AMBIENT + (1.0 - AMBIENT) * np.abs(np.asarray(mesh.face_normals) @ LIGHT)


def heatmap_cmap(vrange: tuple[float, float]):
    """as in the viewer: the diverging blue - neutral - red scale for a range
    with values on both sides of 0, viridis for one that's all distances
    (one sign only)"""
    low, high = vrange
    return fc.DIVERGING if low < 0 < high else fc.SEQUENTIAL


def heatmap_norm(vrange: tuple[float, float]) -> Normalize:
    """the colour scale of a (low, high) mm range: neutral at 0 whenever the
    range spans it (blue below, red above, each side stretched to its own
    end), a plain linear scale otherwise."""
    low, high = vrange
    if low < 0 < high:
        return TwoSlopeNorm(0.0, low, high)
    return Normalize(low, high)


def _measurement_overlays(ax, measurements, result) -> None:
    """lines, outlines, fills and points of each measurement, in its own
    colour, from a batch result's review geometry."""
    points = result.landmark_points
    color_of_point: dict[str, str] = {}
    for m in measurements:
        color = m.color or fc.GREEN
        raw = [points[pid] for pid in m.point_ids if pid in points]
        for pid in m.point_ids:
            color_of_point.setdefault(pid, color)
        path = result.render_paths.get(m.id)
        faces = result.render_faces.get(m.id)
        if m.type in ("area", "asymmetry"):
            if faces:
                tris = np.asarray(faces, dtype=float).reshape(-1, 3, 3)
                ax.add_collection(
                    PolyCollection(tris[:, :, :2], facecolors=to_rgb(color), edgecolors="none", alpha=FILL_ALPHA, zorder=4)
                )
            outline = path or raw
            if len(outline) >= 3:
                xy = np.array([[p.x, p.y] for p in outline] + [[outline[0].x, outline[0].y]])
                ax.plot(xy[:, 0], xy[:, 1], color=color, linewidth=1.4, zorder=5, solid_capstyle="round")
            continue
        line = path or raw
        if len(line) >= 2:
            if m.type == "angular" and len(raw) == 3:
                line = raw
            xy = np.array([[p.x, p.y] for p in line])
            ax.plot(xy[:, 0], xy[:, 1], color=color, linewidth=1.4, zorder=5, solid_capstyle="round")
    for pid, color in color_of_point.items():
        p = points.get(pid)
        if p is not None:
            ax.scatter([p.x], [p.y], s=22, color=color, edgecolors="white", linewidths=0.8, zorder=6)


def _draw_triangles(ax, triangles: np.ndarray, colors: np.ndarray, zorder: int) -> None:
    """(T, 3, 3) triangles in their (T, 3) colours, painted back to front -
    equally deep ones in mesh order, so every figure of a mesh paints them
    alike."""
    order = np.argsort(triangles[:, :, 2].mean(axis=1), kind="stable")
    ax.add_collection(
        PolyCollection(
            triangles[order][:, :, :2], facecolors=colors[order], edgecolors=colors[order],
            linewidths=0.25, antialiased=False, zorder=zorder,
        ),
        autolim=False,  # the axes are set to the mesh, see _face_axes
    )


def _face_axes(mesh: trimesh.Trimesh, dpi: int, with_bar: bool):
    """(figure, axes) with the plain shaded mesh on it, room left on the
    right for a colour bar when there is one."""
    fig = Figure(figsize=FIGURE_SIZE_IN, dpi=dpi, facecolor=BACKGROUND)
    ax = fig.add_axes((0.02, 0.02, 0.80 if with_bar else 0.96, 0.96))
    ax.set_axis_off()
    vertices = np.asarray(mesh.vertices)
    _draw_triangles(ax, vertices[np.asarray(mesh.faces)], np.clip(MESH_COLOR * _face_light(mesh)[:, None], 0.0, 1.0), zorder=1)
    lo, hi = vertices[:, :2].min(axis=0), vertices[:, :2].max(axis=0)
    margin = 0.04 * float(max(hi - lo))
    ax.set_xlim(lo[0] - margin, hi[0] + margin)
    ax.set_ylim(lo[1] - margin, hi[1] + margin)
    ax.set_aspect("equal")
    return fig, ax


def _png(fig) -> bytes:
    buf = io.BytesIO()
    FigureCanvasAgg(fig).print_png(buf)
    return buf.getvalue()


def face_figure_png(mesh: trimesh.Trimesh, *, measurements=(), result=None, dpi: int = FIGURE_DPI) -> bytes:
    """one front-view figure of a mesh: clean, or with the measurements
    drawn on when given the batch result they were reviewed in."""
    fig, ax = _face_axes(mesh, dpi, with_bar=False)
    if result is not None:
        _measurement_overlays(ax, measurements, result)
    return _png(fig)


def asymmetry_figures(
    mesh: trimesh.Trimesh, views, deviation: np.ndarray, vrange: tuple[float, float]
) -> list[tuple[bytes, bytes]]:
    """front-view figures of one mesh with its asymmetry heatmap inside some
    regions, the plain mesh elsewhere: a (figure, overview tile) pair of pngs
    per view, the tile without the colour bar - the sheet has one for all.
    a view is (regions, outline colour or None); regions are
    facial_measurements.SmoothRegion, a measurement's own or a whole half of
    the face. deviation is the signed one per vertex
    (asymmetry.AsymmetryResult.deviation), vrange the (low, high) mm colour
    range. the mesh itself is by far the slowest to draw, so it's drawn once
    and every view goes on top of a copy of it."""
    fig, ax = _face_axes(mesh, FIGURE_DPI, with_bar=True)
    _colorbar(fig, fig.add_axes((0.86, 0.25, 0.03, 0.5)), vrange, fontsize=8)
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    plain = canvas.copy_from_bbox(fig.bbox)
    faces = np.asarray(mesh.faces)
    d = np.asarray(deviation, dtype=float)
    light = _face_light(mesh)
    out = []
    for regions, outline_color in views:
        canvas.restore_region(plain)
        before = set(ax.get_children())
        for region in regions:
            owner = np.concatenate([region.full_faces, region.part_faces]).astype(int)
            if len(owner) == 0:
                continue
            # whole faces and the cut pieces, each its mean deviation
            value = np.concatenate([
                d[faces[region.full_faces]].mean(axis=1),
                (region.part_bary.mean(axis=1) * d[faces[region.part_faces]]).sum(axis=1),
            ])
            rgb = colormaps.get_cmap(heatmap_cmap(vrange))(heatmap_norm(vrange)(np.clip(value, *vrange)))[:, :3]
            _draw_triangles(ax, region.triangles(mesh), np.clip(rgb * light[owner, None], 0.0, 1.0), zorder=2)
            if outline_color and len(region.curve) >= 3:
                xy = np.vstack([region.curve[:, :2], region.curve[:1, :2]])
                ax.plot(xy[:, 0], xy[:, 1], color=outline_color, linewidth=1.4, zorder=5, solid_capstyle="round")
        added = [a for a in ax.get_children() if a not in before]
        for artist in sorted(added, key=lambda a: a.get_zorder()):
            ax.draw_artist(artist)
        image = Image.fromarray(np.asarray(canvas.buffer_rgba()).copy()).convert("RGB")
        for artist in added:
            artist.remove()
        tile = image.crop((0, 0, int(0.83 * image.width), image.height))  # left of the colour bar
        scale = OVERVIEW_TILE_DPI / FIGURE_DPI
        tile = tile.resize((round(tile.width * scale), round(tile.height * scale)), Image.Resampling.LANCZOS)
        out.append((_image_png(image, FIGURE_DPI), _image_png(tile, OVERVIEW_TILE_DPI)))
    return out


def _image_png(image: Image.Image, dpi: int) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="png", dpi=(dpi, dpi))
    return buf.getvalue()


def _colorbar(fig, cax, vrange: tuple[float, float], fontsize: int) -> None:
    bar = fig.colorbar(ScalarMappable(norm=heatmap_norm(vrange), cmap=heatmap_cmap(vrange)), cax=cax)
    bar.set_label("mm", fontsize=fontsize)
    bar.ax.tick_params(labelsize=fontsize - 1)


def overview_pngs(figures: list[tuple[str, bytes]], vrange: tuple[float, float] | None = None) -> list[bytes]:
    """overview sheets of the given (label, png) figures - tiles without a
    colour bar of their own - at most OVERVIEW_GRID x OVERVIEW_GRID per
    sheet, each figure labelled. with a vrange, one colour bar for the
    whole sheet on its right."""
    per_sheet = OVERVIEW_GRID * OVERVIEW_GRID
    sheets = []
    for start in range(0, len(figures), per_sheet):
        chunk = figures[start : start + per_sheet]
        cols = min(OVERVIEW_GRID, len(chunk))
        rows = math.ceil(len(chunk) / cols)
        bar_in = 0.9 if vrange else 0.0
        width = 2.6 * cols + bar_in
        fig = Figure(figsize=(width, 3.3 * rows), dpi=150, facecolor=BACKGROUND)
        canvas = FigureCanvasAgg(fig)
        grid = fig.add_gridspec(rows, cols, left=0.01, right=1.0 - (bar_in + 0.05) / width, top=0.96, bottom=0.01, wspace=0.03, hspace=0.12)
        for i, (label, png) in enumerate(chunk):
            ax = fig.add_subplot(grid[i // cols, i % cols])
            ax.imshow(imread(io.BytesIO(png), format="png"))
            ax.set_title(label, fontsize=8)
            ax.set_axis_off()
        if vrange:
            left = 1.0 - (bar_in - 0.15) / width
            _colorbar(fig, fig.add_axes((left, 0.3, 0.18 / width, 0.4)), vrange, fontsize=9)
        buf = io.BytesIO()
        canvas.print_png(buf)
        sheets.append(buf.getvalue())
    return sheets
