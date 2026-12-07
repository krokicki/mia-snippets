# png-zip-staged-glob-krokicki-20

Reads greyscale PNG members of a zip whose server ignores `Range`, as a z stack: the zip is staged whole with
`io.fetch(<zip url>)` and its members are read from the local file with `zipfile`.

The other zip snippets (`png-image`, `png-channels`, the `*-zip-glob` readers) reach a member through `io.open`,
`io.fetch`, `io.list` or `io.expand` on the zip, which read its directory by range. A host that answers a ranged
request with 200 and the whole body (www.health-atlas.de, the Leipzig Health Atlas) fails all of them with
`NeedsFetch: ... server ignored Range (status 200); io.fetch can get a whole file, but not a zip member`.
`io.fetch` of the zip itself works there (one plain GET), and that is what this snippet uses. It is
`tiff-zip-staged-instance-masks` for PNG, with a glob that stacks the matches along z.

- **URLs.** Each url is a zip, with no `::`: the pattern for the members goes in `params.glob`. A url with `::`
  raises with that explanation. The url is the zip so that the harness's own `fetch`, which calls `io.expand`
  and `io.fetch` on every binding url, stages and records the zip (`outcome: fetched`, then `cached`); a
  `<zip>::<member>` url would raise `NeedsFetch` there. Several urls are several zips with the same layout,
  concatenated in binding order; a zip named twice raises.
- **`glob`** (required) picks the PNGs inside each zip: an `fnmatch` pattern over member names (`*` also crosses
  `/`). Every match is one z plane, sorted by name as strings within a zip (`tile_01_02` before `tile_01_10`;
  numbers that are not zero-padded sort as text). **How to choose it:** `harness list` and `harness describe`
  cannot list such a zip, so bind any pattern, and when it matches nothing the error lists what the zip holds:
  its file names with every whole-word number replaced by `#` (`specimen_#/specimen_#_tile_#_#/..._channel_CD14_
  type_original_mode_gs.png`; `CD14` and `Pax5` keep their digits), each with its number of files and its first
  name, at most 40 patterns. A zip with no match raises, also when another zip of the array has one.
- **`size: [height, width]`** (optional) keeps only the matched files of that size. An array has one shape, and
  the tiles of a scan are often smaller in the last row and column. Without `size`, matches that differ in
  height or width raise an error listing each size as this param takes it, with its number of files and its
  first and last name; a `size` no file has raises the same list. Bind one array per size, and give a raw and
  the labels paired with it the same `size`: when both globs match one file per tile, the two stacks then hold
  the same tiles in the same order. Sizes come from the PNG headers, read at open.
- **Files.** Greyscale PNG (colour type 0) of bit depth 1, 2, 4, 8 or 16, stored or deflated in the zip. RGB,
  RGBA, grey + alpha and palette PNGs raise at open, naming the file; so does a member that is not a PNG. All
  files of one array must have one bit depth (a glob that takes 8-bit images and 1-bit masks together raises
  with the count of each). A grey PNG with a `tRNS` chunk raises at `read` (the decoder returns it with an alpha
  sample).
- **Values.** As stored. A 1-, 2- or 4-bit PNG gives its stored sample values (a 1-bit mask is 0/1, a 4-bit
  image 0..15), not the 0..255 that libpng and most viewers stretch them to: a record written from a decoded
  file lists such a mask as {0, 255}. The same pixels are non-zero either way.
- **Axes.** `zyx`, and `z` is there for one file too. The z axis is a stack of separate images in name order,
  not depth.
- **dtype.** `uint8`, or `uint16` for 16-bit files.
- **Access.** `plane`: a PNG is inflated and decoded whole whatever the region asked for. The last decoded plane
  is kept, so the crops of one plane cost one decode. `open_array` stages every zip of the array with `io.fetch`
  (its whole size counts against the job's byte cap once; later arrays, and later jobs with the same dataset
  cache, hit the cache) and reads the first 33 bytes (the IHDR chunk) of every matched member, inflating only
  the start of a deflated one: no pixels. `zipfile` checks each member's CRC when `read` inflates it.
- **Voxel size.** `None`. A `pHYs` chunk is a print density more often than a pixel size, and is not read.

## Tested on

`lha-dlbcl-macrophage-ihc-fluorescence-masks`: `yh_specimen_01.zip`, 169,231,682 bytes, staged in one GET
(about 15 to 60 s). 1,516 entries, 1,442 of them files (790 stored, 652 deflated): 1,368 PNGs in 72 tile folders
`specimen_01/specimen_01_tile_<row>_<col>/`, rows 01-09 and columns 01-08, 19 PNGs each
(`..._channel_<CD14|CD163|Pax5|DAPI>_type_<original_mode_gs|cartoon_mode_gs|segment_mode_bw|convhull_mode_bw>.png`,
`_type_multiple_mode_bw` for CD14 and CD163, `_type_evalmask_mode_bw` for DAPI) and a `__logfile.txt`. The
`_gs` files are 8-bit grey, the `_bw` files 1-bit grey; chunks are IHDR, tIME, IDAT, IEND only.

The tiles are **not all 1000 x 1000** as the record says: 56 are (rows 01-08, columns 01-07), 8 are 1000 x 680
(column 08), 7 are 960 x 1000 (row 09) and tile 09_08 is 960 x 680, the same for every channel and type. The
example binding therefore binds each channel once per size, 16 raws and their 16 `segment` masks.

Checked there: every plane of the `original`, `segment`, `multiple` and `evalmask` arrays (792 planes, all four
sizes) equals an independent decode of the member with pypng, which returns stored values; raw and label stacks
of one channel and size list the same tile folders in the same order; `harness smoke`, `crop` (16 crops),
`verify`, `preview`, `fetch` and `describe --binding` ran on the example binding. `harness stage` was not run.

## Known limits

- The job's byte cap must admit the whole zip, even for one small member. Use the other zip snippets when the
  server answers `Range`.
- `harness list <zip>` and `harness describe <zip>` still raise `NeedsFetch` on such a host: the member names
  and sizes come from this snippet's errors (above), not from them.
- One array, one size and one bit depth. A set of several sizes is one array per size; nothing is padded,
  cropped or stitched. In the tested zip the tiles of a specimen are neighbouring fields of one scan
  (`tile_<row>_<col>`: the last rows of a tile continue in the first rows of the tile below it, and likewise
  to the right, measured on DAPI at four tiles), but each is read as its own plane, so no crop crosses a tile border.
- Greyscale only: no RGB, alpha or palette PNGs, no channels axis. One stain per file is one array per stain.
- z order is the string order of member names within each zip. A raw and a label pair plane by plane only when
  their globs match the same tiles; the snippet checks that their shapes agree (through the harness), not their
  names.
- A decoded plane is held in memory until another plane is read (1 or 2 bytes per pixel).
