# jpeg-yolo-boxes-zip-light-open-i1703

A YOLO detection set in one zip on a host that counts requests. The array is the 8-bit JPEG images, one per z
plane, or (with `boxes`) the YOLO box tables that belong to them, painted on the grid of the image with the same
file name stem (`group0/labels/a.txt` to `group0/images/a.jpg`). It reads what
`jpeg-yolo-boxes-zip-not-tables-i1300` reads of a set whose images all have one shape, the same planes and the
same boxes, but its open does not touch the images.

It was written for a Kaggle bundle (AI4NTD Kato-Katz, 8,695 fields of view in a 1.34 GB zip). Kaggle's download
endpoint limits requests by count and answers the ones past the limit with 404, for minutes. A reader that looks
at the header of every image at open asks for every block of the zip in one burst and is cut off two thirds of
the way through; the readers with a lighter open have no rule for a row of zero height, of which this set has
one.

## What open does

The one url names the zip (a plain URL; no `::member`). `open_array` reads

1. the zip's directory (the end of the file);
2. **every matched table**. They are small and lie together, so the blocks of the zip that hold them are read
   in a few long reads, one per run of adjacent blocks, and no block that holds no table is asked for;
3. **one image, the first** in name order, as one zip member. Its header gives the shape (Y, X) and the number of
   components of every plane.

No other image is touched. For the Kaggle set that is 9.3 MB of 1.34 GB in 10 requests to the host (for the
zip's size, its directory, the tables of the five folders and the image), whatever the number of arrays a job
opens: a raw and its labels share what the job holds.

Every row of every table is checked at open against that one shape and the params. What does not fit is reported
in **one error** that lists each misfit with what the files hold and the number to set:

| what open finds | rule | param |
| --- | --- | --- |
| a row whose width or height is 0 | covers no pixel: left out, the other rows keep their row numbers | `zero_area_rows`: how many |
| a box with a width and a height that lies wholly outside the image | covers no pixel of it: left out, the other rows keep their row numbers | `outside_rows`: how many |
| a box that reaches past the edge of the image | clipped to the image | `overhang`: pixels the furthest reaches |

Each number defaults to 0 and must be exactly what the files hold: open raises on any other, so nothing is left
out or clipped unseen and a changed zip is noticed.

What is never passed over: a table member that is not a YOLO box table (not text, a line of other text, a row of
more than five numbers, a negative size); an image without a table or a table without an image; two tables or
two images of one stem.

## What a read does

- **An image plane** is one request: the image's zip member, of the member's size (60 to 256 KB in the Kaggle
  set), through `io.fetch`, which inflates it, checks its CRC and keeps it in the dataset cache, so a plane read
  twice is fetched once. Its header is then checked against the first image's. An image of another shape or
  number of components raises there and names both; so does a member that is not an 8-bit JPEG of one or three
  components, and an image with boxes whose Exif orientation turns it. The image is decoded whole (`access` is
  `plane`).
- **A box plane** is painted from the rows read at open on the shape of the first image. It fetches nothing, so
  a search for planes with annotation costs no request. It does not look at its own image: that an image has
  the shape its boxes were painted on is checked when the image plane is read, which a crop always does.

## The arrays

- **Images** (no `boxes`): `zcyx` uint8 with c = R, G, B for three-component JPEGs, `zyx` for grey ones. The planes
  are the members `images` matches, sorted by member name as strings.
- **Boxes** (`boxes: instance` or `semantic`): `zyx` uint16, the same planes. `instance` fills each box with its
  1-based row number in its table (ids restart in every plane; a row that is left out leaves its number unused),
  `semantic` with its class id + 1. 0 is background. Where boxes overlap the smaller one is on top (file order
  breaks ties). An empty table is an all-background plane.
- `voxel_size_nm` is None: neither a JPEG nor a table states one.

A row `class x_center y_center width height` gives fractions of the image's width and height. Its box covers
every pixel it touches: the edges `(centre -+ size / 2) * image size` are moved outwards to pixel boundaries. A
table's numbers are rounded to the most decimals any of them has (up to 12; numbers with an exponent or more
decimals are taken as exact), and an edge within that rounding of a pixel boundary, at most 0.005 px, is on the
boundary.

## Params and how each is chosen

Leave out everything but `images` and `tables` (and `boxes` for a label) and run `harness smoke`: the error names
each of the others with its value. No param needs `harness describe`.

- `images`, `tables`: fnmatch patterns over member names (`*` also crosses `/`), from the layout in the record or
  from the error of an open without them, which lists the zip's folders as patterns with their file counts.
  Both are given to every array, the raw too: its planes are the images that have a table.
- `boxes`: `instance` or `semantic` for a label array; absent for the raw.
- `classes` (with `boxes`): class names in id order, from the record or the set's `data.yaml`. Missing or too
  short, the error lists every id the tables use with its row count.
- `zero_area_rows`, `outside_rows`, `overhang` (with `boxes`): the numbers the error states, with the rows they
  count.
- `count`: the number of planes, from a complete listing; open raises on another number.

There is no param for the shape: it is the first image's, which the opened array's shape shows (`harness smoke`
reports it) and every error about the boxes states.

## Limits

- Every image must have the shape and the number of components of the first one. Open cannot know that they do;
  the read of an image plane that does not raises. For a set whose images differ in shape, or one with members
  that are not what their names say, use `jpeg-yolo-boxes-zip-not-tables-i1300` (`canvas`, `not_tables`,
  `not_images`), which reads every header at open and so needs a host that serves the whole zip in one burst.
- A box plane is painted without its image being looked at (see above); read by itself (`harness describe
  --binding`) it trusts the first image's shape.
- One zip, one image pattern, tables found by file name stem. No rule for an image without a table (other than
  an empty table), for a box narrower than its table's rounding on a pixel boundary (open raises and lists
  them), for polygons, or for a set that mixes grey and colour JPEGs.
- The tables are read through the blocks `io` keeps for a job (1 MiB each), so each job reads them again: 9 MB
  for the Kaggle set. A job without network needs the whole zip in the dataset cache; the images it reads are
  then taken from that file.
- The host's limit still counts a request per image plane. A job that reads more planes in a burst than the host
  allows is refused by it; this snippet makes an open cheap and a read one request, it does not pace reads.

## Tested on

`kaggle-peterkward-ai4ntd-kato-katz-helminth-eggs` (`examples/`): 8,695 planes of 720 x 1280. Both label arrays
compared plane by plane, all 8,695, with a separately written rasteriser (43,919 rows: 43,918 painted, one of
zero height left out, 1,157 clipped); image planes compared with a separate read and decode of the same member.
