# png-targz-grey-canvas-mask-pairs-glob-i1658

Reads the grey PNG images of a gzip-compressed tar archive that **differ in height and width** as one array, one
image per z plane on a canvas (`zyx`), and, with `threshold`, **the masks of those same images** from the same
archive as a label on the same planes (`zyx`, uint8, 0 and 1). It was written for a deposit whose one archive
holds images under `<set>/input/` and masks under `<set>/mask/` with the same file names, the images in 678
sizes, and more masks than images.

What the two nearest readers do not do together:

- `png-targz-size-pairs-glob-krokicki-266` pairs masks with images by file name but gives one array per size.
- `png-targz-canvas-glob-krokicki-200` puts differing sizes on one canvas but takes every match of a glob in name
  order, so a label bound to the mask folder gets the masks that have no image and no longer follows its raw.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane, at row
`(H - h) // 2` and column `(W - w) // 2`; the rest of the plane is `params.fill` (0 unless given), and 0 in the
label. Nothing is cropped or resampled.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL, a gzip stream whatever its name says. A plain tar, a
  zip or another compression raises and says what the file starts with. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`): the regular members whose full names the glob matches, read as one grey sample per
  pixel:
  - a grey PNG of 8 or 16 bit: its stored samples (uint8 or uint16; all images of an array have one depth);
  - a palette PNG whose palette has equal red, green and blue in every entry: the grey value the palette gives
    each pixel (uint8), which is what a decoder shows, not the stored index;
  - anything else (RGB, alpha, a palette of colours, grey of 1, 2 or 4 bit) is not a grey image: open fails and
    states their kinds and their number per folder, or `skip_not_grey: true` leaves them out. No colour is
    converted, also where an RGB image is grey in most of its pixels.
- **Masks** (`pair`, `threshold`). The mask of an image is the member whose full name is the image's with
  `pair[0]` replaced by `pair[1]`: with `['/input/', '/mask/']`, `a/input/x.png` has the mask `a/mask/x.png`.
  The whole path pairs them, so a file name that occurs in several folders is no ambiguity. `pair[0]` must occur
  exactly once in every image name. A mask is a grey PNG of 1, 8 or 16 bit; the label is 1 where its value is
  `threshold` or more (a 1 bit mask is its stored 0 and 1), at the image's place on the canvas, and 0 elsewhere.
  - A mask that no image has is in no array.
  - An image whose mask is missing, or has another height or width than the image, makes open fail with the
    names and their number per folder; `skip_unpaired: true` leaves those images out.
  - A mask that is not empty but has no value as large as the threshold raises when its plane is read and
    states its values: the masks of one archive need not all mark with the same value.
- **Planes.** Plane k is the k-th chosen image, sorted by full member name as strings, whatever order the
  archive stores them in. `z` is a stack of independent images, not depth and not time (`t1`, `t10`, `t100`,
  `t2` is the order of names like `movo_06_t<N>.png`; the snippet presents no series). `access` is `plane`.
  Voxel size `None`: nothing in a PNG is read as a pixel size.
- **The label has the raw's planes** because both are opened with the same `members`, `count`, `pair`,
  `skip_unpaired`, `skip_not_grey`, `canvas`, `skip_larger`, `skip_fitting` and `planes`, and choose, order and
  place the images in the same code; `threshold` alone makes the array the masks. Give `pair` and the skip
  params on the raw too, so that an image the label leaves out is left out of the raw.

## Reaching the members

A tar.gz has no index and cannot be read by range. `open_array` opens the archive with `io.open` and inflates the
gzip stream from its first byte, once, reading each member's tar header and the first 29 bytes of a member (a
PNG's header; of a palette PNG also its palette): that costs every compressed byte up to the last member wanted,
and nothing behind it. The scan asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The archive is never
fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch` stages it.

The scan keeps no pixels. For each member it keeps the header bytes and a copy of the inflater's state at the
1 MiB step of the archive the member starts in (about 40 kB per step, shared by the members of one step). `read`
re-enters the gzip stream there, so a plane costs its own member and at most 1 MiB of compressed bytes before it,
served from `io`'s block cache: no network after the scan. A region that lies on the fill reads nothing. The last
decoded member is kept, so the patches of one image cost one decoding.

Without `count` the scan keeps every member, and all arrays of one job that name the archive share it, whatever
their globs: the raw and its label, the size classes, arrays of several folders. With `count` the scan keeps
only the images and what may be their masks, and is shared by the arrays with the same `members`, `count` and
`pair`.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); nothing needs `harness
describe`'s format parsers.

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive; `*` also crosses `/`) that
  matches the images and not their masks, e.g. `Set/*/*/input/*.png`. Bind without it, or with a glob that
  matches nothing, and the error lists the archive's folders in archive order with the number of files of each
  extension in each.
- `pair`: from that folder list: the text that tells the images' folder from the masks' (`['/input/',
  '/mask/']`), with its slashes so that it occurs once in a name.
- `skip_unpaired`, `skip_not_grey`: bind without them. If open fails for images without a mask of their size, or
  for images that are not grey, the error says how many, which, and in which folders; give `true` to leave them
  out (or narrow the glob), and say in the binding how many are left out.
- `canvas`: bind without it and the error states the sizes, e.g. `the 8392 images are 136 to 1016 pixels high
  and 136 to 1264 wide (height x width; 3 fit 256x256, 5503 fit 512x512, 8391 fit 1024x1024, ...)`, the size
  classes and the smallest canvas that holds all with its share of fill. Where that share is high, bind size
  classes instead, all with the same `members`: `canvas: [512, 512], skip_larger: true`, then `canvas: [768,
  768], skip_fitting: [512, 512], skip_larger: true`. A wrong `planes` states the array's own share of fill.
- `threshold`: the files do not state it. Use a value no larger than the smallest value any mask marks with.
  A threshold too high for some masks raises when such a mask is read (`the mask's values are 0, 77, all below
  params.threshold 128`), in `harness crop` or `harness describe --binding`, not at open, because open decodes
  nothing. Masks with smoothed outlines hold values between; say in the binding what the masks hold.
- `count`: stops the scan at the count-th image in archive order (with `pair`, at the last mask of those images
  if it lies behind). It reads the start of an archive, e.g. its first folders.
- `fill`: 0 unless the images have one uniform background value that the plane should continue.
- `planes`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every job
  (the block cache is per job). There is no way to take members from the middle of an archive without the bytes
  before them.
- **Memory.** A record per member of the archive (without `count`) and the inflater's state per MiB of archive.
  Each member is read whole into memory and decoded whole: this is for images of some megapixels.
- The fill is not data, and an image may hold the fill value too; an image's extent on its plane follows from
  its height and width only. A crop on a canvas larger than the crop size is a window that may hold fill.
- Images that are not grey are left out or raise; none is converted. A PNG with a transparent colour (tRNS)
  decodes with an alpha sample and raises at read.
- The threshold check is made when a mask is read, not at open. A mask whose values all reach the threshold is
  taken as it is: the snippet does not know which value a deposit meant as foreground.
- Pairing is by one text replacement in the full name. A mask named with another stem or extension than its
  image (`x.png` and `x_mask.png` in one folder can be paired with `['.png', '_mask.png']`; `x.jpg` cannot).
- Only gzip-compressed tar; one archive per array, images and masks in the same archive.
- 16 bit images and masks, 1 bit masks, a palette of colours, `count`, a server without Range and the error
  paths were exercised on synthetic archives only.

## Example

`examples/zenodo-6502830-oocyte-membrane-segmentation.yaml`: Zenodo 6502830, transmitted light images of mouse,
human and sea urchin oocytes with a mask of the filled oocyte for each. `SegmentationCortex.tar.gz`
(1,205,253,909 bytes, md5 `1da5d4fd102d8e903744db424f6114c6`) holds 17,066 files in 20 folders,
`SegmentationCortex/<species>/<experiment>/input/` and `.../mask/`, a set's masks stored before its images.

Measured on the downloaded archive (the record describes seven sampled files):

| | number | |
|---|---|---|
| images | 8,451 | 136 to 1016 high, 136 to 1264 wide, 678 sizes, median 486x483 |
| grey 8 bit | 8,328 | read as stored |
| palette 8 bit, grey palette | 68 | sea_urchin; palettes rise from 0 to 204 (58) or to 102 (10); read through the palette |
| RGB 8 bit | 55 | human/clin1_test `ovo_40_t*.png`; samples differ on 0.16% of the pixels; left out |
| mask of another size than the image | 4 | sea_urchin/train (3 grey images and 1 palette image); left out |
| masks | 8,613 | all grey 8 bit; plus 2 `.txt` files in mask folders |
| masks without an image | 164 | in no array |
| masks of 0 and 255 | 8,325 | |
| masks of 0 and 77 | 46 | human/clin2 42, mouse/exp1 2, human/clin2_test 2 |
| masks with values between | 242 | mouse/exp1, smoothed outlines, 0.6% of their pixels |

Every image has a member of its path under `mask/`. 16 file names occur in two folders. The binding reads 8,389
images and their masks as two size classes, 5,503 on a 512x512 canvas (27% fill) and 2,886 on a 768x768 canvas
(44% fill), with `threshold: 39`; its reasons say why, and which 62 images no array holds (55 RGB, 4 with a mask
of another size, 3 larger than 768x768).

Tested:

- All 8,389 raw planes and all 8,389 label planes, read through the snippet from a local range server holding
  the downloaded archive, equal a separate decoding of it (`tarfile`; `imagecodecs` for grey PNGs, `pypng` for
  the palette PNGs; planes chosen from a separate listing, in its name order): each raw plane is its image's
  grey values at the stated place and 0 elsewhere, each label plane its mask's `>= 39` there. The label is 1 on 27.0% and 27.2% of the image pixels of the two
  arrays, and no label plane is empty where its mask is not. The one scan fetched the archive's 1,205,253,909
  bytes in 146 requests (42 s from the local server); the 16,778 plane reads after it fetched nothing.
- With `threshold: 128` the read of a 0-and-77 mask raises and states its values.
- Synthetic archives through the loader and a range server: masks before and behind their images, masks without
  an image, images without a mask, masks of another size, a 1 bit and a 16 bit mask, 16 bit images, grey and
  colour palettes, an RGB image, size classes, `count`, one scan shared by arrays with different globs, a server
  that ignores Range, and each error.
- `harness smoke` on the example binding from `zenodo.org`: see the pull request.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
