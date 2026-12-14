# coco-rle-planes-krokicki-530

Reads the **run-length masks (RLE)** of MS COCO JSON files as label planes, one annotated image per z plane (no
z axis for one image), `uint16`, 0 = background:

- the **urls are the COCO files**, one or several, each a plain url or a zip member `<zip url>::<member>` (a
  glob is expanded);
- **`params.images` lists the annotated images**, as the raw array's binding names them.

It exists because the COCO snippets that stack many images (`coco-url-polygons-krokicki-30`,
`coco-json-polygons`) read polygon rings and refuse a run-length `segmentation`, and the one reader of run-length
masks, `png-7z-coco-rle-krokicki-216`, refuses a `<zip url>::<member>` url and gives one image per array.

No image is read: the grid of a plane is the `height` and `width` its `images` entry states.

Written for `zenodo-15765514-maskterial-2d-material-flakes` (issue #530): 4,537 microscope JPEGs of 1200 x 1920
in the `train_images/` and `test_images/` folders of eight zips, each zip with its COCO files under
`RLE_annotations/`.

## What a plane holds

- **Which image.** `params.images` is expanded (`io.expand`, sorted by name within a glob, binding order across
  urls), and plane k is the k-th image. An image is found by its **file name**, the last path step of its url as
  written, among the `images` entries of all the COCO files: the entry whose `file_name` has that last step.
  Where entries of one name lie in several folders (`a/x.jpg`, `b/x.jpg`), the ones whose whole `file_name` the
  url ends in are taken. An image with no entry raises. Entries that no image of `params.images` names are not
  used, so one COCO file may be bound in parts.
- **Which annotations.** The `annotations` of the entry's own COCO file whose `image_id` is the entry's `id`, in
  file order, of the categories `categories` names (all without it). **An entry without annotations is a
  background plane.**
- **Masks.** `segmentation` is `{"size": [height, width], "counts": ...}`: the lengths of runs of zeros and ones
  in turn, zeros first, **down the columns** of the image (column-major). `counts` is either a list of whole
  numbers, or the string pycocotools packs them into, which is unpacked as `rleFrString` does: 5 bits a
  character, a continuation bit and a sign bit, and from the fourth number on a difference to the number two
  before. The two kinds may be mixed in one file. `size` must be the entry's height and width and the lengths
  must add up to height x width.
- **Values.** `ids: instance` (default): the annotation's 1-based number among the read annotations of its
  image; ids restart in every plane. `ids: semantic`: its COCO `category_id`.
- **Overlapping masks.** A plane holds one id per pixel. Where masks overlap, **the one covering fewer pixels is
  on top, of equals the later in the file** (the rule of `coco-url-polygons-krokicki-30` and
  `png-7z-coco-rle-krokicki-216`). A mask wholly under masks no larger than itself has no pixel in the plane and
  its number is then missing from the ids; so is the number of a mask without a pixel of its own.
- **Axes** `zyx`, or `yx` for a single image. **dtype** `uint16`. **Voxel size** `None`: a COCO file states none.
- **Access** `plane`. A read decodes the run lengths of the plane's masks and paints **only the columns of the
  region asked for** (a run goes down whole columns, so a region costs its columns at full height, not the
  plane); masks that do not reach those columns are passed over. The columns last painted are kept, so a region
  inside them costs nothing more.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files, and an error of this snippet says it.

- **urls**: the COCO file (or files) that list the images of this array. One file per array, unless several
  files list different images of one folder (a train and a val file over one folder). Files that annotate the
  same images, such as variants of one annotation, are arrays of their own: an image with an entry in two of the
  urls raises.
- **`images`** (needed): the urls of the raw array this label pairs with, as its binding names them, globs
  included. That is what makes the planes pair. For a raw bound as a zip url with a `glob` param
  (`jpeg-zip-glob`), write the two as one glob url, `<zip url>::<glob>`: it expands to the same members in the
  same name order. Bind without it once to see what the files hold: the error gives, for each COCO file, the
  number of `images` entries, the first file names, their (height, width), the number of annotations, how many
  images have any, and the categories as (id, name). A name the COCO files do not list raises with the same
  account. A url that is percent-encoded is compared as written, so `a%20b.jpg` does not find the entry
  `a b.jpg`.
- **`ids`**: `instance` (default) when each annotation is one object; `semantic` when the label is the class
  (the categories are then the classes, as that error lists them). With `semantic` the files of one array must
  give the chosen categories the same ids, else open fails with the ids of each.
- **`categories`**: the COCO category names to read, from the same list. A name that is not exactly one category
  of a file raises with that file's `(id, name)` list. Without it every category is read, and with `ids:
  instance` the `category_id`s are then not looked at.

## What raises, at open

Everything is checked at open, for every bound image, so a plane that cannot be painted is not found only by the
crop that reads it:

- a url that is not JSON, or JSON without the lists `images` and `annotations` (`categories` is read where it is
  there, and needed only by `ids: semantic` and `categories`);
- an `images` entry without `file_name` or without an integer or string `id`; a category without an integer `id`
  of its own and a `name`; an image whose entry shares its `id` with an entry of another file name;
- an image of `params.images` with no entry, or with more than one (the error shows each entry's id, annotation
  count and COCO file);
- images whose entries state different `height` and `width`, or none: the error gives each size and the number
  of images of it. Bind the images of each size as an array of their own;
- for an annotation of a bound image: a `segmentation` that is polygon rings (those are for
  `coco-url-polygons-krokicki-30`) or has no `size` and `counts`; a `size` that is not the entry's
  `[height, width]`; run lengths that are not whole numbers, are below 0 or do not add up to height x width; a
  packed string with a character outside its 64, one that ends inside a number, or a number of more than 7
  characters (a 32 bit run length takes no more); `iscrowd` set, with `ids: instance` (one mask over a group of
  objects is not an instance; `ids: semantic` reads it as a region of its category); with `ids: semantic` or
  `categories`, a `category_id` that is none of the file's categories;
- an image that needs an id outside 1..65535 (more than 65535 annotations, or such a category id).

A faulty annotation of an image that is not bound raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`; a zip member is fetched by itself, not with its zip) and
parsed once at open, element by element: the text is held, one annotation at a time becomes Python objects, and
what is kept of it is its run lengths as the file gives them (the packed string, or the list as an array). Open
decodes every bound mask once to check it; a read decodes the masks of its plane again. Here, the
80 opens of the check below (the 52 COCO files of the example's zips, 16 MB, 44,118 masks) took 4.4 s together,
and painting a whole 1200 x 1920 plane took 3 ms on average.

## Known limits

- Run-length masks only: no polygons, no boxes, no keypoints. A file that mixes polygons and run-length masks
  within the bound images is refused.
- The images are not opened, so the grid is the COCO file's word. A COCO file whose `height` and `width` are
  not the image's shows as a label that does not match its raw (smoke's shape check).
- An image is matched by its file name only. Two different images of one name in different folders are told
  apart only when the COCO `file_name`s carry those folders.
- All images of one array share one height and width.
- A file name with several `images` entries raises; there is no param that chooses among them.
- Overlapping masks are flattened by the one rule above, in both `ids`. The dataset's own class PNGs flatten the
  few overlaps of the example otherwise (below).
- Instance ids restart in every plane.
- The decoding was checked against a line-by-line transcription of pycocotools' C code (`rleFrString`,
  `rleDecode` in `maskApi.c`), not against the library itself, which the test environment does not hold, and
  against the dataset's own mask PNGs (below).
- Lists of numbers as `counts`, `categories`, several COCO files in one array, a single image (`yx`), folders in
  `file_name`, crowd masks and the error paths were exercised on synthetic input only; the example's files hold
  packed strings throughout, `iscrowd` 0, and one entry per image.

## Example

`examples/zenodo-15765514-maskterial-2d-material-flakes.yaml`: Zenodo 15765514, the MaskTerial datasets. The
eight `Real_<material>.zip` each hold `train_images/` and `test_images/` (JPEG, 1200 x 1920 RGB),
`*_semantic_masks/` (class PNGs) and `RLE_annotations/`. The binding is the issue's draft (16 raws read by
`jpeg-zip-glob`, each with its class PNGs read by `png-zip-grey-glob-krokicki-92`) plus, for every raw, the
flake instances of `RLE_annotations/<split>_annotations_300.json` read by this snippet.

Measured on all 52 COCO files at the top of the eight `RLE_annotations/` folders (the `<n>_shot/run_<k>/`
few-shot subsets were not read):

- **The files.** Every zip has `{train,test}_annotations_300.json` (one category `foreground`) and
  `{train,test}_annotations_with_class_300.json` (the same masks with layer classes: `1-Layer` .. `4-Layer` in
  the three graphene zips, three classes in hBN_Thin, WSe2 and WSe2L, two in MoSe2, one in WS2). GrapheneL and
  WSe2L also have `_200` and `_full` variants of both, GrapheneH of the `_with_class` file only. Every
  `segmentation` is a packed string on `size` [1200, 1920], `iscrowd` is 0 throughout, every image of a folder
  has exactly one `images` entry (`<uuid>.jpg`) and every entry's image is in the folder.
- **The masks.** The 52 files hold 44,118 masks and none is empty. Every plane this snippet reads from them
  (31,077: each file with `ids: instance`, the `_with_class` files with `ids: semantic` as well) equals a
  separate painting of the same annotations by a plain transcription of pycocotools' decoder. 79,097 of the
  65,668,179 labelled pixels (0.12%) lie in more than one mask, on 3,021 planes, and every mask keeps a pixel
  of its own in its plane. The files' `area` is not the mask's pixel count (it has halves and is 0.80 to 1.04
  times the count in the 80 masks looked at: an outline's area), so it was no check, and it is not read.
- **Against the dataset's PNGs.** The masks of the `_300` files cover exactly the nonzero pixels of the
  `*_semantic_masks` PNGs: all 63 planes of MoSe2 train and the first 40 of GrapheneL train, pixel for pixel
  (GrapheneL's `_200` and `_full` files differ from the PNGs on 6 and 14 of those 40 planes: they add smaller
  flakes). With `ids: semantic`, `train_annotations_with_class_300.json` gives the PNGs' class values exactly on
  all 63 MoSe2 planes and on 37 of the 40 GrapheneL planes; the other 3 differ on 140 pixels, where flakes of
  different classes overlap and the PNG keeps another one than the smaller.
- **The bound planes.** The 16 `_300` files give 4,537 planes with 8,305 flakes: 3,393 planes have flakes and
  1,144 are background (images without annotations). 14,312,336 pixels are labelled, 0.14% of all; 11,936 of
  them lie in more than one mask, on 417 planes.

`harness smoke` passes on the binding, opened from `zenodo.org`: 16 raws of n x 3 x 1200 x 1920 and 32 labels of
n x 1200 x 1920 (n from 53 to 1,362, 4,537 in all), no errors, and as its only warnings that `uint16` is not the
record's label dtype (`uint8`, `unknown`), once for each of this snippet's 16 arrays. It fetched 48,197,101
bytes in a run whose cache already held the COCO files and 103 of the PNGs, and took 8.6 minutes, most of them
waiting out Zenodo's 429 answers.

`harness crop --n 4` made 4 of 4 crops: two placed on an annotation, with two flakes each, and two drawn at
random that are background in both labels. In all four the nonzero pixels of this snippet's label are exactly
those of the class PNG's crop, and the one overlay looked at puts the outlines on faint thin flakes. `harness
verify` then found one thing, `crop.json has no licence`: the record as the issue quotes it carries none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
