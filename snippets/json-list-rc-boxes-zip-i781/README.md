# json-list-rc-boxes-zip-i781

Reads the boxes of a **JSON file that is a list of images**, a member of the zip that holds the images, and
paints them on the images' grids: one image per z plane (`zyx`, `uint16`, 0 where no box is). It reads labels
only. The images are read by another snippet (`jpeg-png-zip-sizes-glob-i565` in the example), and this one
fetches no picture.

The file is the layout of BBBC041's `training.json` and `test.json`:

```json
[{"image": {"checksum": "676b...", "pathname": "/images/8d02117d-....png",
            "shape": {"r": 1200, "c": 1600, "channels": 3}},
  "objects": [{"bounding_box": {"minimum": {"r": 1057, "c": 1440}, "maximum": {"r": 1158, "c": 1540}},
               "category": "red blood cell"}, ...]},
 ...]
```

It is not COCO: there is no `images[]`, `categories[]` or `annotations[]`, no ids, and a class is a text. A JSON
that is an object raises, naming its keys.

- **URL.** One url, `<zip url>::<member>`: the JSON inside the zip that holds its images. No glob, and no plain
  url: the planes are ordered by the images' member names, which the zip's directory gives.
- **Which image is which plane.** An image's `pathname` is read from the folder of the JSON, with or without a
  leading `/`: `malaria/training.json` and `/images/a.png` are the member `malaria/images/a.png`. The planes are
  the listed images **in the order of those member names as strings**, whatever the order of the list (the
  lists of BBBC041 are not sorted). A reader that sorts the same members by name has the same planes, which is
  what `jpeg-png-zip-sizes-glob-i565` does with a glob over the image folder. A pathname that names no member
  raises, with the names and the zip's folders; a pathname that two entries have raises. Members that the JSON
  does not list are not in the array: `__MACOSX/` sidecars and the images of another JSON play no part.
- **Size.** `image.shape` gives each image's height (`r`) and width (`c`), and the array has one. Where the
  images of a JSON differ, `size: [height, width]` picks those of one size and the error without it lists the
  sizes with the number of images of each. `channels` and `checksum` are not read.
- **Boxes.** `r` is a pixel row (y, down from the top) and `c` a pixel column (x, right from the left).
  `minimum` and `maximum` are the box's **edges**: the box is rows `minimum.r` to `maximum.r - 1` and columns
  `minimum.c` to `maximum.c - 1`. See *What the files hold* for why. A number that is not whole is moved to the
  nearest pixel edge (a pixel is in the box when its centre is). **Nothing is clipped or left out:** a box that
  reaches beyond its image or covers no pixel raises, all such boxes of the array together, each with its image
  and its numbers. Such a box would mean that the file is not read as it was written.
- **`boxes`** (needed) says what a box is filled with:
  - `instance`: its 1-based number among its image's `objects`, in list order. Numbers restart in every plane.
  - `semantic`: the 1-based position of its `category` in `classes`.
- **`classes`** (needed with `semantic`, refused with `instance`): the category texts in the order of the
  values 1, 2, ... The file has no category ids, so this list is the only source of the values. Every category
  that an object of the array's images has must be named. A name that no object of this array has is allowed:
  give every array of a dataset the same list, and a file that lacks a class keeps the values of the others.
- **Overlap.** Boxes are painted largest first, by `(maximum.r - minimum.r) * (maximum.c - minimum.c)`, so where
  two overlap the smaller one is on top, and of two equal boxes the later one of `objects`. An overlapped pixel
  has one value, and the other box's claim to it is lost.
- **Axes** `zyx`; z is a stack of independent images, not depth. **dtype** `uint16`. **Voxel size** `None`: the
  JSON states none.
- **Open** reads the zip's directory and the JSON (`io.list`, `io.fetch` of the member; where a server gives no
  range, the zip is staged whole). Every entry and every box is checked at open.
- **Access** `plane`. A plane costs no bytes, and `read` paints only the rows and columns it is asked for; it is
  `plane` so that the harness may take a plane whole and look for an annotation on it.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the file offers.

1. Bind the JSON's url with `boxes: instance` and run `harness smoke`. It passes where the images have one size.
   Else the error lists the sizes with their counts: bind one array per size with `size`, each paired with the
   raw array of that size.
2. For class ids give `boxes: semantic`. Without `classes` the error lists the categories of the array's images
   with the number of objects of each:
   `... have the categories (with the number of objects) 'red blood cell' (77420), 'trophozoite' (1473),
   'difficult' (441), 'ring' (353), 'schizont' (179), 'gametocyte' (144), 'leukocyte' (103); as params.classes,
   the most frequent first: ["red blood cell", ...]`. Order the list as the record orders its classes, and give
   the same list to every array of the dataset.
3. Pair each array with the raw array that holds the same images. The harness compares the shapes, so a raw
   array with an image that the JSON does not list, or the reverse, fails smoke on the number of planes.

## What the files hold

From `malaria.zip` of BBBC041 (2,259,224,287 bytes), read through the harness's `io`:

| | `malaria/training.json` | `malaria/test.json` |
| --- | --- | --- |
| bytes | 9,570,576 | 714,536 |
| images listed | 1,208, all `.png`, all r 1200, c 1600 | 120, all `.jpg`, all r 1383, c 1944 |
| objects | 80,113 (9 to 223 an image) | 5,922 (12 to 108 an image) |
| categories | red blood cell 77,420; trophozoite 1,473; difficult 441; ring 353; schizont 179; gametocyte 144; leukocyte 103 | red blood cell 5,614; ring 169; trophozoite 111; gametocyte 12; schizont 11; difficult 5 |
| `minimum` r, c | from 0 | from 0 |
| `maximum` r, c | up to 1200, 1600 | up to 1383, 1944 |

- Every entry has the keys `image` (`checksum`, `pathname`, `shape`) and `objects`, every object `bounding_box`
  and `category`, and all 344,140 coordinates are whole numbers. No image is without objects.
- **`maximum` is an edge, not the last pixel.** 144 boxes of `training.json` have `maximum.r` = 1200 and 131
  have `maximum.c` = 1600 (8 and 2 of `test.json` reach 1383 and 1944), while `minimum` goes down to 0: read as
  the last row or column covered, those boxes would lie outside their image. Read as edges, every box lies on
  its image and none is empty. Drawn over `002f20ad-2ace-499c-9335-c9080bc3e6b5.png`, the 54 boxes each
  enclose one cell.
- The pathnames of each file are exactly the members that `malaria/images/*.png` and `malaria/images/*.jpg`
  match (1,208 and 120). The zip's directory has 2,667 entries: besides these, the two JSON files and folders,
  a `__MACOSX/` copy of every name (`__MACOSX/malaria/images/._<uuid>.png`), which no pathname names.
- **The boxes overlap.** 12% of the pixels under a box lie under two or more (12.0% and 12.2%), and 1.0% and
  1.4% under boxes of different categories. One box of `training.json` is wholly covered by smaller ones and
  has no pixel of its own in an `instance` plane.

## Known limits

- **The labels are boxes, not masks.** A plane says where a box was drawn, not where a cell's outline is: a box
  holds its cell and the background around it, and often a part of a neighbour. Whether a binding may call that
  `instance` or `semantic` is a human's decision.
- With `semantic`, touching and overlapping boxes of one category are one region; with either mode a pixel
  under two boxes has the value of the smaller one.
- In the four images drawn with their boxes, several cells that the edge of the image cuts have no box. An
  unlabelled cell at a border is the dataset's, not a reading error.
- The JSON's `shape` is trusted: no image is opened, so a picture whose real size differs from its entry is
  found only by the raw array's reader (it then counts a different number of planes for that size).
- Planes are ordered by member name as strings. A raw reader that orders its files another way (natural order
  of numbers, list order) does not have the same planes.
- A box beyond its image or without a pixel raises; there is no param to clip or drop it. A JSON outside a zip,
  several JSON files as one array, and images in several zips are not read.
- Values are `uint16`: at most 65,535 objects an image (`instance`) or classes (`semantic`).
- Stored members, a JSON at the zip's top level, a pathname without a leading `/`, edges that are not whole
  numbers, images of several sizes with `size`, a server without Range and every error were exercised on
  synthetic zips only. The example's JSON files are deflated members in a folder, of one size each, with whole
  coordinates.

## Example

`examples/bbbc041-malaria-pvivax-blood-smears.yaml`: BBBC041, *P. vivax* infected human blood smears. Two raw
arrays read by `jpeg-png-zip-sizes-glob-i565` (the 1,208 training PNGs of 1200x1600 and the 120 test JPEGs of
1383x1944), and one label array each from this snippet, `boxes: semantic` with the record's seven classes:

| label | url | array | values |
| --- | --- | --- | --- |
| 0, pairs with raw 0 | `malaria.zip::malaria/training.json` | `(1208, 1200, 1600)` | 0 to 7 |
| 1, pairs with raw 1 | `malaria.zip::malaria/test.json` | `(120, 1383, 1944)` | 0 to 5 and 7 (no leukocyte, 6) |

1 red blood cell, 2 trophozoite, 3 ring, 4 schizont, 5 gametocyte, 6 leukocyte, 7 difficult.

What was tested:

- `harness smoke` of the example binding from data.broadinstitute.org, in an empty workspace: `ok: true`, raw
  shapes `[1208, 3, 1200, 1600]` and `[120, 3, 1383, 1944]`, label shapes `[1208, 1200, 1600]` and
  `[120, 1383, 1944]`, no error, 1,290,352,489 bytes fetched in 65 seconds. Nearly all of that is the raw
  reader's: it reads every image's header, in 1 MiB blocks. This snippet's two arrays cost 1,652,585 bytes, the
  zip's directory and the two JSON members. The two warnings are `label 0` and `label 1: dtype uint16 is not the
  record's ['unknown']`: the record states no dtype for the boxes.
- All 1,328 planes of both arrays, with `semantic` and with `instance`, read through the snippet and compared
  with a painting written another way (each pixel takes the value of the smallest box over it, the later one
  among equals; boxes taken in list order, images matched to planes by the sorted members of the raw reader's
  glob): no difference. A 256x256 region of every plane and a stepped, reversed region of a z range equal the
  same part of the whole planes, and `read` fetched no byte. The values found are 0 to 7 and 0 to 223
  (`training.json`), 0 to 5 and 7 and 0 to 108 (`test.json`); 36.5% and 30.3% of the pixels are under a box.
- `harness crop --n 8` and `harness preview` on the example binding: 8 crops of planes 90, 603 and 1037 of
  raw 0, none rejected for content or for missing labels; the outlines in the overlays run around the cells.
  Planes 0, 61 and 119 of raw 1, read through both snippets and drawn together, show the same. `harness verify`
  of those crops reports one error for each, `crop.json has no licence`: the record block of the issue has no
  `license` entry. It reports nothing else.
- The errors on the real zip: no `boxes`; `semantic` without `classes` (the list quoted above); `classes:
  [red blood cell]` on `test.json` (`does not name ['ring', 'trophozoite', 'gametocyte', 'schizont',
  'difficult']` and the list); `size: [1200, 1600]` on `test.json` (`is the size of no image ... [1383, 1944]
  (120)`); a member that is not there (the zip's folders with their file counts); the zip's url without a
  member.
- Synthetic zips over the harness's range server cover the rest: the order of the planes against the order of
  the list, overlapping boxes, regions with steps, negative steps, single indices and empty ranges against
  numpy, boxes that end at the image's last row and column, the limits listed above, and every error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
