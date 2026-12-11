# mat5-samples-variable-zip-glob-krokicki-110

Reads **one `(rows, columns, samples)` variable of each MATLAB v5 MAT-file** (`.mat`): the third dimension is
`c`, and the files, zip members or directory files chosen by glob (or listed one by one), are stacked along `z`.
`key` names the variable. It exists for multi-channel images saved from MATLAB one field of view per file, e.g.
a two-filter autofluorescence image `input` (single, 2048x2048x2) or an RGB image `target` (single, 2048x2048x3).
`mat5-variable-zip-glob-i302` reads the 2-D variables of such files and refuses these; this snippet refuses the
2-D ones and names that snippet.

The MAT-file is parsed in the snippet with `numpy`, `struct` and `zlib`; `scipy` is not on the allowlist. A v5
file is a 128-byte header followed by one element per variable, either a `miMATRIX` or a `miCOMPRESSED` element
holding a zlib-compressed `miMATRIX`. That is what MATLAB's `save` writes with `-v6` (uncompressed) and `-v7`
(compressed, its default), and what `scipy.io.savemat` writes. A `-v7.3` file is HDF5 and is refused here;
`hdf5-zip-member-krokicki-103` reads those.

- **URLs.** A glob over a zip's members (`<zip url>::<glob>`) or over an HTTP directory index
  (`<dir url>/::<glob>`), `fnmatch` syntax where `*` crosses `/`; plain file urls and single members work too.
  The matches are sorted by name and become the z planes; several urls keep the binding's order. A file named
  twice raises. One file gives a `cyx` array, more give `zcyx`.
- **`key`** (the only param): the variable's name, the same in every file. It has to be set. Without it, with
  a name the first file does not hold, or with a variable that is not one this snippet reads, `open_array`
  raises and lists every variable of the first file with its class and dimensions; the key is chosen from that
  list, and no other tool has to read the file. For the example's first file:

  ```
  ...Example_images.zip::Example_images/input/001.mat: params.key is required: the name of the variable to
  read. The file holds (class [dimensions]): 'input' (single [2048, 2048, 2]); this snippet reads a real numeric
  variable of three dimensions (rows, columns, samples)
  ```

  Two variables of the same files are two entries of the binding with the same urls.
- **What a variable must be.** A real numeric array (`double`, `single`, `int8` to `uint64`) with three
  dimensions, each at least 1, of the same dimensions and class in every file. A complex, sparse, char, cell,
  struct or object variable, or one with two or more than three dimensions, raises at open with the list above.
  Variables before the one asked for may be of any class; they are skipped by their headers. MATLAB drops a
  trailing dimension of 1, so an image of one sample saved from MATLAB is 2-D and `mat5-variable-zip-glob-i302`'s.
- **Axes.** Rows are `y`, columns `x`, the third dimension `c`: element `(r, k, s)` of the MATLAB array is
  `[s, r, k]` of a file's `cyx`. Sample s is channel s in file order (MATLAB's `(:, :, s + 1)`); what each
  channel shows is not in the file, the binding's `reasons` say it. The third dimension is always read as `c`:
  a variable whose third dimension is depth or time is not told apart, and this snippet would present its
  planes as channels.
- **Values and dtype.** The stored values, in the dtype of the variable's MATLAB class (native byte order);
  nothing is scaled or cast. MATLAB may store a class in a narrower type when the values fit (a `double` array
  of small whole numbers as `uint8` bytes); the dtype is still the class's, here `float64`, and the values are
  the same. A logical array is `uint8` 0/1.
- **Open.** `open_array` expands the urls and opens the first file: a stored member or a plain url on a server
  that honours Range through `io.open`, a deflated member (or a server without Range) staged whole with
  `io.fetch` after `NeedsFetch`. It reads the header and, of each variable up to the one asked for, the tag and
  at most 4096 bytes, of which a compressed variable's are inflated to at most 4096: enough for name, class,
  dimensions and the data's own tag. No value is read or inflated, and the other files are not touched until
  `read`.
- **Read.** `read` returns the region it is asked for (integers and slices of any step on every axis) and gets
  the files of the z planes in it. A MAT-file stores a variable column by column, sample after sample (the
  samples are the slowest dimension), so of each file only this much is decoded:
  - a compressed variable is inflated from its start to the end of the last column asked for of the last sample
    asked for, in pieces of at most 1 MiB of the file, and no further. A 256x256 patch of sample 0 of a
    2048x2048x2 `single` variable inflates 3.7 MB of its 33.6 MB, and a whole plane of sample 0 half of it. The
    inflated part of the last file read is kept, so further patches of that file continue from where it
    stopped;
  - an uncompressed variable is read by the byte range of the columns asked for, one range per sample.

  Each file is checked against the first: other dimensions or another class raises.
- **Access:** `plane`. One file is one z plane, and any region of it costs the file: the whole of a deflated
  member, and of a compressed variable everything before the region.
- **Voxel size:** `None`; a MAT-file has no calibration.

## Known limits

- Little-endian files only (endian indicator `IM`). A big-endian file (`MI`) raises at open: none was at hand
  to test against.
- Three dimensions only, read as `(y, x, c)`. No param reorders them, and only top-level variables are found
  by name (not one inside a struct or cell).
- A compressed variable's checksum (zlib's Adler-32) is checked only by a read that reaches the variable's last
  value, which then also requires the stream to end where the element does. A read that stops sooner returns
  what the stream inflates to, unchecked. A deflated zip member is CRC-checked by the harness when it is
  staged, whatever is read of it.
- The element of the variable asked for must end with its data (within the 7 bytes of padding), as a real
  numeric array's does; anything more after the data raises at open.
- The inflated part of the last file read is held in memory: for a whole read, the size of the variable.
- Every file of an array must have the first file's dimensions and class; sets whose files differ need one
  entry per file (a single url is a `cyx` array). Files are paired with another array's by position in the
  sorted listing.
- The scan stops at the variable asked for: damage after it in the file is not noticed. An error scans the
  whole file to list its variables.

## Example

`examples/zenodo-10203424-autopsy-lung-virtual-staining.yaml`: example fields of view of a virtual-staining
model for unlabeled autopsy lung tissue, in one zip on Zenodo (658 MB). `Example_images/input/001.mat` to
`010.mat` are the autofluorescence inputs: `MATLAB 5.0 MAT-file, Platform: PCWIN64` files of 18.3 to 19.4 MB,
each with one zlib-compressed variable `input` (`single` [2048, 2048, 2], 33.6 MB inflated; sample 0 the
DAPI-filter and sample 1 the TxRed-filter channel, by the record), every member deflated (18.9 MB each on
average in the zip). The binding reads them as one raw, `zcyx` [10, 2, 2048, 2048] `float32`. What was checked
on the real files, through the snippet:

- `harness smoke` on the binding: ok, raw [10, 2, 2048, 2048], no warnings, 19,743,257 bytes fetched (the zip's
  directory and the first member). `harness crop --n 4` made 4 crops, which show tissue.
- All 10 files were read whole: each holds `input` as `single` [2048, 2048, 2], with whole-number values, 391
  to 62104 over the set. `006.mat` alone spans 708 to 62104, the record's `value_range`. Patches read alone,
  with steps and backwards, equal the same region of the whole read.
- Orientation and sample order, on a variable that has an independent copy: the same zip's
  `ground truth/NNN.mat` holds `target` (`single` [2048, 2048, 3], RGB in 0..1) beside its PNG twin
  `ground truth/example_image_NNN.png`. For 001, 006 and 010, `target` x 255 as this snippet reads it (`cyx`
  [3, 2048, 2048]) is within 1 grey level of the PNG's R, G, B at every pixel (mean difference 0.36 to 0.45);
  with x and y swapped the mean difference is 29 to 53, with the samples reversed 4.5 to 9.7.
- A 256x256 patch of sample 0 ending at column 456 inflated 3,735,624 of the variable's 33,554,504 bytes.

The snippet's own reading of the format was tested with MAT-files written for the purpose (every numeric
class, compressed and not, stored and deflated members, plain urls, a server without Range, small data
elements, narrowed storage, logical flags, char and struct variables ahead of the one read, every kind of
region against numpy's indexing, how far a read inflates and which byte ranges it fetches, truncated and
corrupted streams, and the refusals above); those tests are not part of the snippet directory. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
