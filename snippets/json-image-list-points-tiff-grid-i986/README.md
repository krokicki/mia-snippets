# json-image-list-points-tiff-grid-i986

A label only. Reads the **point locations that one JSON file holds for a whole set of single-page TIFF images**
and draws them on the images' grids, one image per z plane. Written for `train.json` of the Mendeley dataset
`89s3ymz5wn` (A431 cells), which lists the nucleus locations of all 500 training images in one line of JSON:

```json
[{"img_id": 0, "mask_file": "masks_0000.tif", "locations": [[319, 333], [194, 392], ...], "image_file": "img_0000.tif"},
 {"img_id": 1, "mask_file": "masks_0001.tif", "locations": [[94, 139], ...], "image_file": "img_0001.tif"}, ...]
```

`locations` is a list of pairs, one per point, in pixels of the image `image_file` names. The label is a points
table, not a mask: it says where each nucleus is, not which pixels it covers.

Every other point reader of the catalog wants one annotation file per image
(`tiff-json-labels-points-zip-glob-i437`, `tiff-json-cell-cores-zip-glob-krokicki-313`) or a delimited table with
one point per row (`tiff-points-table-image-id-i419`). This one reads one shared JSON list with one entry per
image.

## Binding it

```yaml
- snippet: json-image-list-points-tiff-grid-i986
  urls: [<zip url>::train.json]                 # the one JSON file
  params:
    images: [<zip url>::train/img_*.tif]        # the urls of the raw it pairs with, copied
    order: row-column
    max_outside: 5
  pairs_with: 0
  segmentation_type: semantic
```

The url is a zip member (`<zip url>::<member>`) or a plain URL, exactly one file (a glob that matches one file
will do). `images` takes zip members, plain URLs and globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## What it gives

- **Planes.** The images `params.images` names, in that order, each with the entry whose `image_file` is the
  image's file name without folders (`train/img_0000.tif` and `"image_file": "img_0000.tif"`). Give `images` the
  urls of the image array exactly as its binding lists them, and plane k of the label is the points of plane k
  of that array. The order of the entries in the file plays no part.
- **Every image has an entry and every entry an image.** An image without an entry, or an entry without an
  image, raises at open with up to three names of each and what both sides hold. So do two images of one file
  name (an entry names its image without a folder) and two entries for one image.
- **Array.** `zyx` `uint8`; z is the image, also when there is only one. Each plane is on the grid of its own
  TIFF: the height and width come from that TIFF's header (the first image's at open, each other one's when its
  plane is first read; no pixel is decoded). All images must have the first one's height and width, and one that
  differs raises when its plane is read. A TIFF with more than one page is refused.
- **The file.** One JSON list; each entry an object with exactly the keys `img_id` (a whole number),
  `image_file` and `mask_file` (file names) and `locations` (a list of pairs of numbers; an empty list is an
  image without points). Anything else raises and says what the file holds, so nothing in it is dropped unseen.
- **`img_id` and `mask_file` are read and checked, not used.** An entry says three times which image it is: the
  number `img_id`, and the numbers in the names `image_file` and `mask_file` (`img_0007.tif`, `masks_0007.tif`:
  the last run of digits before the extension). The three must agree, or the entry raises with all three: the
  points are drawn on `image_file`, and a file where they part needs a reader that knows which one is right.
- **Placement.** Rows run down and columns right from the top-left pixel, 0-based. A pair marks pixel
  `(floor(row), floor(column))`: pixel `(i, j)` covers rows `[i, i + 1)` and columns `[j, j + 1)`.
  `order: row-column` takes a pair as `[row, column]` (`[y, x]`), `column-row` as `[column, row]` (`[x, y]`).
- **Values.** The pixel holding a point is 1, every other pixel 0 (bind as `semantic`: one class, id 1). 0 is
  "no point here", not "background". Two points in one pixel mark it once.
- **A point outside its image raises at open**, for every image at once: the error names the images that have
  more points outside than `max_outside` allows, with how many each has, the first such point, and what each
  order would put outside. `max_outside: n` lets up to n points of one image lie outside it: they mark nothing,
  being on no pixel of the image. They are not moved onto the edge.
- **Reading.** `open_array` reads the JSON file whole (it is the one file there is, and it says which images it
  covers) and the first image's header. `read` makes only the region it is asked for; the first read of a plane
  also reads that image's header. A stored member or a plain file is read by range, a deflated member is staged
  whole with `io.fetch`. `access` is `plane`.
- **Voxel size** is `None`: the JSON states none.

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows; nothing needs
`harness describe`.

- `images`: the `urls` of the raw the label pairs with, copied. Without it the error lists the images the file
  has entries for:

  ```
  params.images must be the list of the urls (globs included) of the TIFFs the points are on, as the image
  array's binding lists them, got None. <zip url>::train.json has 500 entries, for the images (image_file)
  ['img_0000.tif', 'img_0001.tif', 'img_0002.tif'] ... 'img_0499.tif' (500 in all)
  ```

- `order`: bind without it and the error states what the file offers:

  ```
  params.order must be one of ['row-column', 'column-row'], got None. It says which value of a pair is the row
  (down from the top) and which the column (to the right): 'row-column' is [row, column] = [y, x], 'column-row'
  is [column, row] = [x, y]. <zip url>::train.json has 123072 pair(s) in 500 entries, whose first values span
  0..511 and whose second values span -1..512; the first image is 512 rows by 512 columns (rows 0..511, columns
  0..511). Under each order - 'row-column' (rows 0..511, columns -1..512): 7 point(s) outside in 3 image(s), at
  most 5 in one (img_0209.tif); 'column-row' (rows -1..512, columns 0..511): 7 point(s) outside in 3 image(s),
  at most 5 in one (img_0209.tif)
  ```

  On images that are not square the order that keeps the points inside is the one. On square images, as here,
  the extents do not decide and the pixels must: draw the points on a crop under each order (`harness preview`)
  and take the one that puts them on the objects. A file that comes with masks decides it too (Tested on).
- `max_outside`: leave it out, and raise it only to what the error reports (`at most 5 in one`, and the list of
  images with their counts) when those are few stray points next to the image's edge. Many points outside is a
  wrong `order` or the wrong images, which this param must not hide.

## Known limits

- The JSON file is read and parsed whole in memory at open (1.5 MB here).
- Only the first image's header is read at open. An image of another size, or a file that is not a single-page
  TIFF, is found when its plane is read, so a binding is sure only after every plane was read (as was done for
  Tested on).
- Reading a plane reads its image's header. For a deflated zip member that stages the whole member; in a binding
  that also binds the images as raw it is a cache hit.
- Pairing is by file name without folders, so the images of one array must have distinct file names: two
  folders with the same names, each with a list of its own, are two arrays. For the same reason the snippet
  cannot tell a folder of other images that carry the same names: it is the binding that says which images the
  file is about.
- There is no disc around a point: one pixel per point. The points have no ids of their own: every marked
  pixel is 1.
- `column-row`, values with fractions, images that are not square, an image of another size, a file read by
  range (a stored member) and every refusal were run on synthetic files over a local stand-in for `io` only; the
  real file holds whole numbers for 512 x 512 images in deflated zip members, read with `row-column`. A plain
  URL and an HTTP directory glob were not run.

## Tested on

`mendeley-89s3ymz5wn-a431-weakly-annotated-cells` (examples/): the dataset's one zip (243,004,748 B, 1051
members), read from the S3 address of the record's sample urls. The binding also carries the 500 training
and 25 test images and their masks, read by `tiff-zip-glob-rgb` as the issue's draft bound them. `train.json`
and all 500 training images' headers were read, and every plane of the label through the snippet.

- **The zip.** All 1051 members are deflated, so `train.json` and each image are staged whole (`io.fetch`); a
  label plane's first read costs its image's member (526 KB), which the raw of the same binding has to fetch
  anyway.
- **The file.** One line of 1,465,725 characters: a list of 500 objects, each with exactly the four keys.
  `img_id` runs 0..499 in file order, and in all 500 entries `image_file` is `img_<img_id as 4 digits>.tif` and
  `mask_file` is `masks_<same>.tif`. 65 to 506 pairs per entry (median 240), 123,072 in all, every value a whole
  number; no entry is empty and no two points of an image share a pixel. All 500 pair with the 500 members
  `train/img_*.tif`; the 25 test images have no entry (their names, `img_0001.tif` to `img_0025.tif`, are also
  names of training images, so bind `images` to the `train/` glob only: the snippet raises on the test glob
  because 475 entries are then without an image).
- **Images.** All 500 headers read: single-page, 512 x 512.
- **`order: row-column`.** The images are square, so the extents (first values 0..511, second -1..512) do not
  decide. The dataset's own training masks do (`train/masks_NNNN.tif`, the weak foreground of the cells): read
  as `[row, column]`, 99.97 % of the points lie on mask foreground (all of them in 472 of the 500 images, at
  least 98.6 % in every image); with the values swapped 78.1 % do, which is what the foreground's share of the
  images gives any position (all of them in only 12 images, as few as 7.9 % in one). Looked at on the raw
  (`train/img_0000.tif`, `img_0001.tif` and the crops' overlays), the points as `[row, column]` sit in the dark
  nucleus of one cell each, and swapped they fall on membranes and on empty background. The raw's intensity
  alone is weaker evidence: the mean at the points over the mean of the foreground is 0.84 as `[row, column]`
  and 0.88 swapped, lower as `[row, column]` in 349 of the 500 images.
- **Points outside: 7 of 123,072, in 3 images, at most 5 in one**, hence `max_outside: 5`. All are one pixel
  past the left or right edge: `[53, -1]` in `img_0022.tif`, `[0, 512]` in `img_0099.tif`, and five with column
  512 in `img_0209.tif` (rows 324, 242, 195, 215, 149). They mark nothing. The 500 label planes hold 123,065
  marked pixels, one for every other point, and each plane equals the entry's pairs drawn directly from the
  JSON.
- **Points on the image's edge (the data's, not this snippet's).** 8,461 of the marked points lie on an
  outermost row or column, in 499 of the 500 images: 1,966 to 2,250 on each of the four edges, where a row or
  column inside the image holds about 235, and the eight or so rows and columns next to an edge hold fewer than
  that (30 to 62 in each of the two nearest). The deposit seems to locate a nucleus that the image's edge
  cuts on the edge itself; the seven points outside are the same kind, one pixel further. They are marked where
  the file puts them.
- **Regions.** On every one of the 500 planes a random 256 x 256 box, a stepped and a reversed slice, one row,
  one pixel and a slice past the edge equal the same selection of the whole plane; a stepped z range equals its
  planes stacked.
- **Harness.** `smoke` ok: raw `[500, 512, 512]`, `[25, 512, 512]`, labels `[500, 512, 512]`, `[25, 512, 512]`,
  `[500, 512, 512]`, no warnings and no errors. `crop --n 8` made 8 crops (none rejected for content or for want
  of a label, 12 for overlap), all from the training images; the points label of each holds exactly the JSON's
  points of its plane inside its box (85, 52, 53, 63, 23, 60, 116 and 78 marked pixels), and `preview` shows
  them in the nuclei. `verify` found nothing but `crop.json has no licence` on all 8: the issue's Record block
  has no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
