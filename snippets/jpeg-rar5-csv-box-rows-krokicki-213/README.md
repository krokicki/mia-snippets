# jpeg-rar5-csv-box-rows-krokicki-213

Reads the JPEG images inside a **RAR 5 archive** as one array, one image per z plane, and the boxes that the
**CSV tables in the same archive** give for those images, filled on the same planes.

- **Images** (`glob` alone): every member the glob matches is one z plane, sorted by member name. RGB JPEGs read
  as `zcyx` with R, G, B as `c`, grey ones as `zyx`; dtype as decoded (`uint8`).
- **Boxes** (`glob` and `tables`): `zyx`, `uint16`, the planes of the image array bound with the same `glob`.
  A table has one row per box under the header

  ```
  Class,x,y,w,h,file,resolution_x,resolution_y
  1.Thymbra,1570,204,178,159,Lam.T.capX400wF(1029)(0)A.JPG,3072,2304
  ```

  `file` is the file name of a JPEG, `x`, `y` the column and row of the box's **top left corner** in that
  image's pixels (from 0), `w`, `h` its width and height in pixels, `resolution_x`, `resolution_y` the image's
  width and height. A box covers columns `x` to `x + w - 1` and rows `y` to `y + h - 1`.

It was written for `zenodo-4756361-cretan-pollen-cpd1` (Cretan Pollen Dataset v1): `Raw Data.rar`, 154.6 MB,
with 156 JPEGs of 2304 x 3072 in `Raw Data/Images/<n>.<Taxon>/` and 20 tables
`Raw Data/Annotations/<n>.<Taxon>/labels.csv` holding 4,424 boxes of single pollen grains.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`glob`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*` also
  crosses `/`), e.g. `Raw Data/Images/*/*.JPG`. Bind the array without it, or with a guess that matches
  nothing, and the error lists the archive's folders with the kind and number of their files, as patterns to
  copy: `'Raw Data/Images/*/*.JPG' (156 files in 20 folders, the first 'Raw Data/Images/1.Thymbra'),
  'Raw Data/Annotations/*/*.csv' (20 files in 20 folders, ...)`. The url is the archive's plain url, never
  `<url>::<member>` (a zip member address, which the harness expands through a zip directory).
- **`tables`** (box arrays, and what makes an array one): a pattern, as `glob`, over the member names of the
  CSV tables, e.g. `Raw Data/Annotations/*/labels.csv`. The rows of all matching tables are read at open, the
  tables in member name order. Give the box array the `glob` of the image array it pairs with.
- **`boxes`** (required with `tables`): `instance` fills each box with its 1-based number among the rows of its
  image, in table order; ids restart in every plane. `semantic` fills it with the id of the row's `Class`.
- **`classes`** (required with `boxes: semantic`): every value of the `Class` column in class id order (id =
  position, from 1), as strings. Bind without it and the error lists the tables' values with their row counts;
  a value the tables use that is not listed raises the same way. A listed value without rows is allowed.

## How rows, images and planes go together

- A row belongs to the image, among those `glob` matches, whose file name is the row's `file`. Where several
  images have that file name (the same name in two folders), it is the one in a folder named as the table's
  folder (`Annotations/5.Myrtus/labels.csv` -> `Images/5.Myrtus/`); if that does not single one out, open
  raises. (In the dataset this was written for no file name repeats.)
- Open raises, listing them, when rows name files that are not among the images, and when images have no row.
  A table has one row per box, so nothing in it says that an image without rows was annotated: such an image
  is not read as an empty plane. Narrow `glob` to the images of the tables.
- All images of an array have one size, the first image's (it is decoded at open). An image that decodes to
  another shape or dtype raises at `read`, naming the member; a row whose `resolution_x`, `resolution_y` is
  not that size raises at open. Bind images of another size as an array of their own. A box plane is painted
  from the rows alone and does not unpack its image.
- Background is 0. Where boxes overlap the smaller one is on top (of two with the same area, the later row).
- A box may reach past the image's edge (an object the frame cuts): the part on the image is filled. A row
  raises, with its table and line, when a number is not a whole number, `w` or `h` is not positive, the box has
  no part on the image, or it has no `Class` or `file`. Columns other than the eight are ignored.

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python (the reader of `tiff-yolo-boxes-rar5-krokicki-149`, copied: snippets
share no code):

- **Listing.** The members are listed from the copies of the file headers that RAR keeps at the end of an
  archive (the quick open record the main header points to; `Raw Data.rar` has one, so its 176 members are
  listed from reads at the archive's two ends), and where there is none, or a header is not in it, by walking
  the archive from header to header. Every header is checked against its CRC32.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the members of the planes it is asked for and nothing else (`access` is `plane`: a y/x region costs its
  member, about 1 MB packed and 0.2 s to unpack plus the JPEG decode here). Stored members (method 0) and the
  RAR 5.0 compression (methods 1 to 5: LZ77 with Huffman codes, with the delta, x86 and ARM filters undone)
  are read. **Every member unpacked is checked against the CRC32 in its header**, so a stream this reader gets
  wrong raises instead of returning wrong pixels.
- **Refused**, with an error that says which: a member packed *solid*, an encrypted member or encrypted
  headers, a volume of a multi-volume archive, a member without a CRC32 (archives made with BLAKE2 checksums
  only), a link, the RAR 7 compression for dictionaries over 4 GiB, and RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.
- Unpacked members are kept up to 64 MiB for the process.

## What was tested

- On `Raw Data.rar` (all members method 3, not solid; one delta filter block in the archive): all 176 members
  unpack and pass their CRC32; all 156 image planes equal the JPEGs decoded directly, and all 156 planes of
  both box arrays (`instance`, and `semantic` with the 20 taxa) equal a second, independent painting of the
  4,424 rows. `harness smoke` on the example binding fetches 1.5 MB.
- The corner convention was checked on the pixels (boxes drawn on three images frame the stained grains) and
  on the numbers (`y + h` equals the image height 2304 in 12 rows, `y` is 0 in one, no box passes an edge).
- On hand-made archives of stored members: grey JPEGs, boxes past the edge, the same file name in two folders,
  an image of another size, a server without ranges, and every error above.
- The x86 and ARM filters have met no real data here either; the CRC32 check is what stands behind them.

## Limits

- One archive per array (one url); the tables are in the archive of their images.
- `voxel_size_nm` is always `None`: neither a table nor a JPEG gives a pixel size (JFIF density is a print
  size).
- Filled boxes are detection boxes, not outlines: an `instance` array of them is one id per box, and whether
  that may be published as instance segmentation is the binding's and the reviewer's call.
- The snippet cannot check that two arrays were bound with the same `glob`; the binding's `reasons` say so.
- Grey and three-sample JPEGs only (a CMYK JPEG raises).
- Unpacking is pure Python, about 5.5 MB of unpacked bytes per second: a crop job reads a handful of planes;
  reading all 156 planes of this dataset once takes about 30 s of one core.
- The fields of this dataset are circular, with black outside the circle. The snippet returns the JPEG as it
  is, so a crop drawn from a corner of a plane is black (JPEG noise) and holds no box.
