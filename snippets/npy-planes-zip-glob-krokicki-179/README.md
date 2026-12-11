# npy-planes-zip-glob-krokicki-179

Reads a set of **2-D NumPy `.npy` files as one `zyx` array, one file per z plane**, the files chosen by a glob
over the members of a zip (or over an HTTP directory, or named one by one).

Why it exists: `image-npy-zip-member` reads one `.npy` file per array and refuses a glob, because it was written
for sets whose files differ in shape. A folder of thousands of equally shaped `.npy` images (here 224x224 cell
crops, 1306 to 1406 a folder) would be thousands of `raw` entries, each opened before anything is read. This
snippet binds the folder as one stack and opens it by reading one file's header.

A file is what `np.save` writes: a text header (shape, dtype, C or Fortran order) followed by the values,
uncompressed. The header is parsed with `numpy.lib.format` and the values are taken from the file's bytes.
Nothing is unpickled.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob over
  an HTTP directory index `<dir url>/::<pattern>` or a plain `.npy` url (`fnmatch` syntax; `*` also crosses `/`).
  A glob is expanded with `io.expand` and sorted by name as strings (`1.npy, 10.npy, 100.npy, 2.npy`); several
  urls are concatenated in binding order, and a file named twice raises. A zip glob that matches nothing raises
  with what the zip holds, as `<folder>/*.<extension>` patterns and their counts, e.g. `SW480_OPD/*.npy (1308),
  SW480_amplitude/*.npy (1306), ...`: the glob is chosen from that list or from `harness list <zip url>`.
- **Axes.** Always `zyx`, also for one file (a stack of one plane). A file's first axis is `y` and its second
  `x`. The z axis is a stack of independent images in name order, not depth.
- **dtype.** The first file's: bool, any integer or any float, in the native byte order (a big-endian file is
  byte-swapped, its values unchanged). Values are returned as stored; nothing is scaled or cast.
- **Open.** `open_array` expands the urls and reads the first file's header, nothing else: the array's height,
  width and dtype are that file's. For a deflated zip member that is one request for the member (nothing of a
  deflated member can be read without all of it); for a stored member or a plain url, the file's first block.
- **Read.** `read` reads the files of the z planes it is asked for. Each file's header is checked against the
  first: a file of another shape or dtype raises at `read` of its plane, naming the file, what it holds, what the
  array's planes are and the `skip` pattern that leaves it out. A C-ordered file read by range gives the rows the
  region covers and no more; a Fortran-ordered file is read whole and kept while its plane is being read. The
  last file opened is kept, so the patches of one plane open it once.
- **Access.** `plane` when the first file had to be staged whole (a deflated member, a server without Range) or
  is Fortran-ordered: one file is one z plane and any region of it costs the file. `chunk` when the first file is
  C-ordered and read by range through `io.open` (a stored member, a plain url). The first file decides for the
  array; a file stored the other way is still read correctly, at its own cost.
- **Voxel size.** `None`: an `.npy` file is its values and nothing else.

## Params and how they are chosen

No param is needed for a folder whose files are alike; bind without params first.

- **`skip: [pattern, ...]`**: files left out of what the urls name, by `fnmatch` pattern over the zip member's
  whole name (or a plain file's url), e.g. `['*/opd_007.npy']`. It answers one error of `read`: a file of another
  shape or dtype than the first, or one that is not a 2-D `.npy` array. The error states the file, its shape and
  dtype and the pattern to use. A pattern that matches no file raises with the first and last names the urls
  give. An array that pairs with this one plane for plane needs the same planes left out, or its planes shift.

`smoke` reads plane 0 only, so a later file that differs shows when its plane is read: in a crop round, or with
`harness describe --binding ... --planes N` for label arrays. Where the zip's listing shows every file with one
uncompressed size (an `.npy` file's size is its header plus height x width x itemsize), the files very likely
agree; that is how the example's 5,426 files were judged (below).

## What is refused, with the reason in the message

- a file that does not start with the `.npy` magic bytes (an `.npz`, which is a zip of arrays, is named as such;
  `npz-image-zip-member-krokicki-120` and `npz-instance-masks-zip-glob-krokicki-114` read those);
- an object array (its values are pickled), a structured, complex, string or other dtype that is not bool,
  integer or float;
- any shape that is not 2-D and non-empty: a `(y, x, samples)` or `(z, y, x)` file is not split into planes here;
- a format version other than 1.0, 2.0 or 3.0, a header that does not parse or claims more than 10,000 bytes;
- a file that ends before its header's shape is complete (found when the missing values are read).

At open these concern the first file; for a later file they are raised at `read` of its plane, with the `skip`
pattern for it.

## Known limits

- Only the first file is looked at when the array is opened. A binding is safe once every plane has been read or
  the files are known to be alike.
- An array has one height, width and dtype. Files of other sizes are left out with `skip`, not padded or cropped;
  a set whose files all differ in shape belongs to `image-npy-zip-member`, one file per entry.
- Over HTTP every deflated member is its own request, made when its plane is first read. Zenodo limits the
  requests of a client address, and the harness waits when a window is nearly used up, so reading many planes
  from there is slow, not wrong: reading 96 planes of the example took 10 minutes.
- Float values that are not finite (NaN, inf) are returned as stored.
- The z order is the name order as strings. Names with unpadded numbers do not sort numerically; pair two arrays
  only when both globs give the same stems in the same order.

## Example

`examples/zenodo-15723128-sw480-sw620-holography-event-camera.yaml`: cells of the colorectal cancer lines SW480
and SW620 flowing through a microfluidic chip, two zips at Zenodo (644 MB and 661 MB), one per cell line. Each
holds a folder of optical path difference maps (`SW*_OPD/*.npy`) and one of amplitude images
(`SW*_amplitude/*.npy`), which this snippet reads, and folders of hologram and event-camera PNGs, which
`png-zip-grey-glob-krokicki-92` reads as in the issue's draft. Eight raw arrays, no labels: the annotation is
the cell line, given by the zip and folder name.

| array | files | shape (`zyx`) | dtype | deflated size |
| --- | --- | --- | --- | --- |
| `SW480_OPD/*.npy` | 1308 | 1308 x 224 x 224 | float64 | 83.6 MB |
| `SW620_OPD/*.npy` | 1406 | 1406 x 224 x 224 | float64 | 80.3 MB |
| `SW480_amplitude/*.npy` | 1306 | 1306 x 224 x 224 | float64 | 471.8 MB |
| `SW620_amplitude/*.npy` | 1406 | 1406 x 224 x 224 | float64 | 507.1 MB |

What was looked at while the snippet was written:

- **Every file, by the zips' directories.** All 5,426 `.npy` members are deflated (so `access` is `plane` and a
  plane is one request of 31 kB to 367 kB) and every one is 401,536 bytes uncompressed: a 128-byte header and
  224 x 224 float64 values. No file can differ in shape or dtype from the first without differing in size, so no
  `skip` is needed.
- **96 planes against `np.load`.** 24 planes spread evenly through each of the four arrays, read through the
  snippet (whole, and a 113 x 161 region) and compared with `np.load(..., allow_pickle=False)` of the same
  member: equal in shape, dtype and every value. All 96 are `.npy` 1.0, C-ordered, little-endian (`<f8`), with
  no NaN or inf.
- **Values.** OPD: 0 to 0.79, and most of a plane is exactly 0 (the 24 SW480 planes: 74% to 89% zeros; the 24
  SW620 planes: 13% to 91%, median 87%), so the map is nonzero on part of the picture only. Amplitude: 0.03 to
  1.0, no zeros. The unit of the OPD is not stated in the record.
- **Pairing is by name, not by position.** The three per-cell folders of a zip do not hold the same cells
  (SW480: 1308 OPD, 1306 amplitude, 1305 hologram files), so plane k of one array is not the cell of plane k of
  another. The binding has no labels and pairs nothing.
- **Cost.** `harness smoke` of the binding (eight arrays) fetched 5.3 MB from an empty cache: the two zips'
  directories and one file per array.

The snippet's reading of the format was also tested on `.npy` files written for the purpose, through the loader
and `io` over the harness's range server: deflated and stored members, plain urls, an HTTP directory glob, a
server without Range, C and Fortran order, both byte orders, bool, integer and float dtypes, format versions
1.0 to 3.0, regions with steps, negative steps and single indices against numpy's own indexing, `skip`, and each
refusal above. Those tests are not part of the snippet directory. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
