# hdf5-gzip-patch-stack-class-vector-i1427

A stack of image patches in an HDF5 file that is served **gzip-compressed as a whole** (`.h5.gz`: a bare gzip
stream around one HDF5 file, no tar inside), and the **per-patch class vector** that annotates it, which may lie
in a second `.h5.gz`.

Written for PatchCamelyon (Zenodo 2546921). Each split is two files:

| file | gzip | dataset | stored |
|---|---|---|---|
| `camelyonpatch_level_2_split_valid_x.h5.gz` | 805,965,320 B | `x` | uint8 [32768, 96, 96, 3], chunks [32, 96, 96, 3], no HDF5 filter |
| `camelyonpatch_level_2_split_valid_y.h5.gz` | 3,038 B | `y` | uint8 [32768, 1, 1, 1], contiguous, values 0 and 1 |

`x` is 32,768 RGB patches of 96 x 96 pixels and row k of `y` is the class of patch k. Neither file has an
attribute: no axis names, no pixel size, no class names.

No other snippet reads this. The plain HDF5 readers hand the gzip bytes to h5py (`file signature not found`),
`hdf5-targz-member-i799` needs a tar inside the gzip stream, `hdf5-gzip-sample-axis-i1265` presents one patch per
binding entry (32,768 entries here) and reads no class vector, and `hdf5-patch-class-vector-axes-i1128` wants the
vector and the stack in one file that is not gzip-compressed, with the vector stored [N], [N, 1] or [1, N].

## The two arrays it opens

The params choose which of two readers an entry of the binding is.

**The stack (a raw)**: no `classes`, no `patches`. One url. `key` names the dataset and `axes` its storage order,
with **z the patch**. The array is presented in `czyx` order whatever the storage order: `x` stored `zyxc`
[32768, 96, 96, 3] is `czyx` [3, 32768, 96, 96]; a stack without channels is `zyx`.

**The class vector (a label)**: `classes` and `patches` set. `key` names the vector, `patches` the stack it
annotates and `axes` that stack's storage order, the same value as the raw's. The array is `zyx`
[patches, height, width], the raw's grid without its channel, and every pixel of plane k is the class id of
patch k. The stack is asked for its shape only; a read of a region touches no file.

`urls` of a label are the file that holds the vector and, where the stack lies in another file, that file too:
one or two urls, **in any order**. `key` and `patches` are looked for by name in each file, and each must be a
dataset of exactly one of them. The vector is a dataset with one dimension that counts the patches and every
other dimension 1 ([N], [N, 1], [1, N], [N, 1, 1, 1]); its length must be the stack's along z.

z is the patch index and nothing else: the patches are independent images, not sections of a volume. A crop is
taken inside one plane, so it is one patch, or a part of one.

### Class ids

A plane holds the **1-based position of its patch's number in `classes`**, not the number: 0 is "no class" to
the harness, and a class the file numbers 0 must keep an id. With `classes: [0, 1]`, stored 0 is id 1 and
stored 1 is id 2. `classes` must be exactly the numbers the vector holds, each once; the file names no class,
so the binding's reasons say what each number means. The label's dtype is the smallest of uint8, uint16 and
uint32 that holds the last id.

For PatchCamelyon (the record's classes, from the dataset's README):

| stored in `y` | id | meaning | patches of the valid split |
|---|---|---|---|
| 0 | 1 | no tumor in the central 32 x 32 px | 16,399 |
| 1 | 2 | at least one tumor pixel in the central 32 x 32 px | 16,369 |

The class is a statement about the patch's centre and the label paints the whole 96 x 96 plane with it: it is a
class per patch on the patch's grid, not a mask of the tumor.

## Params, and how each is chosen

No param needs `harness describe`: run `harness smoke` with the param left out and the error names the choices.

| param | chosen from |
|---|---|
| `key` | Left out, or naming nothing, the error lists what the root of each file in `urls` holds: every dataset with its dtype, stored shape and layout, e.g. `x (uint8 [32768, 96, 96, 3], chunks [32, 96, 96, 3])`. A path into a group lists that group's members. The stack is the dataset of rank 3 or more; the vector the one with one number per patch |
| `axes` | The stored shape in that error, and what the record says of the images. One letter of `czyx` per stored dimension, in storage order: `z` on the dimension that counts the patches (as long as the record's number of patches, and as the vector), `c` on the one as long as the record's channels, `y` and `x` on a patch's rows and columns. Only a rank 3 stack has a default (`zyx`). A label takes its raw's value; a `z` that is not as long as the vector is refused, naming the dimension that is |
| `classes` | Left out while `patches` is set, the error lists every number the vector holds with its count of patches, e.g. `0 (x16399), 1 (x16369)`. Name exactly those, in the order the record's class list gives them ids |
| `patches` | The raw's `key`. Left out while `classes` is set, the error lists what each file holds |

A wrong url is refused too: a file that is HDF5 as it is (not gzip), a gzip stream that does not inflate to an
HDF5 file (a tar, text), and a stream that ends before the HDF5 file in it does, each with what was found.

## How the bytes are read, and what a read costs

A gzip stream has no index and starts only at its first byte, and HDF5 is read by offset. The snippet inflates
the stream through `io.open` (range requests, cached by `io`, counted against the job's cap), only as far as a
read asks, and keeps the inflater's state every 8 MiB of inflated bytes (zlib's `copy()`, some tens of kB each).
A byte met before is reached again by inflating one span from its kept state, out of `io`'s cache; the last six
spans are held in memory. h5py reads the inflated file through a file object over that, so the layout is read as
HDF5 wrote it. Nothing is staged whole and nothing is written. The arrays of one binding that name the same url
share the stream, its states and the open file.

So **a patch costs the gzip stream from its start up to what HDF5 reads for it, once in a job**; everything
before that point is then free. Measured on the valid split (inflated 906,040,528 B; `harness smoke` and a scratch
script through the harness's `io`):

| read | gzip bytes the job has fetched by then |
|---|---|
| open the stack (its header) | 1 MiB |
| open the label (`y` whole, and the stack's header) | 3,038 B + 1 MiB |
| patch 0 | 66 MB: the root of the dataset's chunk index lies at inflated byte 57.5 MB, behind the first 65 chunks |
| patch 4,000 | 100 MB |
| patch 16,384 | 435 MB |
| patch 32,767 | the whole file, 806 MB |

The stream is read ahead in pieces that double from 1 MiB to 32 MiB, so a job fetches up to 32 MiB past the byte
it needs. A crop job that draws patches across the stack fetches most of the file once (806 MB for the valid
split, under a job cap of 5 GB), and inflates it once. Zenodo answered many of these requests with 429 and a
wait, which `io` waits out: the whole file took about ten minutes.

`access` is `chunk` for a chunked stack and `plane` for a contiguous one, as HDF5 reads them; the label is
`chunk` (its reads cost nothing).

## Tested on

`examples/zenodo-2546921-patchcamelyon-lymph-node-metastasis.yaml`: the valid split, `x` as the raw and `y` as
its label. Against the two files gunzipped whole with Python's `gzip` and read with plain h5py, all equal: the
whole of nine patches from 0 to 32,767 (read in an order that goes back behind the stream's tip), 200 boxes at random patches, channels and places with the label's box at each, boxes
several planes deep with steps, reversed slices and negative indices, and the label's 32,768 ids (16,399 of
id 1, 16,369 of id 2). `harness smoke` on the example: ok, no warnings, raw [3, 32768, 96, 96], label
[32768, 96, 96], 66,063,326 bytes fetched. `harness crop --n 4` on it: 4 crops made, at patches 835, 8,418,
10,336 and 26,096 (two placed on the annotation, two at random), no warning and no error; the crops are
96 x 96, a whole patch each, and look like H&E tissue with its rows and columns in place.

Local tests over a range server (not part of the repository): a chunked `zyxc` stack and a `[N, 1, 1, 1]` vector
in two files, in both url orders; stack and vector in one file, in a group, behind an HDF5 user block, in a gzip
file of several members, the stack contiguous, big-endian uint16 and rank 3, the vector float32 [1, N]; regions
with steps, reversed slices, negative indices and boxes several planes deep; spans of 16 kB so that states are
kept and spans inflated again; a byte cap passed in the middle of the stream (raised as `BudgetExceeded`, and
what was read before still reads); every error above.

## Known limits

- **z is not depth.** It counts independent patches. The harness places a crop inside one plane; nothing here
  stops a stage rule that asks for crops several planes deep, which would stack unrelated patches.
- **No voxel size.** `voxel_size_nm` is always None: the PatchCamelyon files state none (the record's 972 nm is
  from the paper), and the snippet reads no attribute for it.
- **The train split does not fit a 5 GB job.** `camelyonpatch_level_2_split_train_x.h5.gz` is the same format
  (6,421,353,462 B gzipped, [262144, 96, 96, 3]) and opens the same way, but a patch far into it costs the stream
  up to it. It is not bound and was not read.
- **One stack per entry.** The stacks of several files (train, valid, test) are several raws, each with its own
  label entry; they are not joined along z.
- **The vector is read whole when the label is opened** (32,768 bytes here; refused beyond 2^26 numbers), since
  `classes` is checked against it.
- A file whose chunk index lies at its end costs the whole stream for the first patch. Nothing can be done about
  that from outside the file: the index is where HDF5 put it.
- The snippet reads a gzip stream only. A plain `.h5` is refused with a pointer to the plain HDF5 readers, a
  `.tar.gz` is `hdf5-targz-member-i799`'s.
