# hdf5-volumes-z-run-canvas-zip-glob-i1443

Reads a **set of independent 3-D HDF5 volumes, one file per volume, that differ in depth, height, width and
dtype**, chosen by a glob over the members of one zip, as **one `zyx` array**. Written for Zenodo 14330011
(SynapseNet training data): `synapse-net.zip`, 5.5 GB, 351 deflated `.h5` members of 10 to 30 MB, each a TEM
tomogram `raw` with `labels/vesicles` or `labels/AZ` next to it.

**This snippet adds voxels the files do not hold.** An array has one shape, so:

- **z-run.** The files follow each other along z in the order of the urls, a glob's matches sorted by member
  path as text (`io.expand`). File k is the planes `start_k = depth_0 + ... + depth_(k-1)` onwards, `depth_k` of
  them. Every plane of the array is one plane of one file; a plane never joins two files.
- **canvas.** The array is as high and as wide as the largest file. A file's voxel `(p, y, x)` is array voxel
  `(start_k + p, y, x)`: its planes lie unchanged at the canvas origin, and the array is **0** beyond the file's
  own height and width. The fill is 0 for a raw and for a label alike.
- The array is `(sum of depths, largest height, largest width)`; one file bound alone is that file, without fill.

## Params

| param | |
|---|---|
| `key` | the HDF5 path of the 3-D `(z, y, x)` dataset read from every file: `raw`, `labels/vesicles`, `labels/AZ` |
| `layout_key` | the dataset whose shapes lay the files out, when `key`'s own header cannot be read at open (below): `raw` |
| `dtype` | the array's dtype. Needed with `layout_key`; otherwise it is taken from the files |
| `unsigned` | the files whose signed integers are read as unsigned (int8 as uint8, bytes unchanged), by member path: 18 of this record's raws |

How each is chosen, with no tool but `harness smoke` (nothing here needs `harness describe`):

- `key`: open without it (or with a wrong one). The error lists the first file's datasets of numbers with
  dtype, shape and the byte at which each header lies:
  `the file's datasets of numbers (dtype, shape, where its header lies): labels/vesicles (uint32 [84, 446, 290],
  header at byte 9111564), raw (int8 [84, 446, 290], header at byte 800) of 9889258 bytes`.
- `layout_key` and `dtype`: bind `key` alone first. Where the dataset's header lies at the file's start, that is
  all: shapes and dtypes come from the files. Where it does not, the open raises an error that says to set
  `layout_key` to the dataset of the same shape with the lowest `header at byte` and to set `dtype`; with
  `layout_key` but no `dtype`, the error names the first file's dtype. `dtype` is the type that holds every
  file's values: the widest the files are known to have (`int16` where `labels/AZ` is int8 in most files and
  int16 in some).
- `unsigned`: file by file, from the pixels ("How to choose `unsigned`" below; for this record the table there
  is the answer). An entry is a file's whole member path as `harness list <zip url>` prints it; one that names
  no file of the array raises with the array's files.
- A glob that matches nothing raises with the zip's folders and their file counts. The pattern is matched
  against the whole member path, and `*` also crosses `/`.

## Why `layout_key`: where an HDF5 header lies

An array needs every file's shape before it is opened, and a deflated zip member starts only at its first byte.
HDF5 writes a dataset's header where the file ended when the dataset was created. In these files `raw` was
written first: its header is at byte 800 and everything h5py reads to state its shape and dtype lies in the first
4.5 kB. `labels/...` was created after `raw`'s chunks were written: its group and header lie behind them, at 92%
of the file (byte 9111564 of 9889258 in `vesicles/test/chemical_fixation/tomogram-004.h5`). Reading the label
headers of 351 files would fetch the zip nearly whole (5.5 GB at 0.2 to 0.75 MB/s).

So an array of `labels/...` is laid out by the shapes of `raw` (`layout_key: raw`) and takes its dtype from the
binding, and **nothing is assumed**: at open the first file is fetched whole and its `key` checked (it exists,
is 3-D, has the layout's shape); every other file is checked the same way when a read first reaches it, and a
label that is not on its raw's grid raises, naming the file and both shapes.

## How a label lines up with its raw

A raw (`key: raw`) and its label (`key: labels/..., layout_key: raw`) bound to **the same urls** have the same
files in the same order and the same layout, computed once in a job from the same headers: file k's label voxel
`(p, y, x)` and raw voxel `(p, y, x)` are the same array voxel. The harness pairs them by `pairs_with`; nothing
else ties them, so the two entries must name the same glob.

## `unsigned`: int8 files that hold unsigned bytes

**18 of the record's 293 int8 raws hold unsigned bytes**: grey values 0..255 written under the type int8 (as
bytes taken from an MRC mode 0 file that IMOD wrote). Read as declared, every value from 128 up lands below
those from 0 to 127: the tissue, whose grey values lie around 140, is torn into black and white speckle, a
plane's p1 and p99 sit at -128 and 127, and membranes come out bright. The first head of this snippet returned
what each file declares, and a crop reviewer rejected a vesicle crop of one of these files for exactly that
("signed/unsigned wraparound: tissue values pile up at both int8 ends (p1 -127, p99 126), the texture is broken
into black-and-white speckle, and the membrane shows bright where TEM membranes are dark").

No file says which it is: no attribute, the same dtype, and both kinds share a folder. So the binding names the
files, and the snippet presents each named file's dataset as the unsigned type of the same width, **the stored
bytes unchanged**: int8 -128 reads 128 and -1 reads 255; nothing is scaled or clipped. The array's dtype is the
one that also holds these values (int8, uint8 and int16 files together: int16). A named file whose dataset is
not a signed integer raises with its dtype (at open; with `layout_key`, when the file is read). A label is not
named: `unsigned` goes in the raw's entry only.

### How to choose `unsigned`

Under the wrong reading the values just past one end of the type's range go on at the other end. In a crop
(`harness smoke`'s patch, `harness crop`) that shows as speckle of the darkest and brightest value side by side
where the picture should be smooth, with p1 and p99 at the two ends of the type. In numbers, two counts over a
file's `raw` decide it:

- **the histogram of the stored bytes**, 0..255: where its peak is and what share lies below 128 (the bytes int8
  reads as 0..127, the rest as -128..-1). A signed tomogram has one mode around byte 0 to 34 (or just below 0:
  byte 253, 255); an unsigned one has its one mode around byte 140, across the 127/128 seam;
- **the pairs of neighbouring voxels along x that differ by 128 or more**, half the range, under each reading. A
  tomogram is smooth at that scale: the reading that tears values apart at its wrap has hundreds of thousands
  of such pairs and the other next to none.

Every one of the 351 files was measured so (2026-12-18), outside the snippet: each member was inflated from its
first byte for 1.25 MiB and the gzip chunks of `raw` that lie whole in that prefix were decoded, 27 or more
chunks, 1.51 to 1.76 million voxels of the first planes of each file. 58 files are int16 (not in question:
their values lie far inside the type). Of the 293 int8 files, 275 are signed as declared: 0 to 2,632 pairs as
int8 against 95,896 or more as uint8, peak at byte 0 to 34, 253 or 255. These 18 are unsigned:

| member | `raw` zyx | peak (byte) | % of bytes below 128 | pairs ≥ 128 as int8 | as uint8 |
|---|---|---|---|---|---|
| `active_zones/test/single_axis_tem/WT_Unt_SC_05646_D4_02_DIV16_mtk_02.h5` | 140 × 446 × 446 | 146 | 16.2 | 251 171 | 999 |
| `active_zones/train/single_axis_tem/WT_Unt_05646_D1_3.1_DIV16_3.1.h5` | 128 × 446 × 446 | 144 | 13.2 | 234 016 | 18 |
| `active_zones/train/single_axis_tem/WT_Unt_05646_D1_4.1_DIV16_4.1.h5` | 120 × 446 × 446 | 139 | 22.9 | 336 385 | 586 |
| `active_zones/train/single_axis_tem/WT_Unt_05646_D1_5.2_DIV16_5.2.h5` | 101 × 446 × 446 | 142 | 26.1 | 278 218 | 603 |
| `active_zones/train/single_axis_tem/WT_Unt_SC_05646_D4_01_DIV16_mtk_01.h5` | 128 × 446 × 446 | 144 | 26.1 | 291 705 | 5 427 |
| `active_zones/train/single_axis_tem/WT_Unt_SC_05646_D4_04_DIV16_mtk_04.h5` | 116 × 446 × 446 | 146 | 18.7 | 249 797 | 2 193 |
| `active_zones/train/single_axis_tem/WT_Unt_SC_05646_D4_05_DIV16_mtk_05.h5` | 130 × 446 × 446 | 136 | 30.4 | 388 413 | 956 |
| `active_zones/train/single_axis_tem/WT_Unt_SC_05646_D4_07_DIV16_mtk_07.h5` | 121 × 446 × 446 | 143 | 17.3 | 296 662 | 373 |
| `active_zones/train/single_axis_tem/WT_Unt_SC_05646_D4_08_DIV16_mtk_08.h5` | 116 × 446 × 446 | 142 | 25.4 | 291 755 | 790 |
| `vesicles/train/single_axis_tem/tomogram-000.h5` | 101 × 434 × 250 | 139 | 35.3 | 353 835 | 2 650 |
| `vesicles/train/single_axis_tem/tomogram-001.h5` | 100 × 397 × 299 | 146 | 24.9 | 308 883 | 42 |
| `vesicles/train/single_axis_tem/tomogram-002.h5` | 97 × 389 × 303 | 150 | 24.0 | 288 583 | 142 |
| `vesicles/train/single_axis_tem/tomogram-003.h5` | 101 × 411 × 292 | 121 | 35.4 | 404 132 | 134 |
| `vesicles/train/single_axis_tem/tomogram-004.h5` | 98 × 310 × 277 | 145 | 23.4 | 291 803 | 486 |
| `vesicles/train/single_axis_tem/tomogram-005.h5` | 94 × 359 × 353 | 142 | 27.1 | 331 266 | 30 |
| `vesicles/train/single_axis_tem/tomogram-064.h5` | 102 × 432 × 357 | 143 | 20.7 | 252 979 | 224 |
| `vesicles/train/single_axis_tem/tomogram-065.h5` | 107 × 437 × 446 | 139 | 22.5 | 344 962 | 442 |
| `vesicles/train/single_axis_tem/tomogram-066.h5` | 94 × 435 × 305 | 139 | 32.8 | 315 875 | 478 |

The nine active-zone files are those with `05646` in their names; the nine vesicle files are numbered 000 to 005
and 064 to 066 under `train/single_axis_tem` (the zip does not say which vesicle file is which active-zone
file). Nothing lies between the two groups: the least torn unsigned file has 234,016 pairs as int8, the most
torn signed one 2,632 (against 265,065 as uint8), a file with 0.3% of the voxels measured at -128 or 127.

`vesicles/train/single_axis_tem/tomogram-001.h5` was then read whole through the snippet both ways: as int8
-128..127 with p1 -128, p50 -91, p99 126 and 2,368,517 such pairs; with `unsigned` 0..255 with p1 67, p50 143,
p99 205 and 105 pairs. Its middle plane as int8 is speckle with bright membranes; as uint8 it is a smooth grey
tomogram slice with dark membranes and vesicle outlines.

## dtype: files of unlike type in one array

Values are never changed (a file named by `unsigned` reads as the unsigned values its bytes are). Without
`dtype` the array has numpy's promotion of the files' types as presented, which holds every file's values as
they are: int8 where all are int8, **int16 where int8 and int16 files share a folder, or int8 files and int8
files read as uint8** (a signed int8 file's -128..127 stay -128..127, an unsigned one's 0..255 stay 0..255). Integer files that only a float would hold together (int64 with
uint64) are refused. With `dtype`, a file's block is converted only where its type always fits or every value
read fits; a value that does not fit raises at the read, naming the file and the type that would hold it.

The raws are on unlike scales (the signed int8 files read fill -128..127 around a mode of 0 to 34, the
unsigned ones 0..255 around 140; the int16 file `20190524_09204_F4_SC_07_SP.h5` holds -825 to 1880). The snippet does not rescale: that is not a reader's work
(SPEC §2).

## What a read costs

- **Open.** The zip's directory, then for each deflated member its local header and the start of its data: the
  member is inflated from its first byte only as far as h5py asks while it reads the layout dataset's header
  (16 kB of the zip, 4.5 kB inflated), through range reads of the zip. `io` reads in 1 MiB blocks, so that is
  **one 1 MiB block per member**, all asked for at once (`io.read_many`, four requests in flight). No member is
  fetched whole for the layout; with `layout_key`, the first file is (once, shared with the reads). The arrays of
  one job that share urls and layout dataset (a raw and its label) share one measurement. A header that is not
  within the first 1 MiB of the inflated file is not chased: that is the `layout_key` error.
- **Read.** The members the box's planes lie in, each fetched whole once with `io.fetch` (CRC-checked, kept in
  the dataset cache; the raw and the label of a file are one member), and h5py reads the box from the staged
  file, decoding only the chunks under it. A member is taken whole because a deflated stream cannot be entered
  in the middle and a chunked dataset's index lies all over the file (the B-tree nodes of `raw` in tomogram-004
  are at bytes 1400, 2406720, 3083762, ... 8075426), so even plane 0 needs most of the stream.
- **Access** is `plane`: a box costs its plane's file, and crops drawn on one plane share it. It is reported the
  same for members `io` reads by range, so that every job draws alike.
- A stored member, a plain url and a member that an offline job finds in the dataset cache are read through
  `io.open` (h5py by range, header and boxes alike), with no zip range reads of this snippet's own.

## Must not get wrong

- **z is not depth across files**, and the array's z says nothing about which tomogram a plane is from except
  through the order of `harness list <url>` and the depths. A box one plane deep never joins files; a deeper one
  can.
- **int8 is not always signed.** 18 of the record's int8 raws hold unsigned bytes and must be named in `unsigned`
  (table above); read as declared they are speckle. The other 275 must not be named: read as uint8 they tear
  the same way.
- **The fill is not data.** 0 is inside the range of a signed int8 raw (mid grey), the darkest value of an
  unsigned one and below the range of the int16 files; in a label it reads as background. Which part of a plane is the file is not in the array.
- **Instance ids start again in every file.** `labels/vesicles` ids are per tomogram: the same id on planes of
  two files is two vesicles. The snippet returns the stored ids and does not renumber them.
- **`labels/AZ` is binary with an unlike foreground value** (2 in some files, 8 in others): nonzero is active
  zone; the values are not classes. Returned as stored.
- **File names repeat across folders** (`tomogram-004.h5` under `vesicles/test/chemical_fixation` and
  `vesicles/train/single_axis_tem`): files are told apart by their whole member path, and a file named by two
  urls of one array raises.
- No voxel size: the files carry no attributes, and files of one array need not share one. `voxel_size_nm` is
  `None`.

## Known limits

- Every job pays the open: 1 MiB per deflated member (368 MB for the example binding, most of what a small job
  fetches), because the layout is measured, not bound. A variant that pins the shapes in the binding, as
  `tiff-zstacks-canvas-glob-i918` does, would open for the cost of the directory; it would be a new snippet.
- With a canvas wider than a file, a crop can hold fill beside the file (a file 290 wide on a canvas 446 wide
  under a 256 crop). The harness's content filter drops a crop that is nearly all one value.
- A wrong `dtype`, or a label off its raw's grid, is noticed when the file is read, the first file at open.
- `unsigned` is set by hand, file by file. The table rests on the first 1.5 to 1.75 million voxels of each file
  (its first planes), not on whole volumes: reading all 351 whole is the 5.5 GB the open avoids. The two groups
  are far apart on that sample, and one unsigned file was read whole. A crop that still shows speckle with p1
  and p99 at the ends of int8 names a file to add.
- 3-D datasets of numbers only (no 2-D planes, channels or time; `hdf5-dataset-zip-glob-i436` reads a 2-D
  dataset per file). Stored and deflated members; no other zip method, no encryption.
- The files of a glob are those the zip lists when the array is opened; planes move if the zip changes.

## Example

`examples/zenodo-14330011-synapsenet-training-tem-tomograms.yaml`: two raws and their labels, one glob per top
folder, each raw with the nine files of its folder that are read unsigned. Tested on the data (2026-12-18); the
first three points and the crops are from the head before `unsigned`, whose layout and labels are unchanged:

- **Layout.** The zip's directory has 351 `.h5` members, all deflated. `vesicles/*/*/*.h5` (175 files) opens as
  `zyx [17220, 446, 446]` and `active_zones/*/*/*.h5` (176 files) as `[17826, 446, 446]`, both raws int16 (int8
  and int16 files in each folder), each label with its raw's shape.
- **Against the files read apart.** The three files the issue names were staged whole by the harness
  (`io.fetch`, CRC-checked) and read with h5py alone, then compared with the arrays, a raw and its label each:
  `vesicles/test/chemical_fixation/tomogram-004.h5` (int8 `[84, 446, 290]`, raw -128..127, labels uint32 with
  239 values) in an array of that folder's three files (`[274, 446, 390]`, the others 95 planes of 446 x 390 and
  446 x 354); `active_zones/test/chemical_fixation/20171006_05_MS.h5` (int8 `[84, 446, 446]`, `labels/AZ` int8
  with values 0 and 2) and `active_zones/test/single_axis_tem/20190524_09204_F4_SC_07_SP.h5` (int16
  `[93, 446, 446]`, raw -825..1880, `labels/AZ` int16 with values 0 and 8) in one int16 array of seven files.
  In every case the file's whole volume equals its run of planes at the canvas origin, the array is 0 beyond
  the file's height and width, a 256 box and a stepped, reversed region are equal, and a box over the joint of
  files 0 and 1 holds the last planes of one and the first of the other.
- **`harness smoke`** on the example binding: `ok: true`, shapes as above, 399,211,202 bytes in 17 min 15 s (one
  1 MiB block per member at about 0.36 MB/s, then the first vesicle file whole for the patch and the first file
  of each label array). Warnings, all three about the record's dtypes: `raw 0: dtype int16 is not the record's
  ['int8']`, the same for raw 1, and `label 1: dtype int16 is not the record's ['int8', 'uint32']`. Run again
  with `unsigned` in the binding: `ok: true`, the same shapes and the same three warnings (23,531,399 bytes, in a
  workspace that already held the members' first blocks from the survey above).
- **`harness crop --n 4`**: 4 of 4 made, 483,715,202 bytes in 27 min; 9 draws rejected for overlap and 3 as
  unlabelled, none by the content filter; one vesicle crop (plane 1449) and three active-zone crops, two of the
  four placed on an annotation. The overlays of two were looked at: vesicle outlines lie on the vesicles, and
  the active-zone outline lies along a membrane. `harness verify` reports one error, the same for each crop:
  `crop.json has no licence`; the record block of the issue carries no licence.

- **`unsigned`**, with the example binding's two raws opened as bound and each label beside it:
  `vesicles/train/single_axis_tem/tomogram-001.h5` is file 39 of the vesicle array, planes 3788 to 3887. Its run
  equals the staged file's `raw` bytes viewed as uint8 (0..255, 105 pairs of x neighbours 128 or more apart;
  middle plane p1 64, p50 143, p99 202), 0 beyond its 397 x 299, and its label run equals `labels/vesicles`
  (81 values); the discs of the label lie on the vesicles of the picture. In the same array
  `vesicles/test/chemical_fixation/tomogram-004.h5`, not named, is still the file's int8 values (-128..127,
  middle plane p1 -54, p50 10, p99 67). `active_zones/test/single_axis_tem/WT_Unt_SC_05646_D4_02_DIV16_mtk_02.h5`
  is file 38 of the active-zone array, planes 3807 to 3946: its run equals the file's bytes as uint8 (0..255,
  middle plane p1 68, p50 145, p99 204; the whole volume has 5,811 such pairs as uint8 and 5,256,949 as int8),
  its label run equals `labels/AZ` (values 0 and 2), and the label lies along the membrane between two
  terminals. 399,096,567 bytes for the two opens and three members.

Synthetic files over the harness's range server (not committed: a PR adds one directory) covered: deflated and
stored zips, a plain url, files of unlike shape and dtype against a canvas built with numpy (boxes, single
planes, stepped and reversed regions, a region over a file joint, empty and out-of-range regions), an offline
job reading from the dataset cache with no request, a read fetching only its member, every error above, a label
off its raw's grid, values that do not fit `dtype`, and a byte cap that stays `BudgetExceeded` through h5py. For `unsigned`: a
named file among signed int8 and int16 files in a deflated and in a stored zip (whole array, single plane,
stepped and reversed region, stored bytes unchanged), the array without it, the dtype of int8 files with one
unsigned (int16) and of an unsigned file alone (uint8), a file named by its whole url, a `dtype` that does not
hold the unsigned values, entries that name no file (a bare file name, a pattern), values that are not a list of
names, a named file that is not a signed integer, and the label over the same glob unchanged.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
