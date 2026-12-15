# tiff-zip-member-i566

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array. Supersedes `tiff-zip-member-i396`: it takes the same params (`axes`,
`channel`, `all_channels`, `z_first`/`z_last`, `y_first`/`y_last`, `dtype`) and presents the same arrays, with
one difference:

- **The TIFF Orientation tag is applied.** A file that says its rows are stored from the bottom up, or its
  columns from right to left, is presented the right way up, so that it lies on a pair that is stored the usual
  way. `tifffile` hands on the stored order (as ImageJ does), and `tiff-zip-member-i396` with it.
  `orientation: stored` keeps the stored order.

Why it exists: in `s-biad1026-go-nuclear-plant-nuclei-3d` every label file
(`<stack>_n_stain_StarDist_goldGT.tif`) carries `Orientation = 4` on each of its pages, "row 0 is the bottom of
the picture", and the raw beside it (`<stack>_n_stain_TO-PRO-3.tif`) carries no such tag, so its row 0 is the
top. Both have the same shape, so nothing failed: `tiff-zip-member-i396` laid the labels over the raw mirrored
top to bottom. The crop judge saw nucleus outlines on dark gaps and on background noise, and bright nuclei
without one, in 8 of the sample crops. Nothing else is wrong with the files: turned as the tag says, the labels
lie on the nuclei to the voxel (below).

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs tifffile needs and the requested planes are fetched. A deflated
  member (or a server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole
  file with `io.fetch` (`access: file`). `open_array` reads headers only.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped. The native order is kept (an RGB `YXS` file is `yxc`, an LSM `ZCYX`
  is `zcyx`). Any other axis (`T`, …) or two letters mapping to the same axis fails with a message asking for
  `params.axes`. With `channel` the `c` is then removed.
- **Orientation.** The TIFF `Orientation` tag (274) of the series' first page says where the page's stored row
  0 and column 0 lie in the picture. Without the tag, or with 1, row 0 is the top and column 0 the left, and
  the page is read as stored. With 4 the rows are stored from the bottom up, with 2 the columns from right to
  left, with 3 both: the array then presents them turned round, so that its row 0 is the top of the picture
  and its column 0 the left. Only the selection changes: a read of rows `a..b` of the picture asks the file
  for its stored rows `rows-1-b..rows-1-a` and hands them back in the picture's order, through every read path
  below (pages decoded whole, a one-IFD stack and one channel's strip by offset), and no more is decoded than
  before. Values 5 to 8 exchange rows and columns, and the open refuses them, naming the value and the two
  choices of `orientation`. A value TIFF does not define (0, 9, ...) is taken as the default. With
  `orientation: stored` the tag is not looked at.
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
  `tiff-zip-member-i396`: plane `k` at `page 0's data offset + k * plane bytes`, only the rows asked for.
- **What `dtype` checks, and when.** At `read`, not at `open`. A page decoded whole is checked whole, also when
  the region asked for is a small box of it. Rows read by offset (a one-IFD stack, one channel's strip) are
  checked as far as they were read. The error names the file and the plane and says which kind of value stands
  in the way and, when the numbers are whole and non-negative but too large, the smallest dtype that holds them.

## Params

All optional, except that a Zeiss LSM with several channels needs `channel` or `all_channels`.

- `orientation`: `file` (the default, the same as leaving it out) or `stored`. **Leave it out**: the tag is what
  the file says of itself, a file without one is read as stored either way, and so the param changes nothing
  for most files. Set `stored` only on evidence that a file's tag is not true, and say which in `reasons`:
  - the open refused a tag of 5 to 8 (the error names the value), and the array's pair is known to be stored
    the same way, for example both written by one tool;
  - a round's crops, or a measurement, show the array mirrored against its pair with the tag applied and in
    place without it. For labels of a stain, read both ways and compare the raw's mean inside the labels with
    its mean outside: the right way is the one with the larger ratio (2.3 against 6.5 on stack 1135 here).
  Any other value fails at open and names the two.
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
  without it).
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order, including a `c` that `channel` collapses. Use it only when the file's own axes are wrong
  (a plain multi-page TIFF is `IYX` or `QYX`, read as `zyx`; when its pages are channels, `axes: cyx`), and give
  the reason in the binding's `reasons`. A wrong number of letters fails at open with the file's axes and shape.
- `z_first`, `z_last`: the run of file planes that forms the array. Fail at open, naming the number of planes,
  when the file has no z axis or `0 <= z_first <= z_last < planes` does not hold. **Give a raw and its label
  the same values**: the harness compares their shapes, not their offsets. A crop's `plane.z` in `crop.json`
  counts from the run's start: file plane = `plane.z + z_first`.
- `y_first`, `y_last`: the run of the picture's rows, counted from its top, that forms the array (a data bar
  above or below the image is left out). Fail at open when `0 <= y_first <= y_last < rows` does not hold. A
  crop's `box.y` counts from the run's start: picture row = `box.y + y_first`, which is the page's stored row
  of that number unless the file's tag says its rows run from the bottom up (then `rows - 1 -` that).
- `dtype`: `uint8`, `uint16` or `uint32`, for a **label** file that stores whole numbers in a dtype the stage
  cannot take (a 0/255 mask or ids saved as float32). Choose the smallest that holds the record's largest
  value; if it is too small, or the file is not whole numbers after all, the read fails and says which dtype
  holds the values or that none does. Leave it out for raw images.

No param needs `harness describe`'s format parsers: channels and a refused orientation come from this snippet's
errors, and the others from the record or from the errors named above.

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
- The Orientation tag is read from the first page of the series and stands for all its pages. Rows and columns
  stored in reverse are turned round; a tag that exchanges them (5 to 8) is refused, not applied.
- The array does not say that it was turned round. `crop.json`'s `box` is in the picture's rows and columns, so
  a box of a turned array is not the same rows of the stored page.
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

`examples/s-biad1026-go-nuclear-plant-nuclei-3d.yaml`: the five stacks of
`Training image dataset_Tiff Files.zip` (2,795,118,570 B, 35 files), each with its TO-PRO-3 stain as raw and
its gold nuclei GT as label, no params. The ten members are deflated, so each is staged whole (`access: file`).

| file (one per stack) | TIFF | array |
|---|---|---|
| `<stack>_n_stain_TO-PRO-3.tif` | ImageJ 1.52p, big-endian, one uncompressed strip a page, no Orientation tag; uint8 (1135, 1136) or uint16 (1137, 1139, 1170) | `zyx`, read as stored |
| `<stack>_n_stain_StarDist_goldGT.tif` | little-endian, LZW, an ImageJ description (`ImageJ=1.45l`, `labels=true`), `Orientation = 4` on every page; uint16 | `zyx`, rows turned round |

Shapes: 1135 `[263, 1024, 1024]`, 1136 `[268, 1120, 1120]`, 1137 `[262, 1080, 1080]`, 1139
`[280, 1120, 1120]`, 1170 `[241, 753, 1672]`; voxel about 127 nm in y and x and 278 to 284 nm in z, from the
ImageJ metadata.

What was checked on the real files, through this snippet and the harness's loader and `io`:

- Every array read whole and compared with `tifffile` on the staged member: each raw equals the stored stack,
  each label equals the stored stack with its rows reversed, and with `orientation: stored` the stored stack.
  All 241 to 280 pages of each label file carry the tag 4; no page of a raw carries one.
- The raw's mean inside the labels and outside them, each stack read whole:

  | stack | ids | as the tag says: inside / outside | ids on signal | as stored (i396): inside / outside | ids on signal |
  |---|---|---|---|---|---|
  | 1135 | 1172 | 51.0 / 7.9 | 99.9 % | 21.0 / 9.1 | 60.5 % |
  | 1136 | 1479 | 58.3 / 8.7 | 100 % | 31.0 / 9.8 | 78.2 % |
  | 1137 | 1649 | 16828 / 1985 | 99.9 % | 7157 / 2462 | 67.4 % |
  | 1139 | 1589 | 14243 / 1391 | 100 % | 4893 / 1772 | 62.6 % |
  | 1170 | 3546 | 16068 / 2822 | 99.9 % | 4878 / 3916 | 39.2 % |

  "ids on signal" is the share of label ids whose own mean of the raw is more than twice the raw's mean outside
  all labels. Stored order still overlaps in part, because the ovule fills the middle of the frame either way;
  that is why some of the rejected crops looked nearly right.
- With the tag applied, the labels shifted against the raw by -8 to 8 voxels along each axis: on all five stacks
  the mean inside is highest at no shift in y and in x, within one plane of it in z, and lower from two voxels
  on in every direction (1135: 51.0 at 0, about 50.4 at 2 and 44.6 at 8 rows or columns). Of the other ways to
  lay the stored labels on the raw (planes reversed, columns reversed, rows and columns exchanged on the four
  square stacks, shifts of up to 40 rows or columns and 20 planes) none passes 1.15 times the stored order's
  mean inside.
- `harness smoke`: ok, no errors; the five shapes above for raw and labels; three warnings, `raw 2`, `raw 3` and
  `raw 4: dtype uint16 is not the record's ['uint8']` (the record sampled stack 1135 only); 1,202,438,885 B
  fetched, the ten members whole.
- `harness crop --n 16`, the same seed with this snippet and with `tiff-zip-member-i396`: 16 crops each, none
  rejected for content. With this snippet the outlines in the overlays lie on the nuclei; with i396 the
  judge's findings are there again (outlines on noise and between nuclei, bright nuclei without one).
  `harness verify` finds one thing on each crop, `crop.json has no licence`: the record block of the issue
  carries no licence, which is not this snippet's to give.

Not from real data, on files written for the purpose and served by the harness's range server: tags 1 to 4 and
no tag, on stored and deflated members, uncompressed and LZW pages, a one-IFD stack and one channel's strip read
by offset, an RGB page (the samples are not turned), with ints, stepped, reversed and empty slices, each equal
to the picture the writer was given; `y_first`/`y_last` counted from the picture's top; `dtype` and `axes` with
the tag; tags 5 to 8 refused and read with `orientation: stored`; undefined tag values; a wrong `orientation`;
and, on files without the tag, the same arrays as `tiff-zip-member-i396` with the same params.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
