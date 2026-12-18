# jpeg-zip-stack-csv-boxes-i992

Reads **the boxes that a CSV table inside a zip gives for the JPEG images beside it, where one row is the box of a
whole stack of images**. It is a label reader only: the images themselves are read by `jpeg-zip-glob`, and this
snippet gives the label array that pairs with that raw, with the same planes in the same order.

It was written for the multi-focus white blood cell dataset (figshare 26781052). Its zip holds 25,773 cells, each
as ten focal planes `<img_num>_<plane>.jpg` (plane 0 to 9, 200x200 RGB), and one `labels.csv` with a row per
cell, not per file:

```
img_num,rel_x,rel_y,cell_roi_w,cell_roi_h,label
0,43,55,114,90,metamyelocyte
1,57,52,87,96,myelocyte
```

No reader took this: `jpeg-zip-inner-csv-boxes-krokicki-93` reads a table inside the zip, but one that names a
file per row with two corners (`img,celltype,xmin,xmax,ymin,ymax`), and `jpeg-zip-csv-box-rows-krokicki-29` takes
the table as a second url with the header `NAME,x1,y1,x2,y2,class`. Here a row names ten files by their common
number and gives its box as an origin and a size.

## What it reads

- **URL.** Exactly one, plain (no `::`): the zip that holds the images and the table. It is read by range
  (`io.open`), or staged whole (`io.fetch`) where the server takes no ranges, as `jpeg-zip-glob` reads it.
- **`glob`** is the glob of the `jpeg-zip-glob` raw array, unchanged: an `fnmatch` pattern over the zip's member
  names (`*` also crosses `/`). The planes are the matching members sorted by member name as strings, which is
  the rule of `jpeg-zip-glob` (`0_0.jpg` … `0_9.jpg`, then `10000_0.jpg`, not `1_0.jpg`), so plane k of the label
  is the box of plane k of the raw. Like `jpeg-zip-glob`, the array is `zyx`, and `yx` when the glob matches one
  member.
- **Images.** A matched member is named `<img_num>_<plane>.<ext>`: the part of the file name before the last
  underscore is the stack's number, compared with the table's `img_num` as written, and the part after it is
  the focal plane, in digits. A member named otherwise raises at open, naming it. Every matched member must lie
  **in the folder of the table**: a row names its images by number alone, and the zip has a second folder
  (`validation/`) with the same numbers and a table of its own, so the images of another folder would silently
  take the wrong boxes. Such a glob raises and names the members. The first image is decoded at open for its
  height and width, which are every plane's; no other image is read.
- **`table`** is the member name of the CSV. UTF-8 (a BOM is dropped), comma-separated, parsed with Python's
  `csv`. The header must name `img_num`, `rel_x`, `rel_y`, `cell_roi_w`, `cell_roi_h`, `label`, each once, in any
  order; other columns are ignored, cells are stripped of spaces and blank lines passed over. A table with
  another header raises and shows it. One row is one box, for **every image of its `img_num`**:
  - `rel_x`, `rel_y` are the column and the row of the box's **top left corner** and `cell_roi_w`, `cell_roi_h`
    its width and height, in pixels of the image, 0 at the top left. The box covers columns `rel_x` to
    `rel_x + cell_roi_w - 1` and rows `rel_y` to `rel_y + cell_roi_h - 1`. See *How the corner was settled*.
  - The four numbers are whole numbers (`43`, also `43.0`). A fraction, a cell that is no number, or a width or
    height below 1 raises with the line: the table counts pixels, and this snippet does not decide which
    pixels a fractional box covers.
  - **A box that reaches over the edge of the image is cut there.** 26 of the example's 25,773 rows do (a cell or
    a smudge larger than the 200x200 crop, e.g. `5292,-30,-17,261,234,artifact`, which fills its whole plane). A
    box with no pixel on the image raises with its line: it is not a box of these images.
  - An image whose number has no row is an **all-background plane**. A row whose number has no matched image is
    passed over (a glob may choose some of the stacks), but it is still checked like every other row. When no
    matched image has a row at all, open raises and shows how the images and the table are numbered.
  - An `img_num` may have several rows (the example has one each): all its boxes are painted on each of its
    planes, the largest first, so that a box inside another stays visible, and of two equal ones the later row
    on top.
- **The array** is `uint16`, 0 for background, `access: plane`. `open_array` reads the zip's directory, the table
  and the first image; **`read` fetches nothing**: a plane is painted from the table, and only the region asked
  for is returned. `voxel_size_nm` is `None` (neither the table nor the JPEGs state one).

## Params, and how each is chosen

No param needs `harness describe`: each one missing or wrong raises an error that lists what the zip offers.

| param | chosen from |
|---|---|
| `glob` | the glob of the raw array this label pairs with (`jpeg-zip-glob`), copied. Missing, or matching nothing, the error lists the zip's folders that hold `.jpg`/`.jpeg` members with their file counts (`__MACOSX/` and `._*` files left out). |
| `table` | the CSV in the folder of those images; the record's layout names it. Missing or not a member, the error lists the zip's `.csv` members; one with another header raises and shows its header. |
| `boxes` | `semantic`: a box is filled with the 1-based position of its `label` in `classes`. `instance`: with its 1-based number among the rows of its `img_num` in table order, which is 1 wherever a stack has one row, and restarts in every plane. Missing, the error lists the table's `label` values with their row counts. |
| `classes` | with `semantic` only, required then: the table's `label` values in id order, from the record's classes. Missing, or lacking a value the table uses, the error lists the table's values with their row counts. A listed value without rows is allowed. |

## How the corner was settled

The record does not say whether `rel_x`, `rel_y` is the box's top left corner or its centre. The deposit's own
numbers and pictures decide it:

- Read as the top left corner, the centre of the box (`rel_x + cell_roi_w / 2`, `rel_y + cell_roi_h / 2`) is the
  centre of the 200x200 image, (100, 100) within half a pixel, in 23,090 of the 25,773 rows of `labels.csv`
  (8,343 of 9,184 in `validation/labels.csv`): the crops were cut around the cell's box. Read as the centre, the
  same numbers put 15,418 of the boxes partly outside their image.
- Of the 26 boxes that reach over the edge, 25 are centred in the same way: boxes larger than the crop that was
  cut around them. So the overhang is cut, not an error.
- Drawn as top left corner plus size, the boxes lie on the stained cells, also the 2,683 that are off centre
  (e.g. `15501`: 146, 9, 51, 66 on a cell at the top right; `10647`: 3, 113, 81, 81 on one at the lower left).

The paper (PMC11464576) and the baseline code (github.com/seongjinpark34/multi-focus-wbc-dataset) were not
read: the job that wrote this snippet is granted the data's hosts only, and its proxy refused `github.com`,
`raw.githubusercontent.com` and `pmc.ncbi.nlm.nih.gov`. The reading rests on the three points above.

## Example

`examples/figshare-26781052-multifocus-wbc-18-class.yaml`: the raw by `jpeg-zip-glob`
(`multi-focus-wbc-dataset/[0-9]*_[0-9].jpg`, 257,730 planes, zcyx 257730x3x200x200 uint8) and the label by this
snippet with the same glob, `multi-focus-wbc-dataset/labels.csv`, `boxes: semantic` and the record's 18 classes
(zyx 257730x200x200 uint16).

Tested on the real zip (2.33 GB, 441,436 members, a directory of 52.6 MB):

- `harness smoke`: ok, raw `[257730, 3, 200, 200]`, label `[257730, 200, 200]`, 55.5 MB fetched (the zip's
  directory, the table and the first image). Its one warning, `label 0: dtype uint16 is not the record's
  ['unknown']`, is the record giving no dtype for a CSV.
- 3,057 label planes (3,000 drawn at random, the first and last, and two planes of each of the 26 overhanging
  boxes) equal an independent reading of `labels.csv` with the member names of the raw array's own plane list;
  reading them fetched 0 bytes.
- `harness crop --n 4`, `harness verify` and `harness preview`: 4 crops, the boxes on the cells in the overlays.
  `verify` passes all 4 with a record that states a licence; with the issue's record block, which has none, its
  only finding is `crop.json has no licence`.
- `validation/` (91,840 images, 9,184 rows, six other class names) opens the same way with its own glob and
  table (`boxes: instance` smoke: ok, `[91840, 200, 200]`); the training table bound to the validation images
  raises the folder error.

## Limits

- One zip, one table, one folder: the images and their table lie in the same folder of the same zip. A table
  beside the zip, or in another folder than its images, is another snippet's.
- A box is a rectangle around a cell, not its outline; every pixel of it gets the id. The table has one class
  per stack, so the ten focal planes of a cell carry the same plane.
- The plane size is the first image's. This snippet decodes no other image, so an image of another size is
  found by the raw array's reader (`jpeg-zip-glob` raises on it at read), not here.
- Opening costs the zip's directory (52.6 MB here) and the table for each array that reads the zip.
- `instance` ids restart in every plane and are 1 where a stack has one row; they do not number the cells of
  the dataset.
