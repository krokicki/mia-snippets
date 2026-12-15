# png-yolo-polygons-zip-table-select-i553

Reads a YOLO segmentation set (the layout Roboflow and Ultralytics export) of grey PNG images from a zip: a
folder of images and, beside it, one `.txt` of polygons per image. One array is either

- **the images** (no `polygons` param): one image per z plane (`zyx`), one grey plane per file whatever PNG
  colour type it was saved with; or
- **their labels** (`polygons: instance | semantic`): for each of the same images, the polygons of its label
  file filled on that image's grid (`zyx`, `uint16`, 0 = background).

What it adds to the catalog: the images of an array can be chosen by **a column of a CSV table in the same zip**.
A set can mix image sizes under hashed names that no glob separates (here 1,248 frames of 2056 x 2452 and 115
exports of 640 x 640, scattered over train/val/test), and an array has one shape. Telling the sizes apart from
the files costs a request and at least 1 MiB per image through `io` (1,363 requests to a host that limits
them: `png-zip-canvas-glob-krokicki-73` did not finish in 20 minutes); telling them apart from the table that
the dataset ships costs the table. `yolo-polygons-glob` and `image-tiles-glob-krokicki-344` have no such
choice, `jpeg-yolo-polygons-zip-glob` reads JPEG and tests every header, and `png-zip-grey-glob-krokicki-92`
reads no labels.

- **URLs.** `<zip url>::<member or glob>` over the **image** members (`fnmatch`; `*` also crosses `/`), e.g.
  `<zip url>::dataset_v3/images/*/*.png`, expanded with `io.expand` and sorted by name; several urls are
  concatenated in binding order. A label array takes the same urls as its raw: the images name the label files.
  Every file must be a `.png` member of a zip.
- **`table`, `name_column`, `column`, `value`** (optional, the four together). `table` is the member name of a
  CSV (comma separated, first line the column names; a `.tsv` or `.tab` member is read tab separated) in the
  urls' zip. `name_column` is its column that names each image, by its member name or by its file name alone;
  `column` is the column tested and `value` the cell the kept images have (compared as text, blanks stripped).
  The array's planes are the images the urls name whose row holds `value`, in the urls' order. Rows that name
  no image of the urls are ignored (other folders, excluded files); an image of the urls without a row raises,
  and so do two rows for one image that disagree.
  **How to choose them:** `harness list <zip url>` shows the zip's `.csv` members, and the dataset's README or
  `harness describe <zip url>::<table> --text FILE` (a document's text, not a format parser) shows its columns.
  The snippet says the rest itself: a `table` that is no member raises with the zip's CSV members, a wrong
  `name_column` or `column` raises with the table's columns, and a `value` no image has raises with every
  value the column holds and the number of images that have it (`'0' (1248 images), '1' (115 images)`).
  Give a raw and its label the same urls and the same four params: both then hold the same images in the same
  order by construction.
- **The table is trusted for the choice, not for the shape.** The array's height, width and bit depth are the
  first kept image's (its PNG header, read at open). Every other image's header is checked when its plane is
  read, and one that differs raises naming itself, the array's shape and the table params. Without the table
  params the same check makes a mixed folder raise at the first plane of another size.
- **Grey planes.** Colour type grey: the stored values. RGB: the one value the three samples share; a file
  where they differ raises at read with the number of pixels and the first one, and `rgb: red | green | blue`
  then reads that sample of every RGB file (grey files are not affected). An alpha sample (stored, or made by
  the decoder from a tRNS chunk) is left out when it is fully opaque; a pixel that is not raises. Palette PNGs
  and bit depths below 8 raise. 8 bit files are `uint8`, 16 bit `uint16`.
- **Label files.** The label file of `<dir>/images/<sub>/<stem>.png` is `<dir>/labels/<sub>/<stem>.txt`: the
  last `images` folder of the path becomes `labels` and the extension `.txt` (the rule Ultralytics uses; it
  holds for `images/train/x.png` and for `train/images/x.png`). Each non-blank line is
  `<class id> x1 y1 x2 y2 ...`, three or more vertices, x and y as fractions of the image width and height. An
  empty file and a missing file are both an all-background plane (YOLO's convention for an image without
  objects); if none of the array's images has a label member, `open_array` raises instead. Images that are
  not under an `images/` folder raise at open when `polygons` is set.
- **`polygons`.** `instance` fills each polygon with its 1-based line number in its file, so ids restart in
  every plane. `semantic` fills it with its class id + 1. A pixel belongs to a polygon when its centre lies
  inside the closed outline (even-odd rule), with vertex (x, y) at `(x * width, y * height)` and pixel
  `(row, col)` spanning `[col, col + 1) x [row, row + 1)`. Polygons are painted largest first, so where two
  overlap the smaller one is on top. The fill is a scanline one (each edge marks the rows it crosses), so a
  polygon over a third of a 5 megapixel frame costs a fraction of a second.
- **`classes`** (required with `polygons`): the class names in YOLO id order, as the set's `data.yaml` lists
  them under `names`, e.g. `[wound]`. The label files hold ids only, so the names are the binding's statement
  of what the ids mean; a line whose class id is not an index of the list raises, so a class the binding does
  not know is found, not painted. Lines that are not polygons raise too: four numbers after the class id (a
  YOLO box `cx cy w h`), an odd count, or a coordinate outside `[0, 1]`.
- **Access.** `plane`: a PNG is one deflate stream, so an image is fetched (`io.fetch`, one request per member,
  CRC-checked and kept in the dataset cache) and decoded whole whatever the region, and a label file is
  rasterised whole; the last plane is kept, so the patches of one plane cost one decoding. A label plane with
  at least one polygon also reads its image's header (the fractions are of that image's width and height, so
  it must have the array's shape), which fetches the image the raw array reads anyway; an empty label file
  fetches no image.
- **What `open_array` costs:** the zip's central directory, the table, and the first kept image (for its
  header). No other image, whatever the number of files.
- **Voxel size:** `None`; a PNG's pHYs chunk is a print resolution and the label files carry none.

## Known limits

- The table decides which images an array holds; a table that is wrong about an image is found only when that
  image's plane is read (its size or bit depth differs), not at open.
- **The label ids are polygon fills, not the annotator's own raster.** A pipeline that rasterises with OpenCV
  (`fillPoly` on rounded vertices, edges included) can differ from this by a pixel along outlines. A polygon
  thinner than a pixel can enclose no pixel centre; its id is then absent from the plane.
  Where a hand-drawn outline pinches or doubles back within a pixel, the fill is cut there, and an id then
  has a second component of a few pixels (in the example's frame `Snap-09_66_png.rf.DXbL...`, 14 pixels
  beside 229,624 and 1 beside 42,852).
- Instance ids are line numbers per file: they mean nothing across planes.
- A COCO JSON of the same polygons, YOLO boxes (`cx cy w h`), oriented boxes and keypoints are not read. JPEG or
  TIFF images are not read. Images outside a zip (plain urls, a directory index) are not read: the table and
  the label files are looked up in the image's zip.
- One test per array (`column` equals `value`); a choice over two columns takes a glob for one of them (a
  split folder) or another snippet.
- Colour pictures are read only as one sample (`rgb`); there is no c axis.

## Example

`examples/zenodo-23453791-wound-healing-scratch-assay-brightfield.yaml`: one 3.7 GB zip at zenodo.org with
1,363 brightfield frames of scratch assays (PNG members stored, the `.txt` and `.csv` members deflated) under
`dataset_v3/images/{train,val,test}/`, their YOLO polygon labels under `dataset_v3/labels/`, one class
(`wound`), and `data/mapping_dataset_v3_poco.csv`, whose column `arquivo_b` holds each image's file name and
`recorte_640` is `1` for the 115 images that exist only as a 640 x 640 export and `0` for the 1,248 frames of
2056 x 2452. Bound as two raws and two instance labels, one pair per value of `recorte_640`. The set mixes
PNG colour types: of the 11 images decoded while testing, 9 are 8 bit RGB whose three samples are identical
copies and 2 are stored grey; each reads as one grey plane. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
