# incucyte-channel-folders-voc-zip-time-series-i1536

Reads a time-lapse that a zip keeps as **one grey image file per frame and channel**, in **a folder per channel**
with the same file names in each (`phase_contrast/`, `GFP_calibrated/`, `mCherry_calibrated/`), each file **named
with the time elapsed since the first scan** (`VID193_A5_4_01d06h00m.png`: 1 day, 6 hours, 0 minutes, the way an
IncuCyte names its exports), as **one array with a t and a c axis** (`tcyx`), and the **Pascal VOC boxes** of its
frames, one XML per frame, rasterised on the same frames (`tyx`).

How it stands to the readers of the same files:

- `incucyte-frames-voc-zip-time-series-i1457` reads these files too, in the same frame order and with the same
  boxes, but **one channel folder per array** (`tyx`). It reads the example's record as it is (checked:
  `harness smoke` gives (48, 256, 256) for a video and its boxes) and stays the reader for one channel. This
  snippet is its reading code with the channel folders joined along c, for a record that states several channels
  of one image; it supersedes nothing. On a pattern without `{channel}` the two give the same array.
- `png-voc-zip-sizes-i483` presents each file as a z plane, in the order of the names as text; SPEC §2 forbids
  that for a record with time.

## What it reads

- **URL.** One url: the zip (a plain URL). The files inside it are chosen by params, not by a `::<glob>` url,
  which raises.
- **`images`** (every array). An `fnmatch` pattern over the zip's member names (`*` also crosses `/`) for the
  image files of **one video**, with `{channel}` written once where the name of the channel's folder stands:
  `zenodo/test/{channel}/VID193_A5_4_*.png`. In each channel the matched files differ in their elapsed time
  only; a pattern that matches two videos (`zenodo/test/{channel}/*.png` holds two wells) raises and lists a
  pattern for each. `{channel}` stands in the folder part of the pattern, never in the file name. macOS sidecar
  members (`__MACOSX/`, `._name`) are never frames; a pattern that matches any other file without an elapsed
  time in its name (a folder's `.DS_Store` under `folder/*`) raises and names it.
- **`channels`** (with `{channel}`). What `{channel}` stands for in each channel, in c order:
  `[phase_contrast, GFP_calibrated, mCherry_calibrated]`. Each entry is taken as written, not as a pattern. The
  array is `tcyx` with one channel per entry, also for a list of one. **The order is the binding's**: the files
  state no channel order, so the binding takes it from the record and says so in its reasons. Open raises unless
  - every channel holds a file at every elapsed time of the first, under the same file name (the times missing
    on either side are named), and
  - the first file of every channel is of one format, size and dtype (each channel's is named). Values are read
    as stored, so channels of different dtypes are not joined: they are arrays of their own.
- **A pattern without `{channel}`** names one channel's files and gives `tyx`, as
  `incucyte-frames-voc-zip-time-series-i1457` does; `channels` then raises.
- **`annotations`.** The pattern for the video's VOC XMLs. Needed with `boxes`. On an array of images it is
  optional and only checked. Either way open raises unless it matches the same elapsed times as `images` and
  every XML has the file name of its image (without folder and extension), and names the times without a
  partner. A raw and its label that are given the same `images`, `channels` and `annotations` therefore hold
  the same frames, **label frame i being raw frame i**, and a frame's boxes lie on all its channels. A video
  without XMLs is read with `images` alone.
- **Frame order.** Frame i is the file with the i-th shortest elapsed time. The time is the last
  `<days>d<hours>h<minutes>m` in the file name (set off from letters and digits around it), read as numbers:
  `(days*24 + hours)*60 + minutes`. `2d0h0m` comes before `10d0h0m`, and zero padding does not matter. Neither
  the zip's member order (shuffled in the example: `VID193_A5_4_03d20h00m.png` is stored first) nor the names
  as text are used. A file without such a time, or two files of one time in one channel, raise. The order rests
  on the names alone: the example's PNGs hold no other time (their only chunks are IHDR, IDAT and IEND), and
  the XMLs' `<filename>` repeats the name.
- **`count`** pins the number of frames; another number raises with the times found.
- **`gaps`.** Elapsed times that are not evenly spaced (a scan missing) raise at open, naming where the times
  jump; `gaps: true` presents the frames there are, in time order.
- **Images** (no `boxes`): `tcyx`, or `tyx` without `{channel}`; also for one frame. Values as stored.
  - PNG: 8- or 16-bit grey, decoded by libpng (`imagecodecs`); `uint8` or `uint16`. RGB, palette, alpha and
    samples below 8 bits raise and say what the file is.
  - TIFF: the frame is the file's **first page**, one grey sample per pixel (MINISBLACK) of whole or real
    numbers. Pages after it must hold one pixel each and are passed over: an IncuCyte TIFF ends in a 1x1 page.
    A file whose further pages are images is a stack, and raises.
  - The format is told from the file's first bytes, not its extension. Every file of an array is of one
    format, size and dtype: the first frame's, checked on each file when it is read.
- **Boxes** (`boxes` and `classes`): `tyx`, `uint16`, 0 where no box is; no c axis. Height and width are the
  XMLs' `<size>`, which must be one size.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its frame's XML. **The numbers
    restart in every frame and are not track ids**: object 5 of frame 3 is not object 5 of frame 4.
    `boxes: semantic` fills it with the 1-based position of its `<name>` in `classes`.
  - `classes`: the `<name>`s in class id order; every name the video's XMLs use must be in it. Give the
    videos of one dataset the same list and they have the same ids.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in `incucyte-frames-voc-zip-time-series-i1457`,
    `png-voc-zip-sizes-i483` and `tiff-jpeg-voc-zip-glob`. See *Known limits* for what the example's files say
    about the convention.
  - A box that reaches past its image is cut to it. A box that keeps no pixel raises, as does a corner that is
    not a whole number.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value.
  - An XML without `<object>` is an all-background frame. An XML with a `DOCTYPE` or entity declaration or a
    root other than `<annotation>` raises. `<filename>`, `<folder>`, `<depth>`, `pose`, `truncated`,
    `occluded` and `difficult` are not read.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where a cell's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: one channel of one frame is one file, a deflated zip member and (for PNG) one deflate
  stream, so any region of it costs the file. A read takes the files of the channels it asks for and no others
  (`c: 2` reads one file, a slice of c one per channel); the channels last read of one frame are kept. Of a TIFF
  only the strips or tiles that meet the region are decoded. A frame of boxes costs no bytes (the XMLs were
  read at open). The zip is read by range through `io.open`; a zip that cannot be (`NeedsFetch`) is staged
  whole.
- **Open** reads the zip's directory and, for images, the first frame's file of each channel (its header is
  parsed; no pixel is decoded); for boxes, every matched XML and no image.
- **Voxel size:** `None`. The example's PNGs carry no `pHYs`, its TIFFs' resolution tags are the 72 dpi default,
  and VOC XML has no field for it. No time interval is reported either: the harness has no place for one. It
  is in the names (2 h in the example).

## Choosing params

Nothing has to be measured, and no other tool has to look into the files; each error lists the choices:

- `images`, `channels`, `annotations`: leave `images` out and the error lists every video of the zip as a ready
  pattern with its frame count and time span, the folders of one video's channels joined into one pattern:
  `'zenodo/test/{channel}/VID193_A5_4_*.png' with channels ['GFP_calibrated', 'mCherry_calibrated',
  'phase_contrast'] (48 frames, 00d00h00m..03d22h00m each)`,
  `'zenodo/test/labels/VID193_A5_4/VID193_A5_4_*.xml' (48 frames, 00d00h00m..03d22h00m)`. Videos are joined
  where their patterns differ in one folder name only. The folders are listed sorted by name; their order
  along c is taken from the record. A pattern that matches nothing, a missing `channels` and a channel that
  holds no file of the video give the same list.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the matched XMLs with its object count: `'Dead' (2211), 'RAJI' (2858)`.
- `count`: the record's frame count, or the frame count in the listing above.
- `gaps`: only after the error that names the missing times, and with a reason.

## Known limits

- Frames are ordered by the elapsed time in their names and by nothing else. A series named otherwise (a
  frame counter, a date) is another snippet's.
- The channels are folders (or parts of folder names) that hold the same file names. Channels told apart in the
  file name, or kept as samples of one file (RGB), are another snippet's.
- That the folders are channels of one field of view, pixel on pixel, is the record's statement, which the
  binding cites; the snippet checks times, names, format, size and dtype, not the content.
- Channels of different dtypes are not joined (the example's train video: phase contrast `uint8`, GFP and
  mCherry `float32`).
- One array is one video and one frame size.
- The pairing of images and XMLs is checked by file name and elapsed time at open. That an image has the
  height and width of its XML's `<size>` is not checked by the snippet (an array of boxes opens no image); the
  harness refuses a label whose shape differs from its raw's.
- Each PNG is decoded whole; each file's member is inflated whole.
- No RGB, palette, alpha or tRNS PNGs; no colour or multi-image TIFFs; no polygons.
- More than 65,535 objects in one frame, or classes, raise.
- **The box convention is not stated in the files.** In the example's 9,753 boxes no `xmin` or `ymin` is 0: the
  smallest corner is 1 (661 times) and the largest `xmax` or `ymax` is 256, the image's width and height (472
  times). Read as `[min, max)`, as this snippet does, a box at the left or top edge leaves the first pixel
  column or row unpainted; read as 1-based inclusive corners, every box would be one column and one row larger
  at its left and top. The XMLs name no tool. `incucyte-frames-voc-zip-time-series-i1457` measured the same on
  the sister record's files and found the image content undecided between the two. The difference is at most
  one pixel on two sides of a box.
- The example's zip holds no 16-bit PNGs, names without zero padding, unevenly spaced times, channels that
  lack a frame or folders whose file names or sizes differ: these were exercised on synthetic zips only. Tiled,
  big-endian and integer TIFFs of more than 8 bits were not exercised here; that code is
  `incucyte-frames-voc-zip-time-series-i1457`'s, unchanged.

## Example

`examples/zenodo-3484127-lymphocyte-raji-detection.yaml`: Tracking Lymphocyte Populations, one 214 MB zip (every
member deflated) of an IncuCyte screen of lymphocytes co-cultured with Raji cells.
`zenodo/test/{phase_contrast,GFP_calibrated,mCherry_calibrated}/` hold the 256x256 8-bit grey PNGs of two
videos, wells `VID193_A5_4` and `VID193_A6_4`, 48 frames each from `00d00h00m` to `03d22h00m` every 2 h, under
the same names in the three folders, and `zenodo/test/labels/<video>/` one VOC XML per frame: 9,753 boxes named
`RAJI` (5,962) or `Dead` (3,791). Bound as two `tcyx` raws (48, 3, 256, 256), c = phase contrast, GFP, mCherry,
each with an `instance` and a `semantic` label (48, 256, 256; 1 = RAJI, 2 = Dead).

Tested on all of it, through the harness's loader, on a downloaded copy of the zip, against a separate reading
(plain `zipfile`, `imagecodecs`, `tifffile`, `ElementTree` and a separate rasterisation, frames sorted by a
separate parse of the names):

- every frame of the two test videos in all three channels, read whole in a shuffled order and by region (one
  channel, a slice of channels, a stepped slice of x), and every `instance` and `semantic` box frame of both
  (288 image planes, 192 box frames);
- other channel lists (two folders in another order, one folder) and a pattern without `{channel}` (`tyx`);
- the train video `VID193_A1_1`, which the example does not bind (no labels in the archive, and its
  36 x 1040 x 1408 frames would take nearly every crop from the labelled videos): three frames of its
  phase-contrast TIFFs (uint8, LZW, a second 1x1 page) as `tyx` (36, 1040, 1408) and of its GFP and mCherry
  TIFFs (float32) as `tcyx` (36, 2, 1040, 1408), whole and by region; the three folders together raise, naming
  each channel's dtype;
- the refusals: no params, `{channel}` without `channels`, a folder that does not exist, a pattern of two
  videos, `channels` without `{channel}`, `{channel}` in the file name, the other video's XMLs, `boxes` without
  `annotations` or `classes`, a class that is not listed, a wrong `count`;
- on small zips made for the test: 16-bit PNGs under names without zero padding (`2d0h0m` before `10d0h0m`),
  `{channel}` as a part of a folder name and a folder name with a `[` in it, `gaps` and its refusal, a channel
  that lacks a frame, folders whose file names differ, channels of two sizes, and a later frame of another
  size than the first (refused when it is read).

That the order is the order in time shows in the data too: in both test videos consecutive phase-contrast
frames differ less (mean absolute difference 7.8 and 7.9 grey levels) than frames 24 apart (12.4 and 11.9), and
the number of boxes per frame changes smoothly along t (71, 77, 77, 78, ... 138, 146, 144 in `VID193_A6_4`).

Over the network (`zenodo.org`), `harness smoke` on the binding fetched 8.5 MB, and `harness crop --n 6` drew
six labelled crops, each one channel of one frame; in `harness preview` the boxes lie on the cells of an mCherry
frame.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
