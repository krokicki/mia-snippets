# tiff-frame-files-zip-t-runs-i1211

A time-lapse kept as one single-page TIFF per frame among the members of one zip, presented as one array with a
`t` axis: `tyx`, or `tcyx` for pages with samples (RGB) whose `channel` is not chosen. Where the frame size
changes inside a series, or a frame number is missing, the series is several t arrays, one per **run** of
consecutive frames of one layout, and the binding names the run each array presents. Nothing is resampled,
padded or cut.

Written for `zenodo-21298293-ciproseg-ecoli-phase-contrast` (issue #1211): `CiproSeg_v1.0.0.zip`, 133,064,429
bytes, 590 members named with backslashes, 289 phase-contrast frames under
`CiproSeg_v1.0.0\dataset\images\<condition>\NN.tif` and their 289 binary masks under `...\masks\<condition>\NN.tif`,
four conditions, each a time-lapse. `tiff-zip-staged-glob-krokicki-53` reads such members stacked along z and
refuses a series whose frame size changes; no reader of the catalog presented them along t.

## What it reads

- **url**: one, the zip's plain url. No `::`: the frames are chosen by `members`.
- **the zip** is taken whole with `io.fetch` and read locally with the standard library's `zipfile`, which
  checks each member's CRC-32 when it is read. Why whole: every TIFF member here is deflated, so none can be
  read in part, and an array's runs are known only from the TIFF header of every chosen frame (the IFD lies at
  the end of the file in 259 of the 289 raw frames), so opening the arrays of a binding costs the members of
  its series, which are 122.5 of the zip's 133 MB. Member by member that is one request each of a host whose
  rate limit is shared by every job of an address: measured on 2026-12-18, 12 members took 250 s (0.3 s to
  85 s each), the whole zip 76 s. With the plain url in the binding, `harness fetch` stores the zip once and
  every later job, a stage without network included, reads it from the cache.
- **the frames**: the file members `members` matches (directory entries and macOS sidecars never match). Member
  names are matched as the zip writes them: this zip uses `\` between folders, another `/`.
- **the order, and which label frame belongs to which raw frame**: the number in the file name. `00.tif` is frame
  number 0, `49.tif` 49; the default takes the one run of digits in the file name (without its ending) as a
  whole number, so `2.tif` comes before `10.tif`, and `number` gives the expression where a name holds several.
  Two chosen files with one number raise. For this dataset the README of the zip says so: the frames of a
  condition are numbered in time order, and "each microscopy image has a corresponding mask with the same
  filename and experimental condition".
- **runs**: in the order of their numbers, the chosen files fall into runs; a new run starts where a frame's
  layout (height, width, dtype, samples, photometric interpretation) is not that of the frame before it, or
  its number is not the next one. Compression is no part of the layout: `treatedsilica` changes from LZW to
  uncompressed at `20.tif` inside one run. `frames: [first, last]` names one run, and frame `i` of the array is
  the file numbered `first + i`. A raw and a label bound to the same `frames` therefore pair by number, by
  construction, and the reader refuses a `frames` that is not exactly one run of the files it was given.
- **a frame's file**: a TIFF of one page (`YX`, or `YXS` / `SYX` with samples), any dtype and compression
  `tifffile` decodes. The page count is that of the file's IFDs. An ImageJ description that still tells of the
  stack a frame was cut from (`images=50 slices=50` on a file of one page, as in 154 raw frames and 45 masks
  here) is not read, so such a file is one frame, not a stack. A file of several pages, a palette or a
  MINISWHITE page, or a file that is not a TIFF raises at open with its name.
- **samples**: a grey page is `tyx`. A page with samples is `tcyx` with every sample in file order, or `tyx`
  with the one sample `channel` names. Nothing is averaged.
- **dtype**: the files'. A mask of 0 and 255 is presented as 0 and 255.
- `access` is `plane`: a frame is one deflated member and one page, so any box of it costs it whole. The frame
  decoded last is kept, since the crops of one frame are read one after another.
- `voxel_size_nm`: `None`, or with `calibration` the pixel size the dataset's own table gives for the run (y and
  x; time has no entry). The frames' resolution tags are not read: here they are 300 dpi defaults (the LZW
  frames and `treatedsilica` 20-49, whose ImageJ unit is `inch`), a header copied from a stack (the others) or
  absent (the masks), and they disagree inside a run.

## Choosing the params

No param needs `harness describe`: each is chosen from an error of `harness smoke`, which lists what the zip
holds.

- `members`: leave it out (or match nothing) and the error lists the zip's folders as ready globs with their
  file counts and first and last names, e.g. `'CiproSeg_v1.0.0\dataset\images\controlsilica\*.tif' (85: '00.tif'
  to '84.tif')`. Take the folder of one series. In YAML write a glob with backslashes plain or in single
  quotes; in double quotes YAML reads `\d` as an escape.
- `frames`: leave it out and the error lists the runs of the chosen files, e.g. `[0, 39]: 40 frames of 446 x 512
  (y x), uint8, 3 samples (RGB); [40, 84]: 45 frames of 968 x 1292 (y x), uint8, 3 samples (RGB)`. Bind one
  array per run, and give a label the `frames` of its raw. A series of one size has one run and still names it.
- `channel`: only for pages with samples, when one of them is the picture (grey stored as RGB: 0). The runs'
  layout in the error above says how many samples a frame has; an index out of range raises with them.
- `number`: only when the error says a file name holds no or several runs of digits; a regular expression whose
  group matches the frame number in the member's full name.
- `calibration`: the member name of a CSV with the columns `series, frame_start, frame_end, um_per_pixel`, when
  the zip has one (it is among the `.csv` globs of the `members` listing; a wrong name raises with the zip's
  csv, tsv and txt members, another table with its columns). The row used is the one whose `series` is the name
  of the folder directly above the run's frames and whose frame range covers the run; without exactly one pixel
  size from such rows the error lists the table's rows.

## Tested on

`examples/zenodo-21298293-ciproseg-ecoli-phase-contrast.yaml`: six raw arrays and their six masks, 289 frames.

| series | `frames` | array (t, y, x) | nm per pixel |
|---|---|---|---|
| controlnonsilica | [0, 49] | 50 x 537 x 573 | 107.9 |
| treatednonsilica | [0, 53] | 54 x 537 x 573 | 106.4 |
| treatedsilica | [0, 49] | 50 x 668 x 448 | 204.1 |
| treatedsilica | [50, 99] | 50 x 370 x 340 | 204.0 |
| controlsilica | [0, 39] | 40 x 446 x 512 | 204.6 |
| controlsilica | [40, 84] | 45 x 968 x 1292 | 107.0 |

- `harness smoke`: ok, no warning, the twelve shapes above, 133,064,429 bytes on an empty cache and 0 after.
- Every frame of the twelve arrays (578 reads) equals an independent decode of the member numbered `first + t`
  (sample 0 for the raws), read straight from the zip with `zipfile` and `tifffile.imread`.
- Across the size changes, one after the other: `treatedsilica\49.tif` (last frame of `[0, 49]`) then
  `treatedsilica\50.tif` (frame 0 of `[50, 99]`), `controlsilica\39.tif` then `40.tif`, and the four matching
  masks; the mask outlines lie on the cells on both sides of the change.
- `harness crop --n 12` made 12 crops with their labels, and their previews show the outlines on the cells.
- On zips made for the test: a missing frame number splits a series into two runs, forward-slash names, a
  `number` expression for `pos2_t017_c1.tif` names, 16-bit grey frames, and the refusals of a multi-page file,
  a palette page, a MINISWHITE page and a file that is not a TIFF.

## Known limits

- The zip is taken whole. For a zip much larger than the series bound from it this is the wrong reader, and a
  zip above the job's byte cap raises `BudgetExceeded`.
- `open_array` inflates every chosen member once to read its TIFF header (the 100 `treatedsilica` frames, 53 MB,
  take under a second); no pixel is decoded before a read.
- A series is one file per frame with one page each. A frame of several channels as several files, or z planes
  as pages, is not read.
- A run is presented as stored. In this dataset `controlsilica` 40.tif to 84.tif carry a red "10 µm" scale bar
  burned into the pixels (1,546 pixels at y 897-935, x 1177-1270, the same in all 45 frames): the three
  samples are equal everywhere else in all 289 frames, and on the bar sample 0 is bright (255) and samples 1
  and 2 are dark (0), so every choice of `channel` shows it. `treatedsilica` 50.tif has a black one in the same
  corner. No mask marks them.
- Runs are split where a number is missing, so a series that skips numbers by design (every second frame kept)
  comes as runs of one frame each.
- The calibration table's column names are those of this dataset.
