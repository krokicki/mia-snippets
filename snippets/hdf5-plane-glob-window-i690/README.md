# hdf5-plane-glob-window-i690

Reads **one 2-D dataset of each HDF5 file, one file per z plane, as a window of the stored plane**: the files
are chosen by a glob over an HTTP directory index (or listed one by one), `key` names the dataset, and `shape`
and `origin` state the window.

Why it exists: EMPIAR-12535 keeps its mitochondria labels as one HDF5 file per raw slice. For two of its three
volumes the label planes have the raw's size. For the brainstem they are stored 17408 x 15360 (34 x 512 by
30 x 512) while the raw planes are 16449 x 15303: a segmentation of the raw's grid, padded after its data to a
multiple of 512. `hdf5-dataset-zip-glob-i436` reads the files but returns planes as stored, and smoke refuses a
label that is not on its raw's grid. This snippet cuts the raw's grid out of the stored plane.

- **URLs.** A glob over an HTTP directory index (`<dir url>/::<glob>`, `fnmatch` syntax); plain file urls work
  too. A glob is expanded with `io.expand` and its matches are sorted by name as strings; several urls are
  concatenated in binding order, and a file named twice raises. Every file the urls name is a plane, so a glob
  must match the HDF5 files and nothing else. A glob that matches nothing raises with what the directory holds,
  as `*.<extension>` patterns with their counts and its subdirectories.
- **`key`** (needed): the HDF5 path of the dataset, the same in every file, e.g. `data`. How it is chosen: bind
  without it, or with a guess, and `harness smoke` fails with the first file's numeric datasets, e.g. `the
  file's datasets of numbers (dtype, shape): data (uint32 [17408, 15360])`; the key is one of those names.
  `snippet.yaml` declares it `required: false` only so that this list is reached. A missing key, a group, text
  or a compound, and a dataset that is not 2-D or is empty each raise with the reason and the same list.
- **`shape`** `[height, width]`: the window the planes are presented as. How it is chosen: it is the y and x
  size of the raw the array pairs with, which smoke reports when a binding without `shape` fails (`label 2 zyx
  [3893, 17408, 15360] does not match raw 2 zyx [3893, 16449, 15303] outside c`). Without `shape` the planes
  are presented as stored, and `origin` must be absent too.
- **`origin`** `[first row, first column]`: where the window lies in the stored plane. It is needed whenever
  `shape` is not the stored plane's size: no file states it, and the snippet does not guess. A binding that
  leaves it out is refused with the stored shape and the origins that fit, e.g. `params.origin is required:
  params.shape [16449, 15303] is not the stored plane's [17408, 15360] (y, x) in ..., and the file does not say
  where in it the window lies (y: 959 more than the window, origin 0 to 959; x: 57 more than the window, origin
  0 to 57)`. A window that does not fit (an origin too large, a shape larger than the stored plane) raises with
  the same numbers; the snippet cuts and never pads. **How it is chosen** is the next section.
- **`count`**: the number of files the urls must stand for, from a complete listing, the record's layout or the
  z size of the raw. Open fails on another number and says how many files it found, the first and last and
  which numbers are missing from the names. It is there because this host's index is at times incomplete (see
  the limits).
- **Axes.** `zyx`, or `yx` when the urls name one file. A dataset's first dimension is `y`, its second `x`; z is
  the files in sorted name order.
- **dtype and values.** The first file's dtype in native byte order; values as stored, nothing scaled or cast.
- **Open.** `open_array` expands the urls and opens the first file: the stored size and dtype are its
  dataset's, and the window is checked against it. No other file is touched and no pixel is read.
- **Read.** A region is a region of the window: `read` adds the origin and asks h5py for exactly that part of
  the stored dataset, so only the chunks it covers are fetched and decoded (ints, slices with steps, reversed
  and negative ones behave as numpy's on the window; an index outside the window is an `IndexError`, never a
  read of the padding). Each file is checked against the first: another stored shape or dtype raises at `read`
  of its plane, naming the file. The last file opened stays open, so the patches of one plane open it once.
- **Transit.** `io.expand`, and the open and read of each file, are tried again when they fail in transit (a
  timeout, a dropped or cut connection, a proxy or gateway error, a 5xx or 429): 8 tries over about three
  minutes, on top of `io`'s own. The file is opened afresh for each try. An error that stays is a
  `TransitFailure` naming the url; a 404, `BudgetExceeded` and `HostNotAllowed` are raised at once, as `io`
  raised them. A host that does not serve ranges (`NeedsFetch`) has its files staged whole with `io.fetch`.
  Nothing of a failed try is kept but its error, without its traceback: a traceback through h5py's open holds
  h5py's file-access property list, and HDF5 2.2 ends the process with a segmentation fault (exit 139) when
  the interpreter exits with one alive, after the job has read and written everything (see the tests below).
- **Access.** `chunk` when the first file is read by range and its dataset is chunked; `plane` when the file
  had to be staged whole or the dataset is stored in one piece.
- **Voxel size.** `None`: the files carry no attributes.

## Choosing `origin`

The file does not say where the raw's grid lies in a larger stored plane, so the binding's author establishes
it from the data, with two measurements that need only the label files and a few raw rows:

1. **Where the labels end.** Read some planes spread over the stack whole, as stored (bind without `shape`),
   and take the extent of the nonzero labels. If no label lies beyond row `height - 1` and column `width - 1`
   on any of them while labels reach those very rows and columns on some, the labelled area is the window at
   `[0, 0]` and the rest is padding after it. Labels that end short of the stored plane on the low side instead
   (nothing in the first rows or columns) point to padding before the data, and the origin is where they
   begin.
2. **Agreement with the raw.** For a band of raw rows and the label rows around it, measure for each shift
   how different the raw is under the label mask from the rest (mitochondria are darker than their
   surroundings in EM: the mean of the raw minus its band mean, under the mask). The right origin is a
   single sharp extremum; a wrong one (the centred window, say) shows no contrast at all. This measure
   is good to a few pixels, not to one: on volumes whose labels are stored on the raw's own grid it finds its
   extremum up to 3 pixels from zero, since the masks are drawn a little wider than the dark bodies and not
   evenly so. It tells the candidates of (1) apart; it does not refine them.

## Known limits

- **The host's index is not always complete.** On 2026-12-16 four listings in a row of
  `Hualab-DCN-A23-CBA-2M/raw/` lacked `..._slice_2335.tif` and `..._slice_2925.tif` (3891 names) and those of
  `brainstem_mito_segmentation_h5/` lacked `3054.h5` (3892 names). The files exist (a request for each is
  answered) and were listed again minutes later. A plane left out of a listing would shift every plane after
  it against the raw, so the example binds `count` on every array; such a listing then fails at open, and a
  new job lists again. `io` keeps a listing for the length of a job, so the snippet cannot ask again itself.
- One window for the whole array: every file must have the first file's stored shape, and only the first file
  is looked at when the array is opened. A file that differs shows when its plane is read.
- The window is a cut. Labels stored smaller than the raw, shifted outside it, scaled or rotated against it
  are not read by this snippet; it does not pad or resample.
- `origin` is as good as the measurements behind it. For the example they fix it exactly through (1) and
  confirm it to within a few pixels through (2); see below, including a 3-row residue that (2) leaves.
- 2-D datasets only; a MATLAB v7.3 variable (reversed dimensions) is refused.
- Names are sorted as strings, so a series must be zero-padded to pair by position (`0000.h5` ... `3892.h5`
  is); the raw's snippet orders its own files.
- A file that h5py refuses (not HDF5, or shorter than its superblock says) is reported with its url and is not
  tried again: h5py does not say whether the bytes or the file are at fault.

## Example

`examples/empiar-12535-mito-segem-sbem-vem.yaml`: EMPIAR-12535 (mito-SegEM), three volume EM stacks of mouse
tissue with proofread mitochondria instance labels, each a folder of single-plane TIFFs and a folder of
gzip-chunked HDF5 files with one dataset `data` (uint32, no attributes) per plane.

| volume | raw (`tiff-series-glob-checked-i584`) | label planes as stored | chunks | bound with |
| --- | --- | --- | --- | --- |
| intestine | `[1000, 5024, 6808]` uint8 | 5024 x 6808 | 79 x 213 | `key`, `count` |
| testis | `[2605, 4884, 10419]` uint8 | 4884 x 10419 | 77 x 326 | `key`, `count` |
| brainstem | `[3893, 16449, 15303]` uint8, PackBits | 17408 x 15360 | 136 x 240 | `key`, `count`, `shape: [16449, 15303]`, `origin: [0, 0]` |

The raw files of the intestine and testis are numbered from 000001 and the h5 files of all three from 0000;
both series are complete, so plane k pairs with plane k by position.

**The brainstem origin `[0, 0]`**, from the data:

- Extent. Planes 0, 300, 700, 1000, 1500, 2000, 2500, 3000, 3500 and 3892, read whole as stored (3.7 to
  4.3 MB each): no nonzero label in stored rows 16449..17407 or columns 15303..15359 on any of them. The
  labels reach row 16448 on planes 300 and 700, column 15302 on plane 0, row 0 on plane 3892 and column 0 on
  planes 300 and 1000. The labelled area is rows 0..16448 by columns 0..15302, the raw's size exactly, and any
  other origin would cut labels off.
- Agreement, coarse. A 1024 x 1024 raw patch of each of planes 0, 2000 and 3892 against the label mask at
  every shift of -64..1099 rows and -64..199 columns: one minimum of the raw under the mask, at (-2, -2),
  (1, -3) and (3, -2), 5.1 to 5.4 times deeper than the 1% quantile of all shifts. At the centred origin
  (479, 28) the contrast is 7% of that at (0, 0) or less. At `[0, 0]` the raw's mean under the labels is 46
  to 53 against 72 to 90 elsewhere.
- Agreement, fine. Over 1024-row bands of the full width on the same planes, whole and in thirds, the minimum
  lies at +2.9 to +3.7 rows and -0.8 to +1.0 columns, the same on all twelve measurements; the measure
  changes by 3 to 4% between that shift and zero. The same measure on the volumes whose labels are stored on the
  raw's grid gives (-2.1, +1.6) and (+0.4, +0.3) on intestine planes 0 and 500, (+1.6, -2.8) and (+2.9, -2.0)
  on testis planes 0 and 1300. So a residue of this size is what the masks leave everywhere in this set and
  is not evidence of another origin; a 3-row offset of the brainstem labels against their raw can be
  neither shown nor excluded by it, and an origin of `[3, 0]` would cut off the labels of rows 0 to 2.
- Edges. The raw planes are an aligned stack with black (zero) borders that move through z, and the
  segmentation left bands of labels inside the border, a few rows from the data: they stop 4 rows above the
  raw's first data row (plane 0: labels in rows 1376..1391, data from 1396; plane 3000: 284..311, data from
  316) and start 6 rows below its last (plane 3892: data to 15046, labels in 15053..15069). The labels follow
  the raw's data edge on both sides to within a few rows. Those bands are in the files and are returned as
  stored: about 15,000 pixels wide on plane 0. They lie where the raw is black.

What was checked through the snippet, on the real files:

- `harness smoke` on the binding: ok, labels `[1000, 5024, 6808]`, `[2605, 4884, 10419]` and
  `[3893, 16449, 15303]`, equal to their raws, no warning, 10,410,880 bytes fetched.
- Brainstem plane 0 and then plane 2000 (`2000.h5` against `DUP_aligned_Prefix_ONPOINT_slice_2000.tif`),
  opened as the harness opens the binding: 256 x 256 patches of plane 0 (y 9000, x 4000 and the origin) and of
  plane 2000 (y 8000, x 7000 and the window's last 256 rows and columns), and plane 2000 whole, are equal to a
  plain h5py read of the staged files cut to `[:16449, :15303]`. A patch costs 1 or 2 MiB of `io`'s blocks of
  a 4.3 MB file. Under the labels of the plane 2000 patch the raw's mean is 51.5, elsewhere 70.4.
- `harness describe --binding --planes 5`: ok. Testis: every id one 4-connected component (39 to 65 ids on a
  central 1024 x 1024); intestine 12 to 33 of 15 to 39 ids one component, brainstem 88 to 170 of 95 to 183, at
  most 4 components; id values rise with z in all three (instance ids).
- `harness crop --n 4` on the binding: 4 crops made, none rejected, 49,583,464 bytes fetched; one from the
  intestine, one from the testis and two from the brainstem (one placed on an annotation at y 13707, x 8125,
  one drawn at y 2774, x 10240). In the overlay of the first the label outlines lie on the dark mitochondria.
  `harness verify` finds the PNGs, boxes and labels in order; its one complaint, `crop.json has no licence`,
  comes from the record block the test was run with, which carries none.
- The errors above were read from the real files: without `key`, with `shape` and no `origin`, and with
  `origin: [960, 0]`.
- The exit status. The crop job on the snippet's first head (`8b682cd`) made and verified its 16 crops and
  ended with exit 139: a request for a label file had failed for good in `io` while h5py was opening the file,
  the snippet's second try read it, and the error of the first, kept with its traceback, crashed HDF5 when
  the interpreter exited (Transit, above). Reproduced on the real files with the harness's own `crop`, its
  HTTP client made to drop the first four requests (as many as `io` asks) for each of the first eight `.h5`
  files: at `8b682cd` 4 crops made, a report without errors and exit 139; with this snippet the same 4 crops,
  PNG for PNG, and exit 0. `harness smoke` with the same drops on three files: ok and exit 139 before, ok and
  exit 0 now. Without any injected failure, `harness smoke` (ok, 6,956,598 bytes; 5 of 25 requests dropped and
  asked again by `io`) and `harness crop --n 16` (16 crops made, none rejected for content or overlap, no
  warning or error, 216,141,366 bytes: 14 from the brainstem, 7 of them placed on an annotation, one each from
  the intestine and the testis) exit 0; in that crop job the host dropped 82 and cut short 6 of 263 requests,
  and 5 requests failed for good in `io` and reached the snippets, which asked again.

The snippet's own behaviour was tested with HDF5 files written for the purpose and served by the harness's
range server, through the real loader and `io`: windows at several origins against numpy on the stored planes
(ints, steps, reversed, negative and empty slices, out-of-range indexes), planes as stored, one file as `yx`,
several urls, a patch of a later plane costing less than its file, contiguous, big-endian, bool and float
datasets, a server without Range, the refusals (window, key, count, a later file of another shape or dtype, a
file that is not HDF5, a glob without a match), requests answered 503 or cut short more often than `io` asks
again, a failure that stays, and 404, byte cap and host errors raised without a second try. With reads made
to fail inside an open, inside a read, in both, on every try and with a 404, a process that reads four planes
through the snippet ends with every handle it opened freed before the interpreter exits and with exit 0 (at
`8b682cd` a failure inside an open left three handles alive and the process ended with exit 139). Those tests
are not part of the snippet directory. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it).
