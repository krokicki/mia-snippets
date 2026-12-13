# n5-http-krokicki-244

Reads one dataset of an N5 container stored as plain objects under an HTTP(S) URL (a public GCS or S3 bucket
over https included): the dataset's `attributes.json` and one object per block, `<dataset>/<x>/<y>/<z>`. It never
lists the store. Block keys are computed from `attributes.json`, so it works on a bucket with no directory index,
where the dataset URL itself answers 404.

The two other N5 snippets read a container inside a zip or a tar.gz; `zarr2-http-krokicki-37` reads the same kind
of store for Zarr v2 and answers `.zarray not found` here.

- **URL.** Exactly one: the dataset's directory (`…/container/s0`, trailing slash or not) or its
  `attributes.json` (`…/container/s0/attributes.json`). Both open the same array. **Prefer the `attributes.json`
  form in a binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the
  directory is not an object (404), while `attributes.json` is one with validators. The URL names a dataset, not a
  group: a URL whose `attributes.json` has no `dimensions` raises an error that lists the datasets under it with
  their `attributes.json` URL, data type, shape and voxel size. They are the `s<N>` the group's `scales` promise,
  and the subdirectories of a directory index where the server has one (a bucket has none).
- **Metadata.** `dimensions`, `blockSize`, `dataType` (`uint8` … `int64`, `float32`, `float64`) and `compression`
  (`raw`, `gzip` as a gzip member or a zlib stream, `bzip2`, `xz`, `zstd`, `blosc`). Anything else raises at open,
  naming what was found and what is read.
- **Axes.** N5 counts its dimensions x, y, z and stores x fastest. The array is presented reversed: `zyx` for three
  dimensions, `yx` for two. An `axes` attribute, on the dataset or on the group above it (`["x", "y", "z"]`),
  is used when its names are `czyx` letters; four dimensions without it, or other names, need `params.axes`.
  Blocks are big-endian; the array reports the native byte order.
- **Access.** `chunk`, or `plane` when one block spans the whole y and x extent (a coarse pyramid level).
  `open_array` reads the dataset's `attributes.json` and the group's (one directory up; absent is fine), and no
  block.
- **Only the start of a block is read.** A block is one compressed stream of its values, z slowest. A read that
  needs planes 0–20 of a block needs only the start of the object, so the object is asked for by range up to where
  those planes are expected to end (by the block's compression ratio so far, plus a tenth and 64 KiB, rounded up
  to `io`'s 1 MiB pieces), inflated as far as it came, and continued from there when that was short or a later
  read goes deeper. A block of this dataset is 256³ voxels in about 12.7 MB; plane 20 of one cost 2 MiB. `zstd`
  and `blosc` blocks have no such stream here and are fetched whole.
- **Decoded blocks are kept**, as far as each was decoded, most recently used first, up to 256 MiB over all the
  arrays a process has open (each block counted at its full size, 16 MiB here): neighbouring planes are not
  fetched or inflated again.
- **Missing blocks.** A block object the server answers **404** for was never written and reads as 0, as in N5.
  It costs two small requests and no bytes, once per array. Only 404 means that; any other status raises.
- **Edge blocks.** A block is read at the size its own header gives. One cut at the array's edge is read as cut;
  one stored at the full `blockSize` past the array's edge (this dataset's are: `s9/0/0/1` holds 256 planes of a
  volume that has 6 left) is cut to the array; where a block holds less than the array, the rest is 0.
- **Voxel size.** The N5 viewers' convention: `pixelResolution` (`{"dimensions": [x, y, z], "unit": "nm"}`; nm,
  µm, mm and Å are known) times the dataset's downsampling factors. Both from the dataset's own attributes
  (`pixelResolution`, `downsamplingFactors`, 1 without them), or from the group above it: its `pixelResolution`
  times the dataset's own `downsamplingFactors`, or else the entry of the group's `scales` that a dataset named
  `s<N>` has. `None` when neither states a resolution, when it has no unit this snippet knows, or when the group
  has a resolution and nothing says which of its scales the dataset is. No other convention (`resolution` with
  `units`, `transform`, OME-NGFF) is read.

## Params

Chosen from the binding and this snippet's own errors; nothing else is needed.

- `axes` (optional): one `czyx` letter per dimension, **in the order the array is presented in**, which is the
  file's reversed: `zyx` for stored dimensions x, y, z; `czyx` for x, y, z, c; `zcyx` for x, y, c, z. Leave it out
  for a dataset of two or three dimensions whose axes are x, y(, z), and for one whose `axes` attribute names them.
  A dataset that needs it raises at open with its stored dimensions, the names its attributes give them and the
  default, if there is one. Give the reason in the binding.

## Known limits

- **A read deep in a block pays for the block up to there.** The last plane of a 256-plane block costs the whole
  object (12.7 MB here), the first about 1 MiB, and a 256 × 256 patch that crosses block edges in y and x touches
  up to four objects. The format has no index into a block.
- **Empty is not the only background.** Blocks outside the imaged volume do not exist and read as 0, which the
  harness's content filter rejects (about 84 % of this dataset's bounding box). Imaged resin beside the tissue is
  stored, and is noise around a constant grey: a crop there passes the filter and shows no structure.
- **No `grid`.** N5 has no attribute for where a dataset lies, so the array is presented at its own extent, and a
  label pairs with it when it has the same shape (`s0` here has the shape of the precomputed layers of the same
  bucket family). A level that differs from a label's grid by a row (this container's `s1` is 39158 rows, the
  CLAHE layer's 16 nm scale 39159) is not padded by this reader.
- **Only the dataset's `attributes.json` is in the binding's `urls`.** The harness knows sources from `urls`:
  `crop.json` validators and `harness stage`'s `derived_from` cover that object, while the group's
  `attributes.json` and the block objects are read through `io` (counted, host-checked, validators in
  `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten block an error, not 0. (For the group's `attributes.json` alone, 403 is read as absent.)
- Default-mode blocks only: no varlength or object blocks (header mode 1, 2), no `lz4`, no string or object
  `dataType`. A gzip block of several members is read to the end of its first.
- One dataset is one resolution level; no pyramid is read, and no time axis (`t` has no letter in `czyx`).
- Each block object costs a HEAD before its first range.

## Example

`examples/janelia-male-cns-v1-fib-sem-connectome.yaml`: the MaleCNS aligned EM,
`https://storage.googleapis.com/flyem_cns_z0720_07m_dvidcoords_n5`, paired with the proofread v1.0 segmentation
that `precomputed-http-brotli-krokicki-71` reads from `flyem-male-cns`.

| object | says | presented |
|---|---|---|
| `attributes.json` (the root, a group) | `pixelResolution` 8, 8, 8 nm; `scales` [1,1,1] … [512,512,512]; `axes` x, y, z | not a dataset: the error lists `s0` … `s9` |
| `s0/attributes.json` | dimensions 94088 × 78317 × 134576, blockSize 256³, uint8, gzip | `zyx` 134576 × 78317 × 94088, 8 nm, `chunk` |
| `s1/attributes.json` | 47044 × 39158 × 67288 | `zyx` 67288 × 39158 × 47044, 16 nm |
| `s9/attributes.json` | 183 × 152 × 262, blockSize 183 × 152 × 256 | `zyx` 262 × 152 × 183, 4096 nm, `plane` |

Tested on that data:

- `harness smoke` on the example: ok, no warnings, raw and label both `[134576, 78317, 94088]`. Its patch is the
  volume's origin, which holds no block, so it proves the open and the 404 path only.
- Against the same objects fetched separately and inflated with zlib: planes 20, 200 and 250–255 of block
  `s0/180/100/128` and a patch over four blocks are equal; `s9` plane 64 and the planes across its padded edge
  block are equal; a patch of `s1` is the 2 × 2 × 2 average of `s0` there (correlation 0.9999).
- `harness crop --n 4` (117 MB fetched for raw and label; 24 draws, 5 rejected as empty and 15 as unlabelled),
  `harness verify` and `harness preview`: PNGs, boxes and filters pass (verify's one complaint is `crop.json has
  no licence`, which is the issue's record block having no `license`), and in the overlays the body outlines
  follow the membranes of the raw, which is what says zyx and the shared grid are right.

Only gzip blocks of uint8 are met on this data. The other compressions and data types, blocks cut or padded at
the edge, a server that ignores Range, the cache, four dimensions with `axes`, every voxel-size case and every
error above were checked against datasets written by hand over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
