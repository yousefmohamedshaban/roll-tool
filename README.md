# Roll Tool

A desktop layout tool for a photo print shop. You load portrait images, give each one its print size in centimetres, and the tool arranges them on a roll of paper so the roll is used as fully as possible. The arranged roll is then exported as a print-ready PDF, a layered PSD for Photoshop, an SVG for editing, or a raster image.

The interface is in Arabic and reads right to left. Everything runs locally on Windows. Nothing is uploaded anywhere.

## The problem it solves

Portraits are printed at fixed sizes (30.5 x 40.5 cm in the shop this was written for) on a roll about 147 cm wide. Placing them by hand leaves long empty strips, and every empty strip is wasted paper. Roll Tool packs the images with several layout strategies, compares the results by roll length, and keeps the shortest arrangement.

## Features

- Four tools in one window: roll packing, a frame tool, chain packing, and a canvas compositor.
- One print size per image, typed in centimetres. Sizes can differ from image to image.
- Roll packing settings: roll width (default 147 cm), margin and gap between images (0.5 cm each by default), and a maximum page length.
- Several packing strategies, tried together and compared: general rectangle packing, column strips, row combinations whose widths add up to the roll, section packing by size class, and a skyline search over image orientation and row order.
- Optional automatic orientation: each image may be turned 90 degrees if that shortens the roll.
- An "improve" pass that keeps searching for about ten seconds after the first arrangement.
- Reports the roll length before and after improvement, plus the fill ratio and the real waste percentage (gaps and margins excluded).
- Frame tool: adds a solid frame of a chosen thickness and colour, then saves the images or sends them to the packing tool.
- Chain packing: front and back images are stacked as one unit on fixed-size paper, for double-sided portrait chains.
- Compositor: places several images on one canvas of a size you choose, with a list of suggested distributions and a fill percentage for each.
- Export formats: PDF, PSD (one layer per image, opens in Photoshop), SVG, TIFF, JPG, PNG.
- Colour handling: RGB or CMYK output, an optional destination ICC profile for the lab, rendering intent, black point compensation, and a proof preview of the converted colours.
- Print options: crop marks, JPEG quality, TIFF compression (LZW, ZIP, JPEG), and a light PSD mode that drops the merged composite image to keep the file small.
- Resolution in dpi or pixels per centimetre, with a helper that sets the resolution to the lowest actual resolution among the loaded images.
- Preview, arrangement and export run in background threads, so the window stays usable with large rolls.

## Getting started

You need Python 3.9 or newer with tkinter, and Pillow.

```
pip install pillow
python roll_tool.py
```

Roll packing:

1. Add images (JPG, PNG, TIF, WEBP, BMP).
2. Check each image's print size in centimetres. Double click a row to edit it.
3. Set the roll width, the gap, the margin and the resolution.
4. Press Start packing, then look at the preview and the waste figure.
5. Choose an output format and export.

The other three tools open from the home screen and keep their work when you switch between them.

## Building the Windows executable

The `RollTool.spec` file is a PyInstaller spec that produces a single windowed exe with no console.

```
pip install --upgrade pyinstaller pillow
pyinstaller --clean --noconfirm RollTool.spec
```

The spec expects the program file to be named `roll_tool.py` and to sit next to it. The result is `dist\RollTool.exe`. If you are on PyInstaller 5.x, use the fallback command written in the comments at the top of the spec instead.

## Requirements

- Python 3.9 or newer (developed on Windows with Python 3.14)
- Pillow
- tkinter, which ships with the python.org Windows installer
- PyInstaller, only for building the exe

## Project layout

```
roll_tool.py     the program
RollTool.spec    PyInstaller build file for the exe
README.md
.gitignore
```

## Notes on the output

- PSD files are written with 8-bit channels in RGB or CMYK, one layer per placed image with its own transparency, and no background layer. Very long rolls are written as PSB automatically, and the page length setting is capped to stay inside the format limit.
- PDF pages are limited to 508 cm, so a longer roll is split into several pages.
- Images without a resolution tag are read at the fallback resolution you set, not at 72 dpi.
