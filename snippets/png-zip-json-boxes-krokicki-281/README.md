# png-zip-json-boxes-krokicki-281

Reads a zip of PNG images, each with a small JSON of its name that states the image's size and its boxes, as
arrays: one image per z plane, and the boxes of its JSON painted on the same plane.

```json
{"filename": "image_00001.png",
 "size": {"width": 2028, "height": 1520},
 "objects": [{"label": "HKW.", "bbox": [543.0000118, 597.0000148, 621.9999722, 710.0000095], "area": 8926.995},
             {"label": "SCH.", "bbox": [1494.9999411, 878.9999628, 1660.0000405, 1057.0000267], "area": 29370.03}]}
```

`labelme-json-polygons` rejects this layout (no `shapes`), and `png-zip-canvas-glob-krokicki-73` reads such PNGs
but opens every one of them to learn its size, which a host that limits requests does not let finish for 10,562
images in a 36 GB zip. This snippet takes the sizes from the JSONs instead.

**It adds no pixels.** An array has one shape, and images of differing size are not put on a canvas: an array
holds the images of **one size** (`size`), and a zip whose images have four sizes is bound as four raws with four
labels. Every plane is its file's pixels, unshifted, and a box's coordinates are plane coordinates.

## What it reads

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the harness's `fetch` and `stage`
  fetch every binding url, and the zip is one download where two member globs would be one request per file
  (21,124 for the example).
- **`glob`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the PNGs and for the JSONs. They must match the same file names (without folder and
  extension): an image without JSON or a JSON without image raises at open and is named. A JSON's `filename`,
  where it has one, must be its image's file name. One folder per pattern: two matches of one file name raise.
- **`size`** `[height, width]`. The array's planes are the images whose JSON states exactly this `size`, sorted
  by file name as strings. An array of images and an array of boxes that are given the same `glob`,
  `annotations` and `size` therefore hold the same file in the same plane.
- **Images** (no `ids`): 8 or 16 bit grey (colour type 0) or RGB (colour type 2) PNGs, stored or deflated in the
  zip. Axes `zcyx` with c = R, G, B for RGB files, `zyx` for grey ones; all files of an array have the first
  one's bit depth and colour type. A PNG whose height and width are not its JSON's `size` raises (the first of
  the array at open, from its header; the others at `read`), as does a palette or alpha PNG.
- **Boxes** (`ids`): `zyx`, `uint16`, 0 where no box is.
  - `ids: semantic` fills each box with the 1-based position of its `label` in `classes`; `ids: instance` with
    the 1-based number of its object in its JSON (ids restart in every plane).
  - `bbox` is `[xmin, ymin, xmax, ymax]`, the edges of a rectangle in image coordinates in which pixel (row y,
    column x) is the square `[x, x + 1) x [y, y + 1)`. A box covers the pixels whose centre lies in
    `[xmin, xmax) x [ymin, ymax)`: for whole-number edges, columns `xmin .. xmax - 1` and rows
    `ymin .. ymax - 1`. In the example the edges are whole numbers with float noise (543.0000118, 621.9999722:
    all 84,468 are within 0.0001 of one), `area` is `(xmax - xmin) * (ymax - ymin)` in every object, and 1,890
    boxes have `xmax` equal to the image's width or `ymax` to its height, none beyond: edges, not the index of a
    last pixel.
  - A box that reaches past its image is cut to it; one that keeps no pixel (empty, or wholly outside) raises
    at open and names its file. The example has neither.
  - Boxes are painted largest first (by the area their edges give), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost.
  - A JSON whose `objects` is empty is an all-background plane.
  - `area` and any other key are not read.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `semantic` or `instance` is a human's decision.
- **Access.** `plane`: a PNG is decoded whole whatever the region, and the last plane built is kept, so the
  patches and c planes of one image cost one fetch and one decoding. `z` is there for one image too; it is a
  stack of independent images in name order, not depth.
- **dtype.** `uint8` or `uint16` for images, as stored; `uint16` for boxes. **Voxel size:** `None`: the JSONs
  give none and a PNG's pHYs is not read as one.

## What is read when

The zip is read by range through `io.open`, in `io`'s 1 MiB blocks; this snippet finds each member's bytes from
the zip's directory itself and asks for them in one read, so that a member costs one request (two beyond 8 MiB)
and not one for its header and one for its data. A deflated inner zip, or a server without Range, raises
`NeedsFetch` and the whole zip is staged with `io.fetch`.

- **Open** reads the zip's directory, **every matched JSON** and, for an array of images, the first 4 KiB of
  its first PNG (bit depth, colour type, and its size against its JSON's). It reads no other PNG.
  - The JSONs must all be read: the sizes choose the planes, and the errors for `size` and `classes` state what
    the files offer. Members that lie within 1 MiB of each other are read in one request of up to 64 MiB. In the
    example the 10,562 JSONs are the first 4.09 MB of the zip, ahead of all images: **one request of four
    blocks**, shared by all arrays of a job (blocks are cached). Opening the example's arrays cost 10.6 MB in
    all: the directory (3.28 MB, 21,130 entries), the JSONs, and the first PNG header of each of the four sizes;
    with the blocks there, an open takes 0.3 s.
  - In a zip where every JSON lies beside its multi-megabyte image, open would cost one request per JSON. This
    snippet is then the wrong one on a host that limits requests.
- **`read`** of an image plane fetches that one PNG (2.0 to 11.8 MB in the example, 3.4 MB on average, rounded
  out to 1 MiB blocks), inflates it, checks it against the directory's size and CRC-32, and decodes it. `read`
  of a box plane reads nothing: the boxes were parsed at open.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files; every choice can be made from this
snippet's own errors (`harness smoke` shows them).

- `glob`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts: `'STH_and_SM_Dataset_v1_0/annotations/*.json' (10562), 'STH_and_SM_Dataset_v1_0/documentation/*.md'
  (1), 'STH_and_SM_Dataset_v1_0/documentation/*.txt' (1), 'STH_and_SM_Dataset_v1_0/images/*.png' (10562)`.
  Anchor them at the folder and the start of the file name.
- `size`: bind without it. If all images have one size the array opens; otherwise the error lists the sizes:
  `the JSONs state these image sizes (height x width, with the number of images): 1232x1640 (6855), 1520x2028
  (3040), 1232x1664 (546), 2464x3280 (121)`. Bind one raw and one label for each size that is wanted, and say
  in the binding which sizes are left out.
- `count`: the number given beside the size, so a changed zip fails at open instead of shifting z.
- `ids`: `semantic` where the labels are classes that the binding's `label_key` names; `instance` where each
  box is one object and its class is not wanted.
- `classes` (with `ids: semantic`): bind without it and the error lists the labels with their object counts,
  those of the array's own images and those of all matched JSONs: `'ASC.' (8600), 'HKW.' (4512), 'SCH.' (3922),
  'TRI.' (4083)`. Their order is the class ids, which the files do not give: take it from the dataset's
  documentation (the example's `documentation/class_map.txt`: 1 ASC., 2 TRI., 3 HKW., 4 SCH.). Give every
  array the same full list, so that an id means the same class in all of them; names an array does not use are
  allowed.

## Known limits

- One array per image size. A set with hundreds of sizes needs a canvas reader
  (`png-zip-canvas-glob-krokicki-73`), which has no boxes.
- Open reads every JSON the pattern matches (see *What is read when*).
- Only the first image's header is read at open. A PNG of another size than its JSON states, of another bit
  depth or colour type than the first, or one that is not a PNG, is noticed when its plane is read.
- A label that is not in `classes` raises; there is no way to map a label to background.
- A pixel that two boxes cover carries the smaller box's value.
- Grey and RGB PNGs of 8 or 16 bit only; a PNG with a transparent colour (tRNS) decodes with an alpha sample and
  raises at read. Grey and 16 bit files, stored members, nested zips, boxes with fractional edges or reaching
  past the image, and the error paths were exercised on synthetic data only; the example is 8-bit RGB PNGs and
  JSONs, all deflated, in a plain zip URL.

## Example

`examples/zenodo-13843815-sth-sm-helminth-eggs-kk.yaml`: Zenodo 13843815, `STH_and_SM_Dataset_v1_0.zip` (36.0 GB,
21,130 entries): 10,562 fields of view of Kato-Katz thick smears with boxes around helminth eggs of four
classes.

Measured on all 10,562 JSONs (4.09 MB, read whole) and on the PNGs named below:

- **Sizes.** The JSONs state four image sizes, not the two the record reports from two probed files: 1232x1640
  (6,855 images), 1520x2028 (3,040), 1232x1664 (546) and 2464x3280 (121). `image_00001` to `image_02430` are
  1520x2028 and the sizes are mixed after that. Eight PNGs, two of each size, were decoded and have the size
  their JSON states.
- **Images**: 8-bit RGB PNGs, deflated again in the zip, 2.0 to 11.8 MB each.
- **JSONs**: every one has exactly the keys `filename`, `size`, `objects`, its `filename` is its image's, and
  every object has `label`, `bbox`, `area`. 21,117 objects: ASC. 8,600, TRI. 4,083, HKW. 4,512, SCH. 3,922 (the
  zip's README says 4,082 TRI. and 3,920 SCH.). 1 to 13 objects per image; **no JSON is empty**. No label
  `???` (class 0 of `class_map.txt`) occurs.
- **Boxes**: 3.3% of all pixels lie in a box (0.9% of the 1520x2028 images, 4.4% of the 1232x1640, 7.1% of the
  1232x1664, 6.5% of the 2464x3280). Boxes overlap in 893 images; no box is wholly covered by others.

Bound as four raws and four labels, one pair per size, `ids: semantic` with `classes: [ASC., TRI., HKW., SCH.]`
(ids 1 to 4 as in `class_map.txt`).

Tested through the snippet from `zenodo.org`:

- `harness smoke`: ok, raw shapes `[6855, 3, 1232, 1640]`, `[3040, 3, 1520, 2028]`, `[546, 3, 1232, 1664]`,
  `[121, 3, 2464, 3280]` and the labels' without c; 13.8 MB fetched, 76 s.
- **All 10,562 label planes**, as `semantic` and as `instance`, equal a separate painting of the JSONs (other
  code, corners rounded to whole numbers, larger boxes first).
- **Eight raw planes** equal their member fetched with `io.fetch` and decoded separately: `image_00001`
  (1520x2028, plane 0 of raw 1; its label plane holds ids 3 and 4, the HKW. and SCH. boxes of
  `annotations/image_00001.json`) and then `image_10562` (1232x1640, plane 6854 of raw 0, id 1), as the issue
  asks, and `image_02431`, `image_09810`, `image_02436`, `image_10547` (1232x1664), `image_02576` and
  `image_10555` (2464x3280). A plane cost 3.1 to 12.6 MB (its PNG, rounded out to 1 MiB blocks). Drawn
  over their images, the boxes of `image_00001`, `image_10562` and `image_02576` enclose the eggs.
- `harness crop --n 4`: 4 of 4 crops (1 draw rejected for overlap, none for content), 18.0 MB fetched, 101 s;
  `harness verify` passes all four with a record that has a licence (the issue's record block has none, and
  verify then reports only `crop.json has no licence`).

Zenodo limits requests: the harness waited on its rate limit window several times (an open that needed one
HEAD request took 30 s), which is why a reader that asks once per image at open does not finish here.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
