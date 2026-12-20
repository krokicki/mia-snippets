# jpeg-voc-id-lists-i1283

Reads a Pascal VOC detection deposit that is served as plain HTTP files by a host without a directory index
(a GitHub repository through `raw.githubusercontent.com`): 8-bit JPEGs in one folder, one VOC XML per image
in another, paired by file stem. No glob can stand for such files (`harness list` of the folders answers 404),
and typing them is a binding of 728 urls. The deposit says itself which files it has, in its id lists
(`ImageSets/Main/trainval.txt`, `test.txt`: one id per line), so **the urls are the id lists** and two params say
where an id's files are.

One id is one z plane. An array is either

- **the images** (`images`): `zcyx` `uint8`, c = R, G, B as libjpeg decodes them (`zyx` for grey files); or
- **the boxes** (`annotations`, `boxes`, `classes`): `zyx` `uint16` on the grid that the XMLs' `<size>` states,
  every `<object>` box filled with its object number (`boxes: instance`) or its class id (`boxes: semantic`).

It stands beside `tiff-jpeg-voc-zip-glob` (same boxes, but its files come from a glob or are typed one by one,
and it raises on a box without area) and `jpeg-voc-zip-empty-boxes-i427` (same `empty_boxes`, but one zip).

## Planes

- The urls are one or more id lists: plain text files, one id per line. Blank lines are skipped and the space
  around an id is not part of it. An id is letters, digits and `._~-`; any other line raises and shows itself
  (a list with a second column, as VOC's `<class>_trainval.txt`, is not read).
- The planes are the ids of all lists together, **sorted as text** (by code point; zero-padded numbers as
  `BloodImage_00007` are thereby in number order). The order of the urls and of the lines does not matter.
- An id that occurs twice, in one list or in two, raises and names both places: bind `trainval.txt` and
  `test.txt`, not `train.txt` beside `trainval.txt`.
- `count` pins the number of ids. Open raises on another number and says how many each list holds.
- A raw and its labels take **the same urls and count**. Both then hold the same ids in the same order, so plane
  k of the label is the XML of plane k's JPEG. The snippet cannot compare two arrays; the binding's `reasons` say
  that the urls are the same.

## Params, and how each is chosen

| param | array | how it is chosen |
|---|---|---|
| `images` | images | the url of an id's JPEG with `{id}` where the id goes: `https://raw.githubusercontent.com/<owner>/<repo>/<branch>/BCCD/JPEGImages/{id}.jpg`. From the deposit's layout (the record's tree and sample urls): the host lists no folder. A wrong one is `... is not there (HTTP 404)` on the first id's file at open. |
| `annotations` | boxes | the same for an id's XML: `.../BCCD/Annotations/{id}.xml`. |
| `boxes` | boxes | `instance` or `semantic`; it is what makes the array the boxes. |
| `classes` | boxes | every `<name>` the XMLs use, in class id order. Bound without it (or with one missing), open raises with every name found and its object count. |
| `empty_boxes` | boxes | how many boxes have no area. Bound without it where there are some (or with another number), open raises and lists each one: file, object number, name, corners, and the number to set. Default 0. |
| `count` | both | the number of ids, from the lists (the error of a wrong count and smoke's `shapes` give it). |

A param of the other kind of array raises (`images` with `boxes`; `annotations`, `classes` or `empty_boxes`
without), and so does a template that is not a whole http(s) url with `{id}` in its path. Where both `classes`
and `empty_boxes` are wrong, one error says both. No param needs `harness describe` to be chosen.

## Boxes

- A box covers the pixels `[ymin, ymax) x [xmin, xmax)`: the corners are taken as labelImg writes them, edges
  between pixels counted from 0 with a minimum of 1 (in the example's files `xmin`/`ymin` are never 0 and
  `xmax`/`ymax` reach the width/height). Read as the 1-based inclusive boxes of the original VOC devkit, the same
  numbers would cover one more column on the left and one more row on top.
- `instance`: the object's 1-based number in its file. Ids restart in every plane. `semantic`: the 1-based
  position of its `<name>` in `classes`. Background is 0.
- Boxes are painted largest first, so where two overlap the smaller one is on top (of two equal ones, the later
  in the file). An overlapped pixel carries one value.
- **A box without area** (`xmin` = `xmax` or `ymin` = `ymax`) covers no pixel. It is left out and the other
  objects keep their object numbers, so that number is missing from its plane. `empty_boxes` declares how many
  the array's XMLs hold, so none is left out unseen.
- Raised, not repaired: corners in the wrong order, a box that reaches past its `<size>`, a corner that is not a
  whole number, an object without `<name>`, a root other than `<annotation>`, a `DOCTYPE` or entity declaration,
  more than 65,535 objects in a file, and XMLs that state more than one `<size>` (the error lists the sizes
  with their file counts).
- **The labels are boxes, not masks.** They say where a box was drawn, not where a cell's outline is.

## What a read costs

- `access` is `plane`: one id is one file.
- Every file is taken whole with `io.fetch` (they are small, and it puts them into the dataset cache).
- **Images.** Open reads the lists and the first JPEG (its header only is parsed). A plane is its JPEG, fetched
  and decoded whole; the last decoded plane is kept, so its three `c` are one decode. Each file must have the
  first file's height, width and sample count, else its read raises and names it. A JPEG that is not 8-bit, has
  other than 1 or 3 samples, or has an Exif orientation other than 1 raises.
- **Boxes.** Open reads the lists and every XML, one request after the other: 364 files took 10 to 24 s here.
  A plane then costs nothing. A second label array in the same job reads them from the cache.
- Voxel size: `None`. A JPEG's density is a print size and VOC XML has none.

## Known limits

- One array has one shape: lists whose images are of several sizes are not read (no `size` or canvas param).
- The images are not held against the XMLs' `<size>` by the snippet (the harness compares a label's shape with
  its raw's), and `<filename>`, `<depth>`, `difficult`, `truncated` and `pose` are not read.
- JPEG only (no PNG or TIFF images), plain files only (no zip members), `http(s)` templates only.
- An id is put into the url as it is; ids that would need escaping are refused.

## Example

`examples/github-shenggan-bccd-blood-cell-detection.yaml`: BCCD, 364 blood smear JPEGs (480x640 RGB) with a VOC
XML each, in `Shenggan/BCCD_Dataset` on GitHub. `trainval.txt` (292 ids) and `test.txt` (72) give the 364 planes;
the XMLs hold 4,888 objects (RBC 4,155, WBC 372, Platelets 361), two of them without area
(`BloodImage_00338` object 13 of 14, `BloodImage_00343` object 4 of 12), hence `empty_boxes: 2`. Bound as one
`zcyx` raw and two labels, `boxes: instance` and `boxes: semantic`.

Tested on all of it: every label plane (both modes) equals a rasterisation written another way (regular
expressions instead of an XML parser, a per-pixel smallest-box rule instead of painting in order), every image
plane was read and has the first one's shape, `BloodImage_00338` read right after `BloodImage_00000` holds 13
instance ids (1 to 14 without 13) and `BloodImage_00343` 11 (1 to 12 without 4), and
`harness describe --binding ... --planes 364` ends `ok: true`. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
