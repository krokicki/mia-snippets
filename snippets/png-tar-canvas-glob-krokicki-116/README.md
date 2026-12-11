# png-tar-canvas-glob-krokicki-116

Reads a set of grey PNG images that **differ in height and width**, members of a **plain, uncompressed tar**
(a WebDataset shard, for example), as one array: one image per z plane. With `class_files` and `classes` it
reads the class of each of those images, a small text member beside the image, and paints it on the image's
pixels, so a raw and its label pair plane for plane. It was written for image patches cut to the size of each
detected feature (34x34 to 137x99 pixels in the example), each with a one-character class file.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is 0. Nothing is cropped or resampled.

The other PNG-in-tar snippets (`image-targz-glob`, `image-targz-palette-glob`, `image-targz-member`) read a gzip
stream. This one reads a tar without a gzip layer, by range, and images of differing size.

## What it reads

- **URL.** One: the tar's own, a plain http(s) URL. The images are chosen by `members`, not by a `::<glob>` part
  of the URL (`io.expand` knows zips and directory indexes, not tars); a URL with `::`, or several URLs, raise.
  One array is one tar; bind a tar per array for a dataset in several (train, val, test).
- **The tar.** ustar, pax (extended headers, as Python and GNU tar write them for long names or precise times)
  and GNU (long names) are walked header by header with `tarfile`. Only regular files count; a leading `./` is
  dropped from names; a name written twice is its later entry. A gzip stream, a zip, or a tar that ends inside a
  member or at something that is not a header raises and says how the file starts.
- **Images** (`members`). 8 or 16 bit grey PNGs (colour type 0), sorted by member name as strings. All images of
  one array have the first one's bit depth. An RGB, palette or alpha PNG, another bit depth, or a member that is
  not a PNG raises at open and says what the member is.
- **Raw form** (no `class_files`, no `classes`). Plane k is the k-th kept image. dtype `uint8` or `uint16`, as
  stored.
- **Label form** (`class_files: [old, new]` and `classes`). Same url, `members`, `canvas`, `skip_larger`,
  `skip_fitting` and `count` as the raw it labels, so plane k of both is the same image. The class file of an
  image is the member whose name is the image's with its ending `old` replaced by `new`
  (`val_000012.image.png` -> `val_000012.label.cls`): at most 64 bytes of ASCII text, read with the white space
  around it dropped. Plane k is `uint8`: the class id on every pixel of image k, 0 on the canvas around it. See
  *Label values*.
- **Both:** axes `zyx`; `z` is there for one image too. It is a stack of independent images in name order, not
  depth. `access` is `plane`. Voxel size `None`: nothing in the files is read as a pixel size.

## Choosing params

Every choice can be made from this snippet's own errors, which `harness smoke` shows; no other tool is needed.

- `members`: bind without it and the error lists the tar's files by name pattern with the number of each, e.g.
  `*.eds.json (563), *.image.png (563), *.label.cls (563)` (a pattern is the folder and what follows the first
  dot of the file name). Give the pattern of the images, with its folder when the tar has folders
  (`train/*.image.png`; `*` crosses `/`).
- `canvas`: bind without it and the error states the sizes, e.g. `the 563 images that params.members matches are
  35 to 132 pixels high and 34 to 87 wide (height x width; 0 fit 32x32, 549 fit 64x64, 562 fit 128x128, 563 fit
  256x256), so [132, 87] is the smallest canvas that holds them all`. A canvas smaller than the largest image
  gives the same statement and names one image that does not fit.
  - Where one canvas holds every image without most of every plane being 0, give that.
  - Where a few images are far larger than the rest, bind size classes instead: one array with `canvas: [64, 64],
    skip_larger: true`, the next with `canvas: [137, 137], skip_fitting: [64, 64]`, and so on. Prefer square
    canvases no larger than the crop size (256): the harness crops such an array whole, one image per crop. On
    a canvas that is not square the crop is a square of the shorter side, and may cut an image.
- `skip_larger`, `skip_fitting`: as above. Give the label the same values as its raw.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed tar fails at open instead of
  shifting z.
- `class_files`: the ending that an image's name and its class file's name do not share, and what replaces it
  (`['.image.png', '.label.cls']`), read off the name patterns in the `members` error. An image without its
  class file raises at open, naming the image and the member looked for.
- `classes`: bind with `class_files` alone and the error lists the texts the class files hold with the number
  of files of each, e.g. `'0' (108 files), '1' (441 files)`. List every one of them, in the order the ids are to
  have. A text that is not listed raises at open.

## Label values

The files hold one class per image, not a mask. The label form presents it as a semantic map on the image's
grid: every pixel of image k holds the **1-based position in `classes`** of the text in its class file, and the
canvas around the image holds 0.

- **Ids start at 1 because 0 is the canvas.** A dataset whose class files say `0` and `1`, both real classes,
  is bound `classes: ['0', '1']` and read as ids 1 and 2. The ids are therefore not the numbers in the files:
  the binding says which class each id is.
- The id is constant over an image. It says what the patch as a whole shows; it does not outline anything in
  it, and a crop that holds a part of an image holds that image's id on that part.
- Every kept image has an id, so no plane is empty and the image's extent on its plane is exactly the nonzero
  pixels of the label.

## What the canvas means

- The 0 around an image is not data. An image may hold 0 too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`), and in a bound pair from the label's nonzero pixels.
- The harness stretches a crop's values over the whole crop, canvas included, so a crop's contrast starts at 0
  and not at the image's own darkest pixel.
- The planes are independent images. Position on the canvas says nothing about where a patch lay in the field
  it was cut from.

## Known limits

- **Open reads the tar.** A tar has no index: `open_array` reads every member header, then the first 29 bytes
  of every image `members` matches and, in the label form, every kept image's class file. `io` reads in 1 MiB
  blocks and the walk asks for 4 MiB at a time, so a tar of small members is read whole, once per job (blocks
  are cached and the arrays of one job share them): the example's three tars are 35.7 MB. A tar of members far
  longer than 4 MiB costs 4 MiB per member at open and the members themselves only when they are read. A server
  that states no length for the tar has it fetched whole.
- Every array of a job walks the tar again (from the cache, no network): 0.1 s for 1,689 members, 0.5 s for
  8,004.
- A tar cut off exactly between two members has no sign of it and opens with the members before the cut;
  `count` notices it.
- Each image is inflated and decoded whole when a region meets it; the last one decoded is kept. A region that
  lies on the canvas only reads nothing. The label form reads no image.
- Grey PNGs of 8 or 16 bit only. A grey PNG with a transparent colour (tRNS) decodes with an alpha sample and
  raises at read. No pixel size is read (a PNG's pHYs is a print size).
- The size classes are rectangles given by the binding; images no class holds are not in any array.
- 8-bit images, GNU and pax long names, folders, text class names, duplicate names and the error paths were
  exercised on synthetic tars only; the example is 16-bit images with one-digit class files at the top level of
  pax tars.

## Example

`examples/zenodo-20758431-ti-ulc-steel-inclusions-bse.yaml`: Zenodo 20758431, backscattered-electron patches of
features that an automated SEM run detected on polished Ti-ULC steel, each classed by hand as a true
non-metallic inclusion or a false detection. Three plain pax tars, WebDataset style, `<split>_NNNNNN.image.png`,
`.label.cls` and `.eds.json` per sample (the EDS composition is not an array and is not read).

Measured on all files of the three tars (the record describes 60 patches of the val tar):

| tar | bytes | members | images | class file `0` / `1` | fit 64x64 | larger |
|---|---|---|---|---|---|---|
| `features_train_public.tar` | 24,750,080 | 8,004 | 2,668 | 491 / 2,177 | 2,560 | 108 |
| `features_val_public.tar` | 5,201,920 | 1,689 | 563 | 111 / 452 | 549 | 14 |
| `features_test_public.tar` | 5,775,360 | 1,854 | 618 | 118 / 500 | 587 | 31 |

- **Images**: 16-bit grey PNGs, not interlaced, 34 to 137 pixels high and 34 to 99 wide (the record's 38 to 46 is
  the range of its 60 samples), 3,849 in all. Values 335 to 32767; no image holds a 0. The steel around a
  feature is bright (the median of an image's border is about 24,700) and the feature dark.
- **Classes**: one character, `0` (false detection) or `1` (true non-metallic inclusion), for every image; the
  counts per split equal `class_counts` in the record's `metadata_public.json`.

Bound as six raws and six labels: per tar, the patches that fit 64x64 on a 64x64 canvas (2,560 / 549 / 587
planes) and the larger ones on a 137x137 canvas (108 / 14 / 31), so every patch is in one array and each crop
is one whole patch. Labels: `classes: ['0', '1']`, so **1 = false detection, 2 = true non-metallic inclusion,
0 = canvas**. 55 to 56% of the 64x64 arrays and 74 to 77% of the 137x137 arrays is canvas.

All 3,849 raw planes and 3,849 label planes were read through the snippet and compared with a separate decoding
(`tarfile` and pypng, the planes chosen and placed there independently) of copies of the tars downloaded from
`zenodo.org`: every raw plane is its image at the stated place and 0 elsewhere, every label plane its class id
there and 0 elsewhere. Read from `zenodo.org` through the harness: `harness smoke` ok (35,727,360 bytes, the
three tars once); `harness crop --n 8` made 8 of 8 crops (21 draws rejected for overlap: the sampler draws four
boxes on a plane, and a plane here has one; none for content, and all 3,849 whole-plane crops pass the content
filter). The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name
the commit that adds it); a binding written by the worker names a commit that contains the snippet.
