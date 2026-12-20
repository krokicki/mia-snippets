# incucyte-frames-voc-zip-time-series-i1457

Reads a time-lapse that a zip keeps as **one grey image file per frame, named with the time elapsed since the
first scan** (`VID193_A5_4_01d06h00m.png`: 1 day, 6 hours, 0 minutes, the way an IncuCyte names its exports), as
**one array with a t axis** (`tyx`), and the **Pascal VOC boxes** of its frames, one XML per frame, rasterised
on the same frames.

`png-voc-zip-sizes-i483` reads the same PNGs and XMLs but presents each file as a z plane, in the order of the
names as text; SPEC §2 forbids that for a record with time. The time-series snippets for a file per frame
(`tiff-frame-files-zip-glob-time-series-i1376` and its like) order frames by one run of digits in the name,
which these names do not have (days and hours both change), read no boxes, and refuse a TIFF of two pages.

- **URL.** One url: the zip (a plain URL). The files inside it are chosen by params, not by a `::<glob>` url,
  which raises.
- **`images`** (every array). An `fnmatch` pattern over the zip's member names (`*` also crosses `/`) for the
  image files of **one video**: files whose names differ in their elapsed time only. A pattern that matches
  two videos (`zenodo/test/phase_contrast/*.png` holds two wells) raises and lists a pattern for each. macOS
  sidecar members (`__MACOSX/`, `._name`) are never frames.
- **`annotations`.** The pattern for the video's VOC XMLs. Needed with `boxes`. On an array of images it is
  optional and only checked. Either way open raises unless the two patterns match the same elapsed times and
  every XML has the file name of its image (without folder and extension), and names the times without a
  partner. A raw and its label that are given the same `images` and `annotations` therefore hold the same
  frames, **label frame i being raw frame i**. A video without XMLs is read with `images` alone.
- **Frame order.** Frame i is the file with the i-th shortest elapsed time. The time is the last
  `<days>d<hours>h<minutes>m` in the file name (set off from letters and digits around it), read as numbers:
  `(days*24 + hours)*60 + minutes`. `2d0h0m` comes before `10d0h0m`, and zero padding does not matter. Neither
  the zip's member order (shuffled in the example: `02d10h00m` is stored first) nor the names as text are
  used. A file without such a time, or two files of one time, raise. The order rests on the names alone: the
  example's PNGs hold no other time (their only chunks are IHDR, IDAT and IEND), and the XMLs' `<filename>`
  repeats the name.
- **`count`** pins the number of frames; another number raises with the times found.
- **`gaps`.** Elapsed times that are not evenly spaced (a scan missing) raise at open, naming where the times
  jump; `gaps: true` presents the frames there are, in time order.
- **Images** (no `boxes`): `tyx`, also for one frame; values as stored.
  - PNG: 8- or 16-bit grey, decoded by libpng (`imagecodecs`); `uint8` or `uint16`. RGB, palette, alpha and
    samples below 8 bits raise and say what the file is.
  - TIFF: the frame is the file's **first page**, one grey sample per pixel (MINISBLACK) of whole or real
    numbers. Pages after it must hold one pixel each and are passed over: an IncuCyte TIFF ends in a 1x1 page.
    A file whose further pages are images is a stack, and raises.
  - The format is told from the file's first bytes, not its extension. All frames of a video are of one
    format, size and dtype: the first frame's, checked on each frame when it is read.
- **Boxes** (`boxes` and `classes`): `tyx`, `uint16`, 0 where no box is; height and width are the XMLs'
  `<size>`, which must be one size.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its frame's XML. **The numbers
    restart in every frame and are not track ids**: object 5 of frame 3 is not object 5 of frame 4.
    `boxes: semantic` fills it with the 1-based position of its `<name>` in `classes`.
  - `classes`: the `<name>`s in class id order; every name the video's XMLs use must be in it. Give the
    videos of one dataset the same list and they have the same ids.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in `png-voc-zip-sizes-i483` and
    `tiff-jpeg-voc-zip-glob`: this snippet's planes equal `png-voc-zip-sizes-i483`'s on the same XMLs. See
    *Known limits* for what the example's files say about the convention.
  - A box that reaches past its image is cut to it. A box that keeps no pixel raises, as does a corner that is
    not a whole number.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value.
  - An XML without `<object>` is an all-background frame. An XML with a `DOCTYPE` or entity declaration or a
    root other than `<annotation>` raises. `<filename>`, `<folder>`, `<depth>`, `pose`, `truncated`,
    `occluded` and `difficult` are not read.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where a cell's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: a frame is one file, a deflated zip member and (for PNG) one deflate stream, so any
  region of it costs the file. The last frame read is kept; of a TIFF only the strips or tiles that meet the
  region are decoded. A frame of boxes costs no bytes (the XMLs were read at open). The zip is read by range
  through `io.open`; a zip that cannot be (`NeedsFetch`) is staged whole.
- **Open** reads the zip's directory and, for images, the first frame's file (its header is parsed; no pixel is
  decoded); for boxes, every matched XML and no image.
- **Voxel size:** `None`. The example's PNGs carry no `pHYs`, its TIFFs' resolution tags are the 72 dpi
  default, and VOC XML has no field for it. No time interval is reported either: the harness has no place for
  one. It is in the names (2 h in the example).

## Choosing params

Nothing has to be measured, and no other tool has to look into the files; each error lists the choices:

- `images`, `annotations`: leave `images` out and the error lists every video of the zip as a ready pattern
  with its frame count and time span: `'zenodo/test/phase_contrast/VID193_A5_4_*.png' (36 frames,
  00d00h00m..02d22h00m), 'zenodo/test/labels/VID193_A5_4/VID193_A5_4_*.xml' (36 frames, ...)`. A pattern that
  matches nothing gives the same list, and one that matches several videos lists theirs.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the matched XMLs with its object count: `'Dead' (1554), 'RAJI' (2185)`.
- `count`: the record's frame count, or the frame count in the listing above.
- `gaps`: only after the error that names the missing times, and with a reason.

## Known limits

- Frames are ordered by the elapsed time in their names and by nothing else. A series named otherwise (a
  frame counter, a date) is another snippet's.
- Folders of one video's channels (the example's `phase_contrast`, `GFP_calibrated`, `mCherry_calibrated`,
  with the same file names) are separate arrays; the snippet does not join them along c.
- One array is one video and one frame size.
- The pairing of images and XMLs is checked by file name and elapsed time at open. That an image has the
  height and width of its XML's `<size>` is not checked by the snippet (an array of boxes opens no image); the
  harness refuses a label whose shape differs from its raw's.
- Each PNG is decoded whole; each frame's member is inflated whole.
- No RGB, palette, alpha or tRNS PNGs; no colour or multi-image TIFFs; no polygons.
- More than 65,535 objects in one frame, or classes, raise.
- **The box convention is not stated in the files.** In the example's 6,865 boxes no `xmin` or `ymin` is 0:
  the smallest are 1 (in 121 and 356 boxes) and the largest `xmax` and `ymax` are 256, the image's width and
  height (in 155 and 131). Read as `[min, max)`, as this snippet does, a box at the left or top edge leaves
  the first pixel column or row unpainted; read as 1-based inclusive corners, every box would be one column
  and one row larger at its left and top. The image content does not decide it: the mean offset of the
  phase-contrast signal's centroid from `(min + max) / 2` is -0.60 to -0.78 px (x and y, both classes), where
  `[min, max)` predicts -0.5 and 1-based inclusive -1.0. The XMLs name no tool. The difference is at most one
  pixel on two sides of a box 3 to 27 px wide.
- 16-bit PNGs, tiled, big-endian and integer TIFFs, names without zero padding, `gaps` and the refusals were
  exercised on synthetic zips only.

## Example

`examples/zenodo-3515446-cart-lymphocytes-phase-contrast-boxes.yaml`: the Lymphocytes dataset, one 212 MB zip
(every member deflated) of an IncuCyte screen of CAR-T lymphocytes and Raji tumour cells.
`zenodo/test/phase_contrast/` holds the 256x256 8-bit grey PNGs of two videos, wells `VID193_A5_4` and
`VID193_A6_4`, 36 frames each from `00d00h00m` to `02d22h00m` every 2 h, and `zenodo/test/labels/<video>/` one
VOC XML per frame: 6,865 boxes named `RAJI` or `Dead`. Bound as two `tyx` raws (36, 256, 256), each with a
`semantic` label (1 = RAJI, 2 = Dead).

Tested on all of it, through the harness's loader and `io` over a local range server holding a downloaded copy
of the zip, against a separate reading (plain `zipfile`, `imagecodecs`, `tifffile`, `ElementTree` and a separate
rasterisation, frames sorted by a separate parse of the names):

- every frame of the two test videos, read in a shuffled order, and every `instance` and `semantic` box frame
  of both (72 + 144 frames), whole and by region;
- the GFP and mCherry folders of both test videos (uint8 PNG, 36 frames each), as further `tyx` arrays;
- the train video `VID193_A1_1`, which the example does not bind (no labels in the archive, and its
  36 x 1040 x 1408 frames would take nearly every crop from the labelled videos): all 36 phase-contrast TIFFs
  (uint8, LZW strips, a second 1x1 page) as `tyx` (36, 1040, 1408), and four frames each of its GFP and
  mCherry TIFFs (float32), whole and by region.

That the order is the order in time shows in the data too: in both test videos consecutive frames differ less
(mean absolute difference 7.6 and 6.8 grey levels) than frames 18 apart (12.2 and 9.7), and the number of boxes
per frame changes smoothly along t (71, 77, 77, 78, ... 109, 112, 111, 116 in `VID193_A6_4`).

Over the network (`zenodo.org`), `harness smoke` on the binding fetched 5.6 MB, and `harness crop --n 6` drew
six labelled frames with the boxes on the cells in `harness preview`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
