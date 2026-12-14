# coco-url-polygons-unsized-krokicki-550

Reads the polygon segmentations of MS COCO JSON files as label planes, one annotated image per z plane (no z
axis for one image), `uint16`, 0 = background. It is for COCO files that are **not beside their images**, and
whose `images` entries **may state no size**:

- the **urls are the COCO files**, one or several, each a plain url or a zip member (a glob is expanded);
- **`params.images` lists the annotated images**, as the raw array's binding names them;
- an `images` entry that states no `height` and `width` takes the grid from **`params.shape`**.

It reads everything `coco-url-polygons-krokicki-30` reads, with the same params and the same pixels (the drawing
code is that snippet's, unchanged), and differs in one thing: that snippet refuses a set of images whose entries
do not all state one positive `height` and `width`; this one lets the binding give the size for the entries that
state none. It does not supersede that snippet (`supersedes: null`): whether to retire it is a maintainer's
decision.

Written for `zenodo-18661323-lung-mito-mitosis-subphases` (issue #550): 3526 H&E tiles
`Lung_mito_extended/NNNNNN.png` in `Lung_mito_extended.zip`, and one COCO file `Lung_mito_extended.json` (43 MB,
5423 polygons of 7 categories) at the root of the same zip, outside the image folder. Its entries of
`000001.png` to `002070.png` state `height` 1024 and `width` 1024; those of `002071.png` to `003526.png`, the
second part of the set, state `"width": 0, "height": 0`.

## What a plane holds

- **Which image.** `params.images` is expanded (`io.expand`, sorted by name within a glob, binding order across
  urls), and plane k is the k-th image. An image is found by its **file name**, the last path step of its url as
  written, among the `images` entries of all the COCO files: the entry whose `file_name` has that last step.
  Where entries of one name lie in several folders (`a/x.tif`, `b/x.tif`), the ones whose whole `file_name` the
  url ends in are taken. An image with no entry raises. Entries that no image of `params.images` names are not
  used, so one COCO file may be bound in parts.
- **Which grid.** The `height` and `width` the image's entry states, in pixels. An entry states none when the two
  are not both positive integers: 0, `null`, absent, a float, only one of the two. Such an entry takes
  `params.shape`, `[height, width]`. An array has one grid, so the entries that state a size must all state the
  same one, and `params.shape`, where given, must be that size.
- **Which annotations.** The `annotations` of the entry's own COCO file whose `image_id` is the entry's `id`, in
  file order, of the categories `categories` names (all without it). An entry without annotations is a
  background plane.
- **Pixels.** `segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image, x right and y
  down, the image spanning `[0, width] x [0, height]`. Pixel (y, x) belongs to an annotation when its centre
  (x + 0.5, y + 0.5) is inside one of the annotation's rings, each closed and filled by the even-odd rule. A ring
  that leaves the grid is cut at its border.
- **Values.** `ids: instance` (default): the annotation's 1-based number among the read annotations of its
  image; ids restart in every plane. `ids: semantic`: its COCO `category_id`. Where annotations overlap, the one
  covering fewer pixels is on top, of two equal ones the later in the file; an annotation wholly under smaller
  ones, or enclosing no pixel centre, has no pixel.
- **Axes** `zyx`, or `yx` for a single image. **dtype** `uint16`. **Voxel size** `None`: a COCO file states none.
  **Access** `plane`: any region of a plane costs the drawing of the whole plane (about 5 ms for a 1024x1024
  tile of this dataset with its 1 to 7 objects); the last plane drawn is kept.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files and in the images, and an error of this
snippet lists it.

- **`images`** (required): the images of the raw array this label pairs with, in the raw's order. Where the raw's
  binding lists image urls or member globs, copy them. Where the raw's snippet takes the zip as its url and a
  member glob as a param (`jpeg-png-zip-rgb-glob`: url `<zip>`, `glob: Lung_mito_extended/*.png`), join the two:
  `<zip>::Lung_mito_extended/*.png`. Both sort a glob's matches by name, so the planes pair. A name the COCO
  files do not list raises with the number of such images, some of their names, and some of the `file_name`s the
  files do list. A url that is percent-encoded is compared as written.
- **urls**: the COCO files that list those images. A file too many only costs its download and parsing, a file
  too few leaves images without an entry, which raises.
- **`shape`**: only when open fails with "N of the M images of params.images have an `images` entry that states
  no `height` and `width`". That error is what the value is chosen from. It gives
  - what those entries have in place of a size, and the first five of their names;
  - the sizes the other entries state, with the number of images of each: where there are some, `shape` can only
    be that size (anything else raises);
  - the extent of the unsized images' polygons, x and y, over all their annotations: the grid is about that large
    or larger. It is a hint and no bound, since annotators draw a little past the border (here x reaches 1031.6
    on 1024 pixel tiles);
  - the height and width that the first, the middle and the last unsized image state in their own header (PNG
    `IHDR`, JPEG frame header), read for this message only. An image of another format is named with its first
    bytes and not sized.

  `shape` is the height and width of the raw array the label pairs with; `harness smoke` compares the two shapes
  and fails when they differ. Leave it out when every entry states its size.
- **`repeated`**: only when open fails with "N of the M images have more than one `images` entry", see below.
- **`categories`**: the COCO category names to read. A name that is not exactly one category of a file raises
  with that file's `(id, name)` list. Without it every category is read. For one label array per class, bind the
  same urls once per category.
- **`ids`**: `instance` (default) when each annotation is one object; `semantic` when the label is the class.
  With `semantic` the files used must give the chosen categories the same ids, else open fails with the ids of
  each.

### Repeated file names

A COCO file should list an image once. Where a file name has two `images` entries with different `id`s, each
with an annotation list of its own (LIVECell has 148 such images), open raises without `repeated`; the error
counts the file names and shows the first five with each entry's id, annotation count and COCO file.
`repeated: first` takes the first entry in the order of the urls and then of each file's `images`,
`repeated: last` the last. The other entries and their annotations are left out. Before choosing, find out what
the entries are: bind the label twice in a scratch binding, once with `first` and once with `last`, and compare
the planes of the names the error shows (`harness describe --binding` gives the fraction of nonzero pixels and
the number of ids per plane). Entries whose masks coincide are two annotations of one image, and either may be
taken. Entries whose masks do not overlap would be parts of one annotation, or annotations of different images
under one name; this snippet has no param that merges them. The binding's `reasons` say what was found.

Two entries with the same `id` and the same `file_name`, height and width are one entry. Two entries with the
same `id` and different names raise for an image that needs either of them.

## What raises, at open

Everything is checked at open, for every bound image, so a plane that cannot be drawn is not found only by the
crop that draws it:

- a url that is not JSON, or JSON without the lists `images`, `annotations` and `categories`;
- an `images` entry without `file_name` or without an integer or string `id`; a category without an integer
  `id` of its own and a `name`;
- images whose entries state different sizes: the error gives each size and the number of images of it, and how
  many state none. Bind the images of each size as an array of their own;
- entries that state no size, without `params.shape` (above); a `params.shape` that is not two positive
  integers, or not the size the other entries state;
- for an annotation of a bound image: a `category_id` that is none of the file's categories; a run-length (RLE)
  `segmentation` (`iscrowd` masks; this snippet reads polygons only); no polygon at all (a box-only annotation);
  a ring that is not an even number of 6 or more numbers; a coordinate that is not finite; an annotation wholly
  outside the grid (the entry's, or `params.shape`), which means the polygons were drawn on another frame;
- an image that needs an id above 65535 (more than 65535 annotations with `ids: instance`).

A faulty annotation of an image that is not bound raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`, into the dataset cache) and parsed once per array at open,
element by element: the text is held, one annotation at a time becomes Python objects, and the coordinates go
into flat arrays. For this dataset that is 3.4 MB of download (the deflated member) and under a second per
array; `harness smoke` of the example binding, one raw and seven label arrays, took 9 s and fetched 6.4 MB from
an empty cache (the zip's directory, the first tile for the raw, the COCO file).
No image is read by a complete binding. The error that asks for `params.shape` opens three images: by range
where the file allows it (the first 256 KiB), a deflated zip member whole (2 MB each here).

## Known limits

- Polygons only: no RLE masks, no boxes, no keypoints.
- The images are not opened, so the grid is the COCO file's word, and for the entries that state none the
  binding's. This snippet checks `params.shape` against the entries that do state a size and against the
  polygons (an annotation wholly outside it raises), not against the images: reading every image's header costs
  a request and a megabyte or more each (deflated zip members; `png-zip-canvas-glob-krokicki-73` did not finish
  opening this dataset's 3526 tiles in 20 minutes). What checks the images is the raw: `harness smoke` compares
  the label's shape with the raw's, and a raw reader that gives every image the first image's size
  (`jpeg-png-zip-rgb-glob`) raises at the read of an image of another size. With a raw reader that pads images
  of differing size onto a canvas, an unsized image smaller than `shape` would have its polygons drawn from the
  canvas's corner, wherever that reader put the image: do not pair this snippet's `shape` with such a raw.
- A COCO file whose stated `height` and `width` are not the image's shows as a label that does not match its raw
  when the difference is in size, and not at all when they are merely stated for a rescaled image of the same
  size.
- An image is matched by its file name only. Two different images of one name in different folders are told
  apart only when the COCO `file_name`s carry those folders.
- All images of one array share one height and width.
- A plane is drawn through arrays as long as the summed pixel count of its annotations, some tens of bytes per
  such pixel while it is drawn: fine for images of some megapixels, not for whole-slide grids, for which
  `svs-coco-polygons` draws per region.
- Instance ids restart in every plane, and with `repeated` they number the chosen entry's annotations only.

## Example

`examples/zenodo-18661323-lung-mito-mitosis-subphases.yaml`: the 3526 tiles as one raw read by
`jpeg-png-zip-rgb-glob` (`zcyx` uint8, 3526 x 3 x 1024 x 1024; the tiles from `002071.png` on are RGBA with an
alpha of 255 everywhere, which that snippet drops), and seven label arrays, one per COCO category, each
3526 x 1024 x 1024 with `shape: [1024, 1024]` for the 1456 entries that state 0 x 0.

What was tested, on the real files:

- `harness smoke` passes: raw `[3526, 3, 1024, 1024]`, seven labels `[3526, 1024, 1024]`; the only warnings are
  that `uint16` is not the record's label dtype `unknown`.
- Without `shape` the same binding fails at open with the error described above: "1456 of the 3526 images ...
  state no `height` and `width` in pixels (in their place, (height, width): number of images = {(0, 0): 1456}),
  e.g. ['002071.png', ...]", the other entries' `{(1024, 1024): 2070}`, the polygons' span x -2.03..1031.55,
  y -4.42..1025.3, and `002071.png`, `002799.png` and `003526.png` each "a PNG of height 1024, width 1024".
- Plane 0 (`000001.png`, an entry of 1024 x 1024) and then plane 2070 (`002071.png`, an entry of 0 x 0) were
  read and compared, pixel for pixel, with a separate rasterisation that tests every pixel centre against every
  edge of every polygon read from the JSON with `json.load`: equal. So were 60 more planes drawn at random (25
  with a stated size, 35 without) with all categories, and 20 of them with `categories: [Metaphase]` and with
  `[Atypical]`.
- All 2070 planes whose entries state a size equal the planes `coco-url-polygons-krokicki-30` gives for those
  images.
- Every plane of all seven label arrays was drawn (24,682 planes in 127 s). 5422 of the file's 5423 annotations
  have pixels: Prophase 799, Prometaphase 807, Metaphase 1199 of 1200, Anaphase 103, Telophase 298, Negative
  620, Atypical 1596. The one without is annotation 1791 on `001255.png`, a sliver of 6 points and 0.4 square
  pixels that encloses no pixel centre. Most planes of a category are background (Anaphase has an object on 102
  of the 3526 planes, Atypical on 1323).
- Outlines of the labels drawn over the tiles lie on the mitotic figures, on `000001.png` and on five tiles
  whose entries state no size (`002071`, `002072`, `002799`, `003101`, `003526`). `harness crop --n 6` with
  `harness verify` passed 6 of 6 crops, four of them from `002239.png`, and `harness preview` put the outline
  on the figure there too. (With the issue's record block alone `verify` reports "crop.json has no licence":
  that block has no `license`; the six crops were verified with a record that had one added.)
- 12 tiles were decoded while this was written: `000001`, `000002`, `001000`, `002070` are 8 bit RGB;
  `002071`, `002072`, `002500`, `002800`, `003000`, `003300`, `003525`, `003526` are 8 bit RGBA with alpha 255
  everywhere; all are 1024 x 1024. The other tiles' sizes were not read: the raw reader raises at the read of
  one that is not 1024 x 1024.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
