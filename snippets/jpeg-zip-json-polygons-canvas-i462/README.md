# jpeg-zip-json-polygons-canvas-i462

Reads a set of JPEG images that **differ in height and width**, members of a zip, and the cell outlines that a
separate JSON file holds for them: either the images (`read: image`, a raw: `z[c]yx` `uint8`, RGB samples kept
as c) or the outlines filled as polygons (`read: instance` or `semantic`, a label: `zyx` `uint16`). One image
per z plane, on a canvas the binding gives.

It was written for a deposit whose label file no catalog snippet read: the JSON is a plain url of its own, not
beside its images (they are inside a zip, so no folder can be listed for them), its entries are not in the
images' name order, and the images have three sizes. One snippet reads both sides so that the planes of a raw
and of its labels are chosen, ordered and placed by the same code.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image sits unchanged in the centre of its plane, and so do its polygons;
the rest of the plane is 0. See *What the fill means*.

## The JSON

A list with one entry per image, as `scripts/extract_ink_outlines.py` of the deposit writes it:

```json
[{"species": "E. coli", "image": "H1_E1.2.0H", "width": 2213, "height": 1655, "n_polygons": 63, "note": "...",
  "polygons": [[[390.8, 128.3], [390.4, 128.3], ...], ...]}, ...]
```

`image` is the JPEG's member name without folders and extension (`H1_E1.2.0H.jpg`), `width` and `height` the
image's size in pixels, and each polygon one closed outline as `[x, y]` vertices in the pixels of that image, x
to the right and y down from its top-left corner. `species` is the class of every polygon of the entry.
`n_polygons` and `note` are not read.

## What it does

- **URLs.** `read: image` takes one url, the zip. A label takes two, the JSON (the url ending in `.json`) and
  the zip. The zip is named whole and the images are picked by `glob`, not by a `<zip>::<glob>` url: the
  harness fetches every binding url, and the zip is then one download.
- **Planes.** The members of the zip that `glob` matches, sorted by name, whichever `read` is asked for. A raw
  and its labels bound with the same `glob` and `canvas` therefore have the same planes in the same order and
  place. The order of the JSON's entries plays no part (in the example it is not the name order).
- **Matching.** A label finds each plane's entry by `image` = the member's name without folders and extension.
  A plane without an entry raises at open, naming the members and the images the file has entries for; so do
  two matched members with the same such name. Entries without a matched member are not read, so a glob may
  bind a part of the set.
- **Canvas.** An image of `h x w` takes rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to
  `+ w` of its plane. Its polygons are filled on the image's own `h x w` grid (from the entry's `height` and
  `width`) and placed the same way. Nothing is cropped: a label whose canvas is smaller than an entry's image
  raises at open and names the height and width needed; an image array raises when it reads an image that does
  not fit (the sizes are in the JPEG headers, and only the first is read at open).
- **The entry's size is checked against the image.** A label `read` reads the frame header of its plane's
  JPEG and raises when the entry's `height` and `width` are not the image's, since polygons in the pixels of
  another image size would land in the wrong place. Nothing is decoded for it.
- **Fill.** Pixel (row i, column j) covers x in [j, j+1), y in [i, i+1), and is filled when its centre
  (j + 0.5, i + 0.5) is enclosed by the closed polygon. A square with corners 10 and 20 fills 10 x 10 pixels.
  - *Enclosed* means a nonzero winding number. The outlines of the example were drawn by hand, and a pen
    stroke that runs past its own start goes round a part of the cell twice; the even-odd rule would leave
    that part empty, as a hole or notch in the cell (1.1% of the filled pixels of the *E. coli* outlines of the
    example, in 844 of 1,624 polygons; none in the *S. aureus* outlines).
  - A centre exactly on an edge is inside when the polygon lies to its right or below, as for a half-open
    pixel. Vertices are written to one decimal, so this happens.
  - The part of a polygon outside the image is cut off (in the example vertices reach 13.5 px past the edge).
  - `read: instance`: each polygon gets its 1-based position in its entry. Ids restart in every plane.
  - `read: semantic`: each polygon gets the 1-based position of its entry's `species` in `classes`, so a
    plane holds one class id.
  - Background is 0. Polygons are painted largest (by filled pixels) first, so where two overlap the smaller
    is on top and file order breaks ties. An overlapped pixel carries one id; a polygon wholly covered by
    others leaves no pixel and its instance id is absent.
- **Files.** 8-bit baseline or progressive JPEG, grey `(Y, X)` or three-sample `(Y, X, 3)` as
  `imagecodecs.jpeg_decode` returns it. All images of one array are grey or all are colour (the first decides);
  one that differs raises at `read`.
- **Axes.** Images: `zcyx` for colour (c = R, G, B), `zyx` for grey. Labels: `zyx`. `z` is there for one image
  too; it is a stack of independent images in name order, not depth.
- **Access.** `plane`. The last plane built is kept, so the c planes and the crops of one image cost one
  decode or one fill. The zip is read by range where the server allows it (its directory at open, an image's
  bytes when `read` asks), else staged whole with `io.fetch`. A label fetches the JSON whole at open, checks
  every polygon of the entries it binds, and keeps their vertices.
- **dtype.** Images `uint8`, labels `uint16`. **Voxel size:** `None`; the JSON holds pixel coordinates only and
  a JPEG's JFIF density is a print size.

## Choosing params

No param needs `harness describe`: each error names what the files offer.

- `read`: `image` for the raw; `instance` for one id per outlined cell; `semantic` for the species as class.
- `glob`: the member names are what `harness list <zip url>` prints, and a pattern that matches nothing
  raises with them. Use one pattern for a raw and its labels.
- `canvas`: the largest height and the largest width among the images. A label opened with a canvas that is
  too small (`[1, 1]`) raises with exactly these two numbers, taken from the entries it binds; give the raw
  the same canvas. Keep it tight: every pixel beyond an image is fill.
- `classes`: the entries' `species` values in the order of the record's classes. `read: semantic` without it
  raises and lists the values of the entries read.

## What the fill means

- The 0 around an image is not data, and an image may hold real 0 pixels, so the fill cannot be told from
  data by its value; the image's extent can be recomputed from its height and width only. On bright-field
  images such as the example's (light background) the fill is a black frame the images do not have.
- The harness draws crops anywhere on the canvas, so a crop near the frame shows a part of an image with
  black beside it, and its intensity stretch includes the fill.
- In a label the fill is 0 like the background: it says "no image here", not "no cell here".

## Known limits

- **0 in a label means "no outline", which is not always "no cell".** Whether every cell of an image was
  outlined is a fact of the dataset, not of the file (see the example).
- One JSON and one zip per array; a nested zip or a zip glob is not read.
- JPEG images only, 8-bit; CMYK is refused. An entry is matched by name without extension, so two images
  that differ only in extension or folder cannot be bound in one array.
- The canvas (images), the grey/colour agreement and the entry's size against its image are checked at
  `read`, plane by plane, not at open.
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many.
- A label holds the polygons of every bound entry in memory (the example: 13,429 polygons, about 600,000
  vertices) and parses the whole JSON at each open.
- More than 65,535 polygons in one image raise.
- Grey images, a stored zip, a zip that has to be staged whole, folders in member names and the error paths
  were exercised on synthetic files only; the example is colour JPEGs flat in one deflated zip.

## Example

`examples/zenodo-24993961-gram-smear-hand-outlined-cells.yaml`: Zenodo 24993961, 24 bright-field micrographs
of Gram-stained *E. coli* and *S. aureus* smears in `ground_truth_images_24.zip` (8.6 MB, RGB JPEGs: 3 of
1655x2213, 12 of 1532x2048, 9 of 1242x1660) and `ground_truth_hand_masks.json` (10.1 MB, 24 entries, 13,429
hand-drawn outlines: 1,624 *E. coli*, 11,805 *S. aureus*). One raw `(24, 3, 1655, 2213)` and two labels
`(24, 1655, 2213)`, instance and semantic (1 = *E. coli*, 2 = *S. aureus*).

Checked on all 24 images against a separate reading of the downloaded files: every raw plane is its JPEG's
pixels at the stated place and 0 elsewhere; every label plane is 0 outside its image; the entries' sizes are
the JPEGs'; a sample of 12 polygons per image agrees with an independent winding-number test at every pixel
centre that is not on an edge. The frame is right: the mean grey inside the filled outlines is 5 to 64 levels
darker than outside in every image (the stain), against 0 to 19 with the labels moved 25 px and within 1.4
mirrored. 13,428 of the 13,429 polygons keep at least one pixel; polygon 533 of `H4_S2.1.0H` is a copy of
polygon 534 and is covered by it. Up to 1.7% of a plane's labelled pixels lie in two polygons.

The deposit's README says the *E. coli* outlines are a verified subset ("outlines that enclose no stained
object are discarded", so many real cells were never outlined), while the *S. aureus* outlines are dense. On
the 12 *E. coli* planes 0 is therefore often an unoutlined cell.

The deposit's own benchmark rasterises with `cv2.fillPoly` on vertices rounded to whole pixels, in file order:
that also fills the pixels the boundary passes through and leaves the twice-enclosed parts empty, so its masks
differ from these along the outlines.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
