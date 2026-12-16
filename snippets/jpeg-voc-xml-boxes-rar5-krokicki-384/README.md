# jpeg-voc-xml-boxes-rar5-krokicki-384

Reads the JPEG images inside a **RAR 5 archive** and the boxes that the **Pascal VOC XMLs in the same archive**
give for them: the images of one size as one image per z plane, and the `<object>` boxes of their XMLs filled on
the same planes.

- **Images** (`images`, `annotations`, and `size` where the images differ in size): one z plane per image,
  sorted by member name. RGB JPEGs read as `zcyx` with R, G, B as `c`, grey ones as `zyx`; `uint8`, as stored
  (no EXIF rotation is applied).
- **Boxes** (the same three params and `boxes`): `zyx`, `uint16`, the planes of the image array bound with the
  same `images`, `annotations` and `size`. A VOC XML is the annotation of one image:

  ```xml
  <annotation>
    <filename>L0004.jpg</filename>
    <size><width>1280</width><height>960</height><depth>3</depth></size>
    <object>
      <name>Granular cast</name>
      <bndbox><xmin>468</xmin><ymin>369</ymin><xmax>507</xmax><ymax>481</ymax></bndbox>
    </object>
  </annotation>
  ```

  It belongs to the image with its **stem**, the file name without its folders and its last extension
  (`10x_magnification/labels/test/L0004.xml` and `10x_magnification/images/test/L0004.jpg`).

It was written for `figshare-31166800-modus-urine-sediment-detection` (MODUS): two RAR 5 archives,
`10x_magnification.rar` (138 MB, 361 JPEGs and 361 XMLs) and `40x_magnification.rar` (695 MB, 2,820 and 2,820),
each with `images/{train,test}/*.jpg` and `labels/{train,test}/*.xml`. `jpeg-rar5-csv-box-rows-krokicki-213` and
`jpeg-yolo-boxes-rar5-krokicki-251` read JPEGs from such an archive but take CSV and YOLO tables;
`jpeg-voc-zip-canvas-krokicki-28` and `tiff-jpeg-voc-zip-glob` read VOC XMLs but from a zip.

**The images of these archives are not all one size**, which the record does not say (it gives 960 x 1280, the
first JPEG's): a third of the 40x images and four of the 10x images are 858 or 853 pixels high. An array has one
shape, so this snippet reads **one array per size**. It adds no pixel and drops none: nothing is padded or
resampled, and the binding lists an array for each size.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`images`**, **`annotations`** (both needed by every array, images and boxes alike): `fnmatch` patterns over
  the full member names (case-sensitive, `*` also crosses `/`) for the JPEGs and for the XMLs, e.g.
  `10x_magnification/images/*/*.jpg` and `10x_magnification/labels/*/*.xml`. Bind an array without one, or with a
  guess that matches nothing, and the error lists the archive's folders with the kind and number of their
  files, as patterns to copy:
  `'10x_magnification/images/*/*.jpg' (361 files in 2 folders, ...), '10x_magnification/labels/*/*.xml' (361 files in 2 folders, ...)`.
  The url is the archive's plain url, never `<url>::<member>` (a zip member address, which the harness expands
  through a zip directory).
- **`size`** (`[height, width]`; required when the XMLs state more than one size): the array holds the images
  whose XML states this `<size>`, and no others. Leave it out and the error lists the sizes with the number of
  images of each, as does a size that no image has:
  `the <size> of the 361 XMLs gives 3 image sizes as [height, width]: [960, 1280] (357 images), [853, 1280] (2 images), [858, 1280] (2 images)`.
  Bind one image array per size that is wanted, and give its box arrays the same `size`. An archive whose
  images have one size needs no `size`.
- **`boxes`** (what makes an array the boxes): `instance` fills each box with its 1-based `<object>` number in
  its XML (ids restart in every plane) and needs no class names. `semantic` fills it with the 1-based position
  of its `<name>` in `classes`.
- **`classes`** (required with `boxes: semantic`, refused otherwise): the class names in class id order, as
  strings. Every `<name>` the XMLs of `annotations` use, in the images of every size, must be listed; names
  they do not use may be listed too, so that the arrays of several sizes and archives share one list and its
  ids (here the 22 names of the 40x archive, of which the 10x archive uses 8). Bind `boxes: semantic` without
  it, or without one of the names, and the error lists every `<name>` value with its object count:
  `The 361 XMLs of params.annotations (the images of every size) hold 3732 objects with 8 <name> values: 'Air bubble' (186), 'Calcium oxalate crystal (bipyramid)' (296), ...; 0 XMLs have no <object> and are all-background planes.`
  Names are compared exactly, after stripping the spaces around them.

## How XMLs, images and planes go together

- The XMLs of `annotations` and the images of `images` must **pair one to one by stem**. Otherwise open raises
  and lists the XMLs without an image and the images without an XML. An XML without an image has no grid to be
  painted on; an image without an XML has no `<size>` and nothing says that it was annotated. A stem that two
  XMLs or two images of a glob have (the same file name in two folders) raises too: narrow the glob.
- **All XMLs are read at open**, for an image array as for a box array: their `<size>` says how large each image
  is without unpacking it, which is what `size` chooses by. They are small (161 kB packed for the 361 of the 10x
  archive, 1.65 MB for the 2,820 of the 40x archive) and lie together at the end of these archives. What an XML
  holds is kept for the process, so the arrays of one archive parse it once.
- The planes of an array are the images of its size, sorted by member name (`.../test/...` before
  `.../train/...`), and the boxes follow their images.
- **An image array checks every JPEG against its XML**: the frame header of the array's first image at open,
  of every other image when it is read. A JPEG that does not have the height and width its XML states raises
  (the XML's boxes would be in the pixels of another image), as does a JPEG whose sample count is not the first
  image's. `<depth>` is not read: 10 XMLs of the 40x archive say `1` for three-sample JPEGs.
- **A box array reads no image.** Its shape is the XMLs' `<size>`, which the paired image array checks.
- **A box covers the pixels `[ymin, ymax) x [xmin, xmax)`**: the four numbers are the corners of the rectangle
  drawn, in 0-based image coordinates, as in `jpeg-voc-zip-canvas-krokicki-28` and `tiff-jpeg-voc-zip-glob`.
  Here a box that reaches an image's right or bottom edge has `xmax` = width or `ymax` = height (628 and 1,048
  boxes), and one at the left or top edge mostly has `xmin` or `ymin` = 1 (736 and 1,032 boxes; 0 for 26 and
  55): the annotation tool does not write a 0 corner, so such a box misses the image's first column or row.
- A box that reaches past its image is cut to it (none does here). A box that keeps no pixel, a corner that
  is not a whole number, an `<object>` without `<name>` or with more or fewer than one `<bndbox>`, and an XML
  without `<size>` raise at open, naming the member and the object. So does an XML with a `DOCTYPE` or entity
  declaration, or a root other than `<annotation>`.
- Background is 0. Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller
  one is on top; of two with the same area, the later one in the file. An overlapped pixel carries one value
  and the other box's claim to it is lost.
- An XML without `<object>` is an all-background plane (none here).
- `<filename>`, `<pose>`, `<truncated>`, `<difficult>`, `<segmented>` and `<source>` are not read.

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python (the reader of `jpeg-yolo-boxes-rar5-krokicki-251`, copied: snippets
share no code):

- **Listing.** The members are listed from the copies of the file headers that RAR keeps at the end of an
  archive (the quick open record the main header points to), and a header that is not in it by walking the
  archive from header to header. Every header is checked against its CRC32.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the members of the planes it is asked for and nothing else (`access` is `plane`: a y/x region costs its
  member, 86 to 981 kB here). Stored members (method 0) and the RAR 5.0 compression (methods 1 to 5: LZ77 with
  Huffman codes, with the delta, x86 and ARM filters undone) are read. **Every member unpacked is checked
  against the CRC32 in its header**, so a stream this reader gets wrong raises instead of returning wrong
  pixels.
- **Refused**, with an error that says which: a member packed *solid*, an encrypted member or encrypted
  headers, a volume of a multi-volume archive, a member without a CRC32 (archives made with BLAKE2 checksums
  only), a link, the RAR 7 compression for dictionaries over 4 GiB, and RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.
- Unpacked members are kept up to 96 MiB for the process, so the arrays of one archive unpack its XMLs once.

## What the dataset holds

Found by reading every member of both archives:

| | `10x_magnification.rar` | `40x_magnification.rar` |
|---|---|---|
| bytes | 138,022,181 | 694,537,446 |
| JPEGs (stored / RAR method 3) | 361 (315 / 46) | 2,820 (2,227 / 593) |
| XMLs (all method 3) | 361 | 2,820 |
| train / test | 213 / 148 | 1,967 / 853 |
| 960 x 1280 (height x width) | 357 | 1,926 |
| 858 x 1280 | 2 | 675 |
| 853 x 1280 | 2 | 219 |
| objects | 3,732 | 59,315 |
| `<name>` values | 8 | 22 |
| most objects in one XML | 155 (`L0304`) | 1,049 (`H1987`) |

- Every JPEG is 8-bit with three samples and has no EXIF. Each has the height and width its XML states.
- Every XML has at least one `<object>`, a `<filename>` that is its own stem with `.jpg`, and pairs with one
  image; no stem occurs in both `train` and `test`.
- No box is empty, has a fractional corner or reaches past its image.
- The `<name>` values are exactly the 22 class names of the record (from the deposit's `VOC2YOLO.py`, which
  this snippet's author could not read: the job's hosts serve the two archives only). Their object counts in
  the 40x archive: Erythrocyte 31,410, Leukocyte 9,258, Fungal spore 4,309, Calcium oxalate crystal (bipyramid)
  2,636, Crenated erythrocyte 1,999, Uric acid crystal 1,873, Squamous epithelial cell 1,784, Granular cast
  1,593, Calcium oxalate crystal (oval) 1,330, Hyaline cast 970, Triple phosphate crystal 716, Sperm 370,
  Transitional epithelial cell 330, Waxy cast 265, Cellular cast 160, Macrophage 100, Muddy brown cast 59,
  Calcium oxalate crystal (spindle) 51, Bilirubin crystal 37, Oval fat body 27, Air bubble 26, Fatty cast 12.
  In the 10x archive: Hyaline cast 952, Granular cast 830, Uric acid crystal 822, Triple phosphate crystal 330,
  Calcium oxalate crystal (bipyramid) 296, Muddy brown cast 239, Air bubble 186, Waxy cast 77.
- 208 and 2,979 objects are marked `<truncated>1`, 5 and 52 `<difficult>1`; their boxes are filled like the
  others.
- Drawn on the images, the boxes frame the objects closely (casts and crystals at 10x, single cells at 40x).
- No box is hidden entirely by the boxes on top of it: all 63,047 boxes have pixels in their `instance`
  plane. Boxes cover 4.6% of the 10x pixels and 14.0% of the 40x pixels.

## What was tested

- On the real archives: all 6,362 members unpack and pass their CRC32. Every plane of the 18 arrays of the
  example binding (3,181 image planes, and as many `instance` and `semantic` planes) equals a separate reading:
  the JPEG member decoded directly, and the boxes of a second XML parser painted by another routine (the pixels
  whose index lies in the box, in a mask). Region reads were compared on every 50th plane.
- `harness smoke` on the example binding passes and fetches 9.4 MB of the 833 MB (both archives' tails and
  XMLs, and the images it reads a patch of). `harness crop --n 8` wrote 8 crops and `harness verify` passed all
  of them, with a `license` added to the workspace copy of the record: the issue's record block carries none,
  and without it `verify` reports `crop.json has no licence` and nothing else.
- On hand-made archives of stored members: grey JPEGs, images of two sizes with and without `size`, an archive
  of one size without `size`, a box past the edge, nested and equal boxes, a corner written `12.0`, an XML
  without objects, a host without ranges, a z range, an empty z range and a negative z, and every error above
  (no or wrong `images` or `annotations`, a size no image has, `semantic` without or with too few `classes`,
  `classes` without `semantic`, XMLs and images that do not pair, a stem held twice, a glob that chooses the
  other kind of file, an XML without `<size>`, with a `DOCTYPE` or another root, a fractional corner, an empty
  box and one outside the image, a JPEG of another size or sample count than its XML and array say, a member
  that fails its CRC32, a zip member url).
- The x86 and ARM filters of the RAR compression have met no real data here; the CRC32 check is what stands
  behind them.

## Limits

- One archive per array (one url); the XMLs are in the archive of their images.
- One array per image size: the binding grows with the number of sizes (three here, so six image arrays for
  two archives). The glob and `size` are the only ways to choose images.
- Open reads and parses every XML of `annotations`, for the images as for the boxes: 0.2 MB and 1.2 s for the 10x
  archive, 1.7 MB and 4.5 s for the 40x archive the first time in a process, 0.03 s after that.
- Filled boxes are detection boxes, not outlines: an `instance` array of them is one id per box, and whether
  that may be published as instance or semantic segmentation is the binding's and the reviewer's call.
- An overlapped box loses pixels to the smaller one on top of it, and one that smaller boxes cover completely
  is not in the plane at all.
- The snippet cannot check that two arrays were bound with the same `images`, `annotations` and `size`; the
  harness checks that a label has the shape of its raw, and the binding's `reasons` say the rest.
- `voxel_size_nm` is always `None`: neither a VOC XML nor a JPEG gives a pixel size (JFIF density is a print
  size).
- 8-bit grey and three-sample JPEGs only (a CMYK or 12-bit JPEG raises). No polygons, no oriented boxes.
- Unpacking is pure Python, about 6 MB of unpacked bytes per second; four fifths of these JPEGs are stored
  and cost nothing to unpack.
