# npz-patch-volume-i878

Reads **one patch of a stack of patches that one NumPy array holds**: an array of an `.npz` archive, or a bare
`.npy` file, of 3 to 5 dimensions, one of which counts independent patches, e.g. float32 `(n, 40, 128, 128)` =
(patch, z, y, x) or float64 `(n, 128, 128, 40)` = (patch, y, x, z). The array is the patch at `index` along that
axis, handed on as a `zyx` volume (`yx` for a stack of images, `czyx` with a channel axis). The file is at a
plain URL or is a zip member, and is read by byte range.

Why it exists: training sets of registered patch pairs are kept this way (`np.savez(w=..., c=...)`), and no
snippet read them. `npy-volume-i633` reads the `.npy` member of an `.npz` whole and has letters for c, z, y and x
only, so a patch axis has no name there; `npz-image-zip-member-krokicki-120` reads 2-D images and `(n, y, x)`
stacks. The patches of `rodare-4030-widefield-confocal-nuclei-pairs` are `(n, 40, 128, 128)` and
`(600, 128, 128, 40)`, in files of up to 23.5 GB.

An `.npz` is a zip that holds one `<key>.npy` member per array; an `.npy` is a text header (shape, dtype, C or
Fortran order) followed by the values in that order. The zip's directory is read with `zipfile` (zip64
included), the header with `numpy.lib.format`, and the values are taken from the file's bytes. Nothing is
unpickled.

- **URLs.** Exactly one file per array: an `.npz` or an `.npy`, as a plain URL or a zip member
  (`<zip url>::<member>`). A glob is taken when it names one file. Each patch is its own entry of the binding.
- **Axes.** The array has the stored axes without the patch axis, in the order c, z, y, x, whatever order the
  file keeps them in: `(patch, y, x, z)` is handed on as `zyx`. Its shape is the patch's.
- **dtype.** The file's: bool, any integer or any float, in the native byte order (a big-endian file is
  byte-swapped, its values unchanged). Values are returned as stored; nothing is scaled or cast.
- **Open.** `open_array` reads the zip's directory and the header of the array `key` names, and checks that the
  member's length is what the header's shape and dtype take. No value is read. Over HTTP that is the file's last
  block and the block the array starts in (1 MiB each).
- **Read, an array `np.savez` stored.** Only the bytes the region covers, by range. Where the patch axis is
  first, a patch is one stretch of the file; of it the read takes the rows of the planes asked for, as one stretch
  where they lie less than 1 MiB apart (the block `io` reads in), plane by plane otherwise, and cuts the columns in
  memory. In a `(patch, y, x, z)` file the values of one z plane lie through the whole patch, so a plane costs the
  patch's bytes (5.2 MB for 128 x 128 x 40 float64) and no more. A Fortran-ordered array is read the same way with
  its axes reversed.
- **Read, an array `np.savez_compressed` deflated.** A deflated stream has no way to a patch but through what
  precedes it. The first read inflates the array from its start up to the patch, keeps the patch in memory and
  drops the rest; later reads are served from it.
- **Access.** `chunk` for a stored array read by range. `file` for a deflated array, and for a file that had to be
  staged whole with `io.fetch` (a deflated member of an outer zip).
- **Voxel size.** `None`: `.npy` and `.npz` are their values and nothing else.

## Params and how they are chosen

Nothing here needs `harness describe`: bind the file with no params, and each error names the choices.

- **`key`**: the array's name in the `.npz`, as `numpy.load` names it (`w` is the member `w.npy`; `w.npy` is
  taken too). Not needed when the `.npz` holds one array; refused for a bare `.npy`, which is one array. Without
  it on a file of several, or with a name the file does not have, open raises and lists the arrays:
  `params.key is required, the name of the array to read, since the .npz holds 2; arrays of the .npz (dtype,
  stored shape): w (float32 [559, 40, 128, 128]), c (float32 [559, 40, 128, 128])`. Which array is the image and
  which its pair comes from the record.
- **`index`**: which patch this array is, a whole number from 0 along the patch axis. Always needed. Left out
  or out of range, open raises with the count: `params.index is required; array 'w' is float32 [559, 40, 128,
  128] stored as pzyx, 559 patches along p: index takes a whole number 0..558`. Arrays that pair (the `w` and `c`
  of one file) take the same index.
- **`axes`**: the array's axes in the order stored, a letter per dimension, each once: `p` for the patch axis,
  `y`, `x`, and `z` or `c` for the others. Without it a 4-D array is `pzyx` and a 3-D one `pyx`, the patch axis
  first as NumPy code writes it; a 5-D array needs the param. An `.npy` header names no axis, so nothing in the
  file can choose this. It comes from the record (the array's `axes` and `shape`) or from the code that wrote the
  file, checked against the stored shape the errors and `harness smoke` report: an array stored
  `[600, 128, 128, 40]` under a record that says 40 planes of 128 x 128 is `pyxz`, and bound without `axes` it
  would open as `[128, 128, 40]`, 128 planes of 128 x 40. `pyxc` is a stack of `(y, x, samples)` images, `pcyx`
  one with channels first. An `axes` that does not fit (wrong length, a letter twice, no `p`, `y` or `x`, another
  letter) raises with the stored shape, the rule and the default.

  The param names the stored axes; the array is in the order c, z, y, x in every case.

## What is refused, with the reason in the message

- a file that is neither a zip nor an `.npy` (its first bytes are quoted), or a zip whose directory cannot be
  read (an `.npz` cut short);
- an array that is not 3 to 5 dimensions or has an axis of length 0: a 2-D image or a single volume is not a
  stack of patches (`npy-volume-i633` reads the `.npy` member of an `.npz` as one array,
  `<npz url>::<key>.npy`);
- an object array (its values are pickled), a structured, complex, string or other dtype that is not bool,
  integer or float;
- a member that is not an `.npy`, is encrypted, has a format version other than 1.0, 2.0 or 3.0, or whose length
  is not what its header's shape and dtype take; a bare `.npy` shorter than that;
- no url, several urls, or a glob that names several files.

## Known limits

- One array of the binding is one patch. A stack of thousands is thousands of entries, or the sample of them a
  binding chooses; opening one more patch of a file already opened costs no bytes (the blocks are cached).
- Axis names are a statement of the binding, not of the file: an array stored `(patch, x, y, z)` and bound as
  `pyxz` has y and x exchanged and raises nothing.
- The smallest unit read is a run of whole rows of the stored layout, cut in memory, and `io` fetches whole 1 MiB
  blocks. Where the patch axis is not the first stored axis the patch's values lie apart in the file: with the
  patch axis last (`zyxp`) a read covers the values of every patch under the rows it asks for.
- A deflated array costs the inflation of everything stored before the patch at the first read of each opened
  array (the last patch of a large array: nearly all of it), and the bytes of the file up to there. The patch
  is then held in memory whole.
- A zip's CRC is not checked for an array read in part.
- Float values that are not finite are returned as stored.

## Example

`examples/rodare-4030-widefield-confocal-nuclei-pairs.yaml`: widefield z-stacks of Hoechst-stained A549 nuclei
and the confocal stacks registered to them, cut into patch pairs; plain files at
`https://rodare.hzdr.de/record/4030/files/`, every `.npz` written with `np.savez` (stored, zip64).

| file | size | arrays (stored) | `axes` | array |
|---|---|---|---|---|
| `val.npz` | 2.9 GB | `w`, `c`: float32 `[559, 40, 128, 128]` | default `pzyx` | `zyx [40, 128, 128]` float32 |
| `test.npz` | 2.9 GB | `w`, `c`: float32 `[560, 40, 128, 128]` | default `pzyx` | `zyx [40, 128, 128]` float32 |
| `train.npz` | 23.5 GB | `w`, `c`: float32 `[4473, 40, 128, 128]` | default `pzyx` | `zyx [40, 128, 128]` float32 |
| `confocal_widefield.npz` | 6.3 GB | `c_img`, `w_img`: float64 `[600, 128, 128, 40]` | `pyxz` | `zyx [40, 128, 128]` float64 |

The binding lists two patches of each file, the widefield patch and then the confocal patch of the same index
(16 arrays, all under `raw`: the confocal patch is the restoration target, an image and not a segmentation). The
draft's two TIFF z-stacks of the same record pass smoke through `tiff-zip-channel-files-krokicki-104` and are
left out of this example: beside planes of 2048 x 2048 the 128 x 128 patches would get no test crop.

`harness smoke` on the binding as committed, from an empty cache (8 s):

```
{"ok": true, "shapes": {"raw": [[40, 128, 128], ... 16 times], "labels": []},
 "warnings": [], "errors": [], "bytes_fetched": 8390984}
```

What was looked at while the snippet was written, through the loader and `io` against `rodare.hzdr.de`:

- **Open.** A file's first array opens for 2 MiB (the directory at the file's end, the block the array starts
  in) in under 2 s, `train.npz` like the others; a further patch of the same array costs nothing. The arrays
  are `chunk`, `voxel_size_nm` None.
- **Cost of a read.** One plane of a `pzyx` patch: one block. A whole patch (2.6 MB float32): two to three
  blocks. A plane of a `pyxz` patch: the patch, 5 to 6 blocks, and the whole patch is then cached. Patch 4472
  of `train.npz`'s `c` lies 23.4 GB into the file and costs the same as patch 0.
- **Against another reader.** `npy-volume-i633` reads the same member through the harness's own zip transport
  (`<npz url>::w.npy` with the patch axis named `c`). For six patches (first, middle and last ones of all four
  files, both array names, both layouts) a plane, a box with steps and a negative step, a section along z and the
  whole patch were read through both: 24 regions, equal in shape, dtype and value.
- **Values.** Float values within 0 to 1 as stored, all finite. In `train`/`val`/`test` a patch's widefield and
  confocal volumes of the same index correlate at 0.87 to 0.91 (nine pairs), so `w` and `c` pair by index. In
  `confocal_widefield.npz` they correlate at 0.56 to 0.77 and every patch spans exactly 0 to 1.
- **Axes.** Rendered as `zyx`, a `val.npz` patch shows a nucleus coming into focus over the middle planes, the
  widefield cone of blur above and below it in the zy and zx sections, and the same nucleus sharp in the confocal
  patch. A `confocal_widefield.npz` patch read with `pyxz` shows the same along its last stored axis, the only one
  of length 40. Patch 0 of that file is background without a nucleus, which is why the example binds 300 and 599.
- **Crops.** `harness crop --n 4` wrote four crops from four patches of `train.npz` and `test.npz` (12.6 MB
  fetched), each the whole 128 x 128 plane, a raw smaller than the crop size being cropped whole. `harness
  verify` found the PNGs, boxes and checksums in order; its one error, `crop.json has no licence`, is the test
  record's (the issue's Record block carries no licence).

The snippet's reading of the format was also tested on files written for the purpose, through the loader and
`io` over the harness's range server (61 tests): every combination of slices, steps, negative steps and single
indices on every axis against numpy's own indexing, for the patch axis first, in the middle and last, 3-D to
5-D arrays, C and Fortran order, both byte orders, bool, integer and float dtypes, `np.savez` and
`np.savez_compressed`; a bare `.npy` at a plain URL and as a stored and a deflated zip member; an `.npz` inside a
zip; format versions 1.0 to 3.0; that open costs at most three blocks and a plane of a patch of a 67 MB file
one, that a deflated patch is inflated once, and each refusal above. Those tests are not part of the snippet
directory. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name
the commit that adds it); a binding written by the worker names a commit that contains the snippet.
