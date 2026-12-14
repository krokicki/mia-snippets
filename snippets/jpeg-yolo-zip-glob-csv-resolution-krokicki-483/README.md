# jpeg-yolo-zip-glob-csv-resolution-krokicki-483

Reads 8-bit JPEG images with a YOLO box table beside each (`<FileName>.jpg`, `<FileName>.txt`), members of a zip
given as **member globs**, through the deposit's **CSV table of images**, and presents the images of **one
`Resolution` value** as one array, one image per z plane, or their box tables rasterised on the same planes.

It is for a set that the other JPEG and YOLO snippets cannot bind:

- the images come in **several sizes** (1024x768 and 2048x1536 in the example), so they are not one stack;
- the sizes are **interleaved along the file names**, so no glob separates them, and a list of the thousands of
  files to skip would need every JPEG header;
- the images also differ in **pixel size** (five magnification and camera settings in the example, 8x between the
  coarsest and the finest), which one array with one voxel size cannot say;
- the table that tells the images apart is served under a **url without a file name**
  (`https://ndownloader.figshare.com/files/42094881`), so it cannot be told by an extension.

The table has a row per image with its width, height and resolution (pixels per a fixed length). `resolution`
selects the rows of one value; in the table these are images of one width and height, so each Resolution value is
one array of one shape and one pixel size, with nothing padded. A binding has one raw and one label array per
value. z has no spatial meaning: plane k is the k-th selected row of the table, an image of its own.

`jpeg-yolo-zip-csv-resolution-krokicki-271` reads the same kind of set from a zip given whole and a table whose
url ends in `.csv`; this snippet takes the zip's files as globs and finds the table without its name. The pixels
and label planes of the two are the same.

## URLs

The same urls for a raw and its labels, in any order. Every url is expanded by `io.expand`, and each file it
stands for is told by the extension of its name (any case):

- **Images**: `<zip>::<folder>/*.jpg` (or `.jpeg`). A member `<FileName>.jpg` is the image of the table row
  `FileName`, in whatever folder it lies.
- **Box tables**: `<zip>::<folder>/*.txt`. A member `<FileName>.txt` is the box table of that row. One glob for
  both kinds (`<zip>::<folder>/*`) does as well, when it matches nothing else.
- **The table of images**: the one url that stands for neither, whatever it is called: a plain url, or a zip
  member that is not named `.jpg`, `.jpeg` or `.txt`. A header row, then one row per image, with the columns
  `FileName` (the member name without folder and extension), `Witdh`, `Heigth` (the deposit's spellings; `Width`
  and `Height` are read too) and `Resolution`, all whole numbers of pixels; the header's case does not matter
  and other columns are ignored. A UTF-8 byte order mark at the start is read. A repeated `FileName` raises.

When the urls do not sort out so (no image, no box table, no table of images or more than one url left over),
open raises and says how many files of each kind the urls stand for and which are left over. A zip given whole
instead of as globs is such a left-over url; where it is the only one, it is refused by its length (more than
64 MiB is not a table of images) before any of it is downloaded.

macOS sidecars (`._<name>`) are passed over. Every selected row must have exactly one image and one box table
among the files, for a raw and for a label array alike, so both have the same planes; open raises and names the
rows without a file, or the files that share a name. Files that no selected row names are not looked at.

Read by range, an array costs the zip's directory (once per job), the table (0.6 MB in the example) and one
member per plane read. `harness fetch` takes the globs member by member (21,430 requests in the example; figshare
answered about two a second here and refused none) and the table whole, and a job without the host then opens
and reads everything from the cache.

## Params

- `resolution` (whole number, needed by every array): the value of the table's `Resolution` column whose images
  the array holds. **Leave it out once**: the error lists what the table offers, for the example

  ```
  params.resolution is None; set it to one of the Resolution values of
  https://ndownloader.figshare.com/files/42094881, one array per value: 118 (805 images, 1024x768),
  239 (2572 images, 1024x768), 465 (3327 images, 1024x768), 476 (3168 images, 2048x1536),
  930 (843 images, 2048x1536)
  ```

  Bind one raw per value, and its label array with the same `resolution`. A Resolution whose rows differ in
  width or height raises and names the sizes; this snippet does not read such a table.
- `resolution_length_nm` (number, optional): the length, in nm, over which `Resolution` counts pixels: 100000
  when it is pixels per 0.1 mm. The voxel size is then `resolution_length_nm / resolution` on y and x. The table
  does not state its unit, so it is the binding's to give, from the deposit's paper or description, with the
  source in `reasons`; check it against the size of what the images show. Without it the voxel size is `None`.
  Give a raw and its labels the same value.
- `boxes` (`instance` or `semantic`): makes the array the box tables. `instance` fills each box with its 1-based
  row number in its table (ids restart in every plane); `semantic` fills it with its class id + 1. Leave it out
  for the images.
- `classes` (list, required with `boxes`): the class names in class id order, the first is id 0. They come from
  the record or the deposit's description; a YOLO table holds ids only. A table with an id past the list raises
  (the first table at open, each other one at `read`), naming the ids it uses and their box counts, in both
  modes.

No param needs `harness describe`: the choices of `resolution` are in the snippet's own error, and `classes` are
names that only the deposit's documents hold (a YOLO table has ids; the error of an id past the list says which
ids a table uses). The url of the table of images is the deposit's other file; `harness list` shows a zip's
folders for the globs.

## What it returns

- **Images.** `zcyx`, `(images, 3, height, width)` uint8 for colour JPEGs, the samples R, G, B as decoded;
  `zyx` for grey JPEGs. The first image's header decides which, and every other image must agree. Values are the
  file's, unchanged.
- **Box tables.** `zyx`, `(images, height, width)` uint16, 0 for background. Height and width are the table of
  images' `Heigth` and `Witdh` for the chosen Resolution. A box covers every pixel it touches: its edges
  `(x_center ± width / 2) * image width` and `(y_center ± height / 2) * image height` are moved outwards to pixel
  boundaries. Boxes are painted largest first, so where they overlap the smaller one is on top (file order
  breaks ties) and a pixel carries one value. An empty table is an all-background plane.
- **A box that reaches past the image edge is cut to the image.** There is no limit to set or to measure: the
  box of an object that the border cuts commonly reaches out of the image, by a pixel or by tens of pixels. In a
  sample of 300 of the example's 10,715 tables (60 per Resolution), 1,409 of 26,926 boxes do (5.2 %, in 275 of
  the tables), by 1 to 18 px, every one with its centre inside the image. What is left inside is painted. A box
  with nothing inside the image, or without width or height, is not a box of the image and raises, naming the
  file, the box and its pixels.
- **The grid of a label plane is the table's, not the JPEG's.** A label plane reads its box table only (a few
  kB), not its image (about 1 MB). The image's size is checked where the image is read: a JPEG whose header is
  not the width and height of its table row raises at the raw's `read`, naming the file, and nothing is cut or
  padded. The harness reads a crop's raw as well as its labels, so a mismatch cannot pass unseen.
- **Access.** `plane`: a JPEG is decoded whole, whatever region is asked for, and a box table is painted whole;
  the last plane made is kept, so the c planes and the boxes of one image cost one read. Each plane is one zip
  member, staged whole by `io.fetch` (one request for its header and data, inflated and CRC-checked, cached).
  `open_array` reads the table, the zip's directory and the array's first file: the first image, whose header
  is parsed and not decoded, or the first box table.
- **Voxel size.** `{"y": nm, "x": nm}` from `resolution_length_nm / resolution`, else `None`. A JPEG's own
  density (JFIF, Exif) is a print size and is not read.

## Limits

- 8-bit grey or 3-component JPEGs only; a 4-component (CMYK) file raises.
- An image with an Exif orientation of 2..8 raises at the raw's `read`: its stored pixels are turned against the
  picture an annotation tool showed, and this snippet does not turn boxes (`jpeg-yolo-boxes-2` does). No tag,
  0 and 1 are read as stored.
- YOLO box rows only (five fields). A row with more numbers (a polygon) or a field that is not a finite number
  raises, naming the file and line.
- A table of images that is a zip member named `.txt` is taken for a box table; one longer than 64 MiB is
  refused. One table per array.
- Tested on the members of one zip. `io.expand` also expands a glob over an HTTP directory index
  (`<dir>/::*.jpg`), and such files sort out by their names in the same way, as the index spells them
  (percent-encoded); that was not tested on a real host.
- Boxes are cut to the image without a limit, so a table drawn on another image is refused only where a box
  falls outside the image altogether. Pairing is by file name alone.
- More than 65,535 boxes in one table raise (uint16 ids).
