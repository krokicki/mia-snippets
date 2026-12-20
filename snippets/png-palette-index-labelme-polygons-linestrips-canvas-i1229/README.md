# png-palette-index-labelme-polygons-linestrips-canvas-i1229

Reads a set of **palette PNG pictures that differ in height and width** together with the
[LabelMe](https://github.com/wkentaro/labelme) JSON file beside each (`<stem>.json` for `<stem>.png`), as arrays
with one picture per z plane:

- **a raw** (`zyx`, `uint8`): each picture's stored palette index, for pictures whose palette is a ramp of one
  colour (entry i is i times the colour: the red LUT `(i, 0, 0)` of the example, a green one, a grey ramp), so
  that the index is the intensity;
- **a label** (`zyx`, `uint16`): the shapes of each picture's LabelMe file, **chosen by label** and drawn as ids.
  A `polygon` or `rectangle` is filled; a `linestrip` or `line` is drawn as an open line one pixel wide, never
  as a filled outline. A file that holds both kinds (the example: one `soma` polygon and one `trunk_longest`
  linestrip per file) gives one array of each, or one array of both.

It is for what the readers before it refuse: `labelme-json-polygons-rectangles-i545` raises on a `linestrip`
and wants every file to have the first file's size; `png-palette-index-glob` wants the same of the pictures;
`png-grey-rgb-palette-zip-canvas-glob-i1098` refuses a coloured palette; `png-rgba-palette-zip-canvas-glob-i1041`
returns three channels and has no label form.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). A picture of `h x w` sits unchanged in the centre of its plane, at row `(height - h) // 2` and column
`(width - w) // 2`, and its shapes are drawn at the same place; the rest of the plane is 0. Nothing is cropped
or resampled. See *What the fill means*.

- **URLs.** Plain files, zip members `<zip url>::<member>`, zip member globs `<zip url>::<pattern>` or globs
  over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`), expanded with
  `io.expand` (sorted by name within a glob, binding order across urls). The files are told apart by their
  extension: `.png` is a picture, `.json` a LabelMe file; anything else raises.
  - **A raw's urls are the pictures.**
  - **A label's urls are the same pictures and their `.json` files.** The pictures give a label its planes,
    their order and each plane's size, exactly as they give them to the raw, so a raw and a label that name the
    same pictures have the same planes at the same places: the pairing does not rest on two globs sorting
    alike. Each picture's file is the `.json` url with the picture's name (the url without its extension). A
    picture without one, or a `.json` without a picture, raises at open and names them. A label bound with
    `.json` urls only raises and says so.
- **The canvas.** Without `params.canvas`, `open_array` reads the PNG header of every picture (33 bytes; a
  deflated zip member is fetched whole for it) and the canvas is the largest height and the largest width among
  them, not always those of one file. `canvas: [height, width]` gives it and spares that read; a picture taller
  or wider than a given canvas raises when it is read. A raw and its labels need the same canvas: the same urls
  and the same `canvas` (or none) give it.
- **Pictures read** (the raw): palette PNGs (colour type 3) of 1, 2, 4 or 8 bits, interlaced or not, as the
  stored index. The file is re-wrapped in memory as a grey PNG (colour type 0 in the IHDR, the IDAT chunks byte
  for byte, every other chunk dropped) and decoded with `imagecodecs.png_decode`, which gives the indices and
  never the colours (the way of `png-palette-index-glob`). **The palette is checked, not trusted:** for every
  index a pixel of the file has, each of R, G and B of its palette entry must be 0 or the index, and at least
  one of them the index. A file where that does not hold (a LUT that is not a ramp, the colours of a class
  mask, a low-bit palette stretched to 0..255) raises at `read` with the first such entry, its colour and how
  many pixels have it: its index is not an intensity. A palette entry that no pixel uses may be anything. Not
  read, raising with the file's name and what it is: grey, RGB and alpha PNGs (at open with the number of files
  of each kind, when the canvas is measured), a palette with a tRNS chunk (transparency), an index beyond the
  palette, a truncated file.
- **LabelMe files read** (a label): an object with a `shapes` list, `imageHeight` and `imageWidth`. **The file's
  `imageHeight` x `imageWidth` must be its picture's size** as the PNG header gives it, else `read` raises and
  names both: shapes are never drawn on a grid that is not the picture's.
  - `polygon` (3 or more points; a shape without `shape_type`, as old labelme versions wrote, is one) and
    `rectangle` (2 opposite corners, in either order) are **filled**: a pixel belongs to the shape when its
    centre is inside the closed outline by the even-odd rule.
  - `linestrip` (2 or more points) and `line` (2 points) are **drawn as open lines**, one pixel wide and
    8-connected, the last point not joined to the first: each point's pixel, and between two consecutive
    points one pixel for each whole step along the longer axis of the piece between them.
  - Any other type of a shape the array draws (`circle`, `point`, `points`, `mask`) raises and names the file,
    the shape and the types that are read. A shape that is left out is not looked at.
  - **Coordinates.** `points` are `[x, y]`, x the column and y the row, in pixels of the picture, origin upper
    left, **with a pixel's centre on its whole coordinates**: the centre of pixel (row r, column c) is the point
    `x = c, y = r`, and a point lies in pixel `(floor(y + 0.5), floor(x + 0.5))`. That is what files written by
    a program from masks and skeletons hold, and the example is such a set (see *Example*). A file drawn by hand
    in the labelme window puts pixel (r, c) on `[c, c + 1) x [r, r + 1)` instead, half a pixel away;
    `labelme-json-polygons-rectangles-i545` fills by that rule. A centre exactly on an edge belongs to the shape
    on its right or below. What lies outside the picture is cut off at the picture's border and never reaches
    the fill around it.
- **Which shapes** (`params`, a label only):
  - `classes`: the labels of the shapes this array draws. Needed for a label.
  - `leave_out`: the labels the files hold that this array does not draw. A shape whose label is in neither
    list raises at `read` with the labels of its file and the number of shapes of each type, so a label the
    binding does not know is found, not dropped.
  - `ids: instance` (the default): each drawn shape has its 1-based number among the shapes this array draws
    from its file, in file order (shapes that are left out are not counted). Ids restart in every plane. A
    shape with a `group_id` raises: labelme uses it to join several shapes into one instance, which this mode
    does not do.
  - `ids: semantic`: each drawn shape has the 1-based position of its label in `classes`.
  - 0 is background, and the canvas around the picture.
- **Overlap.** Filled shapes are painted largest first (by the area of the outline; file order breaks ties), so
  the smaller of two that overlap is on top. Lines are drawn after every filled shape, in file order, so a line
  that crosses a filled shape of the same array stays visible and cuts it.
- **Axes.** `zyx`; `z` is there for one picture too. The z axis is a stack of independent pictures, not depth.
- **Access.** `plane`: a PNG is decoded whole and a LabelMe file parsed whole, whatever the region. A plain url
  or a stored zip member is read by range through `io.open`; a deflated member, or a server without Range, is
  staged with `io.fetch`. A zip of at most 16 MiB is staged whole once, before its directory is read, so its
  directory and all its members cost one request (the example's zip, 687,931 bytes, every member deflated). The
  raw keeps the last plane it built; a label keeps the last file's shapes and paints only the region asked for.
  No pixel is decoded and no shape drawn at open.
- **dtype.** Raw `uint8`, label `uint16`. **Voxel size:** `None`: a LabelMe file has none, and a PNG's only
  calibration, the pHYs chunk, is a print or screen density where it is present; the snippet does not read it
  (the example's files have none).

## What the fill means

- The 0 around a picture is not data. A picture may hold real 0 pixels too (8 of the example's 11 do), so the
  fill cannot be told from data by its value; a picture's extent is its height and width, centred.
- The harness draws crops anywhere on the canvas. A crop therefore shows a picture, or a part of it, with black
  around it, and its intensity stretch includes the fill. In the example 67.9% of the array is fill.
- A label is 0 on the fill, where nothing was annotated because there is nothing there.
- The alternative without fill is one array per size: a glob, or a single url, whose pictures share one size
  gives a canvas of exactly that size. Where every picture has its own size (the example) that is one raw and
  one set of labels per file.

## Choosing params

No param needs `harness describe`: the snippet says what the files offer.

- `classes`, `leave_out`: bind the label without `classes` and the error lists the labels of the first file
  with the number of shapes of each type, e.g. `'soma' (1 polygon), 'trunk_longest' (1 linestrip)`. Put the
  labels one array is to hold in `classes` and the others in `leave_out`. Filled shapes and lines are usually
  different things (an object and its centre line), so they usually go into different arrays. A label that
  first occurs in a later file is found when its plane is read, with that file's labels.
- `ids`: `instance` where one shape is one object, `semantic` where the labels are classes of tissue or
  material; from the record.
- `canvas`: leave it out, and `harness smoke` reports the shape `[n, height, width]` as the snippet measured it.
  Give that height and width only to spare later jobs the header reads, the same on the raw and its labels.

## Known limits

- The fill, above.
- The half pixel of the coordinate convention, above: for files drawn by hand in labelme the filled shapes are
  half a pixel up and left of where `labelme-json-polygons-rectangles-i545` puts them. Lines whose points are
  whole numbers are the same pixels under both readings.
- Lines are one pixel wide. A label of lines is thin: a level of a pyramid coarser than the line keeps it only
  where the harness's reduction of labels does.
- Only the files read are checked: a picture's kind and palette, a file's size, shape types and labels are
  checked when its plane is read (the pictures' kinds also at open when the canvas is measured).
- Self-intersecting outlines follow the even-odd rule: a loop the outline makes over itself is a hole.
- `imagePath`, `imageData`, `flags`, `description` and the labelme `version` are not read: a file belongs to
  the picture with its name. More than 65,535 drawn shapes in one file raise.
- Each picture is decoded whole and each raw plane is a full canvas in memory.
- On real data only the example was read: 8 bit palettes with the red LUT, not interlaced, deflated members of
  one zip, labelme 5.5.0 files with one polygon and one linestrip each. Stored members, plain urls, an HTTP
  directory glob, a server without Range, palettes of 1, 2 and 4 bits, interlaced files, rectangles, lines,
  shapes that overlap or leave the picture, both `ids` modes and every refusal were exercised on synthetic
  files over a local range server, through the harness's loader and `IO`.

## Example

`examples/zenodo-23585259-cellmorph-microglia.yaml`: Zenodo record 23585259 (CellMorph),
`CellMorph-11-minimal.zip` (687,931 bytes): 11 cell-centred fluorescence pictures of Iba1-labelled microglia,
`samples/CellMorph_001.png` to `CellMorph_011.png`, each with a LabelMe 5.5.0 file of the same name that holds
one `soma` polygon (68 to 90 points) and one `trunk_longest` linestrip (190 to 606 points), the centre line of
the cell's longest process. The 11 pictures have 11 sizes, heights 167 to 620 and widths 250 to 664, so the
canvas is 620x664 (the height of `CellMorph_010`, 620x480, and the width of `CellMorph_007`, 374x664). Bound
as one raw `(11, 620, 664)` `uint8`, the `soma` polygons as instance ids and the `trunk_longest` lines as a
second label, both `(11, 620, 664)` `uint16`.

What was tested:

- From zenodo.org: `harness smoke` passes with the shapes `[11, 620, 664]` for the raw and both labels (687,931
  bytes fetched, the zip once; 38 s). `harness crop --n 4` made 4 crops (2 boxes rejected for overlap, none for
  content) and `harness preview` drew the overlays: the soma outline lies on the bright cell body and the line
  along a process. `harness verify` passes on the 4 crops once the record names a licence (the record block of
  the issue has none, and `verify` then reports `crop.json has no licence` and nothing else).
- All 11 raw planes equal a separate decoding of the member by pypng (which does not use libpng) at the stated
  place and are 0 elsewhere. Every file is an 8 bit palette PNG of 256 entries, entry i = (i, 0, 0), with no
  tRNS chunk; the indices range from 0 to 255 over the set.
- All 11 planes of both labels, and of one array of both (`ids: semantic`), equal a separate rasterisation
  written in plain loops (a crossing count per pixel for the polygon, a stepped line for the linestrip) at the
  stated place. Every file's `imageHeight` x `imageWidth` is its PNG's size. A soma fills 762 to 22,066 pixels,
  a line 190 to 606.
- The coordinate convention, from the files: every `trunk_longest` point is a pair of whole numbers and each
  step to the next point is one pixel, so the points are the pixels of a skeleton and the drawn line is exactly
  those pixels. Every `soma` coordinate is a multiple of 0.5 and the extremes of the outlines lie on halves
  (x 86.5 to 137.5, y 70.5 to 121.5 in `CellMorph_001`; 43 of the 44 extremes of the 11 outlines, the other
  being y 178.0 in `CellMorph_008`): the outline of a mask traced between pixel centres on whole coordinates. 0 to 43 pixel centres per soma lie exactly on an edge of its outline and go by the tie
  rule.
- Placement against the pictures: the mean index under the soma is 128 to 215 where the picture's mean is 46 to
  108, in every picture; the mean under the line is higher than under the line moved 3 pixels up, down, left or
  right, in every picture (175 against 158 to 166 in `CellMorph_001`).
- Region reads (boxes, steps, reversed slices, single indices) equal the same slices of whole planes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
