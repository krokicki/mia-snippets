# jpeg-voc-boxes-rar5-i1144

Reads the JPEG images inside a **RAR 5 archive** as one array, one image per z plane, and the boxes that the
**Pascal VOC XMLs in the same archive** give for those images, filled on the same planes.

- **Images** (no `boxes`): RGB JPEGs read as `zcyx` with R, G, B as `c`, grey ones as `zyx`; `uint8`, as stored.
- **Boxes** (`boxes: instance` or `semantic`): `zyx`, `uint16`, the planes of the image array bound with the
  same `images`, `annotations` and `size`. An XML is the annotation of one image:

  ```xml
  <annotation>
    <size><width>1280</width><height>960</height><depth>3</depth></size>
    <object><name>Granular cast</name>
      <bndbox><xmin>468</xmin><ymin>369</ymin><xmax>507</xmax><ymax>481</ymax></bndbox></object>
  </annotation>
  ```

  It belongs to the image of its **file name without folders and last extension** (`labels/test/L0004.xml` and
  `images/test/L0004.jpg`). `<filename>`, `<path>` and `<folder>` are not read.

It was written for `figshare-31166800-modus-urine-sediment-detection` (MODUS): two archives,
`10x_magnification.rar` (138 MB, 361 images) and `40x_magnification.rar` (695 MB, 2,820 images), each with
`<mag>_magnification/images/{train,test}/<name>.jpg` and `<mag>_magnification/labels/{train,test}/<name>.xml`.
`jpeg-yolo-boxes-rar5-krokicki-251` reads such JPEGs but wants YOLO text tables, and the VOC readers of the
catalog (`jpeg-voc-zip-canvas-krokicki-28`, `png-voc-zip-sizes-i483`) read zips.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`images`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*`
  also crosses `/`), e.g. `10x_magnification/images/*.jpg`, which takes `train/` and `test/`. Bind an array
  without it, or with a guess that matches nothing, and the error lists the archive's folders with the kind and
  number of their files: `'10x_magnification/images/*/*.jpg' (361 files in 2 folders:
  '10x_magnification/images/test' 148, '10x_magnification/images/train' 213), '10x_magnification/labels/*/*.xml'
  (361 files in 2 folders: ...)`. The url is the archive's plain url, never `<url>::<member>` (a zip member
  address).
- **`annotations`** (needed by every array, the image array too): a pattern, as `images`, for the XMLs, e.g.
  `10x_magnification/labels/*.xml`. The two patterns must choose the same file names; otherwise open raises
  and names the images without an XML and the XMLs without an image. Every matched XML is read at open.
- **`size`**: which of the matched files the array holds. An array has one shape, and the XMLs' `<size>` say
  which each image has. Where they state more than one, `size` is required, and left out (or naming a size no
  XML has) the error lists them: `[960, 1280] (1926 files, the first '.../H0003.jpg'), [858, 1280] (675 files,
  ...), [853, 1280] (219 files, ...)`.
  - `[height, width]`: the files whose XML states that size, in member name order, each plane exactly its
    file. One array per size; nothing is added. This is what the example binds.
  - `canvas`: all files, on planes of the largest height and width, each file unchanged at the top left of its
    plane and 0 beyond it. One array, but the fill is not data: a crop can show an image's bottom edge with
    black beyond it.
- **`boxes`**: leave it out for the images. `instance` fills each `<object>` box with its 1-based number in
  its file (ids restart in every plane) and takes no class names. `semantic` fills it with the 1-based position
  of its `<name>` in `classes`.
- **`classes`** (with `boxes: semantic`, required then, refused otherwise): the `<name>`s in class id order.
  Left out, or lacking a name the array's XMLs use, the error lists the names of all matched XMLs (of every
  size, so that one list gives the arrays of all sizes the same ids) with their object counts:
  `'Air bubble' (186), 'Calcium oxalate crystal (bipyramid)' (296), 'Granular cast' (830), ...`. The archive
  does not order them; the example takes the order of the dataset's `VOC2YOLO.py`.

## How boxes, images and planes go together

- The planes are the images sorted by full member name (here `test/` before `train/`), and each XML follows
  its image. A file name that two images or two XMLs of a glob have raises: narrow the glob.
- The size of a plane is its XML's `<size>`. The image array checks every JPEG it reads against it (frame
  header: height, width) and raises where they differ; a box array reads no image. The first image of an image
  array is read at open (for grey or colour), not decoded.
- A box is the pixels `[ymin, ymax) x [xmin, xmax)`: the numbers are edges, 0 at the image's left and top, as
  the dataset's own converter takes them (`width = xmax - xmin` in `VOC2YOLO.py`) and as the catalog's other
  VOC snippets do. Here `xmin` and `ymin` reach 0 and `xmax` and `ymax` the image's width and height.
- Background is 0. Where boxes overlap the smaller one is on top (by the area the XML gives; of two with the
  same area, the later object).
- A box reaching past the image is cut to it; one with no pixel on the image raises at open, as do a
  coordinate that is not a whole number, an `<object>` without `<name>` and an XML without `<size>`.
- An XML without `<object>` is an all-background plane (the semantic error counts them; the example has none).
- A JPEG with an Exif Orientation other than 1 raises: it is shown turned or mirrored, and nothing says on
  which grid its boxes were drawn. (The example's files have no Exif.)
- All images of an array are grey or all are colour (the first decides); another kind raises at read.

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python (the reader of `jpeg-yolo-boxes-rar5-krokicki-251`, copied: snippets
share no code):

- **Listing.** The members are listed from the copies of the file headers that RAR keeps at the end of an
  archive (the quick open record), and a header that is not in it by walking the archive from header to
  header. Every header is checked against its CRC32. Here the XMLs lie together at the end of each archive
  (0.2 MB packed for 10x, 1.7 MB for 40x), so open reads an archive's end and not its images.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the images of the planes it is asked for and nothing else (`access` is `plane`: a y/x region costs its
  member, 0.1 to 1 MB here, 0.35 MB at the median of 10x and 0.23 MB of 40x). Stored members (method 0) and the RAR 5.0 compression (methods 1 to 5) are
  read. **Every member unpacked is checked against the CRC32 in its header.**
- **Refused**, with an error that says which: a compressed member packed *solid*, an encrypted member or
  encrypted headers, a volume of a multi-volume archive, a member without a CRC32, a link, the RAR 7
  compression for dictionaries over 4 GiB, and RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.
- The arrays of one binding share their archive within a process: its listing and its parsed XMLs are kept
  (for the last 4 archives), and unpacked members up to 64 MiB per archive.

## What the dataset holds

Found by reading every member of both archives (figshare article version 1, the record's files):

| | 10x | 40x |
|---|---|---|
| members | 361 JPEGs, 361 XMLs | 2,820 JPEGs, 2,820 XMLs |
| train / test | 213 / 148 | 1,967 / 853 |
| `<size>` (h x w) | 960x1280 (357), 853x1280 (2), 858x1280 (2) | 960x1280 (1,926), 858x1280 (675), 853x1280 (219) |
| objects, names | 3,732 in 8 | 59,315 in 22 |
| most objects in one file | 155 | 1,049 |
| pixels in a box | 4.6% | 14.0% |

- **The images are of three sizes**, against the record's single shape `[960, 1280, 3]`: a reader that takes
  the first image's size for all fails at read on 4 planes of 10x and 894 of 40x.
- Every JPEG has the height and width of its XML's `<size>`, 8-bit, three samples, no Exif; all but 7 are
  progressive. `<depth>` says 1 in 10 XMLs of 40x whose JPEGs have three samples; it is not read.
- 315 + 2,227 JPEGs are stored and 46 + 593 packed with method 3, as are all XMLs; none solid.
- No XML is without an object, no box reaches past its image or is empty, every coordinate is a whole number,
  and every box keeps at least one pixel of its own in the `instance` planes.
- The 10x XMLs use 8 of the 22 names. Names with counts are in the semantic error (above).
- A file name is held once per archive (`train/` and `test/` share none), so one glob can take both folders.
- `<truncated>` is 1 for 208 + 2,979 objects and `<difficult>` for 5 + 52; neither is read, those boxes are
  filled like the others.

## What was tested

- On the real archives, from downloaded copies: every plane of the eighteen arrays of the example (3,181
  images, and their `instance` and `semantic` box planes) equals a separate reading: the members' bytes as
  `jpeg-yolo-boxes-rar5-krokicki-251` unpacks them, decoded directly, and a separate rasterisation of the
  XMLs (per pixel, the smallest box that covers it). With `size: canvas` the arrays are `(361, 3, 960, 1280)`
  and `(2820, 3, 960, 1280)`; an 853- and an 858-row plane were compared, 0 beyond the file. Box outlines
  drawn on `L0004.jpg` (the issue's test file) and `H2408.jpg` frame the casts in the pictures.
- Over the network, by range: `harness smoke` on the example binding opens the eighteen arrays and reads a
  patch of raw 0 and its labels with 9.4 MB fetched; `harness crop --n 4` 12.6 MB.
- On hand-made archives of stored members: grey JPEGs, two sizes with `size` as a size and as `canvas`, a box
  past the edge, nested and equal boxes, an XML without objects, `1.0` as a coordinate, a server without
  ranges, a corrupted member, and every error above.
- The x86 and ARM filters of the RAR compression have met no real data here; the CRC32 check is what stands
  behind them.

## Limits

- One archive per array (one url); the XMLs are in the archive of their images.
- One array per size means as many raws as there are sizes, each with its labels; the planes of a size are
  not contiguous in name order.
- Open reads and unpacks every matched XML, whatever the array's `size` (2,820 XMLs: 3.6 s from a local file),
  once per archive and pair of globs in a process (1.0 MB and 14.7 MB of XML unpacked).
- Filled boxes are detection boxes, not outlines: an `instance` array of them is one id per box, and whether
  that may be published as instance segmentation is the binding's and the reviewer's call. Boxes overlap
  (crowded fields of erythrocytes), and a pixel carries one value.
- Boxes only: `<polygon>` or other shapes in an `<object>` are not read.
- `voxel_size_nm` is always `None`: neither a VOC XML nor a JPEG gives a pixel size (JFIF density is a print
  size).
- 8-bit grey and three-sample JPEGs only (a CMYK or 12-bit JPEG raises); pixels as stored.
- More than 65,535 objects in one file, or classes, raise.
- The snippet cannot check that two arrays were bound with the same globs and `size`; the harness checks
  their shapes.
- Unpacking is pure Python, about 6 MB of unpacked bytes per second for a compressed member (a stored one is
  not unpacked): a compressed JPEG of this dataset takes under 0.2 s.

## Example

`examples/figshare-31166800-modus-urine-sediment-detection.yaml`: six `zcyx` raws, one per archive and image
size, each with an `instance` and a `semantic` label. The record's files are those of figshare article
version 1. Version 2 of the article (2026-12-03) replaces the two RARs with zips of other member names and
counts (359 and 2,815 images); this snippet does not read them.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
