# txt-fractional-points-planes-krokicki-598

Reads **headerless tables of fractional point positions in text files, one file per image**, as a points label
on the grid of the images: one file is one z plane. Written for the `lmk_centers_NN.txt` cell centres of Zenodo
344879 (yeast cells in bright field), which lie at plain URLs beside the images and masks they annotate:

```
44.728 58.222   one point per line: two decimal numbers separated by spaces or tabs
34.234 119.69   no header line, no image size, no word on which number is x or where a pixel's centre is
11.745 247.13
```

The label is a points table, not a mask: it says where each cell's centre is, not which pixels the cell covers.
`txt-points-planes-i398` reads the same layout when every number is a whole pixel and raises on a fraction,
because which pixel `12.5` is in depends on where the writer put the centre of a pixel. This snippet takes that
as a param (`origin`) and reads both; it takes the tables alone and does not open the images.

## What it reads

- **URLs.** One per table, each a plain URL or a zip member `<zip url>::<member>`; a glob (`<zip url>::<glob>`,
  `<dir url>/::<glob>`) stands for its matches in name order. The planes are the urls in the binding's order
  (globs expanded in place), so list them in the order of the raw's images. A url named twice raises.
- **Table.** UTF-8 text (a byte order mark is skipped), LF or CRLF lines, with or without a last line end. Every
  line that is not blank is one point: two decimal numbers separated by spaces or tabs, with nothing else on
  the line. A number is digits with or without a decimal point, a sign and an exponent of up to three digits
  (`44.728`, `119`, `7.`, `.5`, `-0.25`, `4.4728000e+01`). A header line, a comma or semicolon, a third column,
  `nan` or `inf`, or a line of more than 200 characters raises with the line and its number. Blank lines are
  skipped. A file without points is an image without points. At most 4 MiB and 65,535 points per file.
- **Array.** `zyx` `uint16`, shape `params.shape`; z is the image, a stack of independent images and not
  depth. With `shape: [height, width]` and one url it is `yx`, for a raw that has no z.
- **Placement.** With `columns: xy` a line `a b` is the position x = `a`, y = `b`; with `yx` it is y = `a`,
  x = `b`. x counts columns right from the left one and y rows down from the top row, as the images are stored.
  `origin` is the number the files give the centre of the first (top-left) pixel, the same for x and y.
- **How a fraction becomes a pixel.** A pixel is a square of side 1 around its centre, and a position is marked
  at the pixel whose square holds it:

  ```
  index (from 0) = floor(v - origin + 1/2)
  ```

  Pixel `i` holds the positions from `origin + i - 0.5` (its own) up to `origin + i + 0.5` (the next pixel's):
  a position exactly on the line between two pixels goes to the one with the larger index, in x and in y,
  whatever its sign (round half up, not half to even). The grid holds the positions from `origin - 0.5` up to
  `origin - 0.5 + size`. With origin 1 that is `round(v) - 1`, with origin 0 `round(v)` and with origin 0.5
  `floor(v)`. The index is computed on the decimal number as written, exactly (as a fraction, not a binary
  double), so `0.49999999999999994` with origin 0 is pixel 0 and a number on a pixel border is on it.
- **Values.** The pixel of a point holds the point's 1-based number among its file's points (its line number
  when the file has no blank lines); every other pixel is 0. Numbers start again in every plane. 0 is "no point
  here", not background. Of several points in one pixel the first is kept. The sub-pixel part of a position is
  not kept: the label says which pixel a point is in.
- **Access** is `plane`. `open_array` makes no request (but lists a glob's container): it checks the params
  and the number of urls. A table is read whole, once, when a region of its plane is first asked for, by
  `io.open`, or `io.fetch` for a deflated zip member; `read` then places only the points inside the region.
- **Voxel size** is `None`: the tables state none.

## Choosing the params

The files hold two numbers per point and nothing about them, so all three params are required and each needs a
reason in the binding. They are declared optional in `snippet.yaml` only so that the snippet's own error can
answer instead of the loader's: with one missing or wrong, `open_array` raises naming each, and says what the
first file holds, e.g. `The first of the 15 files, lmk_centers_01.txt, has 72 points and starts with the lines
'44.728 58.222', '34.234 119.69', '11.745 247.13'. The file's first numbers run from 11.745 to 992.27 and its
second numbers from 58.222 to 963.78; 143 of its 144 numbers have a fractional part`. No other tool is needed.

- **`shape`**: the shape of the raw the label pairs with, without its channels: `[images, height, width]`, or
  `[height, width]` for one table and a raw without z. Take it from the raw: the record's shape, or the shape
  `harness smoke` reports for the raw. The number of images must be the number of urls (the error gives both).
  The harness checks the label's shape against the raw's, so a wrong height or width fails there.
- **`columns`**: `xy` or `yx`. Take it from the documentation of the program that wrote the files; without one,
  lay the points over the images or their masks both ways (on the objects one way, at chance the other).
- **`origin`**: the number of the centre of the first pixel.
  - `1`: pixel centres are the whole numbers from 1 and the image reaches from 0.5 to size + 0.5. MATLAB's
    image axes: `ginput`, `getpts`, `impoint`, `regionprops` centroids.
  - `0`: pixel centres are the whole numbers from 0 and the image reaches from -0.5 to size - 0.5. numpy
    indices: scikit-image, scipy.ndimage `center_of_mass`, napari points.
  - `0.5`: positions are measured from the image's top-left corner, a pixel reaching from a whole number to
    the next and the image from 0 to size. ImageJ (ROI coordinates and centroids), QuPath.

  A number below 0 in the files means `0`, one below 0.5 means `0` or `0.5`, and one of at least the height or
  width means `1`. Where the numbers fit all three, take it from the program that wrote the files. Where that
  is not known either, clicked positions can still give it away: a click lands on a screen pixel, so the
  numbers lie on a lattice whose spacing is the display zoom and whose offset is the coordinate of the image's
  edge (see *Tested on*). A table of whole numbers has no `0.5`: that would move every point half a pixel.

A point that is not on the grid raises when its plane is read, with the number of such points, the first one's
line, the positions the grid holds under the params given, the file's range of each number, and which of the
six choices of `columns` and `origin` put every point of the file on the grid: `Every point of this file is on
the grid with columns 'yx' with origin 0.5, or columns 'yx' with origin 1`, or that none does (then `shape` is
not the image's, the positions are not in pixels, or the points belong to another image).

## Known limits

- **A wrong `columns` or `origin` is silent where the points still fit.** On square images, with points away
  from the border, all six choices fit: `origin` then moves the points by half a pixel or one and `columns`
  mirrors them across the diagonal, and nothing in this snippet can tell. The binding's reasons carry the
  evidence.
- **Tables are checked when their plane is read, not at open.** `harness smoke` reads plane 0 only, so a
  malformed line or a point off the grid in a later file is met by `crop` or `stage`. Reading every table at
  open would be one request per file before anything is known to be needed.
- **A point off the grid raises; it is not dropped or moved onto the border.** A table whose writer let
  positions run past the image's edge needs another reader.
- Positions in pixels only. A table in microns, or in fractions of the image size, is not scaled: its points
  land in the first few pixels or raise as off the grid.
- One table per image, one size for all images, one `columns` and `origin` for all files. Tables with a header,
  with more columns (a class, a radius, a z) or with other separators are other snippets'.
- Zip members, globs, `yx`, `origin` 0 and 0.5, the `[height, width]` form, exponents and the errors were run
  on synthetic files, and `yx` and the other origins also on the example's tables against planes painted by
  hand (through the harness's `IO` over a local range server); the example itself uses plain URLs, `xy` and
  origin 1.

## Tested on

`zenodo-344879-yeast-bright-field` (examples/): the 15 tables `lmk_centers_01.txt` .. `lmk_centers_15.txt`
(1,062 to 2,331 bytes, CRLF lines, no last line end, 72 to 158 points, 1,768 in all) as one `zyx`
`(15, 1024, 1024)` label beside the binary masks `DS01_NN_gt.tif`, both paired with the raw `DS01_NN.tif`.

- **`columns: xy`.** Neither the files nor the record say. Over the same-numbered mask (the masks cover 14 to
  26 % of an image) 1,692 of the 1,768 points lie on a cell as (x, y) and 403 as (y, x), which is what chance
  gives. Drawn over the crops, each point is inside a cell's outline.
- **`origin: 1`.** The numbers run from 5.7474 to 1022.3 on 1024x1024 images, so the files fit all three
  origins, and the masks cannot tell half a pixel apart (1,692 points on a cell under each). The numbers
  themselves do. 1,760 of the 1,768 points have both numbers, to the last digit written, at

  ```
  0.5 + (k + 0.5) * 1024/683     for a whole k:  7.2467, 8.746, 11.745, 13.244, ...
  ```

  the centres of the 683 screen pixels on which the 1024 image pixels were shown, when the image reaches from
  0.5 to 1024.5. That is MATLAB's image axes, pixel centres at 1..1024: the points are clicks on a MATLAB
  figure at 66.7 % zoom. With the image reaching from 0 to 1024 (origin 0.5) or from -0.5 to 1023.5 (origin 0)
  not one of the 1,760 is on the lattice, and of the screen sizes 300 to 2048 only 683 fits. The other 8
  points (in files 10, 11 and 15) are whole numbers written with two decimals (`553.00 441.00`), added some
  other way; 7 of them are on a cell. The files also look MATLAB-written (at most five significant digits,
  CRLF), and the sister deposit Zenodo 344888 (`txt-points-planes-i398`) holds MATLAB dot annotations counted
  from 1. So `44.728 58.222` is column 44 and row 57 counted from 0. A third, weaker sign: against the
  centroids of the 1,541 mask components that hold exactly one point and do not touch the border, the points
  lie on average 2.1 pixels right and 1.4 below under origin 0 and 1.1 and 0.4 under origin 1 (standard error
  0.07). The clicks are not centred well enough for that to decide, but origin 1 is the nearest.
- **Every plane was read** from the deposit's files served by a local range server (the snippet through the
  harness's loader and `IO`): each plane equals the plane painted by hand with Python's `decimal` module
  (`plane[floor(y - 0.5), floor(x - 0.5)] = line number`), whole and on regions with steps; no two points of a
  file share a pixel, so all 1,768 are in the label with the ids 1..N of their file; each table is asked for
  once. The same for `yx` and for origins 0 and 0.5 on planes 0, 9 and 14.
- **Harness, on the deposit's files served locally.** `smoke` ok. `crop --n 12` made 12 crops of planes 1, 5,
  7, 10, 12, 13 and 14, six placed on an annotation: each crop's `labels/unknown-cell-points.png` equals its
  table placed by hand (2 to 13 points a crop, 79 of 88 on a cell of the mask crop), and each
  `labels/unknown-cell-semantic.png` the mask file's nonzero pixels. `verify` on the issue's record block
  reports only `crop.json has no licence` for each crop: that block has no `license`. `preview` drew them.
- **Harness, on zenodo.org.** `smoke` ok in 54 s, 1,062,200 bytes (from `DS01_01.tif`, `DS01_01_gt.tif` and
  `lmk_centers_01.txt`), with two warnings: the labels' dtypes (uint8, uint16) are not the record's (`bool`,
  `unknown`). `crop --n 4` made 4 crops of planes 0, 8, 9 and 11 in 3 min 44 s (6,333,595 bytes; Zenodo's
  rate limit, which `io` waits for): each points crop equals its table placed by hand (23 points, all on a
  cell) and each mask crop the file's nonzero pixels, on 1-bit and uint8 mask files alike; `verify` again
  reports only the missing licence.
- **The masks beside it.** The issue's draft read `DS01_NN_gt.tif` with `tiff-series-http`, which passed smoke
  on plane 0. The 15 files are not of one sample type: five are 1-bit (01, 02, 13, 14, 15) and ten uint8
  {0, 255} (03 to 12), and that snippet refuses a later file whose dtype is not the first one's, so planes 2
  to 11 raise at `read`. The example binds them with `tiff-single-ifd-zip-glob-krokicki-238`, which gives a
  1-bit image as 0/1 in uint8: all 15 planes read, nonzero where the files are.
- The synthetic runs (see *Known limits*) covered: where numbers on and beside pixel borders go under each
  origin, a number that binary doubles would round across a border, tabs and spaces, LF and CRLF, a byte order
  mark, blank lines, exponents, `7.` and `.5`, two points in one pixel, an empty file, whole-number tables
  (the same pixels as `txt-points-planes-i398` gives them), regions by slice, step, negative step and single
  index against a brute-force plane, stored and deflated zip members, a glob, and each error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
