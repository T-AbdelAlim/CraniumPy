"""colours that carry data in the saved figures - the same values the viewer
uses (frontend/src/lib/dataColors.js), keep the two in sync. categorical
colours are the Okabe-Ito set, signed deviations get a zero-centred blue -
neutral - red scale, unsigned distances get viridis."""

from __future__ import annotations

from matplotlib.colors import LinearSegmentedColormap

VERMILLION = "#d55e00"
BLUE = "#0072b2"
GREEN = "#009e73"
SKY_BLUE = "#56b4e9"
ORANGE = "#e69f00"
PURPLE = "#cc79a7"

HC = VERMILLION
BPD = BLUE
OFD = GREEN

GUIDE = "#6b7a7f"  # contours, midlines - lines that aren't data
GUIDE_LIGHT = "#9aa6a9"
CAPTION = "#52656a"

MESH = "#c9d1ce"  # the mesh itself, when no colour encodes anything

# ColorBrewer RdBu reversed, as in the viewer
DIVERGING = LinearSegmentedColormap.from_list(
    "craniumpy_diverging", ["#2166ac", "#67a9cf", "#d1e5f0", "#f7f7f7", "#fddbc7", "#ef8a62", "#b2182b"]
)
SEQUENTIAL = "viridis"
