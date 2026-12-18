# json-annotator-keypoints-png-zip-i956

Reads, as a label, **one JSON keypoint file that covers a whole set of PNG pictures in a zip and holds the points
of several annotators**. Written for RIVA (`riva_1.0.zip`: `annotations/annotations.json` beside
`images/<class>_<patient>_<n>.png`), a Label Studio keypoint export:

```json
{"LSIL_45_3": {"annotator_2": [{"x": 97.70992366412213, "y": 51.399491094147585, "keypointlabels": "ASCUS"}, ...]},
 "LSIL_7_7":  {"annotator_1": [...], "annotator_2": [...], "annotator_3": [...], "annotator_4": [...]},
 ...}
```

The top-level keys are the pictures (the base name without its extension: `LSIL_45_3` for
`images/LSIL_45_3.png`), each value is an object keyed by annotator, and each of those is a list of points with
`x`, `y` and the class name under `keypointlabels`.

The label is a points table, not a mask: it says where each cell was marked and what class it was given, not
which pixels the cell covers. It reads no picture array; bind the pictures with `jpeg-png-zip-rgb-glob`.

## What it returns

- **Url.** The JSON file, `<zip url>::<member>` (or a plain URL with `params.images`). Exactly one.
- **Planes.** One picture per z plane (`zyx`), ordered and sized as `jpeg-png-zip-rgb-glob` orders and sizes its
  planes for the same zip and `glob`: the members matching `params.glob` sorted by name as strings (per zip, the
  zips in the order given), every plane of the first picture's height and width. With the picture array's glob
  (and count), plane k of the label lies on plane k of that array. `numbers` of that reader has no counterpart
  here: a picture array bound with it is not matched.
- **One annotator per picture.** A picture takes the points of the first annotator of `params.annotators` it has
  an entry of. Annotators who marked the same picture marked the same cells, so drawing all of them would mark a
  cell several times at slightly different pixels. An entry that is an empty list is that annotator's answer (no
  point) and is taken as such: the plane is then all 0, even where a later annotator has points. Every picture
  must have an entry of a listed annotator.
- **Values.** The pixel that holds a point is the 1-based position of the point's class in `params.classes`
  (`uint8`, `uint16` from 256 classes; bind as `semantic`). 0 is "no point here", not "background". Two points of
  a picture in one pixel: the later of the list stays.
- **Placement.** x runs right and y down from the upper left corner. With `unit: percent` a point is in column
  `floor(x * width / 100)` and row `floor(y * height / 100)` (`fraction`: without the `/ 100`; `pixel`:
  `floor(x)`, `floor(y)`): pixel j covers the coordinates from j to j + 1. A product within 1e-6 below a whole
  number is that whole number, and a point on the far edge (100 %) is in the last column or row. A point outside
  its picture in the chosen unit raises at open.
- **Access** is `plane`, **voxel size** `None` (the file states none), **dtype** `uint8`.

## What it reads

`open_array` reads the JSON file whole (a deflated zip member is staged with `io.fetch`), the zip's directory and
the first picture's PNG header. `read` draws the points of the region it is asked for from memory; the first time
a plane is read it checks that picture's own header (24 bytes of the member, one 1 MiB block of the zip, which
the picture array's read of the same plane shares) and raises when its size is not the first picture's, as
`jpeg-png-zip-rgb-glob` does for its planes. No pixel of a picture is decoded.

## Params and how each is chosen

No param needs `harness describe`: every choice is listed by the snippet's own errors, read from `harness smoke`.

- `glob` (needed): the picture array's glob, e.g. `images/*.png`. Without it, or when it matches nothing, the
  error lists the zip's file counts by folder and extension.
- `images`: the zip(s) of the pictures. Default: the zip that holds the JSON file. Give it only where the pictures
  lie elsewhere, as the picture array's `urls`.
- `count`: the picture array's count; open fails on another number of pictures.
- `annotators` (needed), `classes` (needed), `unit` (needed): bind without them (or with any wrong value) and the
  error lists what the file holds. For RIVA:

  ```
  ValueError: params.annotators, params.classes, params.unit are needed. annotators: the annotators to take, in
  order of preference (...). classes: every class of the file once, in id order (...). unit: what x and y count,
  one of ['percent', 'fraction', 'pixel'] (...). https://zenodo.org/records/17288879/files/riva_1.0.zip::
  annotations/annotations.json holds 959 pictures (keys such as ['LSIL_45_3', 'LSIL_7_7', 'HSIL_11_5'] and 956
  more), 26158 points. Its annotators, with the number of pictures each has an entry of: 'annotator_1' 529,
  'annotator_2' 523, 'annotator_3' 530, 'annotator_4' 535; pictures by their number of annotators: 573 with 1,
  386 with 4. Its classes, with their points: 'ASCH' 416, 'ASCUS' 356, 'ENDO' 1270, 'HSIL' 1835, 'INFL' 8190,
  'LSIL' 3048, 'NILM' 9457, 'SCC' 1586. Over all points x runs 0.129534..99.7455 and y 0..99.2366. The pictures
  are 1024 wide and 1024 high
  ```

  - `annotators`: names in order of preference. When the list leaves pictures without an annotator the error
    says how many and which annotators those pictures have (`['annotator_1']` on RIVA: "leaves 430 of the 959
    pictures without an annotator ... 'annotator_2' 137, 'annotator_3' 144, 'annotator_4' 149; list them after
    the others"). The order decides whose points the pictures with several annotators get; the file ranks no
    annotator.
  - `classes`: every class of the file once, in id order. A class of the file that is missing, or a name the
    file does not have (`INF` for `INFL`), raises with the list.
  - `unit`: the ranges of x and y against the pictures' size tell it: values up to 100 on pictures 1024 wide are
    percent, values up to 1 fractions, values up to the width pixels. A unit under which points fall outside
    their picture raises with the count, examples and the ranges (`fraction` on RIVA: all 14,048 points). The
    check cannot refuse every wrong unit: percent values are also pixels inside any picture of 100 pixels or
    more, so `pixel` opens on RIVA and would put every point in the upper left tenth of its picture. The ranges
    decide, and the binding's reason says what was seen.

## Known limits

- The pictures must be PNG members of a zip; only their headers are read. A JPEG set, or pictures outside a zip,
  need another snippet.
- All pictures of one array are of one size (the first picture's). A picture of another size raises when its
  plane is read, not at open: reading every header at open would cost the whole archive (one 1 MiB block per
  picture).
- One annotator per picture. The points of the other annotators of a picture are not drawn, and there is no
  union, vote or agreement between annotators; a second label with another order of `annotators` gives another
  reading of the pictures that have several.
- A picture is known to the file by its base name without the extension; two matched pictures with one such name
  raise. Keys of the file that no matched picture has are passed over (a glob may bind a part of the set), a
  matched picture without a key raises.
- Fields of a point other than `x`, `y` and `keypointlabels` are ignored; `keypointlabels` must be one string
  (Label Studio's raw export writes a list, which raises). A key written twice in one object raises.
- A point marks one pixel; the file gives no size, so no disc is drawn.

## Tested on

`zenodo-17288879-riva-pap-smear-cytology` (examples/): `riva_1.0.zip` on zenodo.org, 1,410,490,548 B, 959 PNGs of
1024x1024 RGB and `annotations/annotations.json` (4,027,767 B, deflated).

- **The file.** 959 keys, one per picture, all matched; 26,158 points; annotators and classes as in the error
  above. 573 pictures have one annotator (annotator_1 143, annotator_2 137, annotator_3 144, annotator_4 149) and
  386 have all four. 16 annotator entries are empty lists, all on pictures with four annotators.
- **The label of the example binding** (`annotators` 1 to 4 in that order): annotator_1 is taken on 529
  pictures, annotator_2 on 137, annotator_3 on 144, annotator_4 on 149; 14,048 points, each in a pixel of its own
  (14,048 marked pixels). Per class id: 1 NILM 4,175, 2 INFL 4,926, 3 LSIL 2,054, 4 HSIL 998, 5 SCC 844, 6 ENDO
  583, 7 ASCH 281, 8 ASCUS 187. Three planes are without points, annotator_1's entry being an empty list:
  HSIL_LSIL_4_2 (plane 479), SCC_3_14 (902), SCC_5_7 (956). The points of all 959 planes equal a separate
  reading of the JSON file (the picture order from the zip's listing, `floor(percent * 1024 / 100)`).
- **Frame.** Read through this snippet and `jpeg-png-zip-rgb-glob` on 40 planes (every 24th, 581 points): the mean of
  the three colour samples is 81.9 at the points, 123.3 to 133.5 moved 15 px up, down, left or right, 189.4 and
  194.6 with y or x mirrored, 196.7 with x and y exchanged, and 195.2 over the whole pictures. The points sit on
  the dark nuclei with no flip, transpose or offset, so x and y are percent of the width and the height from the
  upper left corner. Drawn on `images/ASCH_2_22.png` (plane 24), each of the 26 points lies on the nucleus of a
  cell. On each of the 40 planes the label read back equals the separate reading, a strided box read equals the
  same slice of the plane, and the picture's own header is 1024x1024.
- **Harness.** `smoke` ok on the example binding: raw `[959, 3, 1024, 1024]`, label `[959, 1024, 1024]`, 2,710,831
  bytes from an empty cache (the zip's directory, the JSON member and the first picture); one warning, the label's
  uint8 against the record's float64 for the table of coordinates. `crop --n 4` made 4 crops with no error
  (6,291,456 bytes), two of them placed on an annotation, with their points in
  `labels/manual_gt-cell-points.png`, and `preview` drew them. `describe --binding` ok on 5 planes: 5 to 8
  marked pixels on planes 95, 287, 671 and 863, class ids within 1..6, and none on plane 479 (HSIL_LSIL_4_2, one
  of the three planes without points). zenodo.org answered most requests of these runs with 429, which the
  harness waited out; the 40 planes above took about 20 minutes.
- **Synthetic files** over a local range server (not real data): deflated and stored members, the three units,
  the far edge and the float snap, two points in one pixel, a picture of another size, a JSON file outside the
  zip with `images`, and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
