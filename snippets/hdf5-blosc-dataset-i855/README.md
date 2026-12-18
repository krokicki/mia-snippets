# hdf5-blosc-dataset-i855

One dataset of an **HDF5 file at a plain URL whose chunks are compressed with the Blosc HDF5 filter** (filter id
32001, which PyTables and deepdish write). h5py in the harness has no plugin for that filter: every array of such
a file opens with the right shape, and every read fails with

```
OSError: Can't synchronously read data (can't open directory (.../lib/hdf5/plugin). Please verify its existence)
```

This snippet does not read through the library's filter pipeline. It asks h5py for each chunk's **stored bytes**
(`read_direct_chunk`, a range request for that chunk) and decodes them with `imagecodecs.blosc_decode`.

Written for issue 855, the DeepD3 files of Zenodo 7590773 (saved by deepdish through PyTables: root attributes
`DEEPDISH_IO_VERSION 12`, `PYTABLES_FORMAT_VERSION 2.1`, every array a `CARRAY`, Blosc level 9 with byte shuffle):

```
Segmentation_{U,V,W}.mask    0.3-0.4 MB   mask                        uint8          71 x 1444 x 366 (z, x, y)   chunks 1 x 358 x 366
DeepD3_Validation.d3set      17.5 MB      data/stacks/x0              uint16         64 x 488 x 468  (z, y, x)   chunks 1 x 140 x 468
                                          data/{spines,dendrites}/x0  uint8          64 x 488 x 468              chunks 1 x 280 x 468
DeepD3_Training.d3set        142.5 MB     data/stacks/x0..x30         uint16, uint8  5..69 planes of 140..1280 x 153..929
                                          data/{spines,dendrites}/x0..x30  uint8     the same shapes
                             (both)       meta                        a pandas table, one row per stack
```

## Urls

One plain url, the HDF5 file; no globs. A file with several arrays is bound once per array, each entry with its
`key`. The file is read by range: opening one dataset of the 142.5 MB training file takes the superblock, the
groups on the way to the key and the `meta` table, and a read takes the chunks under the region. A server that
does not answer range requests gets the file fetched whole (`access: file`).

## Params

| param | how it is chosen |
|---|---|
| `key` | The HDF5 path of the dataset. Leave it out for a file with one array (a `Segmentation_*.mask`). For a file with several, or a key the file does not have, `open` raises an error that **lists every dataset of two or more dimensions with its dtype and stored shape**, in the order of their numbers (`data/stacks/x0 (uint16 [9, 427, 153]), data/stacks/x1 ...`): the stacks of a d3set and their shapes are read from that list. |
| `axes` | One `czyx` letter per dimension in **storage order**; default `yx` / `zyx` / `czyx` by rank. The array is presented in `czyx` order either way. The stored shape is in the key error and in smoke's shapes: a label whose stored shape is its raw's with two axes swapped (a DeepD3 mask, 71 x 1444 x 366 beside a 71 x 366 x 1444 TIFF) takes `zxy`. That the swap is a transposition and not a different grid is measured, not assumed (below). |

Neither needs `harness describe`.

## What is decoded

The dataset's filter pipeline is read from its creation property list.

- **Blosc among the filters**: the snippet decodes. For the region asked for it works out which chunks hold any of
  the indexes (per axis, steps and reversed slices included), fetches each of them once with `read_direct_chunk`
  and undoes the pipeline in reverse order, skipping a filter the chunk's filter mask says was not applied:
  - Blosc (32001): `imagecodecs.blosc_decode`. A Blosc chunk's own header states the compressor (blosclz, lz4,
    zstd, zlib, ...), the type size and whether bytes or bits were shuffled, and the decoder undoes the shuffle;
  - HDF5 shuffle (2), deflate (1) and Fletcher32 (3), which PyTables may put beside Blosc. The checksum is
    dropped, not verified.

  A decoded chunk must be exactly the chunk's shape times the dtype's size; otherwise, or when a chunk does not
  decode, the error names the chunk, its offset in the file and the pipeline. Any other filter beside Blosc is
  refused at `open` with the pipeline. A chunk the file never allocated is the dataset's fill value.
- **No Blosc**: a contiguous dataset, or a chunked one whose filters the HDF5 library has (gzip, shuffle, ...), is
  read by h5py for the region asked. A filter the library lacks is refused at `open` with the pipeline, not at the
  first read.

No chunk outside the region is fetched or decoded. `access` is `chunk` for a chunked dataset, `plane` for a
contiguous one, `file` when the file had to be fetched whole. The dtype is the file's, in native byte order.

## Voxel size

Only a d3set states one. Its `meta` group is a pandas table in PyTables' fixed format (`axis1` the row index,
`block<i>_items` the column names of block i, `block<i>_values` its rows) with a row per stack: the stack `x<n>`
under `data/stacks`, `data/spines` and `data/dendrites` is the row whose index is n. The snippet reads
`Resolution_XY` and `Resolution_Z` from that row. They are micrometres per pixel and per plane as DeepD3 documents
them; the file states no unit. The row is used only if its `Depth`, `Height` and `Width` equal the dataset's z, y
and x sizes, so a table that does not describe the stack gives `None`, as does any file without such a table (the
masks). Only the table's numeric blocks are read: its text columns (`Generated_from`, `Timestamp`) are a pickled
object column, which is not opened.

On the files of the record: Validation x0 is 103.5 x 103.5 x 500 nm. The 31 training stacks state 94 nm (13
stacks), 103.5 (6), 75 (3), 104 (2), 117 (2), 61 (2) and 23.2 (x28, x29) in xy with 500 nm in z, and x30 states
124.5 x 124.5 x 1000 nm. All 32 rows carry their stack's shape.

## Measured on Zenodo 7590773

Every array of the record was read whole through the snippet: the three masks, the three arrays of the validation
file and all 93 of the training file. Every chunk decoded to its full size.

- **Values.** Every label holds only 0 and 1 (uint8): binary masks, not probabilities or ids. Spines cover 0.2 to
  2.3 % of a stack, dendrites 0.1 to 1.8 %. Spine and dendrite masks are separate arrays and overlap a little
  (validation: 8,776 voxels of 100,028 spine and 168,598 dendrite voxels).
- **The masks against the benchmark TIFF** (71 x 366 x 1444, `tiff-series-glob`), mean raw under the mask, with
  `axes: zxy`:

  | annotator | labelled voxels | as bound (transposed) | stored bytes reshaped to the TIFF's shape | y flipped | x flipped | z flipped | whole stack |
  |---|---|---|---|---|---|---|---|
  | U | 279,757 | 847.8 | 184.7 | 193.7 | 184.7 | 353.4 | 176.1 |
  | V | 283,846 | 896.1 | 184.3 | 198.3 | 180.1 | 346.2 | 176.1 |
  | W | 118,975 | 843.8 | 186.2 | 197.7 | 179.9 | 358.0 | 176.1 |

  Shifting the transposed mask by 1, 2 or 4 voxels along z, y or x lowers the mean on both sides for all three
  (U along y: 714, 807, 837, **848**, 837, 807, 714). So the stored order is z, x, y, a plain transposition with
  no flip and no offset.
- **The d3set labels against their stacks** (default `zyx`). Validation: mean raw 909 under spines and 1,980 under
  dendrites against 222 over the stack, falling on both sides of a shift along every axis. Training: in each of
  the 31 stacks the raw under the spine mask is 1.6 to 7.1 times the stack's mean and under the dendrite mask 2.0
  to 17.4 times, and at least 1.46 times (spines) and 1.76 times (dendrites) what it is under the same mask
  flipped in y.
- **Regions.** A box with a step (`z 5:40:3, y 100:356, x 200:456` of the validation stack) equals the same box
  cut from the whole array.
- **Cost.** A smoke of the example binding from an empty cache (the TIFF and 99 HDF5 arrays opened, one patch
  read from the benchmark stack and its three masks) took 1 min 45 s and fetched 24.9 MB. The whole training file
  read stack by stack took about 3 minutes; listing its 93 arrays for a key error took 2 minutes and 47 MB, since
  their headers lie throughout the file, so name keys from one such error instead of probing.

## Limits

- One dataset per binding entry; a d3set is not presented as one array, since its stacks differ in shape.
- Filters beside Blosc other than HDF5 shuffle, deflate and Fletcher32 are refused. Blosc2 (32026), LZ4 (32004),
  Zstandard (32015) and Bitshuffle (32008) datasets are not read.
- Tested on plain urls only. A stored zip member would open by range like a plain url, but none was tested.
- The raw of nine training stacks (x13..x21) is uint8 where the others are uint16: the dtype is the file's.
- The benchmark stack's voxel size (94 x 94 x 500 nm per Zenodo) is in neither the TIFF nor the masks, so the mask
  arrays report `None`.
