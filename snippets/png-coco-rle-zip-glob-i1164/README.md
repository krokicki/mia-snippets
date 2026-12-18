# png-coco-rle-zip-glob-i1164

Reads the **run-length masks** (COCO RLE) that one MS COCO JSON file holds for the images of a zip, as a label
array: one image per z plane, `zyx` `uint16`, 0 = background. The images are chosen by glob from the members of
the zip, and the COCO file is a member of the same zip.

It is the label side of a reader that gives one image per z plane in name order, such as `jpeg-png-zip-rgb-glob`:
with the same url and `glob`, plane k of both arrays is the same image.

It was written for a deposit (issue #1164) whose zip holds, per split, a folder of PNG images and an
`annotations.json` beside it in which every `segmentation` is `{size: [864, 1152], counts: "<packed string>"}`.
`png-7z-coco-rle-krokicki-216` reads such masks only from a COCO file at its own url, one image per array;
`jpeg-coco-polygons-zip-canvas-i431` reads a COCO member of a zip, polygons only.

## What it reads

- **URL**: one, the zip (`<zip url>`, the same url the raw array has). Not a member and not a glob: the images
  are named by `glob`, the COCO file by `annotations`.
- **Planes**: the members `glob` matches, sorted by name as strings. z is a stack of independent images, not
  depth; the z axis is there for one image too.
- **Matching**: a member's entry is the `images[]` entry whose `file_name` is the member's name or the end of it
  from a folder on: `0022.png`, `images/0022.png` and `test/images/0022.png` all name the member
  `coco_format/test/images/0022.png`. Names are compared as written.
  - A member **without an entry raises** at open (with the number of such members and some names): an image
    the file does not list is not known to be free of objects. A zip with one COCO file per split is bound as one
    array per split, each with the glob of its own folder.
  - An entry no member matches is ignored: it belongs to another array.
  - Two entries for one member, two members for one entry (one bare name in two folders), an entry whose `id`
    another entry has, and an entry without a `height` and `width` in pixels raise at open.
- **Grid**: the `height` and `width` the entries state. All images of an array must state one size: nothing is
  padded, and entries of several sizes raise with each size and its number of images. No image is read, so the
  size is the file's word; the harness compares the label's shape with the raw's when the two are paired.
- **Annotations**: the `annotations[]` whose `image_id` is the entry's `id`, in file order; of all categories, or
  of the ones `categories` names. An entry without annotations is a background plane. Annotations of an
  `image_id` that no bound entry has are not read.
- **Masks**: `segmentation` is `{size: [height, width], counts}`. `size` must be the entry's height and width.
  `counts` are the lengths of the runs of 0 and 1 in turn, 0 first, **down the columns** of the image: pixel
  (row y, column x) is at place `x * height + y`. They come as
  - a list of whole numbers (COCO's "uncompressed" RLE), or
  - the string pycocotools packs them into (`rleToString`): each number is a row of characters holding 5 bits
    each, lowest first, counted from `'0'`; bit 5 says another character follows, bit 4 of the last is the sign,
    and from the fourth number on a number is the difference to the one two before it.

  The lengths must be 0 or more and add up to height x width. A run of length 0 is allowed (a mask that starts
  at the first pixel has a first run of 0).
- **Values**: `ids: instance` gives each annotation its 1-based number among the read annotations of its image
  (ids restart in every plane), `ids: semantic` its `category_id`. Where masks overlap, the one covering fewer
  pixels is on top, of two equal ones the later in the file; a mask wholly under smaller ones has no pixel. An
  annotation whose mask has no pixel keeps its number.
- **Axes** `zyx`, **dtype** `uint16`, **voxel size** `None` (a COCO file states none). **Access** `plane`: any
  region of a plane costs painting the whole plane (the runs go down whole columns); the last plane painted is
  kept.
- **I/O**: open lists the zip (`io.list`: the tail of the zip, once) and fetches the COCO member whole
  (`io.fetch`, one request, CRC-checked by the harness), parses it and decodes the run lengths of every
  annotation of the bound images. `read` costs no bytes.

## Params

Both `glob` and `annotations` are needed. Neither is marked required in `snippet.yaml`, so that the snippet's own
error can say what the zip offers; nothing has to be known beforehand, and no other tool has to read the file.

| param | how it is chosen |
|---|---|
| `glob` | The raw array's glob. Left out, or matching nothing, the error lists every folder of the zip with its number of files by extension (`.../test/images/: 104 .png`). |
| `annotations` | The member name of the COCO file. Left out, or no member, the error lists the zip's `.json` members. |
| `ids` | `instance` (default) or `semantic` (the COCO `category_id`). |
| `categories` | Category names to read; default all. A name that is no category, or one without an annotation on the array's images, raises with the file's categories: name, id and number of annotations on the array's images. To see that list before choosing, open once with a name that cannot be a category, e.g. `categories: ['?']`. |

## What raises

- The url is a member (`<zip>::...json`), a glob or several urls.
- `glob` matches the COCO file itself.
- The member is not JSON, or has no `images`, `annotations` and `categories` lists (the error names the keys the
  file has).
- An annotation of a bound image whose `segmentation` is **polygon rings** (the coco polygon snippets read
  those), or anything else that is not `{size, counts}`; a `size` other than its image's; run lengths that are
  not whole numbers, are below 0 or do not add up to the image's pixels; a character outside the packed
  alphabet.
- `ids: instance` and an annotation with `iscrowd` set: one mask over a group of objects is no instance.
  `ids: semantic` reads it.
- An annotation whose `category_id` is none of the file's; with `ids: semantic`, a category id outside
  1..65535 (a category with id 0 that has annotations); with `ids: instance`, more than 65535 annotations on one
  image.

## Known limits

- One height and width per array, no canvas. Images of differing size need one array per size.
- The image files are not opened: a COCO entry that states another size than its image has is not noticed here,
  only by the harness's comparison of the label's shape with the raw's.
- `bbox` and `area` are not read and not checked against the masks. In the deposit of issue #1164 they do not
  equal the masks' own box and pixel count (the box differs by a pixel or two on most annotations and `area` is
  about 1% larger, as numbers taken from an outline would be), so a strict check would refuse a file whose masks
  are right.
- Instance ids are per plane: the same id on two planes is two objects.
- A COCO file with polygons for some annotations and RLE for others is not read.

## Tested on

`zenodo-13120679-hepg2-dic-cells` (`examples/`): 520 PNG images of 864x1152 in three split folders (312, 104,
104), each folder with its own COCO file; 12,198 annotations (11,236 `cell`, 962 `bad_cell`), all packed RLE,
`iscrowd` 0. Every one of the 520 planes, as instance ids, as category ids and with `categories`, equals a
separate decoding written from pycocotools' `rleFrString` and `rleDecode`. No two masks overlap anywhere, and
every annotation keeps at least one pixel. Read down the columns, a mask's box is within 2 pixels of its
annotation's `bbox` for 11,600 of the 12,198 annotations and within 5 for all but 22; read along the rows, it is
more than 5 pixels off for every one of the 306 tried (every 40th). The outlines of plane 0 of the test split
(`0022.png`) drawn over the image lie on the cells' borders and match the deposit's own `visualization/0022.jpg`,
class by class.
