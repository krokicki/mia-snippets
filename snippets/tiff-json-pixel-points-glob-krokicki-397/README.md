# tiff-json-pixel-points-glob-krokicki-397

Reads a set of **single-page grey TIFF images**, one file per z plane, and, as its label form, the **JSON point
lists written for them one file per image**: an object with a flat list of object centres in pixels, without
classes. Written for Zenodo 21361695 (`Full_size_image_annotation/IMG/<stem>.tiff` with
`Full_size_image_annotation/IMG_ANN/<stem>.json`):

```json
{"img_name": "Tianle60min-1fm375-aqDMSO-DSC.json", "labels": [[85.0, 142.0], [100.0, 118.0], ...]}
```

The label is a points table, not a mask: it says where each particle's centre is, not which pixels it covers.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order. File names with spaces, `%` and several dots are
read as they are.

## Image form: `urls: [<TIFFs or globs>]`, no `images`

- **Array.** `zyx`; z is the file, also when there is only one. Values and dtype are the file's own, nothing is
  rescaled.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or dtype
  differs from the first raises when it is read, naming the file.
- **What is refused.** A TIFF with more than one page or series, or whose axes are not `YX` (colour, stacks).
- **Access** is `plane`: a region costs its whole file. A stored member or a plain file is read by range; a
  deflated member is staged whole with `io.fetch`, once per dataset cache.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size (72 dpi in these files).

## Label form: `urls: [<JSON files or globs>]`, `params.images`

- **Planes.** The images `params.images` names, in that order, each with the annotation file of its stem (the
  name without folders and extension: `IMG/f.tiff` and `IMG_ANN/f.json`). Give `images` the urls of the image
  array exactly as its binding lists them, and plane k of the label is the annotation of plane k of that array.
  An image without an annotation file, an annotation file without an image, or two files of one stem raise at
  open.
- **`img_name` is not read.** The file's own name pairs it with its image. In Zenodo 21361695 `img_name` is the
  JSON's own name in 60 files, its TIFF's name in 18 and the name of another image in 52 (see Tested on).
- **Array.** `zyx` `uint16`, each plane on the grid of its own TIFF, whose height and width are read from that
  TIFF's header (no pixel is decoded). All images must have the first one's height and width.
- **Placement.** A pair is `[row, column]` in pixels of the image, row 0 at the top: a point marks pixel
  `(floor(row), floor(column))`, pixel `(i, j)` covering rows `[i, i + 1)` and columns `[j, j + 1)`. The order is
  fixed; it was settled on the files, against their image sizes and the deposit's own dot masks, not taken
  from the deposit's README, which calls the pairs `[x, y]` (see Tested on). A file whose pairs are `[x, y]` is not
  for this snippet.
- **Values.** The pixel holding a point is the point's id, its 1-based position in the file's `labels` list
  (bind as `instance`); every other pixel is 0, which is "no point here", not "background". Ids start again at 1
  in every plane. Two points in one pixel: the later in the file is kept. More than 65,535 points in a file raise.
- **A point in no pixel of its image** (a row or column below 0, or at or beyond the height or width) raises when
  its plane is read, with the file, the image's size and the points, unless `outside` says what becomes of it:
  `drop` leaves it out (its id then does not occur), `clip` moves it to the nearest pixel of the image.
- **`"labels": null`** raises when its plane is read (at open for the first file) and names the stem to give
  `skip`: the file holds no annotation of its image, which is not an empty list. `"labels": []` is a plane
  without points: an image looked at, with nothing to mark.
- **What is refused.** A document that is not an object with the key `labels`; a key other than `labels` and
  `img_name` (nothing is dropped unseen); an entry that is not a list of two finite numbers (`{x, y}` objects,
  three values, strings, NaN).
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc), for a consumer that needs more than one pixel per object. A pixel in reach of several points takes the
  nearest one's id. The files state no size, so a disc is a drawing aid, not the object's extent.

## Params and how each is chosen

None needs `harness describe`; the snippet's errors say what the files offer.

- `images` (label form, required there; it is what makes the array a label): the `urls` of the image array the
  label pairs with, copied from that array's binding.
- `skip` (both forms): stems of files to leave out. Chosen from the error a `"labels": null` file raises, which
  names its stem; give the same list to the label and to the image array it pairs with, so both leave out the
  same planes. A stem no file has raises and shows stems the files do have.
- `outside` (label form): `drop` or `clip`, chosen from the error a point outside its image raises, which lists
  the points. `drop` when a centre outside the image should mark nothing; `clip` when a click just past the edge
  should count on the edge. If most of a file's points are outside, the file is in another order or frame and
  neither value is right.
- `radius` (label form): 0 unless a consumer needs discs.

Only the first annotation file and the first image's header are read at open, so an error of a later file
(`null`, a point outside) comes when its plane is read: `harness crop`, not `harness smoke`, meets it. The
example binding carries the values for every file of Zenodo 21361695.

## Known limits

- The label form reads each plane's image header to size the plane. For a deflated zip member that stages the
  whole member; in a binding that also binds the images as raw it is a cache hit.
- Shape and dtype are checked against the first file when a plane is read, not at open, so a set of mixed
  shapes opens and fails at the first file that differs.
- Grey single-page TIFFs only. Pairs in `[x, y]` order, fractions of the image size, classes, polygons, boxes or
  any other JSON layout are not read (`tiff-json-class-points-glob-i311` reads class keys holding `{x, y}`
  fractions).
- A file is parsed whole in memory.
- Run on synthetic files over a local range server only, not on real data: `outside: clip`, `radius`, an empty
  `labels` list, stored zip members and plain URLs (read by range), uint16 images.

## Tested on

`zenodo-21361695-nanoparticle-counting-light-microscopy` (examples/): `Dataset.zip`
(`https://zenodo.org/records/21361695/files/Dataset.zip`, 246,974,381 bytes), all members deflated, so every
file is staged whole. Every file of `Full_size_image_annotation` was read, the 127 bound pairs through the
snippet.

- **Images.** All 130 TIFFs are one page, `YX`, 1200x1920, uint8, LZW. The 127 bound ones read through the
  snippet are equal to the same members decoded directly (`zyx` 127x1200x1920, values 76..201).
- **Annotations.** All 130 JSON files have the keys `img_name` and `labels`. In 127, `labels` is a list of
  two-float lists, 11 to 1,040 per file (median 99), 23,959 points in all; in 70 files the values are not whole
  numbers. In 3 (`Tianle10ng_0210`, `Tianle1ug_0208`, `Tianle1ug_0210`) `labels` is `null`. These are the three
  images the deposit has no patches and masks of, and other 1 ug samples hold hundreds of particles
  (`Tianle1ug_0406`: 727), so null is "not annotated": they are skipped on both arrays.
- **Outside.** 11 points in 8 files are in no pixel of their 1200x1920 image: rows -4, -2 (twice), -1 (twice) and
  1200, columns 1920 (twice) and 1921 (twice), and `[1288.26, 404.31]` in `10min-1fm21-0.150NPs.json`. The
  binding drops them, so the 127 label planes hold 23,948 marked pixels, each point in a pixel of its own; every
  plane equals the list painted independently.
- **Order and placement.** Over all files the first value ranges -4..1288.3 and the second 0.4..1921: the second
  cannot be a row of a 1200-row image. The deposit's own dot masks (`img_mask/<stem>_<k>.png`, patch k being the
  top-left, top-right, bottom-left and bottom-right quarter of the image for k = 0..3; the 508 patches of
  `img_patch` equal those quarters of the TIFFs pixel for pixel) have a dot at `(floor(first), floor(second))` of
  every one of the 23,948 points inside their image. Rounded instead of floored, 13,089 match; with the two
  values exchanged, 9. The masks hold 20 more dots than that (15 on the first row or column or beside an
  outside point, 5 in two images), which the JSON files do not have.
- **Frame, on the pixels.** The particles are dark. The images are on average 11.4 grey levels below their
  median at the points, against +0.2, +0.4, -0.6 and -1.7 with the points moved 15 px up, down, left and right,
  -0.3 with rows or columns mirrored, -0.3 with row and column exchanged and -0.2 over the whole images: no
  flip, transpose or offset.
- **Pairing by stem, not `img_name`.** 43 of the 52 other names `img_name` holds are of images that are not in
  the deposit. For the 9 that are, the images are 8.4 to 13.5 grey levels below their median at the points on
  the TIFF of the JSON's own stem, and between 1.1 below and 0.7 above on the TIFF `img_name` names. The masks
  agree: the dots of `img_mask/<stem>_<k>.png` are the points of `IMG_ANN/<stem>.json`.
- **The issue's files.** `Tianle60min-1fm375-aqDMSO-DSC.json` (plane 102: 131 points, ids 1..131, id 1 at pixel
  (85, 142)) and then `10min--0am375_water_10%DMSO_DSC_DIPEAcap_new.json` (plane 0, the first by name, whose
  `img_name` is `3min_1pm375_newsilaneAPTES_ACN_DSC_watercapture1_6NP.tiff`: 28 points with fractional values,
  ids 1..28).
- **Errors as the match agent meets them**, on the real files: without `skip`, `...IMG_ANN/Tianle10ng_0210.json:
  'labels' is null: ... add 'Tianle10ng_0210' to params.skip on both`; without `outside`,
  `...IMG_ANN/10min-1fm21-0.150NPs.json: 1 of its 159 points lie outside its image ... (1200 rows x 1920
  columns), read as [row, column]: labels[125] = [1288.26, 404.313]. Set params.outside to 'drop' ... or to
  'clip' ...`.
- **Harness.** `smoke` ok from an empty cache (1,921,199 bytes; shapes raw [508, 600, 960] and [127, 1200, 1920],
  labels the same; one warning: label 1 is uint16 where the record says uint8 or unknown). Smoke reads a patch of
  raw 0 and its label only, so `crop --n 8` was run as well: 8 crops, all from raw 1 and label 1 (planes 64 and
  89), 2 to 12 points each, no rejection, 3,931,971 bytes; in each the raw is far darker at the points than its
  median, and `preview` draws the points on the centres of the dark particles. `verify` reports one error per
  crop, `crop.json has no licence`: the record block of the issue, which the test used, carries no licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
