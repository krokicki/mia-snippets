# json-folder-roi-boxes-zip-i954

Reads the rectangles of the **ROI JSON files of a zip of image folders**, where each folder holds its TIFF
images and ONE JSON with the ROIs of all of them, and paints them on the images' grids: one image per z plane
(`zyx`, `uint16`, 0 where no rectangle is). It reads labels only. The images are read by another snippet
(`tiff-rgb-zip-sizes-glob-i412` in the example), and this one fetches no picture.

The file is the layout of the FASTMAL thick blood films (`FASTMAL_THICK_FILMS/<sample>/<sample>.json`):

```json
{"dataset_id": 465,
 "rois": [{"image_id": 66011, "image_name": "FieldPos000_EDOF_RGB.tiff",
           "roi": [{"height": 120.0, "shape": "rectangle", "shape_id": 13146, "type": "FASTMAL:WHITE_CELL",
                    "user_id": 55, "width": 118.0, "x": 834.0, "y": 76.0}, ...]},
          ...]}
```

It is not COCO (no `images[]`, `categories[]`, `annotations[]`), not LabelMe (`shapes[]` per image) and not one
JSON per image. A JSON of another form raises, naming what it is.

- **URLs.** The JSON members, as `<zip url>::<member or glob>` urls of one zip:
  `...::FASTMAL_THICK_FILMS/*/*.json` for all folders, or single members. A plain url raises: the planes come
  from the zip's directory. A member or glob that names nothing raises with the zip's folders and file counts.
- **Which image is which plane.** `image_name` is a file of the JSON's own folder. The planes are the TIFF
  members (`.tif`, `.tiff`, any case) directly in the folders of the JSON files, **in the order of their member
  names as strings**, taken from the zip's directory and not from the order of the JSON or of the directory. A
  reader that sorts the same members by name has the same planes, which is what a raw bound with the glob
  `<folder>/*/<images>.tiff` gets from `io.expand`. A TIFF that its folder's JSON does not list is a plane
  without rectangles. An `image_name` that is no TIFF of the folder raises, with the folder's TIFFs; so do an
  `image_name` that two entries have and two JSON files in one folder.
- **`size`** (needed): `[height, width]` of every image. The JSON states no image size and no image is opened,
  so this is y and x of the raw array the label pairs with. Left out, the error says how far the rectangles
  reach.
- **Rectangles.** `x`, `y` are the top left corner in pixels of the image, x to the right and y down, and
  `width`, `height` the extent (see *What the files hold* for why). The numbers are floats; a rectangle covers
  the pixels whose centres lie in it, rows `ceil(y - 0.5)` to `ceil(y + height - 0.5) - 1` and columns
  likewise, which for whole numbers is rows `y` to `y + height - 1`.
- **`types`** (needed): the ROI `type` texts that are painted, as the file writes them
  (`FASTMAL:PARASITE`, with a colon). ROIs of other types are neither painted nor numbered, and only their
  `type` is read. Left out, or naming a type that no ROI of the files has, the error lists the types with the
  number of ROIs of each.
- **`boxes`** (needed) says what a rectangle is filled with:
  - `instance`: its 1-based number among its image's rectangles of `types`, in `roi[]` order. Numbers restart
    in every plane.
  - `semantic`: the 1-based position of its type in `types`.
- **`overhang`** (default 0): the largest number of whole pixels by which a rectangle of `types` reaches past
  the grid, measured on the rows and columns it covers. Such a rectangle is cut to the grid. Open raises when
  the number found is another one, and says how many rectangles reach past the grid, how many by each number of
  pixels, which ones and the number to set. So no rectangle is cut unseen, and a `size` that is too small shows
  as a large overhang instead of passing.
- **Nothing is left out.** A painted ROI that is not `shape: rectangle` with four numbers, or that covers no
  pixel of the grid (no area, or wholly outside), raises.
- **Overlap.** Rectangles are painted largest first by `width * height`, so where two overlap the smaller one
  is on top, and of two equal ones the later one of `roi[]`.
- **Axes** `zyx`; z is a stack of independent images, not depth. **dtype** `uint16`. **Voxel size** `None`: the
  JSON states none.
- **Open** reads the zip's directory and the JSON members (`io.list`, `io.expand`, `io.fetch` of each JSON),
  and checks every entry and every painted rectangle. **Access** `plane`: a plane costs no bytes and `read`
  paints only the rows and columns it is asked for; it is `plane` so that the harness may take a plane whole
  and look for an annotation on it.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the files offer.

1. Bind the JSON glob with `size` (y and x of the raw array), `boxes: instance` and no `types`, and run
   `harness smoke`. The error lists the types:
   `... the ROIs of the 239 images of the 13 JSON files of <zip> have the types (with the number of ROIs)
   'FASTMAL:PARASITE' (2914), 'FASTMAL:WHITE_CELL' (2178), 'FASTMAL:IGNORE' (93), 'FASTMAL:BACKGROUND' (73),
   'FASTMAL:PARASITE_CROWD' (57), 'FASTMAL:WHITE_CELL_CROWD' (17)`.
2. Give `types`: one type for a label of one class of objects (`instance`), or several in the record's class
   order for class ids (`semantic`).
3. If rectangles cross the border of their image, the next error says so and names the number:
   `9 of the rectangles of the types ['FASTMAL:PARASITE'] reach past the 2160x2560 grid of params.size, the
   furthest by 3 pixels, and params.overhang says 0: set overhang: 3 if these are rectangles drawn across the
   border of their image ... Pixels past the grid (number of rectangles): 1 (5), 2 (3), 3 (1). The furthest:
   ROI 7 of 'FASTMAL_THICK_FILMS/398/FieldPos097_EDOF_RGB.tiff' (FASTMAL:PARASITE): x 780.5, y -3, width 23,
   height 28, ...`. A few pixels on a few rectangles is an overhang; many rectangles far outside mean that
   `size` is not the images' size. The number depends on `types`.
4. Pair the array with the raw array that holds the same images. The harness compares the shapes, so a raw
   glob that matches other files than the TIFFs of the JSON files' folders fails smoke on the number of planes.

## What the files hold

From `FASTMAL_THICK_FILMS.zip` (figshare file 22404945, 2,698,952,967 bytes), read through the harness's `io`:

- The directory has 266 entries: 14 folders, 239 `FieldPosNNN_EDOF_RGB.tiff` and 13 JSON files, one per sample
  folder (4 to 146 TIFFs a folder). It is not sorted (`465/FieldPos016` comes before `465/FieldPos015`).
- The 13 JSON files (9,709 to 1,298,176 bytes, 1,945,597 together, deflated) are objects with the keys
  `dataset_id` and `rois`. Every entry has `image_id`, `image_name` and `roi`. Together they list 239 images,
  each once, and these are exactly the 239 TIFFs: no TIFF is unlisted, and no image has an empty `roi`.
- 5,332 ROIs, all `shape: rectangle`, 81 at most in one image:

  | type | ROIs | reach past 2160x2560 (whole pixels) |
  | --- | --- | --- |
  | `FASTMAL:PARASITE` | 2,914 | 9, by 1 to 3 |
  | `FASTMAL:WHITE_CELL` | 2,178 | 40, by 1 to 10 |
  | `FASTMAL:IGNORE` | 93 | 2, by 3 and 7 |
  | `FASTMAL:BACKGROUND` | 73 | none |
  | `FASTMAL:PARASITE_CROWD` | 57 | none |
  | `FASTMAL:WHITE_CELL_CROWD` | 17 | none |

  Every ROI has `height`, `shape`, `shape_id`, `type`, `user_id`, `width`, `x`, `y`; the 74 crowd ROIs also have
  `crowd_range` (`""` or `"2"`), which is not read. 4,598 ROIs have a coordinate that is not a whole number.
- **`x`, `y` is the top left corner.** Read so, every rectangle has pixels on its image and 64 reach past it,
  by at most 10.1 pixels (top), 3.7 (left), 3.0 (right) and 7.5 (bottom): rectangles drawn by hand around cells
  at the border. Read as a centre, 350 would leave the image. Drawn over `465/FieldPos000_EDOF_RGB.tiff`, the
  white cell rectangles enclose the dark nuclei and the parasite rectangles the small dots.
- Whether a pixel's centre is at a whole number or at a half is not stated; 2,863 ROIs have `x` ending in .5
  with a whole width, which would fit either. The two readings differ by at most one pixel row or column.
- Parasite rectangles are 18 to 143 pixels wide (median 41), white cell rectangles 17 to 260 (median 126);
  `BACKGROUND` and `IGNORE` rectangles are regions, up to the whole image. One white cell ROI is 17x1 pixels
  (`352/FieldPos006`), a stray stroke; it is painted as written.
- 190 of the 239 planes have a parasite rectangle and 236 a white cell rectangle; the rectangles cover 0.41%
  and 2.72% of the pixels. No rectangle of one type is wholly covered by smaller ones.

## Known limits

- **The labels are boxes, not masks.** A plane says where a rectangle was drawn, not where a cell's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- A pixel under two rectangles has the value of the smaller one; with `semantic`, touching rectangles of one
  type are one region.
- `size` is trusted: no image is opened. A wrong size shows only as an overhang (too small) or not at all (too
  large; the raw array's shape then differs and smoke fails).
- The planes are the `.tif`/`.tiff` members directly in the JSON files' folders. Images of another format,
  images in subfolders, a JSON outside a zip and JSON files of several zips are not read.
- Only `shape: rectangle` is painted; another shape among the chosen types raises. There is no param to drop
  a rectangle.
- Planes are ordered by member name as strings. A raw reader that orders its files another way does not have
  the same planes.
- Values are `uint16`: at most 65,535 rectangles an image.
- The zip is read by range requests; a server without Range is not served.
- Stored members, a JSON at the zip's top level, unlisted TIFFs, images without ROIs, equal rectangles, other
  shapes and every error but those quoted above were exercised on synthetic zips only.

## Example

`examples/figshare-12173568-fastmal-thick-blood-films.yaml`: the 239 fields as one raw array
(`tiff-rgb-zip-sizes-glob-i412`, `[239, 3, 2160, 2560]`) and two labels from this snippet, both from the glob
`FASTMAL_THICK_FILMS/*/*.json`, `boxes: instance`, `size: [2160, 2560]`:

| label | types | overhang | values |
| --- | --- | --- | --- |
| `manual_gt-parasite-instance` | `[FASTMAL:PARASITE]` | 3 | 0 to 65 |
| `manual_gt-white_cell-instance` | `[FASTMAL:WHITE_CELL]` | 10 | 0 to 34 |

What was tested:

- `harness smoke` of the example binding from ndownloader.figshare.com, in an empty workspace: `ok: true`, raw
  shape `[239, 3, 2160, 2560]`, label shapes `[239, 2160, 2560]` twice, no error, 12,194,321 bytes fetched in
  18 seconds. This snippet's arrays cost 1,098,694 bytes, the zip's directory and the 13 JSON members. The two
  warnings are `label 0` and `label 1: dtype uint16 is not the record's ['unknown']`: the record states no
  dtype for the boxes.
- All 239 planes of four arrays (parasite and white cell as in the example, all six types with `semantic` and
  with `instance`) read through the snippet and compared with a painting written another way (each pixel takes
  the value of the smallest rectangle whose extent holds its centre, the later one among equals; planes matched
  to the sorted members of the raw's glob): no difference. A 256x256 region of every plane and a stepped,
  reversed region of a z range equal the same part of the whole planes, and `read` fetched no byte.
- `harness crop --n 8` and `harness preview` on the example binding: 8 crops of planes 11 (folder 352) and 206
  (folder 398), none rejected; the outlines in the overlays run around the white cells and the parasites, so
  the planes pair with the raw's in the first folder and in the ninth. `harness verify` of those crops reports
  one error for each, `crop.json has no licence`: the record block of the issue has no `license` entry. It
  reports nothing else.
- The errors on the real zip: no `types` and `FASTMAL_PARASITE` (the list quoted above), no `size` (`the
  rectangles ... reach down to y + height = 2167.48 and right to x + width = 2563`), no `overhang` for each
  label (quoted above; 40 white cell rectangles, furthest 10), `size: [2160, 2500]` (33 parasite rectangles
  cover no pixel of that grid), no `boxes`, a glob that matches nothing (the zip's folders with their file
  counts), the zip's url without a member. `465/465.json` alone opens as `(17, 2160, 2560)`.
- 18 tests on synthetic zips over the harness's range server cover the rest: the order of the planes against
  the order of the directory and of the JSON, unlisted and empty images, overlapping and equal rectangles,
  rounding of fractional corners, cutting at each border, regions with steps, negative steps, single indices
  and empty ranges against numpy, and every error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
