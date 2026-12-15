# tiff-zip-member-i396

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array. Supersedes `tiff-zip-member-krokicki-17`: it takes the same params
(`axes`, `channel`, `z_first`/`z_last`, `y_first`/`y_last`, `dtype`) and presents the same arrays, with three
differences, all about files that hold several channels:

- **A Zeiss LSM with several channels must say which channel it wants.** Without `channel` the open raises and
  lists the file's channels as its `CZ_LSMINFO` block describes them. `all_channels: true` keeps the `c` axis
  on purpose. `tiff-zip-member-krokicki-17` kept it silently.
- **A Zeiss LSM's voxel size is reported**, from `VoxelSizeX/Y/Z` of the same block.
  `tiff-zip-member-krokicki-17` reported `None` for an LSM.
- **One channel that is stored as its own uncompressed strip is read by offset**: the rows asked for, of that
  channel only, instead of the page with every channel decoded. An LSM stores its channels this way.

Why it exists: the raw of `figshare-24982107-hollandi-mouse-embryo-nuclei-masks` is a five-channel LSM (a DNA
stain, three antibody channels and a transmitted-light picture), and its labels are nuclei. The harness draws a
crop's plane over every non-spatial axis of the raw, `c` included, so an array that keeps `c` gives crops of one
channel each, drawn at random. The binding named no channel (`params: {}`), and 5 of the 16 sample crops showed
the transmitted-light channel under nucleus outlines. Nothing told the binding's author what the five channels
were: the superseded snippet reads none of the LSM header.

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs tifffile needs and the requested planes are fetched. A deflated
  member (or a server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole
  file with `io.fetch` (`access: file`). `open_array` reads headers only.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped. The native order is kept (an RGB `YXS` file is `yxc`, an LSM `ZCYX`
  is `zcyx`). Any other axis (`T`, …) or two letters mapping to the same axis fails with a message asking for
  `params.axes`. With `channel` the `c` is then removed.
- **dtype.** `params.dtype` when set, else the file's.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units); a Zeiss LSM's `VoxelSize{X,Y,Z}` (metres, as
  nanometres); or ImageJ `unit` + `X/YResolution` + `spacing`. Otherwise `None` (plain TIFF resolution tags
  describe print size, not voxels). A run of planes or rows does not change it.
- **Channels of a Zeiss LSM.** One line per channel, in file order, in the error that asks for `channel`:

  ```
  0: Ch2-T1 (colour #0000FF) - track 'DAPI ( Hoechst )', laser 405 nm, detector Pmt2, filter BP 420-480
  1: Ch3-T2 (colour #00FF00) - track 'FITC ( Cy 2 , Alexa 488, EGFP )', laser 488 nm, detector Pmt3, filter BP 505-550
  2: ChD-T2 (colour #FFFFFF) - track 'FITC ( Cy 2 , Alexa 488, EGFP )', laser 488 nm, detector PmtD, detects 415-735 nm; transmitted light (ChD is the transmitted-light detector), not fluorescence
  3: ChS1-T3 (colour #FF0000) - track 'Cy 3 (Rhod.,Texas Red, Alexa 546)', laser 543 nm, detector PmtSPI1, detects 561-636 nm, dye Alexa Fluor 568
  4: ChS1-T4 (colour #FFFFFF) - track 'Ex 633 (CY5)', laser 633 nm, detector PmtSPI1, detects 647-711 nm, dye Alexa Fluor 647
  ```

  The name and display colour are `ChannelColors`. A name `<data channel>-T<n>` points at the n-th acquired
  track of the scan information; when that track has a detection channel of that name, the line adds the
  track's name (the configuration the operator chose, often the dye), its lasers, and the channel's detector,
  emission filter or detection band, and dye. When it does not, the line stops at the name and colour. A data
  channel named `ChD` is Zeiss's transmitted-light detector (behind the condenser, no pinhole): a brightfield
  or DIC picture taken with the laser of its track, marked as such. Everything else on a line is the file's own
  words, cut to 60 characters.
- **One channel by offset.** When the pages store their samples apart (TIFF planar configuration "separate")
  and uncompressed, and the page read has one strip per sample of the full plane's size, a read of one channel
  (`channel`, or a region with one `c`) seeks to that channel's strip and reads the rows from the first to the
  last asked for. Every other page is decoded whole by tifffile, `asarray(key=k)`, as before: compressed or
  tiled pages, several strips per sample, interleaved samples (RGB), a read of all channels.
- **A stack with one IFD for all its planes** (ImageJ's way past 4 GiB) is read by byte offset, as in
  `tiff-zip-member-krokicki-17`: plane `k` at `page 0's data offset + k * plane bytes`, only the rows asked for.
- **What `dtype` checks, and when.** At `read`, not at `open`. A page decoded whole is checked whole, also when
  the region asked for is a small box of it. Rows read by offset (a one-IFD stack, one channel's strip) are
  checked as far as they were read. The error names the file and the plane and says which kind of value stands
  in the way and, when the numbers are whole and non-negative but too large, the smallest dtype that holds them.

## Params

All optional, except that a Zeiss LSM with several channels needs `channel` or `all_channels`.

- `channel`: 0-based index on the channel axis (tifffile `C`, or `S` for samples). **How to choose it for an
  LSM:** bind without it and run `harness smoke`; the error lists the channels (above). Take the one the labels
  annotate: for nucleus labels the DNA stain (a track named DAPI or Hoechst, a 405 nm laser, a blue emission
  filter), not an antibody channel that marks some nuclei, and never the transmitted-light one. Say in
  `reasons` which line you chose and why. For any other file it fails at open, naming the number of channels,
  when the file has no channel axis or the index is out of range; an LSM's error lists the channels again.
- `all_channels: true`: keep the `c` axis of a several-channel LSM. A crop then shows one channel drawn at
  random, with the labels over it, so this is for a file whose every channel is a picture the labels fit, or
  for an unlabelled raw that a stage's channel recipe will combine. It cannot be set with `channel`, fails on a
  file with no channel axis, and changes nothing on a channelled file that is not an LSM (its `c` axis is kept
  without it, as in `tiff-zip-member-krokicki-17`).
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order, including a `c` that `channel` collapses. Use it only when the file's own axes are wrong
  (a plain multi-page TIFF is `IYX` or `QYX`, read as `zyx`; when its pages are channels, `axes: cyx`), and give
  the reason in the binding's `reasons`. A wrong number of letters fails at open with the file's axes and shape.
- `z_first`, `z_last`: the run of file planes that forms the array. Fail at open, naming the number of planes,
  when the file has no z axis or `0 <= z_first <= z_last < planes` does not hold. **Give a raw and its label
  the same values**: the harness compares their shapes, not their offsets. A crop's `plane.z` in `crop.json`
  counts from the run's start: file plane = `plane.z + z_first`.
- `y_first`, `y_last`: the run of page rows that forms the array (a data bar above or below the image is left
  out). Fail at open when `0 <= y_first <= y_last < rows` does not hold. A crop's `box.y` counts from the
  run's start: page row = `box.y + y_first`.
- `dtype`: `uint8`, `uint16` or `uint32`, for a **label** file that stores whole numbers in a dtype the stage
  cannot take (a 0/255 mask or ids saved as float32). Choose the smallest that holds the record's largest
  value; if it is too small, or the file is not whole numbers after all, the read fails and says which dtype
  holds the values or that none does. Leave it out for raw images.

No param needs `harness describe`'s format parsers: channels come from this snippet's error, and the others from
the record or from the errors named above.

## Known limits

- The channel list is read for a Zeiss LSM only. An OME-TIFF or an ImageJ hyperstack with several channels
  keeps its `c` axis without `channel`, as before, and an out-of-range `channel` there names only their number.
- A channel line's track details rest on the name's `-T<n>` meaning the n-th acquired track. Where the file
  does not bear that out (no detection channel of that name in that track) the details are left out, not
  guessed. The transmitted-light mark rests on the name `ChD` alone.
- An LSM's `VoxelSize*` are taken as stated; a time series or a line scan (an axis that does not map to
  `czyx`) fails at open asking for `params.axes`, as any such TIFF.
- `dtype` is checked on what a read decodes, not on the whole file at open, and with one channel read by offset
  only on the rows read. It names unsigned types only.
- `smoke` warns that an array with `dtype` does not have the record's dtype. That is the declared conversion.
- Only `series[0]`; other series (an LSM's thumbnails) and pyramid levels are ignored.
- Pages decoded whole are decoded whole even for a small region. A generic multi-page TIFF (not
  ImageJ/OME/LSM/shaped) makes tifffile read every IFD at open. Only rows can be cut, not columns.
- The offset paths trust the layout tifffile reports: a one-IFD stack whose ImageJ description states the wrong
  plane count is read with the wrong shape, as ImageJ itself would read it.
- `voxel_size_nm` units other than nm/µm/mm (OME, ImageJ) are treated as unknown.
- No one-hot collapse of channels to class ids (`tiff-zip-member-channel` does that), and no choice of one
  class of a class-id map (`tiff-zip-member-class`).
- A deflated zip member is staged whole, however large.

## Example

`examples/figshare-24982107-hollandi-mouse-embryo-nuclei-masks.yaml`: the embryo LSM (figshare file 5886078,
134,891,966 B, read by range) with `channel: 0`, and Expert 1's `Labels.tiff`, a deflated member of
`Expert1.zip` staged whole, with `axes: zyx`.

| file | TIFF | params | array |
|---|---|---|---|
| `4May15FGFRionCD1_SU54_LM1.lsm` | LSM, `ZCYX [99, 5, 512, 512]` uint8, uncompressed, one strip per channel; a second series of thumbnails | `channel: 0` | `zyx [99, 512, 512]` uint8, voxel 1000 x 292.97 x 292.97 nm, `plane` |
| `Expert1/embryo_manual/Labels.tiff` | 99 pages, `QYX`, int32, deflate | `axes: zyx` | `zyx [99, 512, 512]` int32, ids 1-58, `file` |

What was checked on the real files, through this snippet and the harness's loader and `io`:

- The open without `channel` raises with the five lines shown above (1,048,576 B fetched); `channel: 5` raises
  with the same list; `channel` with `all_channels` raises.
- Each channel read whole and compared with Expert 1's labels (2.25 % of the voxels):

  | channel | mean inside the labels | mean outside | median |
  |---|---|---|---|
  | 0 `Ch2-T1`, Hoechst track | 86.7 | 0.7 | 0 |
  | 1 `Ch3-T2` | 31.7 | 0.1 | 0 |
  | 2 `ChD-T2`, transmitted light | 32.0 | 33.8 | 34 |
  | 3 `ChS1-T3` | 26.6 | 0.8 | 0 |
  | 4 `ChS1-T4` | 33.0 | 1.1 | 0 |

  Channel 2 is the grey picture the reviewer saw: the same level inside and outside the nuclei. Channel 0 is the
  brightest in the nuclei and dark elsewhere, and is the one the file's track name calls Hoechst.
- Against `tiff-zip-member-krokicki-17` on the same file: on planes 0, 17, 45 and 98, each of the five channels
  read by offset (whole, with stepped and reversed slices, a single row) equals that channel of the page
  tifffile decodes, and `all_channels: true` presents the array that snippet presents without params (`zcyx
  [99, 5, 512, 512]`), plane for plane. One 256x256 box of one plane costs one 1 MiB block here and two there.
- `harness smoke`: ok, no warnings, no errors, shapes `[99, 512, 512]` and `[99, 512, 512]`, 1,848,023 B.
- `harness crop --n 16`: 16 crops made (8 on an annotation, 8 random), none rejected for content, 11,534,336 B;
  every `crop.json` has `plane.c: null` and the voxel size. The overlays show nuclei on a dark background with
  the outlines on them. `harness verify` finds one thing on each crop, `crop.json has no licence`: the record
  block of the issue carries no licence, which is not this snippet's to give.
- `harness describe --binding`: raw `zyx` uint8 with the voxel size; the label has 5 to 12 ids on each of five
  planes, every id one component.

Not from real data, on files written for the purpose and served by the harness's range server: pages with
samples stored apart, read by offset (little- and big-endian) and by tifffile where the strips do not allow it
(deflate, several strips per sample), each equal to `tiff-zip-member-krokicki-17`'s read; one channel of a
5 MiB page fetched within two blocks; `dtype` and the row and plane runs together with the strip read, and a
fractional value found only when its rows are read; `all_channels` on other files; the channel lines for an LSM
header without names, without tracks, with one track and with control characters in a name; and, without the
new params, the same arrays and the same errors as `tiff-zip-member-krokicki-17` on ImageJ, OME, plain, RGB and
float files, stored and deflated members.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
