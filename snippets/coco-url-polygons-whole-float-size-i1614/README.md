# coco-url-polygons-whole-float-size-i1614

Reads the polygon segmentations of MS COCO JSON files as label planes, one annotated image per z plane (no z
axis for one image), `uint16`, 0 = background. It is for COCO files that are **not beside their images**:

- the **urls are the COCO files**, one or several, each a plain url or a zip member (a glob is expanded);
- **`params.images` lists the annotated images**, exactly as the raw array's binding lists them.

No image is read: the grid of a plane is the `height` and `width` its `images` entry states.

It supersedes `coco-url-polygons-krokicki-30` and reads everything that snippet reads, with the same params and
the same pixels (its parser and painter are that snippet's, unchanged). Two things are new:

1. **A height or width written as a float of a whole-number value is a pixel size.** `"height": 512.0` is 512
   pixels. An exporter that computes an image's size writes it so, and the old
   snippet refused it ("the images of one array need one `height` and `width` in pixels ... {(512.0, 512.0):
   15}"), as `coco-json-polygons-i480`, `coco-file-name-polygons-category-names-i1533` and `tiff-coco-polygons`
   do. A size with a fraction (`512.5`) still raises: it is not a number of pixels, and rounding it would move
   the grid.
2. **`ids: class`**, a class fill for files whose category ids start at 0. `ids: semantic` paints the COCO
   `category_id`, so a category of id 0 would be painted as background; that raises, as before. With `ids:
   class` a pixel holds the 1-based place of its category's name in `categories`.

Written for `zenodo-8199395-tio2-wo3-haadf-stem-aggregates` (issue #1614): HAADF-STEM images of TiO2 / WO3
nanoparticle aggregates, 512x512 TIFFs in folders of two zips, each folder with a COCO file in another folder
of its zip (`json/<split>/COCO/annotation_COCO[_large].json`). The COCO file of the 15 experimental images
states `"height": 512.0, "width": 512.0`, and all the files have the categories `(0, 'Ti')` and `(1, 'W')`.

## What a plane holds

- **Which image.** `params.images` is expanded (`io.expand`, sorted by name within a glob, binding order across
  urls), and plane k is the k-th image. An image is found by its **file name**, the last path step of its url as
  written, among the `images` entries of all the COCO files: the entry whose `file_name` has that last step.
  Where entries of one name lie in several folders (`a/x.tif`, `b/x.tif`), the ones whose whole `file_name` the
  url ends in are taken. An image with no entry raises. Entries that no image of `params.images` names are not
  used, so one COCO file may be bound in parts.
- **Which grid.** The entry's `height` and `width`: an integer above 0, or a float above 0 without a fraction,
  read as that integer. All images of one array state one size (512 and 512.0 are one size).
- **Which annotations.** The `annotations` of the entry's own COCO file whose `image_id` is the entry's `id`, in
  file order, of the categories `categories` names (all without it). An entry without annotations is a
  background plane.
- **Pixels.** `segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image, x right and y
  down, the image spanning `[0, width] x [0, height]`. Pixel (y, x) belongs to an annotation when its centre
  (x + 0.5, y + 0.5) is inside one of the annotation's rings, each closed and filled by the even-odd rule. A ring
  that leaves the grid is cut at its border.
- **Values.** `ids: instance` (default): the annotation's 1-based number among the read annotations of its
  image; ids restart in every plane. `ids: semantic`: its COCO `category_id`. `ids: class`: the 1-based place
  of its category's name in `categories`. Where annotations overlap, the one covering fewer pixels is on top,
  of two equal ones the later in the file; an annotation wholly under smaller ones has no pixel.
- **Axes** `zyx`, or `yx` for a single image. **dtype** `uint16`. **Voxel size** `None`: a COCO file states none.
  **Access** `plane`: any region of a plane costs the drawing of the whole plane (under 0.02 s for a 512x512
  plane of the experimental file, which has up to 316 polygons); the last plane drawn is kept. `read` returns the region it is
  asked for, cut from that plane.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files, and an error of this snippet lists it.

- **`images`** (required): the urls of the raw array this label pairs with, copied from its binding entry,
  globs included. That is what makes the planes pair. A name the COCO files do not list raises with the number of
  such images, some of their names, and some of the `file_name`s the files do list. A url that is percent-encoded
  is compared as written, so `a%20b.tif` does not find the entry `a b.tif`.
- **urls**: the COCO files that list those images. Give every file that describes the folder (train and val);
  a file too many only costs its download and parsing, a file too few leaves images without an entry, which
  raises and says how many images the files given do list. (Here `json/val/COCO/annotation_COCO.json` lists 230
  of the 5,500 val images and `annotation_COCO_large.json` all of them; the error of the first says so.)
- **`repeated`**: only when open fails with "N of the M images have more than one `images` entry", see below.
- **`categories`**: the COCO category names to read. A name that is not exactly one category of a file raises
  with that file's `(id, name)` list, which is where the names are chosen from: bind once with any name and read
  the list from the error. Without it every category is read.
- **`ids`**:
  - `instance` (default) when each annotation is one object. For one instance label per class, bind the same
    urls once per category (`categories: [Ti]`, `categories: [W]`): each array numbers its own annotations.
  - `semantic` when the label is the class and the files' category ids are the values wanted. The ids of the
    annotations read must be 1..65535 and the files used must give the chosen categories the same ids, else
    open fails with the ids of each. An annotation of category id 0 raises with the file's categories and names
    the two ways out. A category of id 0 that no bound image's annotation carries (an exporter's unused
    supercategory) does not stop it.
  - `class` when the label is the class and a category has id 0, or the files do not agree on their ids.
    `categories` is then required and its order gives the values: `categories: [Ti, W]` paints Ti as 1 and W
    as 2, whatever ids the files state. Without `categories` open fails and lists the files' category names.
    The binding's `segmentation_type` is then `semantic`, and its reasons say which value is which class.

### Repeated file names

A COCO file should list an image once. Where a file name has two `images` entries with different `id`s, each
with an annotation list of its own (LIVECell has 148 such images, two separate annotations of the same cells),
painting both would draw every object twice, so one entry makes the plane.

Without `repeated` such a set raises; the error counts the file names and shows the first five with each
entry's id, annotation count and COCO file. `repeated: first` takes the first entry in the order of the urls and
then of each file's `images`, `repeated: last` the last. The other entries and their annotations are left out.
Before choosing, find out what the entries are: bind the label twice in a scratch binding, once with `first`
and once with `last`, and compare the planes of the names the error shows (`harness describe --binding` gives
the fraction of nonzero pixels and the number of ids per plane). Entries whose masks coincide are two
annotations of one image, and either may be taken. Entries whose masks do not overlap would be parts of one
annotation, or annotations of different images under one name; this snippet has no param that merges them,
and such a file needs a snippet of its own. The binding's `reasons` say what was found.

Two entries with the same `id` and the same `file_name`, height and width are one entry (512 and 512.0 being
the same height). Two entries with the same `id` and different names raise for an image that needs either of
them, because the file then does not say whose the annotations of that `image_id` are.

## What raises, at open

Everything is checked at open, for every bound image, so a plane that cannot be drawn is not found only by the
crop that draws it:

- a url that is not JSON, or JSON without the lists `images`, `annotations` and `categories`;
- an `images` entry without `file_name` or without an integer or string `id`; a category without an integer
  `id` of its own and a `name`;
- images whose entries state different sizes, or a `height` or `width` that is not a whole number of pixels
  above 0: a float with a fraction, 0, a negative number, a string, `true`, `null`, or none at all. The error
  gives each stated (height, width) and the number of images of it. Bind the images of each size as an array of
  their own; a size with a fraction or without a value is one this snippet cannot draw on;
- `ids: class` without `categories`; a name in `categories` that is not exactly one category of a file;
- for an annotation of a bound image: a `category_id` that is none of the file's categories; with `ids:
  semantic`, a `category_id` outside 1..65535; a run-length (RLE) `segmentation` (`iscrowd` masks; this snippet
  reads polygons only); no polygon at all (a box-only annotation); a ring that is not an even number of 6 or
  more numbers; a coordinate that is not finite; an annotation wholly outside the image's width and height,
  which means the polygons were drawn on another frame;
- an image that needs an id above 65535 (more than 65535 annotations with `ids: instance`).

A faulty annotation of an image that is not bound raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`, into the dataset cache, so a later job of the same dataset does
not download it again) and parsed once at open, element by element: the text is held, one annotation at a time
becomes Python objects, and the coordinates go into flat arrays. After open only the bound images' polygons are
held. A label array per category of one COCO file parses that file once per array. The example binding's eight
label arrays over four COCO files open in about three minutes here (`harness smoke`, 270,301,222 bytes fetched
for all twelve arrays; the train file, 24,000 images, parses in about 15 s).

## Known limits

- Polygons only: no RLE masks, no boxes, no keypoints.
- The images are not opened, so the grid is the COCO file's word. A COCO file whose `height` and `width` are
  not the image's shows as a label that does not match its raw (smoke's shape check) when the difference is in
  size, and not at all when width and height are merely stated for a rescaled image of the same size. Look at
  an overlay (`harness crop` and `harness preview`) before trusting a new file.
- A size with a fraction is refused, not rounded.
- An image is matched by its file name only. Two different images of one name in different folders are told
  apart only when the COCO `file_name`s carry those folders.
- All images of one array share one height and width.
- A plane is drawn through arrays as long as the summed pixel count of its annotations, some tens of bytes per
  such pixel while it is drawn: fine for images of some megapixels, not for whole-slide grids, for which
  `svs-coco-polygons` draws per region.
- Instance ids restart in every plane, and with `repeated` they number the chosen entry's annotations only.
- With `ids: semantic` or `class`, where two annotations of different classes overlap, the smaller is on top;
  a pixel holds one class.

## Example and tests

`examples/zenodo-8199395-tio2-wo3-haadf-stem-aggregates.yaml`: the four image folders as four raws read by
`tiff-zip-glob-rgb` (`zyx` uint8; 24,000, 5,500, 5,500 and 15 planes of 512x512), each with two instance
labels from its folder's COCO file, `categories: [Ti]` and `categories: [W]`.

- `harness smoke` passes: raw and label shapes `[24000, 512, 512]`, `[5500, 512, 512]`, `[5500, 512, 512]` and
  `[15, 512, 512]`, no errors, 270,301,222 bytes fetched; the only warnings are that `uint16` is not the
  record's label dtype `unknown`.
- `harness crop --n 12` on the binding and `--n 6` on the experimental arrays alone made 18 crops, and
  `harness preview` puts the outlines on the particles in all 18. In each of the 15 crops that hold both
  classes the image is brighter under the W label than under the Ti label, as HAADF contrast has the heavier
  element.
- The experimental file (15 images, 1,562 annotations, each one ring: 1,074 Ti and 488 W) was drawn whole,
  per category and with all categories, and every plane is identical to (a) a second rasteriser written apart
  from the snippet's painter (pixel centres, even-odd, smaller on top) and (b) `coco-url-polygons-krokicki-30`
  on a copy of the file whose sizes are rewritten as integers. 1,072 of the 1,074 Ti annotations and all 488 W
  annotations have a pixel of their own; the two others lie wholly under smaller ones.
- `ids: class` with `categories: [Ti, W]` passes smoke on the train and on the experimental arrays, and
  `harness describe --binding` finds exactly the ids 1 and 2 on all 15 experimental planes; `ids: semantic`
  on the same files raises for category 0 `Ti` and names `ids: class`.
- Sizes on made-up files: `8.0 x 10.0` gives the planes of `8 x 10`; integer and float entries of one size are
  one grid; `8.5`, `0`, `0.0`, `-8.0`, infinity, NaN, `"8"`, `true`, `null`, a list and a missing size each
  raise with the stated sizes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
