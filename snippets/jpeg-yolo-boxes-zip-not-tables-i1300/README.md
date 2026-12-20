# jpeg-yolo-boxes-zip-not-tables-i1300

A YOLO detection set in one zip, some of whose members are not what their names say. The array is the 8-bit JPEG
images, one per z plane, or (with `boxes`) the YOLO box tables that belong to them, rasterised on the grid of the
image with the same file name stem (`labels/train/a.txt` to `images/train/a.jpg`).

It was written for a Kaggle bundle (OI-PBC, 16,873 blood smear images) in which 1,415 of the `.txt` members are a
143-byte message, `429: This request was rate-limited due to too many requests from your network subnet. ...`,
saved where a table should be, and the same message stands for 1,426 `.jpg` members of the bundle's second copy.
The other snippets for YOLO sets raise on the first such member, so nobody saw how many there were.

## What open does

The one url names the zip (a plain URL; no `::member`). `open_array` reads the zip's directory, **every matched
table and the header of every matched image** (nothing is decoded), and checks all of it against the params. What
does not fit is reported in **one error** that lists every misfit with what the files hold and the number to set,
so one `harness smoke` tells a binding's author everything; `read` then has nothing left to refuse but a JPEG that
does not decode to what its header says.

Planes: the members `images` matches, sorted by member name as strings, less those that get no plane. Give the
raw and its labels the same `images`, `tables`, `not_tables`, `not_images`, `canvas` and `count`, and they hold
the same files in the same order.

| what open finds | rule | param |
| --- | --- | --- |
| a `tables` member that is not text, or text none of whose lines is a row of numbers | it and the image of its stem get no plane | `not_tables`: how many |
| an `images` member that does not start with the JPEG marker `FF D8 FF` | it and the table of its stem get no plane | `not_images`: how many |
| a row whose width or height is 0 | covers no pixel: left out, the other rows keep their row numbers | `zero_area_rows`: how many |
| a box with a width and a height that lies wholly outside its image | covers no pixel of it: left out, the other rows keep their row numbers | `outside_rows`: how many |
| a box that reaches past the edge of its image | clipped to the image | `overhang`: pixels the furthest reaches |
| images of several shapes | each image, and its boxes, at the top left of a plane of one shape, 0 beyond it | `canvas`: [Y, X] |

Each number defaults to 0 and must be exactly what the files hold: open raises on any other, so nothing is left
out or clipped unseen and a changed zip is noticed. The numbers are counts and not lists of names because there
can be thousands (a binding with 1,415 names three times over is not reviewable); the error gives how the members
start, how many lie in each folder and the first names.

What is never passed over, whatever the params: a member with at least one row of numbers that is not a YOLO box
table throughout (a line of other text, a row of more than five numbers, a negative size); a JPEG that is not
8-bit with one or three components; an image without a table or a table without an image; two tables or two
images of one stem; a set that mixes grey and colour JPEGs; an image with boxes whose Exif orientation turns it.

## The arrays

- **Images** (no `boxes`): `zcyx` uint8 with c = R, G, B for three-component JPEGs, `zyx` for grey ones.
- **Boxes** (`boxes: instance` or `semantic`): `zyx` uint16. `instance` fills each box with its 1-based row number
  in its table (ids restart in every plane; a row that is left out leaves its number unused), `semantic` with its
  class id + 1. 0 is background. Where boxes overlap the smaller one is on top (file order breaks ties). An empty
  table is an all-background plane.
- `access` is `plane`: a region costs its image, which is decoded whole; a label plane is painted from the rows
  read at open and costs nothing more. `voxel_size_nm` is None: neither a JPEG nor a table states one.

A row `class x_center y_center width height` gives fractions of the image's width and height. Its box covers
every pixel it touches: the edges `(centre -+ size / 2) * image size` are moved outwards to pixel boundaries. A
table's numbers are rounded to the most decimals any of them has (up to 12; numbers with an exponent or more
decimals are taken as exact), and an edge within that rounding of a pixel boundary, at most 0.005 px, is on the
boundary. For OI-PBC, written with six decimals, that is 0.0003 px, and every edge of every box is then a whole
pixel; without it 36,054 boxes would reach 1 px past their image.

## Params and how each is chosen

Leave out everything but `images` and `tables` (and `boxes` for a label) and run `harness smoke`: the error names
each of the others with its value. No param needs `harness describe`.

- `images`, `tables`: fnmatch patterns over member names (`*` also crosses `/`), from the layout in the record or
  from the error of an open without them, which lists the zip's folders as patterns with their file counts.
  Both are needed by every array: the raw must know which tables are no tables.
- `boxes`: `instance` or `semantic` for a label array; absent for the raw.
- `classes` (with `boxes`): class names in id order, from the record or the set's `data.yaml`. Missing or too
  short, the error lists every id the tables use with its row count.
- `not_tables`, `not_images`, `zero_area_rows`, `outside_rows`, `overhang`: the numbers the error states. Read
  what it lists before setting them: a `not_tables` that is most of a folder means the pattern is wrong or the
  download is broken, not that the planes should go.
- `canvas`: `[Y, X]` at least the tallest and the widest image; the error lists the shapes with their counts and
  the smallest canvas. Not needed when all images have one shape.
- `count`: the number of planes, from a complete listing less the members without a plane; the error says how the
  number comes about.

## Cost

Tables are small and lie together; images are read by their first 4 KB. `io` keeps a remote zip in 1 MiB blocks,
so open fetches every block that holds a table or the start of an image: where images are smaller than a block
that is the whole of the image folders (OI-PBC: 290.8 MB of the 554 MB zip, the other copy of the set not
touched; a smoke of one raw and two labels takes 23 s). The blocks are read ahead in long reads, never one that holds
nothing needed. A raw and its labels opened in one job share the blocks.

## Limits

- One zip, one image folder pattern, tables found by file name stem. A table is not looked for in another folder
  when the one of its stem is no table.
- No rule for an image without a table (other than an empty table), for a box narrower than its table's rounding
  on a pixel boundary (open raises and lists them), for polygons, or for mixed grey and colour sets
  (`jpeg-yolo-boxes-zip-grey-rgb-i520` reads those).
- A deflated member is read from its start, so an image costs its whole compressed size once.

## Tested on

`github-mohamad-abouali-oi-pbc-blood-cell-boxes` (`examples/`): 15,458 planes of 16,873 images; both label
arrays compared plane by plane with a separately written rasteriser, 648 image planes with a separate decode.
