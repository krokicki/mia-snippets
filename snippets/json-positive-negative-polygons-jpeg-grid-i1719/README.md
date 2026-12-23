# json-positive-negative-polygons-jpeg-grid-i1719

Reads one annotation JSON whose top level is an object of named lists of polygons,

```json
{"positive": [{"name": "Annotation 0", "vertices": [[3124, 25411], [3104, 25268], ...]}, ...], "negative": []}
```

and fills one of those lists as a binary mask (`yx`, `uint8`, 0 and 1) on the pixel grid of the JPEG the polygons
were drawn on. It is the layout of the BCNB whole-slide images (`WSIs/<n>.json` beside `WSIs/<n>.jpg`). The JSON
holds coordinates only, no image size, so the grid is read from the JPEG's header. It reads the annotation only:
the JPEG's pixels are bound through an image snippet (`image-tiles-glob-i403` in the example).

- **URLs.** Exactly two: the JSON and its JPEG, plain URLs or zip members (`<zip url>::<member>`), in either
  order. They are told apart by their first bytes, not by name (a Google Drive download URL has no extension): a
  JPEG starts `FF D8`, the JSON with `{` after an optional byte order mark and blanks. Anything else raises and
  says what each URL holds: the first bytes of a file that is neither (an HTML page, say), or that the host handed
  on no bytes for it. No globs: slides differ in size, so each JSON and JPEG pair is an array of its own.
- **Grid.** The height and width of the JPEG's frame header (`SOFn`), found by walking the marker segments in
  front of it. Nothing of the image data is read or decoded. This is the size as stored, which is what an image
  reader that decodes the JPEG presents; an EXIF orientation is not applied. A JPEG without a frame header
  before its image data, or one whose header states 0 lines, raises.
- **Lists** (`params`):
  - `list`: the key of the list that is filled, `positive` when absent. A key the file lacks raises with the
    file's keys and how many polygons each holds.
  - The other lists are **not** holes in the filled one and not background. Where one of them holds polygons the
    array raises at open, naming it and its count, so that it is never dropped unseen. `other_lists: leave_out`
    is the binding's statement that it has seen them: this array then fills `list` alone, and the others are
    bound as labels of their own (the same two URLs with `list: <key>` and `other_lists: leave_out`) or the
    binding's `reasons` say why they are not. The BCNB README does not say what `negative` means.
- **Entries.** An entry is `{"name": ..., "vertices": [[x, y], ...]}` with 3 or more pairs of finite numbers;
  `name` is used in errors only and may be missing. An entry that is anything else raises, naming the list and
  its position: fewer than 3 vertices, a pair that is not two numbers, or a key beside `name` and `vertices`
  (the snippet does not know what it would say about the polygon). A file that is not an object whose every
  value is a list (a LabelMe file, a bare list) raises with its keys.
- **Pixels.** `vertices` are `[x, y]` in pixels of the JPEG: x along the width (columns), y along the height
  (rows), with pixel (row r, column c) covering `[c, c+1) x [r, r+1)`. A pixel is 1 when its centre
  `(c + 0.5, r + 0.5)` lies inside one of the list's polygons by the even-odd rule (a centre exactly on an edge
  belongs to the polygon on its right or below), and 0 elsewhere. Polygons that overlap are one region: the
  mask is their union and does not tell them apart.
- **Off the grid.** Every vertex of every list must lie in `[0, width] x [0, height]`. A polygon that does not
  raises at open with its extent and the grid; nothing is clipped. It means the JSON belongs to another image,
  or to this one at another size, and the error says so when the polygon would fit with x and y exchanged.
- **How the params are chosen.** Neither needs a look into the files first. Bind with no params: the label is
  then the `positive` list. `list` is another key only when the record says another list is the class the label
  is of, and a wrong key raises with the keys the file has. `other_lists` is set only after the error that asks
  for it, which names the lists it concerns and counts their polygons.
- **Access.** `plane`. `open_array` reads the JSON whole and the start of the JPEG (64 KiB at a time until the
  frame header, by range through `io.open`; `io` fetches in blocks of 1 MiB, so the first block), and checks
  every polygon against the grid. A deflated zip member or a server without Range (`NeedsFetch`) is staged whole
  with `io.fetch`, the JPEG included. `read` fetches nothing and fills only the region asked for: each polygon
  over the part of its bounding box that the region holds, at most 16 Mpx of it at a time.
- **dtype.** `uint8`. **Voxel size:** `None`; the JSON states none and a JPEG's JFIF density is not read as one.

## Known limits

- 0 is "not inside a polygon of this list", not a verified class: where the annotation is partial (the BCNB
  authors say theirs is), unmarked tissue of the class is 0 as well.
- A self-crossing outline follows the even-odd rule: the loop it makes over itself is left out. In the files
  read these are slivers where the outline doubles back over one vertex (below).
- The polygons are not told apart; a file whose polygons are objects to count needs an instance reader.
- The pairing of a JSON with its JPEG is the binding's: the snippet can only refuse a polygon that leaves the
  grid. A JSON bound to a larger image of another slide opens.
- A host that answers a URL with a page instead of the file cannot be read. Google Drive does so for a file
  too large for its virus scan (it "can't scan this file for viruses", from about 100 MB): the plain
  `uc?export=download&id=<id>` URL of `1003.jpg` (129,983,430 bytes) states a length of 0, and the snippet
  raises that the host hands on an empty file there. The image reader bound to that URL fails on it as well.
  The form `https://drive.usercontent.google.com/download?id=<id>&export=download&confirm=t` served that file
  by range on 2026-12-20 and the snippet opened it (38704 x 51312); whether a binding uses that form is not
  this snippet's choice.
- Only baseline JPEGs were read on real data. A progressive frame header, a grey JPEG, long APPn segments
  before the frame, a staged file (`NeedsFetch`), floating-point vertices, a non-empty other list, `list` and
  `other_lists`, and every refusal were tested on synthetic files only, against a point-in-polygon test of
  every pixel centre. Zip members were not tested: the snippet does nothing of its own for them, `io` serves
  a member as it serves a URL.

## Example

`examples/bcnb-early-breast-cancer-core-needle-biopsy-wsi.yaml`: slide 1 of the BCNB deposit (Google Drive),
`WSIs/1.jpg` (24,605,378 bytes, a baseline RGB JPEG of 31001 x 11486) and `WSIs/1.json` (5,861 bytes: 7
`positive` polygons of 15 to 37 integer vertices, `negative` empty). Raw is `image-tiles-glob-i403` on the JPEG
(`cyx`, 3 x 31001 x 11486 `uint8`); the label is this snippet on the JSON and the JPEG, `yx` 31001 x 11486.
Opening the label fetched 1,054,437 bytes (the JSON and the JPEG's first MiB). The whole plane holds 2,369,386
pixels of 1 (0.67 %), against 2,369,360.5 for the sum of the seven outlines' areas, and an overlay on the
decoded slide puts each outline around a cluster of tumour cells in the tissue.

Beyond the example, 51 more slides spread over the deposit were looked at (2, 10, 100, 500, 1058 and every 23rd
from 14 to 1049): each JSON read whole, and each pair that its plain URLs serve opened through this snippet and
a 256 x 256 box read at its first polygon, which held pixels of 1 every time. All 52 JSONs have the keys `positive` and `negative` and entries of `name` and `vertices` only, with integer
coordinates; `negative` is empty in every one, `positive` holds 1 to 26 polygons of 6 or more vertices. Grids
run from 7728 to 38704 rows and 7648 to 54256 columns, and no vertex comes nearer than 1274 pixels to an edge
of its JPEG. 51 pairs opened by their plain URLs; slide 1003 is the one above. Two outlines cross themselves
once, each where two successive vertices double back (`267.json` Annotation 6, `773.json` Annotation 0).
