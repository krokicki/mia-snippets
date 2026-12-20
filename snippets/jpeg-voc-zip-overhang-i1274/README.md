# jpeg-voc-zip-overhang-i1274

Reads a zip that keeps JPEG images in one folder and a Pascal VOC XML per image in another (`JPEGImages/` and
`Annotations/`, the VOC layout), paired by file name: one image per z plane, and the XML's `<object>` boxes
rasterised on the same plane. It reads what `jpeg-voc-zip-fractional-boxes-i446` reads, and differs where that
one raises or pads:

- **Boxes may reach past their image or lie wholly outside it.** A box that reaches past its image is cut to
  it; one that keeps no pixel (no area, or wholly outside) is left out, the other objects keeping their numbers.
  The binding declares both as numbers that open measures and holds it to: `overhang`, the largest number of
  pixels by which any box of the array overhangs, and `empty_boxes`, how many boxes keep no pixel (as
  `jpeg-xml-boxes-overhang-i816` does for XMLs that lie beside their JPEGs and have no `<size>`). i446 raises
  on a box that keeps no pixel, when the images are opened as well.
- **An array has one grid.** Where the paired XMLs state several `<size>`s, open raises with the sizes and
  their file counts and `size` chooses the files of one, an array per size. i446 puts such files on a canvas of
  the largest size, with 0 beyond each image, pixels that no file holds.
- **A member is read by its own byte range**, so an image costs the 1 MiB blocks of `io` it lies in (i446 reads
  1 MiB ahead of every member, which is a second block for most).
- **The files macOS's Finder adds to a zip are not data**: the `__MACOSX/` tree, `._<name>` twins and
  `.DS_Store` are in no pattern's matches and in no listing, though they carry `.jpg` and `.xml` names.

## Params and how each is chosen

Nothing has to be measured and no other tool has to look into the files: every param is chosen from an error of
this snippet, which `harness smoke` prints. One open of a boxes array reports everything that is wrong with its
`classes`, `empty_boxes` and `overhang` at once (`... ALSO: ...`).

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the pairing needs both folders,
  and the harness's `fetch` and `stage` fetch every binding url, where the zip is one download and two member
  globs would be one request per file.
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the JPEGs and for the XMLs. Leave one out, or give one that matches nothing, and the
  error lists the zip's folders of that kind as ready patterns with file counts:
  `'microvision/c127_dapi_class/2018/JPEGImages/*.jpg' (65), 'microvision/cos7_nucleopore_class/2019/JPEGImages/*.jpg' (100), ...`.
  A plane is a file name (without folder and extension) that both match; the sorted names (as strings) are the
  z planes. An array of images and an array of boxes given the same `images`, `annotations`, `unpaired` and
  `size` therefore hold the same file in the same plane. One folder per pattern: two matches of one file name
  raise.
- **`unpaired`**. Leave it out first. An image without XML or an XML without image raises at open with the
  names and counts: `4 of 50 images have no XML (010037, 010038, 010039, 010040) and 0 of 46 XMLs have no image
  (none); 46 names have both`. `drop` leaves those files out; set it when that is what the dataset means, on the
  raw and its label alike. An XML that is left out is not read. Where no name has both, open raises whatever
  `unpaired` says.
- **`size`**: `[height, width]`. Leave it out first. Where the paired XMLs state more than one `<size>`, open
  raises and lists them: `state 4 image sizes, and an array has one ... [264, 264] (80 files, e.g. 061669),
  [440, 440] (160 files, e.g. 063751), [512, 512] (360 files, e.g. 110082), [532, 532] (216 files, e.g.
  010041)`. Bind one array per size, each with its `size`, the raw and its label alike. The array then holds
  the files of that size only, and `classes`, `overhang` and `empty_boxes` are those of these files.
- **`boxes`**: `instance` or `semantic`, from what the record says the annotation is; an array without it is
  the images.
  - `instance` fills each box with its 1-based `<object>` number in its file (ids restart in every plane, and
    a box that is left out leaves its number unused); `semantic` with the 1-based position of its `<name>` in
    `classes`.
  - A box covers the pixels `[floor(ymin), ceil(ymax)) x [floor(xmin), ceil(xmax))`: the corners are taken as
    pixel edges counted from 0, and a fractional one is moved outwards, so a box covers every pixel it touches.
  - Boxes are painted largest first (by the pixels they keep on the image), so where two overlap the smaller
    one is on top; of two equal boxes the later one in the file.
  - An XML without `<object>` is an all-background plane.
- **`classes`** (with `boxes`, required then): every `<name>` the array's XMLs use, in class id order. Give
  `boxes` without it and the error lists every name with its object count:
  `The 20 XMLs matched by '...' use these <name>s, with their object counts: 'cell - cos7 nucleopore' (492)`.
  A name that is not listed raises the same way. A class no box uses may be listed.
- **`empty_boxes`** (with `boxes` only; refused on images). Open the boxes array without it. When the XMLs hold
  another number of boxes without a pixel than the declared one (0 when absent), open raises and lists each
  (100 before the list is cut) with its file, object number, corners and which of the two kinds it is:
  `params.empty_boxes is None, but the 20 XMLs hold 8 box(es) with no pixel on their image (125 wide and 125
  high), among 492 boxes: .../Annotations/001205.xml object 41 ('cell - cos7 nucleopore', xmin 125, ymin 36,
  xmax 137, ymax 49): wholly outside the image, ... Set params.empty_boxes to 8 to say that these are left out`.
  A box has no area when `xmax <= xmin` or `ymax <= ymin` as the file states them; it is wholly outside when
  nothing is left of it after the cut.
- **`overhang`** (with `boxes` only). The same way: when the largest overhang is not the declared number (0
  when absent), open raises with how many boxes overhang, in how many files, how many by each number of pixels,
  the furthest ones (12 before the list is cut) and the number to set:
  `params.overhang is None, but 45 of the 492 boxes, in 16 of the 20 XMLs, reach past their image (125 wide and
  125 high, x 0..125, y 0..125), by 12 px at most (px past the edge: boxes) 1: 8, 2: 7, 3: 3, 4: 8, 5: 2, 6: 4,
  7: 4, 8: 3, 9: 1, 10: 2, 11: 1, 12: 2. The furthest: .../Annotations/001209.xml object 35 ('cell - cos7
  nucleopore') by 12 px: pixel edges x 124..137, y 32..44, ... Set params.overhang to 12, ...`.
  The overhang of a box is the largest number of whole pixels by which one of its edges, moved outwards to a
  pixel boundary, lies past the image (`max(-x0, x1 - width, -y0, y1 - height)`); a box without a pixel does
  not count. Both numbers are exact, not limits: a larger one raises too, so the binding states what the files
  hold, no box is cut or left out unseen, and a changed zip is noticed.

## What is read and checked, and when

- **At open:** the zip's directory; every paired XML of the array (for the images too: `<size>` is the grid),
  in the order the zip stores them, so XMLs that lie together cost a few blocks; for images, the first JPEG's
  header. Every XML is well-formed with the root `<annotation>` and without a `DOCTYPE` or entity declaration,
  has a whole-numbered `<size>`, and every `<object>` a `<name>` and four finite corners; an error names the
  file and the object. For boxes, `classes`, `empty_boxes` and `overhang` are held against all of them.
- **At read:** a JPEG whose height and width are not its XML's `<size>` raises (the first at open): the boxes
  are placed by `<size>`. So does a file that is grey where the array's first is colour, or the reverse, and a
  JPEG with an Exif orientation other than 1 whose XML has objects: its stored pixels are turned against the
  picture a viewer shows, and the XML does not say which of the two its coordinates mean. An array of boxes
  reads no JPEG.
- **Images:** baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg (`imagecodecs`).
  Axes `zyx` for grey files, `zcyx` with c = R, G, B for colour ones; `uint8`. **Boxes:** `zyx`, `uint16`.
- **Access** `plane`: an image is decoded whole whatever the region, and the last plane built is kept, so the c
  planes of one image cost one decode. A member is read from where it starts in the zip to where the next one
  starts, inflated here, and its length and CRC are checked against the zip's directory. A deflated inner zip
  or a server without Range raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **Voxel size:** `None`; a JPEG's density is a print size and VOC XML has none.

## Known limits

- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is,
  and overlapping boxes hide each other. Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- **The corners are taken as the file gives them**, as edges between pixels counted from 0. VOC tools differ
  (1-based inclusive pixels, a far corner clamped to `width - 1`), and the files do not say; see the example
  for what its files show. A painted box may be a pixel off the one its author drew.
- The overhang is declared as its largest value only, and the boxes left out as a count. Which boxes they are
  is in the error of an open without the params, not in the array.
- A box that others cover completely is not in the plane at all.
- Open reads and parses every paired XML of the array, also the ones `size` then leaves out, and keeps every
  box of a boxes array in memory: meant for thousands of small files.
- Each image is decoded whole; reading a z range stacks that many planes.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`: the example's XMLs say depth 3 for grey JPEGs too).
- More than 65,535 objects in one file raise. No 12-bit or four-sample JPEG, no PNG or TIFF, no polygons, no
  encrypted member or compression other than stored and deflate.
- Stored members, fractional corners, boxes without area, boxes past the top or left edge, a JPEG of another
  size than its XML and every refusal were exercised on synthetic zips over the harness's local range server;
  a turned JPEG and a zip staged whole were not exercised. The example is deflated members of a plain zip URL
  with whole-numbered corners.

## Example

`examples/zenodo-3894389-microvision-fluorescence-cell-detection.yaml`: `microvision.zip` at Zenodo (272.9 MB,
14,003 files, all deflated, 1,461 of them Finder files), fluorescence images of fixed cultured cells with a
VOC XML of cell boxes each, in 18 folders `microvision/<subset>/<year>/`.

What the 18 folders hold (every XML and every JPEG header was read):

| folder | paired files | image | boxes | past the image | without a pixel |
|---|---|---|---|---|---|
| c127_dapi_class | 65 | 532x532 grey | 460 | 0 | 0 |
| cos7_nucleopore_class | 100 | 512x512 RGB | 1,320 | 192 by 1 px | 0 |
| cos7_nucleopore_scale_10x_class | 20 | 125x125 RGB | 492 | 45 by 1 to 12 px | 8 |
| cos7_nucleopore_scale_40x_class | 11 (11 more XMLs without image) | 501x502 RGB | 348 | 40 by 1 px | 0 |
| erythroblast_dapi_class | 169 | 440x440 grey | 765 | 0 | 0 |
| erythroblast_dapi_glycophorinA_class | 169 | 440x440 RGB | 765 | 0 | 0 |
| erythroblast_dapi_glycophorinA_FOXO3_class | 169 | 440x440 RGB | 765 | 0 | 0 |
| erythroid_dapi_all_class | 101 | 512x512 grey | 2,158 | 164 by 1 px | 0 |
| erythroid_dapi_class | 101 | 512x512 grey | 1,197 | 99 by 1 px | 0 |
| eukaryote_dapi_class | 80 | 264x264 grey | 715 | 0 | 0 |
| fibroblast_nucleopore_class | 46 (4 more images without XML) | 532x532 grey | 219 | 0 | 0 |
| hek_peroxisome_all_class | 110 | 532x532 grey | 872 | 0 | 0 |
| hek_peroxisome_class | 110 | 532x532 grey | 424 | 0 | 0 |
| mixed_col | 520 | RGB, 160 of 440x440 and 360 of 512x512 | 4,931 | 0 | 0 |
| mixed_hetero | 816 | grey, 80 of 264x264, 160 of 440x440, 360 of 512x512, 216 of 532x532 | 7,167 | 0 | 0 |
| mixed_homo | 816 | as mixed_hetero | 7,167 | 0 | 0 |
| neuroblastoma_phal_class | 360 | 512x512 grey | 4,222 | 0 | 0 |
| neuroblastoma_phal_dapi_class | 360 | 512x512 RGB | 4,222 | 0 | 0 |

- Every folder but mixed_hetero uses one `<name>` (`cell - c127 dapi`, `cell - cos7 nucleopore` in the three
  cos7 folders, ...; mixed_col and mixed_homo `cell - multiple types`); mixed_hetero keeps the six names of the
  folders its files come from. No XML is without `<object>`, every corner is a whole number, no JPEG has Exif,
  and every JPEG has the height and width of its XML's `<size>`.
- **The folders repeat images.** Of the 4,127 JPEGs 1,764 are distinct (same file name, zip CRC and length):
  mixed_hetero and mixed_homo are the same 816 files, taken from c127 (60), erythroblast_dapi (160), eukaryote
  (80), fibroblast (46), hek_peroxisome_all (110) and neuroblastoma_phal (360) with their boxes; mixed_col is
  erythroblast_dapi_glycophorinA (160) and neuroblastoma_phal_dapi (360); erythroid_dapi_class and
  hek_peroxisome_class hold the images of their `_all` folders with fewer boxes. The example binds the 13
  folders whose images are in no other bound folder, each as a raw with an `instance` label, and says in its
  `reasons` what is left out and why; that choice is a human's.
- **The corners.** No corner in the 18 folders is 0 and 8,229 boxes have an xmin or ymin of 1, so the tools did
  not let a box start at the first row or column; a box at the far border ends at `width - 1`, `width` or `width
  + 1` depending on the folder (`width + 1` in cos7_nucleopore_class, the 40x folder and the two erythroid ones,
  which is their overhang of 1). The 10x folder's boxes were not clamped at all: 45 reach up to 12 px past the
  125x125 image and 8 start at its far edge. Drawn on `001210.jpg`, the boxes frame the nuclei, those at the
  right and bottom border run on past the image, and objects 30, 33 and 59 lie wholly below it.

Testing, through the harness's loader and `io`:

- All 4,123 paired image planes of the 18 folders (the mixed ones per `size`) and their label planes,
  `instance` and `semantic`, from a downloaded copy of the zip behind the harness's range server, equal a
  separate reading of it (plain `zipfile`, `imagecodecs.jpeg_decode`, `ElementTree`, and a rasterisation
  written another way: a pixel is in a box when its unit square overlaps the open box). Every param was taken
  from the snippet's own errors, as a binding's author would.
- In the order the issue asks for: the label plane of c127 `108650.xml` (plane 18, ids 1 to 10), then of the
  10x folder's `001210.xml` (plane 10: 65 objects, 62 ids on the plane, 30, 33 and 59 absent).
- `harness smoke` on the example, from zenodo.org: ok, the 13 raws and 13 labels open with the shapes of the
  table and a patch is read; its only warnings are that the labels' `uint16` is not the record's `unknown`.
- `harness crop --n 4` from zenodo.org, with an empty cache: four crops with their labels (planes of
  neuroblastoma_phal, neuroblastoma_phal_dapi and hek_peroxisome_all), no error, 30.6 MB fetched, which is
  what every array's open reads (the zip's directory, the XMLs of the 13 folders, each raw's first JPEG) and the
  images of the crops; the parts were not measured apart. With the
  boxes drawn on them, each crop's boxes frame its cells. `harness verify` on them finds only that the
  `crop.json`s have no licence: the record block of the issue, which the run was given, carries none.
  Zenodo answered nine requests in ten with 429 that day and the harness waited them out (16 minutes).
  The example binding's
  `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
  binding written by the worker names a commit that contains the snippet.
