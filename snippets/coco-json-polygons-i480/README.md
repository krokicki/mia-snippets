# coco-json-polygons-i480

Reads the polygon segmentations of [COCO](https://cocodataset.org/#format-data) JSON files as a label array: the
annotations of each image filled onto that image's grid, one image per z plane. Values are instance ids or COCO
category ids.

It is `coco-json-polygons` with one addition, and supersedes it: an image whose `images` entry states **no size**
(`height` and `width` absent, null, or 0, as the EXACT export of LUNG-MITO writes for 1,456 of its 3,526 tiles)
gets its grid from the image's own PNG or JPEG header instead of raising. Where every entry states its size it
reads the same planes with the same params, and requests no image.

## What it reads

- **urls**: the annotated **images**, not the JSON: plain urls, zip members `<zip>::<member>`, or globs
  (`<zip>::<glob>`, `<dir>/::<glob>`), concatenated in binding order; a file named twice raises. Give the label
  array the urls of the raw array it labels (for a raw bound as a zip with a `glob` param, the same members as a
  `<zip>::<glob>` url). Plane k of both is then the k-th image, sorted by name.
- **The COCO file** of an image is `params.annotations`, a path relative to the image's folder (default
  `_annotations.coco.json` beside the image, as Roboflow exports one per split folder; `../name.json` for a file
  one folder above). Images of several folders use their own folder's file; each file is read once, whole, when
  the array is opened (a deflated zip member is staged whole: 3.4 MB for LUNG-MITO's 43 MB file). It needs
  - `categories`: `{id, name}`,
  - `images`: `{id, file_name}` and, when the file has them, `height` and `width`. An image is found by its name,
    the last path step of its url, compared as written with the last path step of `file_name`; exactly one entry
    must have it,
  - `annotations`: `{image_id, category_id, segmentation}`, `segmentation` a list of rings
    `[x0, y0, x1, y1, ...]` in pixels of the image. `bbox`, `area` and `iscrowd` are not read.
- **The array**: `zyx` (`yx` when the urls are one image), uint16, `access: plane`, no voxel size.
- **An image the file lists but no annotation names** is an all-zero plane: COCO lists every image of a set, so
  no annotation means no object was drawn (with `categories`, none of those categories). An image the file does
  not list raises.

## The grid

An array has one grid (Y, X), and every image of it must have that size.

- An entry that states `height` and `width` as positive whole numbers is taken at its word, and its image is
  never requested. All stated sizes must agree; the error counts the images of each size.
- An entry that states none (a key absent, null, 0, or not a whole number) sends the snippet to the image:
  - a PNG's IHDR chunk (checked against its CRC) or a JPEG's frame header (SOF) gives height and width. The file
    is a PNG or a JPEG by its first bytes, not its name; any other file raises;
  - **at open**, the header of the first such image is read. It is the array's grid when no entry states a size,
    and must equal the stated size when some do;
  - **at read**, the header of each other such image is read the first time its plane is read. A size that is
    not the array's raises there, naming both, and the plane is not drawn. So the shape the array reports at
    open is checked for an unstated image only once that image's plane is read, as a tile reader checks each
    tile against the first when it decodes it.
- Cost of a header: only the start of the file is read. A plain url or a stored zip member is read by range. For
  a deflated zip member (LUNG-MITO) the start of its stream is inflated through range reads of the zip, which
  the harness keeps in 1 MiB blocks; that is the block a raw reader that reads the same zip by range
  (`jpeg-png-zip-rgb-glob`) fetches for the tile anyway, so a label plane read after its raw tile costs no
  further bytes, and at most 2 MiB otherwise. A host that serves no ranges has the image staged whole.

## Values

- `ids: instance` (default): an annotation's 1-based number among its image's annotations of the read
  categories, in file order. Ids restart in every plane.
- `ids: semantic`: the annotation's `category_id` as the file states it. It must be 1..65535 (0 is background),
  and all COCO files of the array must give the read categories the same ids and names.
- `categories: [name, ...]` keeps the annotations of those categories only. To get one instance label per class
  (`manual_gt-prophase-instance`, `manual_gt-metaphase-instance`), bind the same urls once per category.

## Rasterisation

Coordinates are pixels of the image, x to the right and y down, pixel (y, x) covering `[x, x+1) × [y, y+1)`. A
pixel belongs to an annotation when its centre `(x + 0.5, y + 0.5)` is inside one of the annotation's rings, each
ring closed and filled by the even-odd rule; an annotation of several rings is their union. Where annotations of
one plane overlap, the one covering fewer pixels is on top (file order breaks ties). The part of a polygon outside
the image is cut off. An annotation that encloses no pixel centre leaves no pixel, so an instance id can be absent.

## Choosing params

No param needs `harness describe`; a wrong value raises with what the files offer.

- `annotations`: only when the COCO file is not `_annotations.coco.json` beside the images. For zip members, a
  path that is no member raises with the zip's `.json` members (`harness list <zip url>` shows them too); count
  the `..` steps from the images' folder.
- `categories`: a name that is not exactly one category raises with the file's `(id, name)` list. Bind without
  `categories` first to open the array with every category, or name any category to get the list.
- `ids`: `semantic` only for a class map in one array; the binding's `segmentation_type` must say the same.
- There is no size param: the size of an image whose entry states none is read from the image.

## Known limits

- Polygon segmentations only. A run-length mask (`segmentation` an object, COCO's form for `iscrowd: 1`) raises,
  and so does an annotation without segmentation (a box-only detection file) or a ring of fewer than 3 points.
  Only annotations of the bound images and read categories are checked.
- A stated size is the JSON's word and is not compared with the image. A header size is the stored pixel grid:
  a JPEG's Exif orientation is not read. Either way a raw of another shape fails the harness's shape check.
- The size of an unstated image is read from PNG and JPEG headers only; a set of TIFFs whose COCO entries state
  no size raises at open. The JPEG path was tested on encoded test files, not on a published dataset.
- Images of several sizes are not one array: the errors say so, and each size is bound as an array of its own
  (by listing its urls or by a glob that matches only them).
- An annotation wholly outside the array's grid raises at open (wrong image or file); one partly outside is cut.
- File names are compared as written: a url whose last step is percent-encoded or carries a query string does
  not match a plain `file_name`.
- Every plane read draws the whole image; the last plane is kept, so the patches of one plane cost one drawing.
- YOLO segmentation `.txt` labels are not read.

## Example

`examples/zenodo-18661323-lung-mito-mitosis-subphases.yaml`: LUNG-MITO, 3,526 H&E tiles of 1024 x 1024 as
deflated PNG members of one 7.6 GB zip on Zenodo, with `Lung_mito_extended.json` at the zip's root, one folder
above the tiles. Raw through `jpeg-png-zip-rgb-glob`; seven instance labels, one per COCO category (Prophase,
Prometaphase, Metaphase, Anaphase, Telophase, Negative, Atypical), each (3526, 1024, 1024). The entries of tiles
000001-002070 state 1024 x 1024, those of 002071-003526 state 0 x 0; the header of 002071.png is read at open and
states 1024 x 1024.

Checked on the real files: `harness smoke` passes; the label planes of 000001.png, 001001.png, 002071.png,
002501.png and 003526.png (the last three with 0 x 0 entries) are equal, pixel for pixel in all seven arrays, to a
separate crossing-number fill of the JSON's polygons, and drawn over the tiles the outlines of 000001.png and
002071.png enclose the nuclei they annotate. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit that
contains the snippet.
