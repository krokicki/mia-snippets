# csv-assetfile-boxes-jpeg-planes-i955

Reads the boxes of a **CSV table beside a zip of JPEG images** as a label stack: `zyx`, `uint16`, each row's box
filled on the z plane of the image that the row's `assetFile` names. The planes are the zip's JPEG members as
`jpeg-zip-glob` stacks them, so the label pairs with a raw array read by that snippet.

It was written for the *T. cruzi* smartphone microscopy dataset (Zenodo 15007339): `images.zip` holds 726
photographs `images/adaptaSpot_<date>_<time>_<ms>-<uuid>.jpg` (3096 x 4128, RGB), and `bboxes.csv`, a file of
its own beside the zip, has one row per parasite box:

```
assetFile,xmin,ymin,xmax,ymax,label_str
adaptaSpot_2021-04-12_14-58-11_867-6fcfdc5d-c887-4da1-a5cd-a379fa7406e7.jpg,2526,1823,2602,1913,Tripanosoma
adaptaSpot_2021-04-12_15-04-12_946-e2e9cbb4-01b5-46f8-87b8-18c28f4fa103.jpg,2081,1555,2154,1643,Tripanosoma
```

The snippets that draw table boxes on image planes did not fit: `jpeg-zip-csv-box-rows-krokicki-29` and
`csv-filename-boxes-plane-files-i891` read other headers (`NAME,x1,y1,x2,y2,class`; `filename`, with a TIFF or
PNG grid), and the rest have other containers or need image-size columns that this table lacks.

## What it reads

- **URLs.** Two plain urls: first the table, then the zip of images, which is the raw array's url. The images
  inside the zip are chosen by `params.glob`, as on the raw; a `::` in a url raises. The zip is opened as
  `jpeg-zip-glob` opens it (by range, or staged whole from a server without Range), so both snippets read the
  same cached blocks of it.
- **Planes.** The zip's members that `glob` matches (`fnmatch`, `*` also crosses `/`), folders left out, sorted
  by member name: the same expression as in `jpeg-zip-glob`, so with the raw's glob plane `z` of the label is
  plane `z` of the raw. Several images are `zyx`; one image alone is a `yx` plane, as the raw then has no z
  either.
- **Table.** UTF-8, comma-separated, with a header (a BOM and CRLF line ends are read; blank lines are
  skipped). The columns are found by their headers, in any order, other columns ignored; each of the six must
  be there once:
  - `assetFile`: the image the row is on, as the **whole file name** of a member, `.jpg` included, without its
    folder (`adaptaSpot_..._867-6fcfdc5d-....jpg` is the member `images/adaptaSpot_..._867-6fcfdc5d-....jpg`).
    A folder written before the name is dropped. The cell must be the file name of exactly one image: a row that
    names no image raises, since a dropped row could not be told from a row of another dataset, and a glob
    that matches two members of one file name raises too.
  - `xmin`, `ymin`, `xmax`, `ymax`: the edges of the box in pixels of that image, x across (columns) and y down
    (rows), from 0 at the top left.
  - `label_str`: the box's class.
- **Boxes.** A pixel belongs to a box when its centre lies inside: column `c` when `xmin <= c + 0.5 < xmax`,
  row `r` when `ymin <= r + 0.5 < ymax`. The table's edges are whole numbers, so a box is columns `xmin` to
  `xmax - 1` and rows `ymin` to `ymax - 1`, `xmax - xmin` wide and `ymax - ymin` high. A box that reaches over
  the edge of the plane keeps its part inside; one that lies wholly outside raises, because the table is then
  not of these images; one with `xmax <= xmin` or `ymax <= ymin` raises.
- **Values.** A box is filled with **its number among the boxes of its image**, from 1, in table order. The
  numbers restart on every plane: they tell the boxes of one image apart and mean nothing across images. A row
  that repeats an earlier row of its image (the same four edges) is that box again and takes its number; 9 of
  the 931 rows of `bboxes.csv` are such repeats, so the table has 922 boxes.
- **Classes.** A table whose `label_str` has one value (`Tripanosoma` here) is drawn whole. One with several
  values raises with the values and their row counts, and `params.label` then names the one class an array
  draws: a box's number says nothing of its class, so one array is one class.
- **Overlap.** Where boxes of one plane overlap, the smaller one is on top (of two of equal area, the later
  row). An image without rows (202 of the 726), and every pixel outside the boxes, is 0.
- **Grid.** The table states no image size. The planes' height and width are read from the frame header
  (SOF) of the **first image** the glob matches: the start of that member is read, the segments before the
  frame header (an Exif block with its thumbnail, tables) are stepped over by their lengths, and nothing is
  decoded. The frame's size is the size of the grid a JPEG decoder gives, which is what `jpeg-zip-glob` uses;
  an Exif orientation tag is not applied by either. A first member that is not a JPEG raises with its first
  bytes.
- **Array.** `uint16`, access `plane`: the boxes are in memory after open, so a whole plane costs no more than
  a part of it and the harness can look over a plane for its few boxes. `voxel_size_nm` is `None`: neither the
  table nor a JPEG states a pixel size.

## Choosing params

- `glob`: the raw array's `glob`, copied unchanged from its `jpeg-zip-glob` params (`images/*.jpg`). Without
  it, or with one that matches nothing, the error lists the zip's folders of JPEG members with their file
  counts. Anchor it at the image folder: this zip also holds macOS sidecars
  (`__MACOSX/images/._<name>.jpg`), which a bare `*.jpg` would match and which are not images.
- `label`: only for a table of several classes; the error of a binding without it lists them. Not set for this
  dataset.

Nothing has to be known about the files beforehand. What does not fit is said by the error that
`harness smoke` shows:

- a table without the six columns lists the table's columns, each with its first row's cell (the whole cell,
  so that a file name can be compared with the member names);
- rows that name a file outside the images are listed, with the first and the last member the glob matches;
- a first member that is not a JPEG is named with its first bytes (a sidecar matched by a wide glob).

## What open and read cost

- **Open:** the table (100 kB), the zip's directory (the end of the zip, which the raw's open reads too) and
  the start of the first image up to its frame header (the first 1 MiB block of a member that the raw's open
  decodes whole).
- **Read:** nothing. A region is painted from the boxes in memory; only the boxes that the region touches are
  drawn.

## Known limits

- The labels are **filled rectangles**, not outlines of the parasites: a box is drawn around a parasite and
  includes the cells and background beside it.
- The grid is the first image's. An image of another size is not noticed here; the raw's snippet refuses it
  when it reads it. Every box of the table is checked against the grid at open.
- The plane order is the raw's only while `glob` is the raw's and the raw is read by `jpeg-zip-glob` from the
  same one zip. The harness compares shapes, not names; the `assetFile` of each row ties it to a member, so a
  row cannot land on a plane of another file.
- One table and one zip per array; a zip nested in another zip, or images spread over several zips, are not
  taken.
- The header names are fixed (`assetFile`, `xmin`, `ymin`, `xmax`, `ymax`, `label_str`); a table that names
  them otherwise needs another snippet.
- A cell must be the whole file name. A name without its extension, or a prefix of a file name, matches
  nothing and raises.
- Whether a whole-number `xmax` is the last column of the box or the first one past it is not stated by the
  dataset. It is read as the edge (`xmax - xmin` wide); the other reading would add one pixel column and row
  to boxes that are 40 to 205 pixels across.

## Example

`examples/zenodo-15007339-t-cruzi-smartphone-microscopy.yaml`: the 726 photographs as the raw
(`jpeg-zip-glob`, `zcyx` 726 x 3 x 3096 x 4128 `uint8`) and the boxes of `bboxes.csv` as the label (`zyx`
726 x 3096 x 4128 `uint16`), 922 boxes on 524 planes, at most 13 on one.

What was checked, through the harness's `io` and loader:

- `harness smoke`: ok, raw `[726, 3, 3096, 4128]` and label `[726, 3096, 4128]`, 8,220,005 bytes fetched from
  an empty cache for the raw and the label together (the table, the end of the zip with its directory, and
  seven 1 MiB blocks of image data, which the raw decodes); the one warning is that the record gives no dtype for a table
  (`label 0: dtype uint16 is not the record's ['unknown']`).
- Pixels, on two images read through both snippets (the first in name order, with one box, and
  `adaptaSpot_2021-04-12_15-17-51_463-...`, plane 305, with 13): the label holds each box's number in exactly
  the row's rectangle, the planes' ids are 1 and 1 to 13, and in the three crops looked at the rectangles frame
  single stained parasites tightly (two of them C-shaped trypomastigotes). The raw's mean inside the 14
  boxes is 112 to 175 against 62 and 67 over the whole plane, most of which is the dark surround of the
  microscope's round field. Neither file has an Exif block, so there is no orientation to apply.
- The whole table, `bboxes.csv` as Zenodo serves it, on the zip's real member names (its listing: 726
  images, 2 sidecars under `__MACOSX/images/`), with stand-in images of which the first has the record's
  size: every one of the 931 rows names a member; on each of the 524 planes with rows the label equals an
  independent rasterisation and every box is visible; the other 202 planes are 0; the member order is the
  one `jpeg-zip-glob` holds. All edges are whole numbers, `xmin` 837 to 3401, `xmax` up to 3478, `ymin` 186
  to 2764, `ymax` up to 2873: no box reaches the edge of the plane. 7 pairs of boxes overlap.
- Variants and refusals over a local range server: stored and deflated members, a progressive frame header,
  a grey JPEG, an Exif block that holds a thumbnail JPEG with a frame header of its own, segments longer
  than one read, fill bytes and stray bytes between segments, a truncated JPEG and one without a frame
  header; a BOM with CRLF, columns in another order, fractional edges, a box over the edge, repeated rows,
  two classes with and without `label`; 200 random regions (single indices, negative indices, steps, empty
  ranges) against the same part of the whole array; one image as a `yx` plane beside `jpeg-zip-glob`'s
  `cyx`; and every error named above.
- Not run here: `harness crop`. Zenodo answered most requests of the session with 429 (the smoke took
  several minutes for its 8 MB), so the four test crops are left to the mia-data worker.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
