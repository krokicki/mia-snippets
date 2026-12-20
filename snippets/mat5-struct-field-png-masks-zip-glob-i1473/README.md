# mat5-struct-field-png-masks-zip-glob-i1473

Reads **one numeric array that lies inside a struct of each MATLAB v5 MAT-file** (`.mat`), and **the binary mask
PNG beside each of those files**, as two arrays over the same planes: one `.mat` file per z plane, zip members or
directory files chosen by glob (or listed one by one).

It exists for acquisition software that saves one field of view per MAT-file as a struct of metadata and image,
with a hand-drawn mask saved next to it under the same file name:

```
4 H2O2/Control/CONTROL_H2O2_1.mat        HAC_Image (struct) . imageStruct (struct) . data (double 1024 x 1024 x 34)
4 H2O2/Control/mask/CONTROL_H2O2_1.png   binary mask, 1024 x 1024 (1-bit grey; others 8-bit RGBA)
```

The other mat5 readers find top-level variables only and refuse a struct, and the grey PNG stack readers refuse
1-bit files, return stored values and pair with a raw only by position in two sorted listings. Here an entry of the binding is one of
two arrays, chosen by which param it sets:

| param | array | axes | dtype |
|---|---|---|---|
| `path` | the image at that path in every `.mat` file | `zcyx` (`zyx` for a 2-D array) | the MATLAB class's |
| `masks` | the mask PNG of every `.mat` file | `zyx` | `bool`, True where the PNG is not 0 |

The z planes of both are **the `.mat` files of the urls**, in the urls' order. The mask of a plane is found from
its `.mat` file's own name, so plane k of the label is the mask of plane k of the raw whenever both entries name
the same `.mat` urls. Nothing depends on two listings sorting alike.

## Urls

A glob over a zip's members (`<zip url>::<glob>`) or over an HTTP directory index (`<dir url>/::<glob>`),
`fnmatch` syntax where `*` also crosses `/`; single members and plain file urls work too. A glob's matches are
sorted by name, several urls keep the binding's order, and a file named twice raises.

- **The raw** names the `.mat` files. `.png` files among its urls are ignored, so it may carry the label's urls.
- **The label** names the same `.mat` files, in the same order, and the mask PNGs. The `.mat` urls only say
  which planes there are (no `.mat` file is read or fetched for the label). The PNGs must be among the urls
  because the snippet reads nothing its urls do not name: that is what `harness fetch` puts into the cache.
- Any file that is neither `.mat` nor `.png` raises, as do urls without a `.mat` file.

## Params and how they are chosen

Exactly one of the two is set. Neither needs another tool: each is chosen from this snippet's own error.

- **`path`**: the name of a variable, then the names of the struct fields that lead to the array, joined by
  `.` (`HAC_Image.imageStruct.data`). A path of one name reads a top-level variable. Open the binding without
  `path` (or with a guess): `open_array` raises and lists the first file's variables, the fields of the last
  struct the path reaches, and the largest arrays of the file that a path can name, each with class and
  dimensions. For the example's first file:

  ```
  ...1 IAA/Control/IAA_ CONTROL_04.05.2022_10.mat: params.path is required to read the image: the name of a
  variable and of the struct fields that lead to the array, joined by '.' (params.masks, to read the masks
  beside these files). The file's variables (class [dimensions]): 'HAC_Image' (struct [1, 1]), '' (uint8
  [1, 104]). The largest arrays of the file that params.path can name (of 31):
  'HAC_Image.imageStruct.data' (double [1024, 1024, 34]),
  'HAC_Image.imageStruct.protocol.filterCubeData.epiFilter_1_355_389_414.excitationResponse' (double [5001, 2]),
  ... and 23 more; this snippet reads a real numeric array of (rows, columns, samples) or (rows, columns) that
  is a variable of the file or a field of 1 x 1 structs below one
  ```

  The image is the large array with image-like dimensions; a path that stops at a struct
  (`HAC_Image.imageStruct`) lists that struct's fields. The lists hold names, classes and dimensions, never a
  value: such files carry operator names and machine details in their metadata.
- **`masks`**: where a `.mat` file's mask lies, from the `.mat` file's folder, with `{stem}` once for the
  `.mat` file's name without `.mat`, and no wildcard: `mask/{stem}.png` for `<folder>/mask/<stem>.png` beside
  `<folder>/<stem>.mat`; `{stem}_mask.png` for a mask in the same folder. Chosen from the member names that
  `harness list <zip url>` or a glob error shows. Every `.mat` file must get a `.png` of the urls and every
  `.png` must be some `.mat` file's mask; otherwise `open_array` raises, says how many pair, and lists the
  `.mat` files without a mask (with the name looked for) and the `.png` files left over. The answer is a
  corrected pattern, or globs narrowed to the files that pair, on the raw and the label alike. No plane of
  zeros is ever made up for a missing mask.

## The image (`path`)

- **Format.** A v5 MAT-file is a 128-byte header and one element per variable, a `miMATRIX` or a
  `miCOMPRESSED` element holding a zlib-compressed `miMATRIX`: what MATLAB's `save` writes with `-v6` and with
  `-v7` (its default). It is parsed here with `numpy`, `struct` and `zlib`; `scipy` is not on the allowlist. A
  `-v7.3` file is HDF5 and is refused.
- **Finding the array.** A struct stores its fields one after the other, each a complete array element. The
  snippet walks the fields in file order, enters only the structs on the path and passes over the others by
  their length; in a compressed variable, passing over means inflating and discarding (at most 4 MiB are held).
  Every struct on the path must be 1 x 1; struct arrays, cells and objects are not entered.
- **What the array must be.** Real numeric (`double`, `single`, `int8` to `uint64`), of three dimensions (rows,
  columns, samples) or two (rows, columns), each at least 1, of the same dimensions and class in every file.
  Anything else raises at open with the lists above.
- **Axes.** Rows are `y`, columns `x`, the third dimension `c`: element `(r, k, s)` of the MATLAB array is
  `[s, r, k]` of a file's plane. The third dimension is always read as `c`; a third dimension that is depth or
  time is not told apart. What each channel shows is not read from the file; the binding's `reasons` say it.
- **Values and dtype.** The stored values in the dtype of the array's MATLAB class (native byte order), not
  scaled or cast. MATLAB may store a class in a narrower type when the values fit; the dtype is still the
  class's and the values are the same.
- **Open.** `open_array` expands the urls and opens the first `.mat` file: a stored member or a plain url on a
  server that honours Range through `io.open`, a deflated member (or a server without Range) staged whole with
  `io.fetch` after `NeedsFetch`. It reads the headers on the way to the array and the array's data tag, no
  value; the other files are not touched until `read`.
- **Read.** `read` returns the region it is asked for (integers and slices of any step on every axis). A
  MAT-file stores an array column by column, sample after sample, so of each file a compressed variable is
  inflated from its start to the end of the last column asked for of the last sample asked for, and no further;
  an uncompressed one is read by the byte range of the columns asked for, one range per sample. Samples are read
  in file order whatever order the region names them in. The stream of the last file read is kept where it
  stopped, so reads that move forward through a file continue; a read of columns before the last one inflates
  the variable again from its start. Each file is checked against the first: other dimensions or another class
  raises.

## The masks (`masks`)

- A mask is a PNG read as a binary picture: **True where the stored colour sample is not 0**, as `bool`. The
  files of one array may differ in PNG colour type, as masks saved by different programs do, and each is read
  by its own header:

  | PNG colour type | read as |
  |---|---|
  | 0, grey (1, 2, 4, 8 or 16 bit) | the grey sample |
  | 4, grey with alpha | the grey sample; the alpha must be opaque on every pixel |
  | 2, RGB | the value the three samples share; samples that differ on any pixel raise |
  | 6, RGB with alpha | both rules |

  A 1-bit mask, an 8-bit 0/255 mask and an RGBA mask painted white on black read alike. A pixel that is not
  opaque, R, G and B that differ, and a palette PNG raise at `read` of the plane, naming the file and counting
  the pixels: a mask whose shape is in its alpha or its colour is not one this snippet can read without
  guessing. A grey picture with intermediate greys reads as True wherever it is not black, so this is a reader
  for masks, not for images (`png-zip-grey-glob-krokicki-92` returns stored values).
- `open_array` reads the first mask's PNG header (a deflated member is staged whole: a mask is a few kB). Each plane is
  decoded whole with `imagecodecs` when it is first read and kept until another plane is read. A mask of
  another height and width than the first raises at `read` of its plane.
- The harness refuses a label whose extent differs from its raw's, so a mask of another size than the image
  shows at smoke.

**Access** of both arrays: `plane`. One file is one z plane, and any region of it costs the file: the whole of
a deflated member, and of a compressed variable everything before the region. **Voxel size:** `None`; the
snippet reads no calibration.

## Known limits

- Little-endian MAT-files only (endian indicator `IM`); a big-endian file raises at open. None was at hand.
- Only 1 x 1 structs are entered: no element of a struct array, no cell, no object.
- A compressed variable's zlib checksum is not checked by a read that stops before the stream's end, which is
  every read of an array that is not the last thing in its variable. A deflated zip member is CRC-checked by
  the harness when it is staged, whatever is read of it; a stream that ends early raises at `read`.
- Only the first `.mat` file and the first mask are looked at when an array is opened. A later file with other
  dimensions, another class or without the path, or a later mask of another size or of a kind that is not
  read, raises at `read` of its plane.
- A whole plane of the image is held while it is read: the region asked for, plus one sample's columns.
- The pairing is by file name only: the snippet cannot see whether a mask was drawn on its image. Check the
  orientation of a mask against its image when binding (see the example).
- `masks` names one mask per `.mat` file in a folder at or below the `.mat` file's; it does not climb (`../`).

## Example

`examples/zenodo-21711396-rpe-autofluorescence-cell-masks.yaml`: autofluorescence multispectral images of
retinal pigment epithelium cells, control and treated, in five zips on Zenodo (3.6 to 6.4 GB each). Every
member is deflated. Each of the 341 `.mat` files (64 to 78 MB), as far as they were opened (see below), is a
`MATLAB 5.0 MAT-file` with one compressed struct `HAC_Image` (and an unnamed `uint8 [1, 104]` element); its field `imageStruct.data` is a `double`
1024 x 1024 x 34 array, 34 excitation/emission channels, that starts 2.26 MB into the 287 MB the variable
inflates to. Beside each lies `mask/<stem>.png`, 1024 x 1024, marking some of the cells of
the field. The binding reads them as one raw `zcyx` [341, 34, 1024, 1024] `float64` and one label `zyx`
[341, 1024, 1024] `bool`. What was checked on the real files:

- `harness smoke` on the binding: ok, raw [341, 34, 1024, 1024], label [341, 1024, 1024], no warnings,
  70,498,804 bytes fetched (the first `.mat` member whole, and the first mask; the five zip directories were
  already in the cache).
- **The zips' directories** (all five): 341 `.mat` and 341 `.png` members and nothing else; every `.mat` file
  has `mask/<stem>.png` in its folder and no `.png` is left over, which is what `open_array` checks for the
  label.
- **Every mask** (all 341, read through the snippet from zips rebuilt from the real PNGs under their member
  names, and compared with an independent decode): all 1024 x 1024 with stored values 0 and 255 only. 297 are
  1-bit grey, 1 is 8-bit grey, and 43 are 8-bit RGB with alpha (3 to 12 in every zip), their three colour
  samples equal and their alpha 255 on every pixel. No mask is empty; a mask covers 0.6% to 32% of its field,
  13% in the median.
- **Images**: `4 H2O2/Control/CONTROL_H2O2_1.mat` and `4 H2O2/Treated/H2O2_300 UM_1.mat` were read whole
  through the snippet: `double` [1024, 1024, 34], values 1198 to 19121 (median 1710.5: the record's
  `value_range`) and 1195 to 18995. A patch read alone equals the same region of the whole read. Opening a
  file inflates 2,259,248 bytes of its variable (1,675,970 compressed) and no value; a whole plane of 34
  channels reads in about a second once the member is staged.
- **Orientation of a mask against its image**, which the record had not checked: for
  `4 H2O2/Treated/H2O2_300 UM_1` (258,089 mask pixels) the mask as this snippet reads it correlates with the
  mean over the channels at +0.34, and at +0.24 or less in each of the seven other orientations (transposed,
  flipped along either axis, rotated); drawn over channel 13 its outlines follow the cells' borders. The mask
  of `4 H2O2/Control/CONTROL_H2O2_1` marks a single cell (6,110 pixels), too small to tell orientations apart
  by correlation; its outline lies on a cell as read. So rows are `y` and columns `x` for both arrays, with no
  flip.
- **The array's header in 13 of the 341 `.mat` files**, of all five zips: the first file of the binding, the
  two files above, and the smallest and the last `.mat` member of each zip (63.6 to 77.5 MB), found with this
  snippet's parser over the start of each member. Each holds `HAC_Image.imageStruct.data` as `double`
  [1024, 1024, 34], stored as doubles, 2,259,240 to 2,259,256 bytes into its variable. The other 328 files
  were not opened (Zenodo served this job about one request a minute); a file whose array differs raises at
  `read` of its plane.

The snippet's own reading of the two formats was tested with MAT-files and PNGs written for the purpose (every
numeric class, compressed and not, stored and deflated members, plain urls, a server without Range, small data
elements, narrowed storage, 2-D arrays, top-level variables, char, empty and struct-array fields ahead of the
one read, every kind of region against numpy's indexing, how far a read inflates, truncated streams, every
refusal above, masks of every colour type mixed in one array, and the pairing errors); those tests are not part
of the snippet directory. The example binding's `snippets_commit` is the commit before this snippet's own (a
binding can't name the commit that adds it); a binding written by the worker names a commit that contains the
snippet.
