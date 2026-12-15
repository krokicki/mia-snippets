# tiff-json-labels-points-zip-glob-i437

Reads a set of **single-page grey TIFF images**, one file per z plane, and, as its label form, the **JSON point
annotations written for them one file per image and kept in another folder**. Written for the full-size images
of Zenodo 21361695 (`Full_size_image_annotation/IMG/<name>.tiff` with
`Full_size_image_annotation/IMG_ANN/<name>.json`):

```json
{"img_name": "Tianle60min-1fm375-aqDMSO-DSC.json", "labels": [[85.0, 142.0], [202.0, 228.0], [67.0, 100.0]]}
```

`labels` is a list of pairs, one per particle centre, in pixels of the image. The label is a points table, not a
mask: it says where each particle's centre is, not which pixels the particle covers.

It differs from `tiff-json-cell-cores-zip-glob-krokicki-313` in the JSON layout (that snippet reads `scaling` and
`cell_cores`) and in the pairing (that one pairs a JSON file with the image beside it in the same folder), and
from `tiff-json-class-points-glob-i311` in the layout and the coordinates (class keys holding `{x, y}` fractions).

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no `images`

- **Array.** `zyx`; z is the file, also when there is only one. Values and dtype are the file's own.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file and both.
- **What is refused.** A TIFF with more than one page or series, or whose axes are not `YX` (RGB included).
- **Reading.** A region costs the strips that hold its rows: they are read and decoded, the rest of the page is
  not. A tiled page is decoded whole. A stored member or a plain file is read by range; a deflated member is
  staged whole with `io.fetch` first. `access` is `plane`.
- **Voxel size** is `None`: the TIFFs of Zenodo 21361695 carry a 72 dpi print resolution and nothing else.
- **`exclude`** leaves files out by name, see below.

## Label form: `urls: [<JSON files or globs>]`, `params.images` and `params.order`

- **Planes.** The images `params.images` names, in that order, each with the annotation file of the same file
  name without folders and extension (`.../IMG/a.tiff` and `.../IMG_ANN/a.json`; names may hold spaces, `%`
  and dots, only the last dot ends the name). Give `images` the urls of the image array exactly as its binding
  lists them, and plane k of the label is the annotation of plane k of that array. An image without an
  annotation file, or the reverse, raises at open and names up to three of each; so do two files of one name.
- **Array.** `zyx` `uint8`, each plane on the grid of its own TIFF, whose height and width are read from that
  TIFF's header (no pixel is decoded). All images must have the first one's height and width.
- **The file.** One JSON object with exactly the keys `img_name` (a string) and `labels` (a list of pairs of
  numbers; an empty list is an image without points). Anything else raises and says what the file holds.
- **`img_name` is read and not used.** In Zenodo 21361695 it names the JSON file itself in 60 files, the image
  in 18, and *another* image in 52, where the points nevertheless belong to the image of the file's own name
  (Tested on). Pairing is by file name only.
- **`"labels": null`** is an image that was not annotated. That is not an image without points, and a label
  plane cannot say it, so the file raises (at open when it is the first, else when its plane is read) and names
  the remedy: `exclude`.
- **Placement.** Rows run down and columns right from the top-left pixel, 0-based. A pair marks pixel
  `(floor(row), floor(column))`: pixel `(i, j)` covers rows `[i, i + 1)` and columns `[j, j + 1)`.
  `order: row-column` takes a pair as `[row, column]`, `column-row` as `[column, row]` (`[x, y]`).
- **Values.** The pixel holding a centre is 1, every other pixel 0 (bind as `semantic`: one class, id 1). 0 is
  "no centre here", not "background". Two centres in one pixel mark it once.
- **A point outside its image raises**, at open for the first file and when its plane is read for the others;
  the error names the file, the point, how many of the file's points are outside, and the extent of the file's
  values and the number of points outside under each order. `max_outside: n` lets up to n points of one file
  lie outside: they mark nothing, being on no pixel of the image. They are not moved onto the edge.

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows; nothing needs
`harness describe`.

- `images` (label): the `urls` of the raw the label pairs with, copied. It is what makes the array a label.
- `order` (label): bind without it and the error states what the first file offers:

  ```
  params.order must be one of ['row-column', 'column-row'], got 'None'. It says which value of a pair is the
  row (down from the top) and which the column (to the right): 'row-column' is [row, column] = [y, x],
  'column-row' is [column, row] = [x, y]. The first annotation file,
  .../IMG_ANN/10min--0am375_water_10%DMSO_DSC_DIPEAcap_new.json, has 28 pair(s) whose first values span
  95.3037..1183.86 and whose second values span 33.559..1787.26; its image is 1200 rows by 1920 columns (rows
  0..1199, columns 0..1919). Under each order - 'row-column' (rows 95.3037..1183.86, columns
  33.559..1787.26): 0 point(s) outside; 'column-row' (rows 33.559..1787.26, columns 95.3037..1183.86): 7
  point(s) outside
  ```

  On an image that is not square the order that keeps the points inside is the one. Do not take it from a
  README alone: that of Zenodo 21361695 says `[x, y]` and the files hold `[row, column]`. On square images the
  extents do not decide, and the pixels must (draw the points on a crop).
- `exclude` (both forms): the names the label form's `labels is null` error gives, one per run, e.g.
  `[Tianle10ng_0210, Tianle1ug_0208]`. Set the same list on the label and on the image array it pairs with;
  `images` stays as that array's urls. A name that no file of the array has raises and shows some that it has.
  The images left out can be bound as another raw without a label, by their urls.
- `max_outside` (label): leave it out, and raise it only to what the errors report (each says how many of its
  file's points are outside) when those are few stray points next to the image's edge. Many points outside is
  a wrong `order` or a wrong image, which this param must not hide.

## Known limits

- The label form reads every image's header to size its plane. For a deflated zip member that stages the whole
  member; in a binding that also binds the images as raw it is a cache hit.
- Only the first file is looked at when an array is opened. A file of another shape, a `null`, a file that is
  not such a JSON or a point outside is found when its plane is read, so a binding is sure only after every
  plane was read (as was done for Tested on).
- A file is parsed whole in memory. There is no disc around a point: one pixel per centre.
- `column-row`, `uint16`, tiled and single-strip TIFFs, stored zip members and an empty `labels` list were run
  on synthetic files over a local range server only; the real files are uint8 TIFFs of 300 LZW strips in
  deflated zip members, read with `row-column`. An HTTP directory glob was not run.

## Tested on

`zenodo-21361695-nanoparticle-counting-light-microscopy` (examples/): `Dataset.zip` on Zenodo, 130 TIFFs in
`Dataset/Full_size_image_annotation/IMG/` and 130 JSON files of the same names in `.../IMG_ANN/`, every member
deflated. The binding also carries the dataset's 508 patches and masks, read by `png-zip-grey-glob-krokicki-92`.
All 130 TIFF headers and JSON files were read, and every plane of the raw (127) and the label (127) through the
snippet.

- **Images.** All 130 are single-page `YX` uint8, 1200 x 1920, LZW with the horizontal predictor in 300 strips
  of 4 rows, 72 dpi; values 76..201 over the 127 bound with the label. A random box of each of the 127 planes,
  and every tenth plane whole, equal what tifffile decodes of the whole page.
- **Annotations.** All 130 are an object with the two keys. 127 hold 11 to 1,040 pairs of floats (23,959 points:
  whole numbers in the 57 files whose `img_name` ends in `.json`, fractions in the 70 whose `img_name` ends in
  `.tiff`), and 3 hold `"labels": null`.
- **`labels: null`: `Tianle10ng_0210`, `Tianle1ug_0208`, `Tianle1ug_0210`.** Looked at, all three images show
  particles like their neighbours (`Tianle1ug_0406` has 727 points), and they are the only three images for
  which the dataset has no `img_patch`/`img_mask` files (508 = 4 x 127). So they are unannotated; the binding
  excludes them from the label and its raw, and binds them as a third raw without a label.
- **Pairing by file name, not `img_name`.** In 52 files `img_name` is not the file's name: in 9 it names another
  image of the folder, in 43 an image that is not in the zip. The mean local contrast at a file's points (|3x3
  mean - 21x21 mean|, over the image's mean of it; particles are dark dots) on the image of the file's own name
  is 5.6 to 10.6 in these 52 files, as in the other 75 (3.8 to 11.1); on the image `img_name` names it is 0.8 to
  2.0 (the 9 files where that image exists), and on three other images of the set 0.7 to 1.8.
- **`order: row-column`.** The first value stays below 1200 but for 2 points and the second reaches 1921, in
  every one of the 127 files (none has all its second values below 1200). The same contrast is 0.6 to 1.5 with
  the values swapped, 0.5 to 1.4 with rows or columns mirrored and 0.8 to 1.3 with the points moved 40 px; the
  points as `[row, column]` have the highest value in all 127 files.
- **Floor, and the dataset's own masks.** `img_mask/<name>_<k>.png` is the dot mask of quarter k (k = 2 x lower
  half + right half) of image `<name>`. On 10 images (3,773 points, 3 of them with fractions) every point
  inside its image has its dot at `(floor(row), floor(column))`; rounding fits only 72 of the 277 points with
  fractions.
- **Points outside: 11 of 23,959, in 8 files, at most 3 in a file**, hence `max_outside: 3`. Rows -4, -2, -2, -1,
  -1 (five points), row 1200 and row 1288.3, columns 1920, 1920, 1921, 1921. The label planes hold 23,948
  marked pixels: every other point, each in a pixel of its own. The dataset's masks have no dot for 7 of the 11
  either. For the 3 with a value equal to the size (`[1200, 1227]`, `[628, 1920]`, `[103, 1920]`) they have a
  dot at the pair less one in both values (`(1199, 1226)`, `(627, 1919)`, `(102, 1919)`), and the masks of
  `Tianle40min-1fm375-aqDMSO-DSC`, whose point `[-4, 596]` is outside, hold one dot, at `(107, 0)`, that is no
  point's pixel. This snippet marks none of these four.
- **Harness.** `smoke` ok: raw `[508, 600, 960]`, `[127, 1200, 1920]`, `[3, 1200, 1920]`, labels
  `[508, 600, 960]`, `[127, 1200, 1920]`, no warnings. `crop --n 8` made 8 crops with no rejection, 4 of them from
  the full-size images (plane 112, `Yang30min-0am375-aqueous-DSC`, 14 points): their label PNGs hold 1, 0, 1
  and 0 marked pixels, the number of JSON points in each box. `verify` found nothing but `crop.json has no
  licence` on all 8, the patch crops included: the issue's Record block has no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
