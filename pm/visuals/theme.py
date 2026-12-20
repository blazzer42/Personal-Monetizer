"""House style for every image. Dark surface (reads well in X's feed in both themes).

Categorical slots validated with the dataviz palette validator on surface #0e1116 (dark mode):
lightness band, chroma, adjacent CVD separation (worst 11.1), normal-vision floor (21.1)
and 3:1 contrast all pass. Keep the order; never cycle colors.
"""
SURFACE = "#0e1116"
PANEL = "#151a21"
TEXT = "#efefef"
TEXT_2 = "#9c9c9c"
GRID = "#2a3039"
SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05"]  # blue, orange, aqua, yellow
POS = "#0aac23"   # status good (dark-mode step)
NEG = "#eb6263"   # status critical (dark-mode step)

WIDTH_PX, HEIGHT_PX, DPI = 1600, 900, 200   # 16:9, shows uncropped in the X feed
FONT_FAMILY = ["Inter", "DejaVu Sans"]   # CI installs fonts-inter; DejaVu is the fallback
