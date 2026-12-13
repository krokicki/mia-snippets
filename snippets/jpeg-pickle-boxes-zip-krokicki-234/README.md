# jpeg-pickle-boxes-zip-krokicki-234

Reads the box annotations that a Python pickle holds for a set of JPEG tiles, as a label array: one tile per z
plane (`zyx`, `uint16`), each plane the tile's boxes filled on the grid of that tile. Pickle and tiles are
members of one zip. It reads **labels only**; the tiles themselves are bound with an image snippet
(`jpeg-zip-glob` with the same glob gives the same z order).

It exists because no catalog snippet reads a pickle, and SPEC §5 forbids `pickle`: the box snippets read YOLO
`.txt`, XML, CSV or JSON.

## The file

A pickle of a `dict`: key = image file name (`<name>.jpg`, no folder), value = `list` of
`({'x1': .., 'x2': .., 'y1': .., 'y2': ..}, class_label)` tuples. The corners are numbers (int or float) in
pixels of that image, x to the right and y down from the top-left corner; `class_label` is a string. This is how
`prospective.py` of keiserlab/amyloid-yolo-paper writes and reads its `prospective_annotations/*.pkl`.

**The pickle is never unpickled.** The snippet walks the opcodes itself and builds only dicts, lists, tuples,
strings, ints and floats: `PROTO` (2 to 5), `FRAME`, `MARK`, `EMPTY_DICT`, `EMPTY_LIST`, `EMPTY_TUPLE`,
`BININT`, `BININT1`, `BININT2`, `BINFLOAT`, `BINUNICODE`, `SHORT_BINUNICODE`, `BINPUT`, `LONG_BINPUT`, `MEMOIZE`,
`BINGET`, `LONG_BINGET`, `TUPLE`, `TUPLE1`-`3`, `APPEND`, `APPENDS`, `SETITEM`, `SETITEMS`, `STOP`. Any other
opcode raises, naming it and its byte offset: `GLOBAL`, `REDUCE`, `BUILD`, `NEWOBJ` and the like (anything that
names or calls code, which is also how numpy scalars and arrays are pickled), bytes, `None`, booleans, long
ints, and the text opcodes of protocols 0 and 1. A truncated file, bytes after `STOP`, a dict key that is not a
str, int or float, and a value that is not the structure above all raise. Nothing is imported or called.

## Params

- **url**: exactly one, `<zip url>::<member>.pkl` (no glob). The tiles are looked for in the same zip.
- **`images`** (always needed): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`) that
  stands for the JPEG tiles, e.g. `<repo folder>/prospective_validation_images/*.jpg`. Every match is one z
  plane, sorted by member name (`io.expand`, the same order `jpeg-zip-glob` gives that glob). A dict key belongs
  to the member whose file name (the part after the last `/`) equals it. **How to choose it:** leave it out and
  the error lists the zip's folders that hold JPEG members with their counts; take the folder whose file names
  are the pickle's keys. A wrong folder cannot pass: every key must name a matched member, or open raises with
  the keys that do not and the names that are there. Two matched members with one file name raise.
- **`boxes`** (required): `instance` fills each box with its 1-based position in its image's list; ids restart
  in every plane. `semantic` fills it with the 1-based position of its class label in `classes`.
- **`classes`** (always needed): every class label the pickle's boxes carry, in semantic id order. **How to
  choose it:** leave it out and the error lists the file's labels with their box counts (here `'CAA' (289
  boxes), 'Cored' (231 boxes)`); the order is the binding's choice and is the semantic id. A label of the file
  that is not listed raises in both modes, so no class is dropped by a typing error; a listed label the file
  does not use is allowed, so one list serves several annotators' files.
- **`only`** (optional): labels out of `classes`; only their boxes are painted. For one label array per class.
  Ids do not change: an instance id is still the box's position among *all* boxes of its image (so the per-class
  arrays of one file have disjoint ids, the same as in the unfiltered array), a semantic id still the label's
  position in `classes`.
- **`clip`** (optional, default false): a box that reaches past the edge of the image raises at open, and the
  error lists such boxes. `clip: true` cuts them at the edge instead: for boxes an annotator drew past the
  picture. **How to choose it:** only after that error, and only when the listed boxes overshoot by a margin
  (here 4 to 88 px on 1536 px tiles); boxes far outside mean the coordinates are not in this image's pixels,
  which `clip` must not hide. A box with no pixel inside the image raises even with `clip`.

`images` and `classes` are declared `required: false` in `snippet.yaml` although the snippet refuses to open
without them: the loader rejects a missing `required` param before the snippet runs, and then the error could
not list what the file offers.

## What a plane is

- **Grid.** Each plane's grid is its own tile's, read from that JPEG's start-of-frame segment (nothing is
  decoded). An array has one shape: `open_array` reads the first tile's header, and `read` checks the header of
  every tile it paints and raises, naming the file, on another size.
- **Pixels of a box.** `[y0, y1) x [x0, x1)` with `x0 = floor(x1)`, `x1 = ceil(x2)` and y likewise: every pixel
  the box touches. A corner within 1e-6 px of a whole pixel is that pixel edge. `x1 >= x2` or `y1 >= y2` raises.
- **Overlaps.** Boxes are painted largest first, so where two overlap the smaller one is on top (list order
  breaks ties). An overlapped pixel carries one value. Background is 0.
- **No boxes.** A key with an empty list, and a tile without a key, are all-background planes.
- **Exif orientation.** A tile *with* boxes whose JPEG has an Exif orientation other than 1 raises: its stored
  pixels are turned against the displayed picture and the file does not say which the boxes were drawn on.
- **The labels are boxes, not masks**: where a box was drawn, not the outline of the plaque or vessel. Whether a
  binding may call that `instance` or `semantic` is a human's decision (see the example's `reasons`).
- **Checks at open**, on the whole file: structure, class labels, key-to-tile matching, and every box against
  the first tile's size (empty, outside, past the edge). At `read`: the tile's size and orientation.
- **Access.** `plane`. A plane costs its tile's JPEG header: the first 64 KiB of a stored member, but a
  deflated member cannot be read in part, so it is staged whole with `io.fetch` (0.8 MB per tile on average here).
  `open_array` reads the zip's directory, the pickle and the first tile's header.
- **dtype** `uint16`. **Voxel size** `None`: neither the pickle nor a JPEG header states one.

## Known limits

- One pickle per array, tiles in the same zip, matched by file name. No plain-URL or directory layout, no keys
  with folders, no other image format than JPEG.
- Only this structure and these corner names. Other pickled box tables (lists of lists, numpy arrays, pandas
  frames, confidences, `x, y, w, h`) raise and need another snippet; pickles of numpy or class objects cannot be
  read by this decoder at all.
- Shape and orientation of tiles beyond the first are checked at `read`, not at `open` (reading every header of
  a deflated set means fetching all of it).
- More than 65,535 boxes for one image raise.
- On real data only protocol-3 pickles and deflated members were read. Protocols 2, 4 and 5 and stored members
  go through the same code and were exercised on a local range server with synthetic files only.
- The raw plane of a crop is read by another snippet through its own requests, so the label plane's tile is
  fetched a second time. Zenodo limits requests per minute and answered many of the test runs' requests with
  `429`; the harness's `io` waits them out, which makes a run slow, not wrong.

## Example

`examples/zenodo-7944799-amyloid-yolo-prospective-boxes.yaml`: one 169.6 MB zip at Zenodo (the GitHub archive
of keiserlab/amyloid-yolo-paper, every member deflated) with 200 RGB 1536x1536 tiles of amyloid-beta
immunohistochemistry under `prospective_validation_images/` and five pickles under `prospective_annotations/`:
the boxes of four neuropathologists (`NP1`-`NP4`) and their `consensus`. The raw is `jpeg-zip-glob` as the draft
had it; the labels are the consensus file three times: Cored boxes and CAA boxes as instance labels (`only`),
and both as class ids.

Tested on the real zip: smoke passes (raw `[200, 3, 1536, 1536]`, three labels `[200, 1536, 1536]`), and a
4-crop run wrote crops with all three labels; its overlays show a box round a cored plaque and one whose corner
follows a stained vessel. All five pickles were decoded (protocol 3; 17 or 18 distinct opcodes each, none
outside the list above) and every plane of each was painted: all have the same 200 keys, which are exactly the
200 tile file names. `consensus` has 520 boxes (231 Cored, 289 CAA; 63 tiles without boxes), all inside
0..1536, each equal to a box of one of the four annotators; 39 pairs overlap, never of different classes, and no
box is hidden. `NP1`-`NP4` hold 629, 306, 516 and 559 boxes; five of them (one in NP1, one in NP3, three in NP4)
reach 4 to 88 px past a tile edge, so those files open only with `clip: true` (NP2 needs none). Averaged over
eight whole tiles, the pixels inside the consensus boxes are darker (more stain) than the tiles as a whole and
than the pixels inside the same boxes transposed or mirrored; an overlay of the tile with the most boxes shows
them round stained vessels.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
