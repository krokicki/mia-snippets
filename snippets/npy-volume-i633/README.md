# npy-volume-i633

Reads **one NumPy `.npy` file that holds one whole array of 2 to 4 dimensions**, from a plain URL (or a zip
member, `<zip url>::<member>`): a 3-D label or image volume saved with `np.save`. The header is read when the
array is opened, and a read then takes the bytes its region covers by range.

Why it exists: the other `.npy` readers take 2-D files only. `image-npy-zip-member` reads one `(y, x)` file per
array and `npy-planes-zip-glob-krokicki-179` stacks 2-D files as z planes, one file per plane; both refuse a
file of shape `(412, 412, 412)`. The labels of `zenodo-8112442-cement-paste-microct-segmented` are three such
files, one whole volume each.

A file is what `np.save` writes: a text header (shape, dtype, C or Fortran order) followed by the values,
uncompressed, in that order. The header is parsed with `numpy.lib.format` and the values are taken from the
file's bytes. Nothing is unpickled.

- **URLs.** Exactly one per array: a plain `.npy` url or a zip member. No glob: a url that is one raises, and so
  do several urls (a set of 2-D files, one per z plane, belongs to `npy-planes-zip-glob-krokicki-179`).
- **Axes.** A 3-D file is `zyx` and a 2-D file `yx`, in the order the file's shape gives them; `axes` names them
  otherwise, and a 4-D file needs it. Nothing is transposed or dropped: the array's shape is the file's shape.
- **dtype.** The file's: bool, any integer or any float, in the native byte order (a big-endian file is
  byte-swapped, its values unchanged). Values are returned as stored; nothing is scaled or cast. (A label array
  has to be integer or bool for the harness; a float `.npy` is read, and refused there as a label.)
- **Open.** `open_array` reads the header, and compares the file's length with what the header promises; no
  value is read. Over HTTP that is the file's first block.
- **Read.** Only the bytes the region covers. In a C-ordered `zyx` file the rows of a plane lie together, so a
  `y`/`x` patch of one plane is one stretch of the file, from its first row to its last, cut to its columns in
  memory. The stretches of several planes (a box some planes deep, a z range with a step) are read as one where
  they lie less than 1 MiB apart, which is the block `io` reads in, so that nothing more is fetched and one
  request serves them; where they lie further apart (a patch in each plane of a large volume) each plane's rows
  are read on their own. A Fortran-ordered file is read the same way with its axes reversed (its first axis is
  the one whose values lie together), so no file is read whole to give a part of it.
- **Access.** `chunk` when the file is read by range through `io.open` (a plain url, a stored zip member).
  `file` when it had to be staged whole with `io.fetch` (a deflated zip member, a server without Range); the
  same reads are then served from the local copy.
- **Voxel size.** `None`: an `.npy` file is its values and nothing else.

## Params and how they are chosen

No param is needed for a 3-D `zyx` or a 2-D `yx` file; bind without params first.

- **`axes`**: the file's axes in the order stored, a letter per dimension out of `czyx`, each once, with `y`
  and `x`: `yxc` for a `(y, x, samples)` file, `cyx` for channels first, `czyx` or `zyxc` for a 4-D one. An
  `.npy` file names no axis, so nothing in the file can choose this: it comes from the record (its `axes` and
  `shape` for the array) or from the code that wrote the file. What the file gives is its shape, and the
  snippet states it:
  - a 4-D file bound without `axes` raises with its dtype and shape and every string that fits, e.g.
    `... holds uint8 (2, 3, 4, 5), 4 dimensions in the order stored: ... params.axes names the axes of this
    one, a letter per dimension: one of czyx, czxy, cyzx, ...`;
  - an `axes` that does not fit the file (wrong length, a letter twice, a letter outside `czyx`, no `y` or
    `x`) raises the same way, with the default the file would get without it;
  - a 3-D file opens as `zyx` without the param, and `harness smoke` reports its shape. A shape such as
    `(512, 512, 3)` under a record that says RGB is the sign that `axes: yxc` is meant.

  The param only names the axes; it never reorders them. A label pairs with its raw when both give the same
  shape under the same letters.

## What is refused, with the reason in the message

- a file that does not start with the `.npy` magic bytes (an `.npz`, which is a zip of arrays, is named as
  such; `npz-image-zip-member-krokicki-120` and `npz-instance-masks-zip-glob-krokicki-114` read those);
- an object array (its values are pickled), a structured, complex, string or other dtype that is not bool,
  integer or float;
- an array of fewer than 2 or more than 4 dimensions, or with an axis of length 0;
- a format version other than 1.0, 2.0 or 3.0, a header that does not parse or claims more than 10,000 bytes;
- a file shorter than its header's shape and dtype need (at open, with both lengths);
- no url, several urls, or a glob.

## Known limits

- One file is one array. Several volumes of different shapes are several arrays of the binding, as in the
  example; files are not concatenated or stacked.
- Axis names are a statement of the binding, not of the file. A 3-D file stored `(x, y, z)` opens as `zyx`
  with its axes in the wrong roles and no error; whether a label lies on its raw is seen in the crops, or
  measured as below (mean raw value per class, as stored and flipped).
- The smallest unit read is a run of whole rows (the values of one index of the last axis but one), cut to
  its columns in memory, and `io` fetches whole 1 MiB blocks. A patch of a very wide plane costs its rows'
  full width.
- A read of the whole array holds the file's values twice while it is copied; a volume too large for the
  job's memory is read in parts, as the harness does.
- A deflated zip member is fetched and inflated whole at open.
- Float values that are not finite (NaN, inf) are returned as stored.

## Example

`examples/zenodo-8112442-cement-paste-microct-segmented.yaml`: micro-CT of hardened cement paste at three
water-to-cement ratios with a phase segmentation of each, plain files at
`https://zenodo.org/records/8112442/files/`.

| array | file | snippet | stored | array |
|---|---|---|---|---|
| raw 0 | `original_030_412_Ring artifact removed.tif` | `tiff-zip-member-i566` | ImageJ stack, uint8, uncompressed, 70 MB | `zyx [412, 412, 412]` uint8 |
| raw 1, 2 | `original_040_550.tif`, `original_045_550.tif` | `tiff-zip-member-i566` | ImageJ stack, uint8, uncompressed, 166 MB each | `zyx [550, 550, 550]` uint8 |
| label 0 | `segmented_030_412_upload.npy` | this | `.npy` 1.0, `\|u1`, C order, 69,934,656 bytes | `zyx [412, 412, 412]` uint8 |
| label 1, 2 | `segmented_040_550_void_extracted.npy`, `segmented_045_550_void_extracted.npy` | this | `.npy` 1.0, `\|u1`, C order, 166,375,128 bytes each | `zyx [550, 550, 550]` uint8 |

Each label pairs with the raw of the same w/c ratio and size in its name. No params: 3-D, `zyx` as stored, which
is the record's axis order. The other `.npy` files of the deposit (`denoised_*`, `HYMOSTRUC_*`, `CEMHYD3D_*`)
are not arrays of the record and are not bound.

The raws are read with `tiff-zip-member-i566`, not the draft's `tiff-pages-staged-i383`: they are uncompressed
ImageJ stacks, which the range reader opens from the first IFD, and the staged reader fetches every file whole
before it reads anything. `harness smoke` on the binding as committed, from an empty cache:

```
{"ok": true, "shapes": {"raw": [[412, 412, 412], [550, 550, 550], [550, 550, 550]],
 "labels": [[412, 412, 412], [550, 550, 550], [550, 550, 550]]},
 "warnings": [], "errors": [], "bytes_fetched": 8713919}
```

With `tiff-pages-staged-i383` for the three raws the same smoke gave the same shapes and fetched 406,124,223
bytes.

What was looked at while the snippet was written, through the loader and `io` against `zenodo.org`:

- **Open.** Each label opens from the file's first block (1 MiB): `zyx`, the shape above, uint8, `access`
  `chunk`, `voxel_size_nm` None; the values start at byte 128.
- **Range reads against `np.load`.** For each of the three files, regions were read by range first and the file
  then fetched whole and loaded with `np.load(..., allow_pickle=False)` as the reference: 256 x 256 patches of
  single planes, a box 32 planes deep, a box of 16 planes with a z step of 4, a region with negative steps in z
  and x and a step of 3 in y, a whole plane, and for the 030 file a whole xz section (25 regions in all). Every
  one is equal to the reference in shape, dtype and value. The whole array read through the snippet is equal to
  the reference too, for all three files.
- **Cost.** A 256 x 256 patch of one plane fetched one block (two when its rows cross a block border). The box
  32 planes deep fetched 6.3 MB of the 412^3 file (planes of 170 kB, read as one stretch) and 9.4 to 10.5 MB of
  a 550^3 file. A section along z (`y` fixed, every plane) touches every block and costs the file.
- **Values.** Semantic ids as stored, as fractions of the volume:

  | file | 0 pore | 1 hydrates | 2 portlandite | 3 clinker | 4 air void |
  |---|---|---|---|---|---|
  | 030 | 0.0533 | 0.6538 | 0.0704 | 0.2225 | none |
  | 040 | 0.0845 | 0.6211 | 0.1157 | 0.1474 | 0.0312 |
  | 045 | 0.1398 | 0.5638 | 0.1616 | 0.1342 | 0.0006 |

  The record's `value_range` of 0 to 3 is from the 030 pair; the two `void_extracted` files also hold id 4.
- **Labels lie on their raws as stored.** The mean raw value per class over each whole pair (the cached
  files, the labels being what the snippet returns), and the clinker - pore difference when the label is
  turned first:

  | pair | 0 pore | 1 hydrates | 2 portlandite | 3 clinker | 4 air void | clinker - pore | z / y / x flipped | yx / zx / zy transposed |
  |---|---|---|---|---|---|---|---|---|
  | 030 | 70.3 | 101.3 | 130.7 | 165.6 | | 95.3 | 3.5 / 3.2 / 3.7 | 3.6 / 2.2 / 3.9 |
  | 040 | 17.2 | 54.6 | 87.1 | 132.1 | 8.5 | 114.9 | 2.9 / 2.4 / 1.6 | 2.2 / 3.4 / 2.4 |
  | 045 | 14.9 | 55.3 | 94.7 | 136.9 | 10.3 | 122.0 | 1.1 / 1.6 / 1.5 | 2.0 / 2.9 / 1.2 |

  The raw value rises with the class, as the record says of the 030 pair (70, 101, 131, 166; 95 falling to 3.5
  under a z flip), the air voids are the darkest voxels, and every flip or transposition removes the contrast:
  the `.npy` axes are the TIFF's, in the same direction. The 040 label against the 045 raw, and the reverse,
  give a difference of 0.4 and -0.2, so the pairs are the ones the names give. Five planes of each pair read by
  range through both snippets give the same means (030: 70.7, 101.0, 130.6, 166.8).
- **Crops.** `harness crop --n 4` wrote four crops, from all three pairs (16.1 MB fetched: raw planes, which
  `tiff-zip-member-i566` reads a plane at a time, and the labels' rows). In the overlays the label outlines
  follow the bright clinker grains and the dark pores of the raw, and in a 040 crop the rim of a large round
  air void. `harness verify` found the PNGs, boxes and checksums in order; its one error, `crop.json has no
  licence`, is the test record's (the issue's Record block carries no licence).
- **Zenodo limits requests.** While this was tested the host answered many requests with 429; the harness
  waits as the host asks, so a smoke that took 45 s once took 6.5 minutes later with the same bytes. That is
  time, not a failure of the read.

The snippet's reading of the format was also tested on `.npy` files written for the purpose, through the loader
and `io` over the harness's range server: every combination of slices, steps, negative steps and single indices
on the three axes against numpy's own indexing, for C and Fortran order, both byte orders, bool, integer and
float dtypes; 2-D and 4-D files and `axes`; format versions 1.0 to 3.0; stored and deflated zip members; a
server without Range; that a patch of a large plane is one request, that planes close together are read with
one request and that open fetches one block; and each refusal above. Those tests are not part of the snippet
directory. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
