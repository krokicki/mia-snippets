# png-zip-grey-outline-mask-krokicki-596

Reads **hand-drawn outlines** as a **filled binary mask**. A file is an 8-bit grey PNG: a canvas of one value
on which a closed curve about one pixel wide is drawn around each object, every curve in the same stored value.
One file is one z plane, chosen by glob from a zip's members or an HTTP directory (`<zip>::<glob>`,
`<dir>/::<glob>`, `fnmatch` syntax) or listed one by one. The array is `zyx`, `uint8`:

| value | pixels |
|-------|--------|
| 0 | outside every curve |
| 1 | on a curve, and everything a curve encloses |

Written for `bbbc030-cho-dic-cell-segmentation`: 60 DIC fields of CHO cells whose ground truth
(`ground_truth.zip::ground_truth/cho*.png`) is the contour of each cell, 255 on 0. Read as stored, a plane marks
0.09 to 0.34 % of its pixels, the lines; the label wanted is the cells.

Why not an existing snippet: `png-zip-grey-glob-krokicki-92` returns the lines. `png-zip-outline-fill-krokicki-398`
wants an outer and an inner curve value and writes classes 1 and 2, does not use the image border, and passes
up to 100 open curve pixels a file without a word. `png-zip-outline-instance-ids-krokicki-371` and the
`png-zip-colour-*-fill` readers want RGB files with a colour per object.

## How a plane is filled

1. **Curve and canvas.** Pixels holding one of `curve_values` are curve, pixels holding `canvas` are canvas. Any
   other stored value raises (below).
2. **What a curve encloses.** The canvas is split into the parts that the curves separate, moving over pixel
   edges only, so a line that goes on diagonally still separates. The largest part is the outside; every other
   part is inside a curve and becomes 1, with all curve pixels.
3. **The image border closes a curve it cuts.** The image is not padded, so a curve that ends on the border
   encloses what lies between it and the border. A curve drawn along the border is closed anyway.
4. **Curve pixels that enclose nothing.** A curve pixel with no enclosed pixel among its 8 neighbours encloses
   nothing: the outer pixel of a thick corner, a spur, or an open curve. These pixels are grouped into connected
   pieces. A piece of at most `max_spur` pixels (default 8) stays as it is, part of the mask. A longer piece is
   an **open curve**.
5. **An open curve is joined or raises.** Its two ends are the two pixels farthest apart along it. An end that
   touches another curve, or lies on the image border, is closed there. A **free** end is joined by a straight
   line to the nearest curve pixel across a gap from it, or to the image border if that is nearer, when the line
   adds at most `max_gap` pixels (default 0: nothing is joined). "Across a gap" means that the way to that pixel
   along the curves, if there is one, is more than 4 times the straight way plus 4: the end's own stretch of
   curve and the curve a spur stands on are not across a gap, the other end of the same curve is. The plane is
   then filled again, and a piece still open raises.

Only open curves are touched: a file whose curves are all closed reads the same at any `max_gap`.

## What raises instead of being guessed

- **An open curve**, with what the file holds, per file: `cho45.png: 264 of the 2831 curve pixels enclose
  nothing, 257 of them in 1 piece(s) of more than params.max_spur = 8 pixels, which is an open curve (gaps of up
  to params.max_gap = 0 pixels were bridged): 257 pixels at y 858..936, x 880..951: its end (y, x) (863, 939) is
  free, a gap of 4 pixel(s) from the nearest other curve pixel at (858, 934), its end (858, 934) is free, a gap
  of 4 pixel(s) from the nearest other curve pixel at (863, 939). params.max_gap = 4 joins every free end named
  here ...`. An end with nothing across a gap within 64 pixels is named as such; no `max_gap` joins it.
- **A stored value the binding does not name**: `cho01.png: the file stores the values {0: 1417007, 191: 1,
  255: 3024} (value: pixels); params name curve_values [255] and canvas 0, so [191] have no meaning (191: 1
  pixel(s) at y 496..496, x 110..110, 1 of them beside a curve pixel)`.
- **A canvas whose outside cannot be told**: the largest part is under half of the canvas pixels, or another
  part reaches from one side of the image to the opposite side (a line across the whole image, not a curve
  around an object).
- **Files that are not outlines**: more than a quarter of the pixels on curves (a filled mask); a PNG that is
  not 8-bit grey (RGB, palette, 16 bit, grey with alpha); a file of another height and width than the first.
- **Planes that do not pair**, with `pair_urls`: stems that do not match one to one.
- A zip glob that matches nothing, with the zip's folders and their file counts.

## Params and how each is chosen

No param needs `harness describe`: the snippet's own errors say what the files offer.

- `curve_values` (always needed): the stored values of the curve pixels. Leave it out and `harness smoke` fails
  at open with the values the first file stores and their pixel counts
  (`... cho01.png stores {0: 1417007, 191: 1, 255: 3024} (value: pixels)`): the canvas is the value nearly every
  pixel has, the curves are the others. A later file with a further value raises at its read, saying where the
  value's pixels lie and how many touch a curve pixel. A value on a curve (here 191, one pixel of cho01, in the
  line of a cell's contour) is added to `curve_values`. A value that lies away from every curve is not a curve;
  this snippet has no param to ignore it, and such a file needs a person or another reader.
- `canvas` (default 0): the value of the pixels no curve is drawn on. Set it for dark curves on white (255).
- `max_gap` (default 0): the read of a file with an open curve raises and names the `max_gap` that joins its
  free ends. Take the largest value named over the files, if a gap that wide can be a slip of the pen (here 1 and
  4 pixels, on outlines of 150 to 340 pixels). The join is a straight line, so the wider the gap, the more of
  the object's edge is a guess.
- `max_spur` (default 8): how long a piece of curve that encloses nothing may be before it is an open curve.
  Here such pieces are at most 4 pixels. A dataset with longer strokes outside its curves (a tail, a line
  between two objects) raises with the piece's length and what its ends meet; raising `max_spur` to that length
  takes them as part of the mask.
- `pair_urls`: the urls of the array the labels pair with, as its binding lists them. Plane k is then the file
  whose stem (name without folders and extension) is the stem of file k of `pair_urls`, and the open fails
  unless the stems pair one to one. Without it the planes are the files in glob order (sorted by name), which
  pairs only when both arrays' names sort alike.

## What was measured on bbbc030 (all 60 files, with the example binding's params)

- Every file is 8-bit grey, 1032 x 1376, not interlaced. 59 store {0, 255}; `cho01.png` stores one pixel of 191,
  at (y 496, x 110), with 255 above it and to its right: a pixel of a contour. 1224 to 4756 curve pixels a file.
- **Border.** In 5 files a contour ends on the image border and the border closes it: cho01 (1 cell), cho04 (2),
  cho07 (2), cho36 (1), cho42 (1), 265 to 1437 enclosed pixels each. In the other files with border cells the
  contour runs along the border.
- **Open curves.** 10 files hold one contour each that is open away from the border, both ends free and facing
  each other: a gap of 1 pixel in cho06, 13, 19, 40, 42, 46, 52, 57 and of 4 pixels in cho45 and cho60. At
  `max_gap` 0 these ten planes raise; at 4 all close, adding 1435 to 5635 pixels to their planes. The other
  50 files read the same at 0 and at 4.
- **Curve pixels that enclose nothing**, after the joins: 0 to 19 a file, 416 in all, in pieces of 1 to 4
  pixels (the outer pixels of thick corners). The shortest piece of an open curve was 24 pixels.
- **Result.** A plane holds 0.0108 to 0.0414 of its pixels as cell, in 6 to 22 connected pieces. Nine planes
  were looked at over their DIC images (cho01, 04, 07, 08, 19, 36, 42, 45, 46): the mask covers the cells,
  border cells included.

## Limits

- One class, one value: touching cells are one piece of the mask. The curve between two touching cells is 1
  like the cells, and a patch of background wholly enclosed by the curves of touching cells is filled as a cell
  would be. This is a semantic mask, not instances.
- The curve pixels are part of the mask, so an object is as wide as the outside of its line.
- The outside is taken to be the largest part of the canvas. A field so crowded that the background is cut
  into parts smaller than half of the canvas raises; a background part cut off between crowded objects and the
  border is filled.
- A curve that ends on the border in two places is closed by the border between them, so a concave object
  that the border cuts twice is filled up to the border in between.
- A join is a straight line between an end and the nearest curve pixel across the gap; the true edge there is
  not known. A free end is joined to a curve it merely passes near, if that is the nearest and within `max_gap`.
- An open curve whose free end has nothing within `max_gap` raises on every read of its plane; the snippet has
  no param to leave a file out.
- The ends of an open piece are its two pixels farthest apart along it; a piece that branches has more ends,
  and only those two are joined.
- `access` is `plane`: what a curve encloses is known only from the whole file, so any region of a plane costs
  fetching and filling its file (0.03 to 0.06 s for 1032 x 1376). The last plane filled is kept. The curve
  pixels of an open curve are walked in Python, which suits fields with thousands of curve pixels, not whole
  slides.
- 8-bit grey PNGs only, all of the first file's size. `open_array` reads the first file's header; a later file
  of another kind shows at the read of its plane.
- `voxel_size_nm` is `None`: a PNG's `pHYs` chunk is a print resolution, not the pixel size.
- Over HTTP every deflated zip member is its own request, made when its plane is first read.
