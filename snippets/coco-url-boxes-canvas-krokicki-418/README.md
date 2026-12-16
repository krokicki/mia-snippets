# coco-url-boxes-canvas-krokicki-418

Reads the **bounding boxes** of MS COCO JSON files as label planes of filled boxes: one annotated image per z
plane, `uint16`, 0 = background. It is for COCO files that hold only `bbox` (no `segmentation`), for a **whole
set of images at once**, for images that **differ in size**, and for COCO files that are **not beside their
images**:

- the **urls are the COCO files**, one or several, each a plain url or a zip member (a glob is expanded);
- **`params.images` lists the annotated images**, the files of the raw array in its order;
- **`params.canvas`** is the raw array's canvas when the images differ in size.

No image is read: where a plane's boxes lie follows from the `height` and `width` its `images` entry states.

The catalog's other COCO readers do not fit such a set: `coco-url-polygons-krokicki-30` and `coco-json-polygons`
rasterise `segmentation` polygons and read no `bbox`; `svs-coco-boxes-i308` fills boxes, but for the one image
`file_name` names, so a set of 13,200 images would be 13,200 label arrays, each parsing the JSON again;
`coco-json-normalised-boxes-krokicki-44` reads centre boxes normalised to 0..1.

Written for `zenodo-15866298-chula-parasiteegg-11-boxes` (issue #418): 11,000 + 2,200 JPEGs of 13 sizes in two
zips, bound with `jpeg-zip-canvas-glob` on a 4032 x 3024 canvas, with `labels.json` (a deflated member of the
training zip, one folder above the images) and `test_labels_200.json` (a plain url, a FiftyOne export).

## What a plane holds

- **Which image.** `params.images` is expanded (`io.expand`: matches sorted by name within a glob, binding order
  across urls), and plane k is the k-th image. That is the order in which `jpeg-zip-canvas-glob` and the other
  glob readers stack their files. An image is found by its **file name**, the last path step of its url as
  written, among the `images` entries of all the COCO files: the entry whose `file_name` has that last step.
  Where entries of one name lie in several folders (`a/x.jpg`, `b/x.jpg`), the ones whose whole `file_name` the
  url ends in are taken. An image without an entry raises, and so does one that still has several. Entries that
  no image of `params.images` names are not used, so one COCO file may be bound in parts.
- **Which boxes.** The `annotations` of the entry's own COCO file whose `image_id` is the entry's `id`, in
  `annotations[]` order, of the categories `categories` names (all without it). Only `bbox` is read, and
  `category_id` where `ids: semantic` or `categories` asks for it; `segmentation`, `area` and `iscrowd` are not
  looked at. An entry without annotations is a plane of 0. An annotation of no image (`image_id` absent or
  null) is in no plane.
- **Where a box lies in its image.** `bbox` is `[x, y, width, height]` in pixels of the image, x to the right and
  y down from the image's corner (`bbox: xyxy` reads corners `[x1, y1, x2, y2]` instead). A pixel belongs to the
  box when its centre `(column + 0.5, row + 0.5)` lies in `[x, x + width) x [y, y + height)`. For whole-number
  edges that is the columns `x .. x + width - 1` and the rows `y .. y + height - 1`. The files this was written
  for hold whole numbers that passed through floating point (`862.0000000000001`, `182.99999999999997`; 2,616 of
  the 13,259 boxes have such a number and none a real fraction): the centre rule gives them the pixels of the
  whole number, where rounding the edges outwards would add a row or a column. A box is cut to its image
  (`height` and `width` of its entry), never to the canvas; a box with no pixel inside its image leaves none, and
  its instance number stays unused.
- **Where the image lies on its plane.** Without `canvas` every image states the same height and width and the
  plane is the image. With `canvas: [H, W]` an image of `h x w` is centred: its row 0 is plane row
  `(H - h) // 2` and its column 0 is plane column `(W - w) // 2`, and the plane is 0 outside the image. That is
  where `jpeg-zip-canvas-glob` puts the image's pixels, and with it the catalog's other canvas readers that
  centre (`png-zip-canvas-glob-krokicki-73`, `jpeg-png-zip-canvas-glob-krokicki-65`, `tiff-tiles-canvas-glob`,
  ...). A reader that puts images at the top left of its canvas (`jpeg-voc-zip-canvas-krokicki-28`) does not
  pair with this snippet.
- **Values.** `ids: instance` (default): the box's 1-based number among the read annotations of its image; ids
  restart in every plane. `ids: semantic`: its `category_id + category_offset`.
- **Overlap.** Boxes are painted largest first (by the pixels a box has before it is cut to the image), so where
  two overlap the smaller one is on top, of two equal ones the later in `annotations[]`. A box wholly under
  smaller ones has no pixel.
- **Axes** `zyx`; `yx` only for a single image without `canvas` (as `jpeg-zip-glob` and `image-tiles-glob` drop
  z for one file, while the canvas readers keep it). **dtype** `uint16`. **Voxel size** `None`: a COCO file
  states none.
- **Access `plane`.** The unit is one image's plane. It costs no bytes (the COCO files are staged and parsed at
  open) and a region of a plane is painted by itself, without the plane being built: a 256 x 256 read is a
  256 x 256 array. `plane` and not `chunk` because the harness looks for annotations on whole planes of a
  plane-access label and tests only the box it drew for a chunked one; on a canvas that is mostly fill, with one
  egg per image, the second finds nothing.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files, and an error of this snippet lists it.

- **`images`** (required): the files of the raw array this label pairs with, as urls. For a raw bound with
  member or directory globs as urls, copy them. For a raw bound as a zip url with a `glob` param
  (`jpeg-zip-canvas-glob`), write `<zip url>::<that glob>`: both list the zip's members matching the pattern
  (`fnmatch`, `*` crosses `/`), sorted by name. The harness then checks that label and raw have the same number
  of planes. A name the COCO files do not list raises with the number of such images, some of their names and
  some of the `file_name`s the files do list. A percent-encoded url is compared as written, so `a%20b.jpg` does
  not find the entry `a b.jpg`; zip member names are not encoded (`.../data/Hymenolepis nana_0001.jpg`).
- **urls**: the COCO files that list those images. A file too many only costs its download and parsing; a file
  too few leaves images without an entry, which raises.
- **`canvas`**: the `canvas` of the paired raw array, copied. Open without it first when the sizes are not
  known: a set whose images differ raises with every (height, width), the number of images of each, and the
  smallest canvas that holds them all, e.g. `{(672, 1280): 684, (960, 896): 700, (4032, 3024): 1685, ...} ... at
  least [4032, 3024]`. Those are the sizes the COCO file states; the canvas reader of the raw raises for an image
  that is in fact larger. An image larger than the canvas raises here too, naming it.
- **`ids`**: `instance` (default) when each box is one object; `semantic` when the label is the class.
- **`category_offset`**: only with `ids: semantic`. 0 is background, so every category's value must be 1 or
  more. COCO's own ids start at 1 and need no offset; files whose ids start at 0 (FiftyOne exports, both files
  of the example) need `category_offset: 1`. Open without it raises with the file's categories and the offset
  that fits: `The category ids run 0..10 ({0: 'Ascaris lumbricoides', ...}), so the values would run 0..10;
  category_offset: 1 makes them 1..11`. The offset is added to every id alike, so the binding's `reasons` state
  what each value means. With several COCO files the chosen categories must have the same ids and names in each.
- **`categories`**: the COCO category names to read. A name that is not exactly one category of a file raises
  with that file's `id: name` list. Boxes of other categories are left out and not numbered. Without it every
  box is read, and with `ids: instance` `category_id` is then not looked at at all.
- **`bbox`**: `xywh` (default) is COCO's own form. `xyxy` is for files that write corners (SlideRunner's
  exports). The file does not say which it uses. In a box-only file `area` tells: it equals
  `width x height` under the right reading (33276 = 177 x 188 for the first training annotation here). A box that
  comes out empty or reversed raises and asks whether `bbox` is right; corners read as `xywh` do not fail by
  themselves, they give boxes as wide as their `x2`.

## What raises, at open

Everything is checked at open, for every bound image, so a plane that cannot be painted is not found only by
the crop that reads it:

- a url that is not UTF-8 JSON, or JSON without the lists `images`, `annotations` and `categories`;
- an `images` entry without `file_name` or without a whole-number or string `id`; a category without a
  whole-number `id` of its own and a `name`; an element of `annotations` that is not an object;
- an image of `params.images` with no entry of its name, or with several; an image whose entry shares its `id`
  with an entry of another file name; an entry without `height` and `width` in whole pixels;
- images of differing size without `canvas`; an image larger than `canvas`;
- for an annotation of a bound image: a `bbox` that is not four finite numbers (an annotation with only a
  `segmentation` raises here: this snippet reads boxes), or is empty or reversed; with `ids: semantic` or
  `categories`, a `category_id` that is none of the file's categories;
- `ids: semantic` whose values would leave 1..65535; `category_offset` without `ids: semantic`; an image with
  more than 65535 boxes for `ids: instance`.

A faulty annotation of an image that is not bound raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`: a plain url, or just the member of a zip, into the dataset
cache) and parsed with `json.loads` at open; the globs of `params.images` cost the directory of their zip, which
the raw array reads as well. `harness smoke` of the example from an empty cache fetched 6.0 MB in all: the two
zip directories, the two COCO files (the 5.3 MB `labels.json` as its deflated member alone) and the first image
of the first raw. After open the array holds four whole numbers and a value per box; `read` costs no bytes.

## Known limits

- **The labels are boxes, not masks**: a filled rectangle around each object, drawn by an annotator, not the
  object's outline. Whether a binding may call that `instance` or `semantic` is a human's decision.
- The images are not opened, so the place of a box is the COCO file's word: `height` and `width` of the entry.
  A file whose sizes are not the images' shows as boxes off their objects when the images are centred on a
  canvas, and as a shape mismatch (smoke's check) without a canvas. For the example the stated sizes were
  compared with the decoded JPEGs for 46 images, at least two of every size in each zip.
- A box that reaches over its image's edge is cut there, and a box wholly outside its image leaves no pixel and
  raises nothing: such a box is a stray annotation, and one in thousands should not make the set unreadable.
  The training file of the example has 3 (see *Example*). A set where many boxes are outside has the wrong
  images or the wrong `bbox`; the snippet does not count them for you.
- A box thinner than a pixel that covers no pixel centre leaves no pixel.
- An image is matched by its file name only. Two different images of one name in different folders are told
  apart only when the COCO `file_name`s carry those folders. One name with two entries (an image annotated
  twice, as LIVECell's files have) raises; this snippet has no param that chooses.
- The whole document is parsed into Python objects at open, some ten times the file's size in memory. That
  suits box files (megabytes); `coco-url-polygons-krokicki-30` parses element by element for files of hundreds
  of megabytes.
- Instance ids restart in every plane, so an id says nothing across planes.
- Reading a z range stacks that many planes (24 MB each on a 4032 x 3024 canvas).
- `bbox: xyxy`, `categories`, the form without `canvas`, several COCO files for one array and plain image urls
  were exercised on synthetic files only; the example is `xywh` boxes on a canvas, one COCO file per array.
- Polygons, RLE masks and keypoints are not read.

## Example

`examples/zenodo-15866298-chula-parasiteegg-11-boxes.yaml`: Chula-ParasiteEgg-11 (Zenodo 15866298), brightfield
photographs of faecal smears with the eggs of 11 parasites, taken with several cameras and phones. Two raws
through `jpeg-zip-canvas-glob` on a 4032 x 3024 canvas: the 11,000 training JPEGs
(`Chula-ParasiteEgg-11.zip`, 13 sizes from 505 x 1546 to 4032 x 3024) and the 2,200 test JPEGs
(`Chula-ParasiteEgg-11_test.zip`, 9 sizes). Each has its boxes twice, by number (`instance`) and by species
(`semantic`, `category_offset: 1`: 1 = Ascaris lumbricoides ... 11 = Trichuris trichiura, the files' ids 0..10
plus one), from `labels.json` in the training zip and from `test_labels_200.json`.

What was checked while it was written:

- `harness smoke` passes: raws `(11000, 3, 4032, 3024)` and `(2200, 3, 4032, 3024)`, labels
  `(11000, 4032, 3024)` and `(2200, 4032, 3024)`; the only warnings are that `uint16` is not the record's label
  dtype `unknown`. `harness crop --n 8` made 8 crops, every other one placed on a box.
- Every plane of the four label arrays (26,400 planes) was read through the snippet, in the window that holds
  the image's boxes, and compared with a separate reading of the JSON files that paints pixel by pixel: the same
  values. 14,520 of the planes (all of both instance arrays, every tenth of the semantic ones) were also read
  whole: nothing is nonzero outside that window.
- The stated sizes equal the decoded JPEGs' for the 46 images looked at, and no JPEG carries an EXIF
  orientation. Laid over the pixels of those images, and in the overlays of 8 crops made by `harness crop`
  through both snippets, each box frames an egg.
- Training file: 11,031 boxes on 11,000 images (29 images have two or three). 98 boxes reach over their image's
  edge and are cut there. 3 more lie wholly outside their image, each the only box of its image, so the planes of
  `Opisthorchis viverrine_0012.jpg` (x -143..-44), `Opisthorchis viverrine_0143.jpg` (y 811..891 of 672 rows) and
  `Hookworm egg_0339.jpg` (y 763..885 of 756 rows) hold no box, although an egg is in the picture: the file's
  coordinates for them are wrong, not this reading. Test file: 2,228 boxes on 2,200 images (28 have two), 18 cut,
  none outside. No box of either file is hidden under another.
- The canvas costs what `jpeg-zip-canvas-glob`'s README says: 42% of the training array and 48% of the test
  array is image, the rest fill. The boxes cover 1.1% and 1.0% of the image pixels.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
