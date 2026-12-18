# coco-category-boxes-tiff-planes-i971

Reads the `bbox` annotations of one MS COCO JSON as a label on the planes of a raw array that holds one image
file per z plane: each box filled on the plane of its image, **of every category or of the categories a binding
names**, as instance numbers or as category ids. It is a label only. The images are read by the raw array's own
snippet (`tiff-rgb-zip-sizes-glob-i412` in the example: single-page RGB TIFFs that are members of the zip the
JSON is in); this snippet reads no image file, so the image format does not matter to it.

It exists because the snippets that paint COCO boxes on a set of images either read JPEG or PNG themselves
(`jpeg-coco-category-boxes-zip-canvas-i542`, which refuses a TIFF) or order the planes by a number in the file
name (`png-json-boxes-numbers-i92`), and in the example that number repeats: `SNAP-003217-0030.tif`,
`SNAP-011924-0030.tif`, `SNAP-070250-0030.tif` and `SNAP-111629-0030.tif` are four images.

- **URLs.** First the COCO JSON: one file, a zip member (deflated or stored) or a plain URL, no glob. Then the
  image files, **written as the urls of the raw array the label pairs with**: a `<zip>::<glob>` or
  `<dir>/::<glob>` url, or the files one by one.
- **Planes.** The image urls in binding order, each glob expanded by `io.expand`, which sorts its files by name
  as a string. That is the order in which `tiff-rgb-zip-sizes-glob-i412` and the other glob readers take them,
  so plane k of the label is plane k of the raw. A file named twice raises.
- **Which image is which entry.** A plane is the `images[]` entry whose `file_name` has its file's name (the
  part after the last `/` or `\`), compared as text. Nothing is read from a number in the name. Where several
  entries have that name, the one whose `file_name` is the end of the file's path is taken; none or several
  raise. A file that `images[]` does not list raises and is named (so end a glob in the images' extension). An
  `images[]` entry without a file among the urls is not in the array. An entry needs a whole-number `id`,
  `height` and `width`, and an id that two entries share raises: an annotation names its image by id.
- **Shape.** `zyx`, `(files, height, width)`, with the one height and width that `images[]` state for the
  array's images. Several sizes raise, each listed with its files: bind the images of each size as an array of
  their own. The raw's snippet checks the files against that size; this one does not open them.
- **`boxes`** (needed): `instance` fills each box with its 1-based number among its image's **read** boxes, in
  `annotations[]` order (ids restart in every plane); `semantic` fills it with its `category_id`, the file's own
  id, which must be an id of `categories[]` in 1..65535.
- **`categories`**: a list of category names. Only the annotations of those categories are read; the others
  are neither painted nor counted, and what they hold is not looked at. Each name must be the `name` of exactly
  one entry of `categories[]` (matched exactly, case included). With it, an annotation of the array's images
  whose `category_id` is not an id of `categories[]` raises. Without it the boxes of all categories are read.
- **A box** is COCO's `[x, y, width, height]` in the image's pixels, x right and y down from the top left
  corner. It covers the pixels whose centre lies in it: rows `[ceil(y - 0.5), ceil(y + height - 0.5))`, columns
  `[ceil(x - 0.5), ceil(x + width - 0.5))`. The part beyond the image is cut; a box that keeps no pixel raises,
  as does a `bbox` that is not four finite numbers. Only read boxes are checked.
- **`rotated`**: for files in which some annotations were drawn as **rectangles turned against the image's
  axes**. Such an annotation's `segmentation` is one ring of four corners that is not upright, and its `bbox` is
  the upright box around it, which can be several times its size. `rectangle` fills the turned rectangle,
  `bbox` the bbox as written; every other annotation is its bbox either way. A file with such annotations among
  the read ones raises without `rotated`. The corners are taken as pixel indices (in the example an upright
  ring's corners are the first and last pixel of its bbox), so a pixel belongs to the rectangle when its index
  (x, y) lies in or on the ring: each row is filled from the leftmost to the rightmost point the ring has on it.
- **Overlap.** Annotations are painted in the order of the pixels they cover, most first, so of two that
  overlap the smaller one is on top, the later one in `annotations[]` among equals. An overlapped pixel carries
  one value. Categories bound as separate arrays do not hide one another.
- An image without a read annotation is a background plane. `area`, `iscrowd` and every other key are ignored.
- **The labels are boxes, not masks.** The array says where a box was drawn around an object, not where its
  outline is. Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`. Open reads the JSON whole (a deflated member is fetched and inflated by `io`) and the
  names of the image files (a zip's directory); `read` paints from memory and costs no bytes.
- **dtype** `uint16`. **Voxel size** `None`: COCO states none.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error states the choices:

- `boxes`: `instance` or `semantic`, from what the record says the annotation is. Left out or wrong, the error
  names the two.
- `categories`: give it when a class is to be left out, or when the record's classes should be labels of their
  own (one label array per class, each with one name). A wrong name (`categories: ['?']`) raises with the
  file's categories and the number of boxes each has on the array's images, e.g. `1: 'Other-phytoplankton'
  (794), 2: 'Non-phytoplankton' (1723), 3: 'Woronichinia' (233), 4: 'Spiroides' (58), 5: 'Dinobryon' (354)`.
- `rotated`: leave it out. If the read annotations include turned rectangles the error says how many, what
  share of their bboxes the rectangles fill and shows the first one; then choose `rectangle` for the shape the
  annotator drew, or `bbox` for upright boxes as an object detector uses them.
- The image urls: the raw's urls, unchanged. A glob that matches nothing raises with the container's folders as
  ready patterns and their file counts.

## Known limits

- One COCO file per array, and one size per array: no canvas, no padding.
- Every file of the urls must be listed in `images[]`. A COCO file that lists part of a folder (a split) needs
  image urls that stand for that part; a file that `images[]` does not list cannot be made a background plane.
- The planes follow the urls, not `images[]`: the label is right only beside a raw that takes the same urls in
  the same order. Whether a file holds the picture its `images[]` entry describes is not checked (no image is
  read); the raw's snippet checks the size.
- A category is chosen by its name, which must be unique in `categories[]`; there is no choice by id or
  `supercategory`. A named category without a box on the array's images gives background and no error.
- Instance numbers restart in every plane and depend on `categories`; they are not the file's annotation ids.
- `semantic` needs category ids in 1..65535; a file that numbers its categories from 0 is read with
  `boxes: instance`, one array per class.
- `segmentation` is read only to find and fill turned rectangles (one ring of four corners). Polygon outlines
  of any other corner count, several rings and RLE are ignored and the bbox is painted: such files belong to a
  polygon snippet. A four-corner ring that is no rectangle is filled as the quadrilateral it is (row by row
  between its leftmost and rightmost point), and a turned rectangle's pixels can lie a pixel outside its bbox
  where the file rounded the two differently.
- The whole JSON is parsed at open and every read annotation kept in memory; a plane is painted whole whatever
  the region, and reading a z range stacks that many planes.
- More than 65,535 read annotations on one image raise.
- Fractional boxes, boxes that reach past the image, repeated file names in several folders, files without
  `categories`, a plain-URL JSON and a directory glob were exercised on synthetic data only; the example is
  whole-number boxes inside their images, read from a deflated zip member.

## Example

`examples/zenodo-11126643-fmpd-freshwater-phytoplankton.yaml`: FMPD, 293 brightfield photographs of lake
phytoplankton (2080x1540 RGB TIFFs, members of one 2.1 GB zip) and `dataset/annotations.json`, a COCO file with
293 `images[]` entries, 3,162 annotations and five categories. The raw is `tiff-rgb-zip-sizes-glob-i412` on
`dataset/dataset/SNAP-*.tif`; the label is this snippet on the JSON and the same glob, `boxes: instance`,
`categories` the four phytoplankton classes (1,439 annotations; `Non-phytoplankton` is left out) and
`rotated: rectangle`. `SNAP-005459-0015.tif` is plane 1 and `SNAP-011924-0030.tif` plane 8, after it.

589 of the 3,162 annotations are turned rectangles (435 of the 1,439 read): the `segmentation` holds the four
corners, `area` the rectangle's area, and `bbox` the upright box around it, of which the rectangles fill 43%.
Drawn on `SNAP-003217-0030.tif`, the turned rectangle of annotation 3 frames a long diatom that lies at an angle,
and its bbox is nearly three times as large.

Every plane of the label, and of five other param combinations (`rotated: bbox`; `semantic` and `instance` of
all categories; `Dinobryon` alone; `Non-phytoplankton` alone as `semantic`), was read through the snippet from the real
`annotations.json` and the zip's member list and compared with a separate rasterisation (a per-pixel test of
every box against pixel centres, and of every turned rectangle by the sign of cross products): all 293 planes
are equal in each. `harness smoke` and `harness crop --n 4` (seed 1: 4 crops of 4, none rejected for content
or for lacking a label) ran against zenodo.org. In the crop of plane 22 (`SNAP-052731-0016.tif`) at x 1529 the
label begins at column 1535, the left edge of annotation 206 (Dinobryon, bbox [1535, 412, 508, 424]), with id
11, its number among that image's phytoplankton annotations, over a colony of Dinobryon cells. The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
