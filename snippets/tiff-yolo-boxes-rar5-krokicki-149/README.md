# tiff-yolo-boxes-rar5-krokicki-149

Reads the members of a **RAR 5 archive** as one array, one member per z plane (`z` is kept for a single
member). The members of one array are either

- **images**: single-page TIFF, grey (`zyx`) or RGB with the samples kept as `c` (`zcyx`); or
- **YOLO box tables**: text, one row per box, `class_id x_center y_center width height`, the four numbers as
  fractions of the image width and height. Rasterised to `zyx`, `uint16`, on the grid of the TIFF with the same
  stem, which may be in a second RAR 5 archive.

Which of the two is decided by the first member's leading bytes (TIFF magic or not), never by its name. An
array that mixes images and tables raises. The painting of the tables and the params `boxes` and `classes` are
those of `tiff-yolo-boxes-stems`, which reads the same pair of formats from a zip or a directory; one thing
differs, see "Boxes past the edge".

It was written for `osf-5j276-b16bl6-cell-division-detection`: `images.rar` (1.31 GB, 1,793 TIFFs) and
`labels.rar` (1.6 MB, 1,800 tables).

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python:

- **Listing.** The url is the archive's plain url (no `::`: that is a zip member address, which `harness list`
  and `harness fetch` would expand through a zip directory). The members are listed from the copies of the
  file headers that RAR keeps at the end of a larger archive (the quick open record the main header points to:
  one range read, 123 kB for the 1.31 GB `images.rar`), and where there is none, or a header is not in it, by
  walking the archive from header to header (64 kB read at each header; a small archive such as `labels.rar`
  is read through once). Every header is checked against its CRC32.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the members of the planes it is asked for and nothing else (`access` is `plane`: a y/x region costs its
  member, 0.7 MB packed and about 0.3 s for a 1.9 MB image here). Stored members (method 0) and the RAR 5.0
  compression (methods 1 to 5: LZ77 with Huffman codes, with the delta, x86 and ARM filters undone) are read.
  **Every member unpacked is checked against the CRC32 in its header**, so a stream this reader gets wrong
  raises instead of returning wrong pixels.
- **Refused**, with an error that says which: a member packed *solid* (it can be unpacked only after every
  member before it; the first member of a solid archive is not solid and still reads), an encrypted member or
  encrypted headers, a volume of a multi-volume archive, a member without a CRC32 (archives made with BLAKE2
  checksums only), a link, the RAR 7 compression for dictionaries over 4 GiB (compression version 1), and RAR
  1.5 to 4 archives (another container and compression).
- Unpacked members are kept up to 64 MiB for the process, so the image a table takes its grid from and the
  plane the raw array reads from the same member are unpacked once.

What the real data exercised: compression method 3, not solid, on all 1,800 tables and all 1,793 images
(every one passed its CRC32), the delta filter (53,791 filter blocks in the two archives, all of that type),
the quick open listing (`images.rar`) and the walk (`labels.rar`). Stored members were tested on a hand-made
archive. No member of these archives uses the x86 or the ARM filter, so those two are written from the
format's description and have met no real data; the CRC32 check is what stands behind them.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`members`** (required): a glob over the full member names (`fnmatch`, case-sensitive, `*` also crosses
  `/`), or one member's full name. Bind the array without it, or with a guess, and the error lists the archive's
  member names (the first 30 and the count). The matching members are **sorted by stem** (the name without its
  last extension, then the extension), so `images/*.tif` and `labels/*.txt` over the same stems are in the same
  order.
- **`exclude`**: stems (member name without directories and last extension) left out of the array. Write them
  as strings: an unquoted `0000755` is a number in YAML and is refused. It is for the two things a glob cannot
  express: a table without an image, and an image whose shape or dtype is not the first member's, which is then
  bound as an array of its own (`members: images/0000755.tif`). Both are found from the errors: open lists the
  stems that do not pair, and `read` names a member that differs from the first. An array has one shape, and
  the snippet does not look through every image for another at open, because that would unpack them all (the
  binding's author does that once; `harness describe --binding` or a crop that meets the member shows it).
  For a table array, `exclude` leaves out both the table and the image of each stem, so give a label the stems
  its raw leaves out, and the reverse: the two arrays then hold the same planes. A stem that no chosen member
  has raises, so a misspelt one is not passed over.
- **Tables only** (`boxes` and `classes` are required for tables, and all four are refused for images):
  - `image_members`: the glob of the TIFF images the tables were drawn on, normally the `members` of the raw
    array the label pairs with. `images`: the plain url of the RAR 5 archive that holds them, when it is not
    the tables' own archive (normally the raw array's url).
  - The tables and the images (after `exclude`) must **pair one to one by stem**; otherwise open raises and
    lists the tables without an image and the images without a table. A table without an image has no grid to
    be painted on; an image without a table is not taken as an empty one, because nothing in the archive says
    it was annotated. Label plane k is the table of the k-th image by stem, so the label has the planes of a
    raw array bound with the same glob and `exclude`.
  - The grid of a table is read from the TIFF header of its image (the member is unpacked for it: RAR
    compresses the whole file, header included). Each plane's image is checked, and one whose grid is not the
    first's raises.
  - `classes`: the class names in class id order (a class map, `obj.names`, the data yaml). A row whose class
    id has no name raises.
  - `boxes: instance`: each box is filled with its 1-based row number among the table's boxes (blank lines are
    not counted). Ids restart in every table (plane). `boxes: semantic`: each box is filled with its class
    id + 1.
  - Background is 0; a table without rows is an all-background plane. Where boxes overlap the smaller one is
    on top (file order breaks ties). An edge is rounded to the nearest pixel boundary, and a box thinner than
    a pixel keeps the pixel its middle lies in.

## Boxes past the edge

`tiff-yolo-boxes-stems` refuses a box that is not inside the image. This dataset's tables hold 1,276 boxes
(of 93,938) that reach up to 15 pixels past the left, right, top or bottom edge: cells the frame cuts, boxed
at their full size. Here such a box is cut at the image edge and the part inside is painted. A row still
raises when it is not five fields, its class id is not a whole number with a name, a number is not finite, a
width or height is not positive, or no part of the box is inside the image.

## Limits

- One archive per array (one url); the images of a table array in one archive.
- Images: single-series, single-page `YX` or `YXS` TIFF, not palette. All members of an array must have the
  first member's shape and dtype. An RGBA TIFF reads as `zcyx` with c = R, G, B, A.
- `voxel_size_nm` is always `None`: TIFF resolution tags describe print size, and a YOLO table has none.
- Filled boxes are detection boxes, not outlines: an `instance` array of them is one id per box, and whether
  that may be published as instance segmentation is the binding's and the reviewer's call.
- The snippet cannot check the pairing of two arrays; the binding's `reasons` say why label and raw hold the
  same stems.
- Unpacking is pure Python: about 6 MB of unpacked bytes per second. A crop job reads a handful of planes;
  reading all 1,792 planes of this dataset once takes about 10 minutes of one core.
