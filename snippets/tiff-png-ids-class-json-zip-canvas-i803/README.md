# tiff-png-ids-class-json-zip-canvas-i803

Reads a zip of annotated images laid out as the TYC labeled set is (TUdatalib 3930, `labeled_set.zip`):

```
<folder>/images/<name>.tif              one grey plane, 8 or 16 unsigned bits
<folder>/labels/masks/<name>.png        RGB or RGB with alpha, 8 bits a sample: the colour is an instance id
<folder>/labels/classes/<name>.json     {"annotations": [{"id": 1, "category_id": 1}, {"id": 2, "category_id": 0}, ...]}
```

One array is either **the images** (a raw array, `uint16`) or **the instances of one class of the masks** (a label
array, `uint32`), one file per z plane. It exists because no other snippet reads these masks:

- **The colour of a mask pixel is an instance id**, `R + 256 * G + 65536 * B`, and 0 is the background (the
  layout of a COCO panoptic PNG). Read from the files: in each of the 105 masks of the example the ids of the
  pixels are exactly the ids its class file lists; G is above 0 in the 26 masks with more than 255 instances, B
  is 0 in all.
- **The class of an instance is in the JSON beside the mask**, not in the mask. `class_id` chooses one class:
  a pixel of an instance of that class keeps the instance's id, every other pixel is 0. Two label arrays over
  the same masks, one per class, are the cells and the traps of the example.
- **The files differ in height and width** (2048x2048 and 2304x2304 within one folder), so every plane is a
  canvas, as in `tiff-png-zip-canvas-glob-i393`, which reads the images but refuses the masks (colour PNGs).
- **The zip's server states no Content-Length**, so it cannot be read by range and is staged whole.

**This snippet adds pixels the files do not hold.** A file's pixels sit unchanged in the centre of its plane; the
rest of the plane is 0. See *What the fill means*.

- **URLs.** Each URL is one zip, with no `::` part (a `::` raises: the pattern for the members is `glob`). The
  files of all the zips are one set; a zip named twice raises. `io.open` reads a zip by range when its server
  allows, or from the raw cache when it is staged; when `io.open` raises `NeedsFetch` (the example's server
  answers HEAD without a Content-Length, so `io` has no size to read ranges against) the snippet stages the whole
  zip with `io.fetch` at open: one GET of 632,684,521 bytes, 32 minutes for the example (the server sends about
  19.5 MB a minute), once per cache. Every array of a binding then reads the same staged file.
- **`glob`** (required) picks the files: an `fnmatch` pattern over member names (`*` also crosses `/`), e.g.
  `labeled_set/*/images/*.tif` for the images of every folder and `labeled_set/*/labels/masks/*.png` for their
  masks. The first matched file's first bytes say which kind the array is (TIFF: images; PNG: masks), and a
  file of the other kind raises. A pattern with no match raises and lists the zip's file counts by folder and
  extension, which is how a glob is chosen.
- **Order.** Planes are ordered by base name (the member name after its last `/`, without its extension), digit
  runs comparing as numbers, whatever folder a file is in. An image, its mask and its class file share a base
  name, so a raw over `*/images/*.tif` and a label over `*/labels/masks/*.png` of the same folders pair plane
  for plane. Two matched files with one base name raise (a glob that matches images and masks, or folders that
  repeat a name).
- **`class_id`** (required for masks, refused for images) is a `category_id` of the class files. At open the
  snippet reads the class file of every matched mask. Without `class_id`, or with one no class file has, it
  raises and lists the choices, e.g. `the class files of the 105 masks give category_id 0 (14541 instances in
  105 masks), 1 (4405 instances in 105 masks); the files do not name the classes`. Which class a number is comes
  from the dataset's documentation, and is worth checking on a picture: for the example the record says
  `trap=0, cell=1` and the files show the reverse (see *Tested on*).
- **A mask's image and class file are found by the mask's place**: `<folder>/labels/masks/<name>.png` has the
  class file `<folder>/labels/classes/<name>.json` and the image `<folder>/images/<name>.tif` (or `.tiff`). A
  PNG outside a `labels/masks/` folder, or one whose class file or image is not in the zip, raises at open and
  lists what the zip holds.
- **A mask is checked against its image.** Both are centred on the canvas by their own size, so a mask of
  another height or width than its image would lie beside its objects: that raises, naming both files and
  sizes. The check reads the image's member whole for its tags, at open for every mask when the canvas is
  measured, and at `read` (once per mask) when `canvas` is given.
- **The canvas.** Without `canvas`, `open_array` reads the header of every matched file and the canvas is the
  largest height and the largest width among them. A PNG's header is its first 29 bytes; a TIFF's tags may
  follow its pixels, so a TIFF member is read (and inflated) whole. On the staged zip of the example this takes
  about 5 s per array (105 TIFFs, 811 MB inflated), for the label arrays too, as they check every image.
- **`canvas: [height, width]`** (optional) gives the canvas and spares that read: only the first file's header
  is read at open. Give the numbers the snippet measured (y and x of the shape `harness smoke` reports for the
  array opened without `canvas`), the same for a raw and its labels. A file of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`. A file larger than a given canvas raises
  at `read`, naming the file and its size: nothing is ever cropped.
- **Images.** TIFF, classic or BigTIFF, either byte order, any compression `tifffile` and `imagecodecs` decode:
  one page in one series whose axes are `YX` once size-1 axes are dropped, 8 or 16 unsigned bits,
  PhotometricInterpretation MINISBLACK. Stacks, RGB, palette and inverted TIFFs, and signed, 32-bit and float
  samples raise, naming the file and what it holds.
- **Masks.** PNG of colour type 2 (RGB) or 6 (RGB with alpha), 8 bits a sample. Alpha must be 255 everywhere
  (it is in the example's 87 masks with alpha): a mask with transparent pixels raises, as what they would mark is
  not known. Grey and palette PNGs and other bit depths raise. A pixel whose id the class file does not list
  raises at `read` and names the ids: the class of such an instance is not known.
- **Class files.** JSON, an object whose `annotations` is a list of `{"id": <1 to 16777215>, "category_id": <a
  whole number from 0>}`. Any other content raises and says what the file holds, and so does an id listed twice.
  An id listed with no pixel in the mask is not an error.
- **Ids.** As the mask gives them: the ids of one class are not consecutive, and the arrays of two classes over
  the same masks never share an id on a plane. Ids start again in every mask, so one id on two planes is two
  objects.
- **Axes.** `zyx`; `z` is there for one file too. The z axis is a stack of independent images in name order, not
  depth.
- **dtype.** `uint16` for images, whatever the files: an 8-bit image's values are returned unchanged, not
  rescaled. `uint32` for masks.
- **Access.** `plane`: `zipfile` inflates the member and checks its CRC, and the file is decoded whole whatever
  the region. The last plane built is kept. No pixel is decoded at open.
- **Voxel size.** `None`, always: the files of one array need not share a pixel size, and of the example's 105
  TIFFs 50 state no resolution, 41 state 9.381 pixels with no unit and 14 the same number per inch.

## What the fill means

- The 0 around a file is not data. In a label array it reads as background; in a raw array it cannot be told
  from a dark pixel by its value, and a file's extent can be recomputed from its height and width only.
- The harness draws crops anywhere on the canvas, so a crop at the edge of a smaller file shows black beside
  the image, and its intensity stretch includes the fill. A crop that holds no image pixel is constant and the
  harness's content filter drops it.
- In the example 78 files are 2048x2048 on a 2304x2304 canvas: a border of 128 pixels on each side, 15.6% of the
  array.

## Choosing params

No param needs `harness describe`:

1. `glob`: open with any pattern (`x`); the error lists the zip's file counts by folder and extension. Take the
   `images/` folders for the raw and the `labels/masks/` folders for the labels, with the same folder wildcard.
2. `class_id`: open the masks without it; the error lists the category ids with their instance counts. Bind one
   label array per class the record names, and check which number is which on a crop's overlay.
3. `canvas`: leave it out, unless opening is too slow; then give what `harness smoke` reported.

## Tested on

`tudatalib-3930-tyc-yeast-microstructures` (`examples/`): brightfield images of yeast cells in microfluidic
traps, 105 images in `labeled_set/{train,val,test,test_ood}/` (81, 8, 8, 8).

- Raw `[105, 2304, 2304]` uint16; labels of class 0 and class 1, the same shape, uint32.
- 78 images are 2048x2048 and 27 are 2304x2304; 87 are uint16 and 18 (`SPD_BF4_*`, LZW) uint8. 87 masks are RGB
  with alpha, 18 RGB. A mask holds up to 518 instances.
- **`category_id` 0 is the cells and 1 the traps**, the reverse of the record's note (`trap=0, cell=1`).
  Outlines of both classes were drawn on five images of five experiments: class 0 lies on the round yeast
  cells, class 1 on the trap posts. A trap instance is mostly a pair of posts with one id (two connected
  components; a cell has one), and there are 14,541 instances of class 0 and 4,405 of class 1.
- Every plane of the three arrays was compared with a separate decoding of every member (tifffile and
  imagecodecs on the member's bytes, ids and class filter recomputed): equal. With `canvas` given, a region
  of one plane of each label array was compared with the same plane of the array that measured its canvas.
- `harness smoke` passes; `harness crop --n 4` made 4 crops of 4 and the overlays of `harness preview` lie on
  the cells and the traps.

## Limits

- The layout is fixed: `images/`, `labels/masks/` and `labels/classes/` under one folder, one base name for the
  three files. Another layout raises; it needs another snippet.
- One class per array. An array of all instances, or of class numbers, is not offered.
- A zip is staged whole when it cannot be read by range (633 MB and 32 minutes for the example, once per cache).
- A plane costs its whole file, and a mask plane its image's member once more for the size check.
- `tifffile` logs `imagej_metadata raised ...` for some of the example's TIFFs, whose ImageJ description it
  cannot parse; the pixels are read from the page and are not affected.
