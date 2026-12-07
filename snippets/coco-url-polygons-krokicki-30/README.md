# coco-url-polygons-krokicki-30

Reads the polygon segmentations of MS COCO JSON files as label planes, one annotated image per z plane (no z
axis for one image), `uint16`, 0 = background. It is for COCO files that are **not beside their images**:

- the **urls are the COCO files**, one or several, each a plain url or a zip member (a glob is expanded);
- **`params.images` lists the annotated images**, exactly as the raw array's binding lists them.

So a COCO file may lie outside the zip that holds the images, and several COCO files may describe one image
folder (a train and a val file over `train_val_images/`). `coco-json-polygons` takes the images as its urls and
looks for one COCO file per image folder, inside the same container, which fits neither; `tiff-coco-polygons`
takes the COCO file as its url but reads one image per array and fills category ids.

No image is read: the grid of a plane is the `height` and `width` its `images` entry states.

Written for `livecell-phase-contrast-cell-segmentation` (issue #30): 5,239 phase-contrast TIFFs in two folders
of `images.zip`, and three COCO files (`livecell_coco_{train,val,test}.json`, 551, 97 and 261 MB, 1,662,447
polygons) at plain urls beside the zip.

## What a plane holds

- **Which image.** `params.images` is expanded (`io.expand`, sorted by name within a glob, binding order across
  urls), and plane k is the k-th image. An image is found by its **file name**, the last path step of its url as
  written, among the `images` entries of all the COCO files: the entry whose `file_name` has that last step.
  Where entries of one name lie in several folders (`a/x.tif`, `b/x.tif`), the ones whose whole `file_name` the
  url ends in are taken. An image with no entry raises. Entries that no image of `params.images` names are not
  used, so one COCO file may be bound in parts.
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
  ones has no pixel.
- **Axes** `zyx`, or `yx` for a single image. **dtype** `uint16`. **Voxel size** `None`: a COCO file states none.
  **Access** `plane`: any region of a plane costs the drawing of the whole plane (0.03 to 0.07 s on average for a
  520x704 LIVECell plane, 0.1 to 0.2 s for the one with 3015 cells); the last plane drawn is kept.

The drawing gives the same pixels as `coco-json-polygons` (same centre and even-odd rule, same order of
overlaps); it was compared with that snippet's painter on 764 LIVECell planes and 4000 random planes.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files, and an error of this snippet lists it.

- **`images`** (required): the urls of the raw array this label pairs with, copied from its binding entry,
  globs included. That is what makes the planes pair. A name the COCO files do not list raises with the number of
  such images, some of their names, and some of the `file_name`s the files do list. A url that is percent-encoded
  is compared as written, so `a%20b.tif` does not find the entry `a b.tif`.
- **urls**: the COCO files that list those images. Give every file that describes the folder (train and val);
  a file too many only costs its download and parsing, a file too few leaves images without an entry, which
  raises.
- **`repeated`**: only when open fails with "N of the M images have more than one `images` entry", see below.
- **`categories`**: the COCO category names to read. A name that is not exactly one category of a file raises
  with that file's `(id, name)` list. Without it every category is read.
- **`ids`**: `instance` (default) when each annotation is one object; `semantic` when the label is the class.
  With `semantic` the files used must give the chosen categories the same ids, else open fails with the ids of
  each.

### Repeated file names

A COCO file should list an image once. LIVECell's do not: 148 images (Huh7 and SKOV3) have **two** `images`
entries of the same `file_name` with different `id`s (and different V7 Darwin image numbers in `url`), each
with an annotation list of its own: 52 in `livecell_coco_test.json`, 65 in `train`, 1 in `val`, and 30 listed
once in `train` and once in `val`. The two lists are two separate annotations of the same cells, not two halves of one: drawn as two
masks they overlap (IoU 0.51 to 0.96 over the 148, median 0.91 in test and 0.86 in train_val). Painting both
would draw every cell twice, so one entry makes the plane.

Without `repeated` such a set raises; the error counts the file names and shows the first five with each
entry's id, annotation count and COCO file. `repeated: first` takes the first entry in the order of the urls and
then of each file's `images`, `repeated: last` the last. The other entries and their annotations are left out.
Before choosing, find out what the entries are: bind the label twice in a scratch binding, once with `first`
and once with `last`, and compare the planes of the names the error shows (`harness describe --binding` gives
the fraction of nonzero pixels and the number of ids per plane). Entries whose masks coincide are two
annotations of one image, and either may be taken. Entries whose masks do not overlap would be parts of one
annotation, or annotations of different images under one name; this snippet has no param that merges them,
and such a file needs a snippet of its own. The binding's `reasons` say what was found.

Two entries with the same `id` and the same `file_name`, height and width are one entry. Two entries with the
same `id` and different names raise for an image that needs either of them, because the file then does not
say whose the annotations of that `image_id` are.

## What raises, at open

Everything is checked at open, for every bound image, so a plane that cannot be drawn is not found only by the
crop that draws it:

- a url that is not JSON, or JSON without the lists `images`, `annotations` and `categories`;
- an `images` entry without `file_name` or without an integer or string `id`; a category without an integer
  `id` of its own and a `name`;
- images whose entries state different `height` and `width`, or none: the error gives each size and the number
  of images of it. Bind the images of each size as an array of their own;
- for an annotation of a bound image: a `category_id` that is none of the file's categories; a run-length (RLE)
  `segmentation` (`iscrowd` masks; this snippet reads polygons only); no polygon at all (a box-only annotation);
  a ring that is not an even number of 6 or more numbers; a coordinate that is not finite; an annotation wholly
  outside the image's width and height, which means the polygons were drawn on another frame;
- an image that needs an id above 65535 (more than 65535 annotations with `ids: instance`).

A faulty annotation of an image that is not bound raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`, into the dataset cache, so a later job of the same dataset does
not download it again) and parsed once at open, element by element: the text is held, one annotation at a time
becomes Python objects, and the coordinates go into flat arrays. Opening the two LIVECell label arrays fetched
909 MB and took 33 s here (most of it download), at a peak of 1.6 GB of memory for the whole smoke run;
`json.loads` of the 551 MB file alone took 3.2 GB. After open only the bound images' polygons are held.

## Known limits

- Polygons only: no RLE masks, no boxes, no keypoints.
- The images are not opened, so the grid is the COCO file's word. A COCO file whose `height` and `width` are
  not the image's shows as a label that does not match its raw (smoke's shape check) when the difference is in
  size, and not at all when width and height are merely stated for a rescaled image of the same size.
- An image is matched by its file name only. Two different images of one name in different folders are told
  apart only when the COCO `file_name`s carry those folders.
- All images of one array share one height and width.
- A plane is drawn through arrays as long as the summed pixel count of its annotations, some tens of bytes per
  such pixel while it is drawn: fine for images of some megapixels, not for whole-slide grids, for which
  `svs-coco-polygons` draws per region.
- Instance ids restart in every plane, and with `repeated` they number the chosen entry's annotations only.

## Example

`examples/livecell-phase-contrast-cell-segmentation.yaml`: both image folders of LIVECell's `images.zip` as two
raws read by `image-tiles-glob-krokicki-9` (`zyx` uint8, 1512 and 3727 planes of 520x704), each with its cell
instances: the test folder from `livecell_coco_test.json`, the train_val folder from `livecell_coco_train.json`
and `livecell_coco_val.json` together. Every image has exactly the entries described above, every annotation
is one ring of category `cell`, and an image holds up to 3015 cells. `repeated: first`, for the 148 images listed
twice; the files do not say which of an image's two annotations is the better one. The planes hold 1,647,950 of
the files' 1,662,447 annotations; 123 of them have no pixel of their own, lying wholly under smaller ones or
enclosing no pixel centre.

`harness smoke` passes (shapes 1512x520x704 and 3727x520x704 for raws and labels; 909,557,579 bytes fetched; the
only warnings are that `uint16` is not the record's label dtype `unknown`). `harness crop --n 6` made 6 crops
whose overlays put the outlines on the cells. Every plane of both label arrays was drawn once while the snippet
was written (5,239 planes in 170 s, none empty). The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
