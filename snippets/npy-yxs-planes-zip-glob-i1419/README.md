# npy-yxs-planes-zip-glob-i1419

NumPy `.npy` images, one file per z plane: pictures saved as (y, x, samples) read as `zcyx`, and 2-D maps of
(y, x) read as `zyx`, from zip members chosen by glob. One snippet binds a folder of RGB patches and the folders
of label maps that carry the same file names, so they pair plane for plane.

## What it reads

Each url is a zip glob (`<zip url>::<folder>/*.npy`), an HTTP directory glob (`<dir url>/::*.npy`), a single
member or a plain url; `io.expand` resolves it, and the files of all urls, in the order the urls give them
(a glob's matches sorted by member name), are the z planes. A glob that matches nothing raises with the zip's
file counts by folder and extension.

A file is what `np.save` writes, format 1.0, 2.0 or 3.0: bool, integer or float values, C or Fortran order,
either byte order. Nothing is unpickled; an object array, a structured dtype and an `.npz` are refused. The
first file says what the array is:

| the files | the array |
|---|---|
| 3-D, (y, x, samples): the samples of a pixel lie last, as an RGB picture is saved | `zcyx`, c = the samples in file order (R, G, B) |
| 2-D, (y, x) | `zyx` |

Values are returned as stored (a big-endian file in the native byte order). `voxel_size_nm` is None: an `.npy`
file holds no calibration.

**Open** expands the urls and reads the first file's header, nothing else, so a folder of thousands of files is
not fetched to open it. **Read** takes the files of the planes it is asked for. A stored zip member or a plain url
is read by range: the rows the region covers, cut to the columns and samples asked for (`access` `chunk`). A
deflated member cannot be read in part and is fetched whole, one request for a plane, and a Fortran-ordered file
is read whole (`access` `plane`). The last file read is kept, so the patches of one plane read it once.

**Every file is checked against the first when its plane is read.** A file of another shape raises, naming the
file and what it holds. A file of another dtype raises as well, unless the binding states the array's dtype:

- `dtype` is then the array's, and a file stored as another type is converted, but only where each value read
  is held exactly: a fraction, a NaN, a value out of range or of the wrong sign raises with examples. Nothing is
  rounded or cut. This is for a set where a few files were saved as another type than the rest. In
  `zenodo-15973142-histo-miner-cscc-nucseg-tumseg` two of 1,706 class maps are float64 holding the whole numbers
  0 to 5, the others int32; with `dtype: int32` they are planes like the rest.

**Pairing.** The harness pairs plane k of a label with plane k of its raw and checks only that the two arrays
are equally long. `same_names_as` gives a label (or a raw) the urls of the array it pairs with; open then
fails unless both name the same base names in the same order, and says which names only one side has and the
first plane where they differ. It reads the other zip's directory and no file.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors and from `harness list`.

- the urls: `harness list <zip url>` shows the folders. One glob per array over the folder that holds its files
  (`set/*/RawImages/*.npy` takes Train and Val together, Train first). Bound without a matching glob, the error
  lists the zip's file counts by folder and extension.
- `dtype`: leave it out. When a read raises "`<file>` holds float64 (256, 256), but the array is int32", decide
  from what the record says the files are: give the dtype the array should have (for a label, an integer type).
  If a value does not fit, the error says which, and the file is not what the record says: `skip` it or bind it
  otherwise. Open cannot see the dtypes of the other files without fetching each, so a file that differs is found
  when a crop reaches it; in a zip, files of another size than the rest in the directory are the ones to look at.
- `same_names_as`: on every array that pairs with another read by this snippet's order, the other array's
  `urls` as its binding writes them.
- `skip`: only for a file the error names as of another shape or not an `.npy` array, and then with the same
  pattern on every array that pairs with this one (`*/tile_007.npy` matches the file in each folder).

## Known limits

- A 3-D file is taken as (y, x, samples). Nothing in an `.npy` file names its axes: a file of (channels, y, x)
  would be opened with the wrong axes, and is read by `npy-channel-planes-zip-glob-i705`. The shape smoke
  reports shows which it is: for (256, 256, 3) files this snippet gives `[n, 3, 256, 256]`.
- One shape for every plane; no canvas. Files of differing height and width raise unless skipped.
- The checks of a file (shape, dtype, values under `dtype`) happen when it is read, not at open; under `dtype`
  the values checked are those the region reads.
- A deflated member costs a request and its whole size per plane. On a host that limits requests (zenodo.org
  answers 429 after a few a minute when several jobs share an address) reads are slow, not wrong.
- The order is the urls' order, names sorted as text (`tile10` before `tile2`). That pairs arrays with the same
  names; it is not an order in space or time, and the array is a stack of separate images, not a volume.

## Tested on

`zenodo-15973142-histo-miner-cscc-nucseg-tumseg`: `NucSeg_OriginalFormat.zip` (deflated members), 1,706 RGB
patches (256, 256, 3) uint8 as `zcyx` [1706, 3, 256, 256], with their instance maps (int32) and class maps
(int32, two float64 files read with `dtype: int32`) as `zyx` [1706, 256, 256], each label checked with
`same_names_as` against the raw's glob. Planes 0, 793, 1049 and 1705 of the three arrays, the two float64 class
maps among them, equal `np.load` of their members. The record's TumSeg pictures and masks are TIFF and PNG and
are read by `tiff-png-zip-canvas-mask-values-i721`; the example's `reasons` give the params that were tested
for them, with the canvas measured for this record.
