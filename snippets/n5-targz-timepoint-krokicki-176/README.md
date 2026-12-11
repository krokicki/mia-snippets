# n5-targz-timepoint-krokicki-176

Reads one N5 dataset whose files (`attributes.json` and the chunk files `<x>/<y>/<z>/…`) are members of a
gzip-compressed tar archive, **at one timepoint**. An `Array` has no time axis, so a `tzyx` dataset is presented
as `zyx` with `params.t` fixed on `t`.

- **URL.** Exactly one: the `.tar.gz` (or `.tgz`) archive itself. The dataset inside it is named by
  `params.dataset`, not in the URL.
- **The archive is staged whole, once.** A tar.gz has no index and cannot be read by range, and the dataset's
  `attributes.json` (dimensions, blockSize, dataType, compression) may lie anywhere in it: in the archive this
  was written for it is the last member, behind all 8100 chunks. Opening an array therefore needs every byte of
  the archive, so the snippet takes it with `io.fetch`: one whole file in the dataset cache, the same file
  `harness fetch` and the prefetch of `harness stage` put there, at no bytes once it is cached. **A job whose
  byte cap is below the archive's size cannot open the array**: `io` refuses the fetch before a byte is asked
  for (`BudgetExceeded: … 24046373448 more bytes would pass the cap`).
- **One pass per process.** The first array opened on an archive inflates it once, front to back (about 90 s
  for the 24 GB archive from local disk), and keeps no pixel: only each regular member's offset and size in the
  inflated stream, the `attributes.json` members, and a copy of the inflater's state every 16 MiB of compressed
  bytes (about 1400 states, some 60 MB, for 24 GB). The index is kept for the process and shared by every array
  on the same URL, so a binding that lists the archive once per timepoint pays one pass.
- **Access.** `chunk`. `read` takes the chunks its region touches. A chunk member is reached by resuming the
  kept state before it (at most 16 MiB of compressed bytes are inflated again) and is decoded on its own; a
  gzip chunk of a dataset whose first axis is `t` is inflated only up to the end of the timepoint asked for. Up
  to 256 MiB of decoded blocks (one timepoint of a chunk each) are kept per array. A 256×256 patch of the
  example costs 1 to 4 chunks, about 0.25 s; a whole 603×1272 plane (15 chunks) about 1 s.
- **Dataset metadata.** From the dataset's `attributes.json`: `dimensions` and `blockSize` (positive integers,
  same length), `dataType` (`uint8`…`uint64`, `int8`…`int64`, `float32`, `float64`) and `compression.type`
  `raw`, `gzip` (also with `useZlib`), `bzip2` or `xz` (N5 1.x `compressionType` is read too). Anything else
  raises, naming what is read.
- **Order of dimensions.** N5 counts its first dimension fastest, so the array in numpy order has `dimensions`
  reversed: `[1272, 603, 125, 450]` is shape `(450, 125, 603, 1272)`. A chunk's member name is its grid
  position in N5 order (`raw/<x>/<y>/<z>/<t>`).
- **Chunks.** Default mode (0) only; chunks are big-endian and the array reports the native byte order. The
  chunk header says how many voxels the chunk holds, and it is read as that: a chunk on the array's edge may be
  cut to the array (the N5 Java library) or written whole (z5py, as in the example). A header that holds more
  than `blockSize` or less than the array needs of that chunk raises. A chunk file the archive does not have was
  never written and reads as zeros.
- **Voxel size.** Always `None`. N5 defines no unit, and a `resolution` attribute is a ratio in pixels (the
  example's `[1, 1, 5, 1]` in N5 order says z is 5 times coarser than y and x, and no more).
- **Tar and gzip.** ustar, GNU (long names) and pax (`path`, `size`) headers; `./` prefixes are ignored when
  names are compared; a gzip file of several gzip members and zero padding behind the last are read. Links are
  not followed: a chunk that is a tar link reads as unwritten.

## Params

None needs another tool to be chosen: opened without them, the snippet raises an error that lists what the
archive offers.

- `dataset` (optional str): the dataset's directory in the archive, e.g. `120828.n5/raw`: the directory whose
  `attributes.json` names `dimensions`. May be left out when the archive holds one dataset. With several, or
  with a name the archive does not have, open raises and lists every dataset with its dimensions and dataType
  (`… holds 2 N5 datasets; set params.dataset to one of: 'vol.n5/a' (dimensions [70, 50, 5, 7], uint16); …`).
- `axes` (optional str): one letter of `t c z y x` per dimension **in numpy order** (the reverse of
  `dimensions`), e.g. `tzyx`. N5 names no axes, so:
  - rank 2 is read as `yx` and rank 3 as `zyx` when it is left out;
  - any other rank needs it, and open raises with the shape to label (`… has rank 4, shape (450, 125, 603,
    1272) in numpy order (N5 dimensions [1272, 603, 125, 450], the first fastest) …: set params.axes …`).

  Which axis is which comes from the record or the data's documentation, and the reason goes in the binding.
  `y` and `x` must be among them; a `c` axis is presented as it is stored.
- `t` (optional int): 0-based index on the time axis.
  - Time axis longer than 1: **required**. Without it open raises, naming the valid range (`… has 450
    timepoints …; set params.t (0..449 …)`), rather than pick a timepoint silently. Out of range raises.
  - Time axis of length 1: may be left out.
  - `axes` without `t`: must be left out.

  A label gets the same `t` as the raw it pairs with. Give the reason for the chosen timepoints in the binding.

## Known limits

- **Every job pays for the whole archive once**, in bytes (unless the dataset cache already holds it) and in
  the pass over it, even to read one chunk at the archive's front. Nothing smaller is possible while the
  dataset's `attributes.json` is not known to lie before the chunks; no param stands in for it, because the
  shape, dtype and compression it gives could not be checked.
- **One timepoint per bound array.** To crop several timepoints, list the archive several times in the binding's
  `raw`, each with its own `t`; they share the pass.
- The index lives in the process's memory; a second harness command makes the pass again (from the staged file).
- A whole chunk member is held in memory to decode it (refused above 1 GiB), and a chunk is inflated from its
  start: with a time axis that is not the first numpy axis, or a compression other than gzip, the whole chunk is
  decoded for one timepoint.
- No `lz4`, `blosc` or `zstd` chunks, no varlength or object mode chunks, no N5 shards, no structured or string
  dataTypes. Group attributes (`n5` version, multiscale `scales`/`downsamplingFactors`, `pixelResolution`) are
  not read: each scale level is a dataset to name.
- A plain `.tar`, a `.tar.bz2` or a zip of N5 files is not read; nor is an N5 directory served over HTTP.

## Example

`examples/figshare-24937092-linajea-drosophila-embryo-tracks.yaml`: the light-sheet recording 120828 of a
Drosophila embryo (linajea), `120828_drosophila_sequence.tar.gz` on Dropbox, 24,046,373,448 bytes, holding
`120828.n5/raw`: dimensions `[1272, 603, 125, 450]`, blockSize `[300, 300, 24, 5]`, `uint16`, gzip, 8100 chunk
files written whole by z5py, `attributes.json` last. Bound at `t` 0, 225 and 449, each `zyx`
(125, 603, 1272) uint16. No labels: the record gives no file URL for the ground-truth tracks.

Tested on that data with `harness smoke` and `harness crop --n 4` under a 100 GB cap (under the 5 GB cap of the
usual smoke the fetch is refused within seconds, see above). The smoke took 6 min 18 s and fetched
25,036,229,192 bytes for the 24,046,373,448-byte archive. Dropbox answers a range request with the whole file
now and then: a first version of this snippet, which read the archive by range through `io.open`, ended there
with `NeedsFetch: server ignored Range (status 200)` after 2 GB. `io.fetch` takes a file by one plain GET when a
range piece is refused, and the 1 GB above the archive's size is presumably the range pieces it had before that
(not looked into further). `crop --n 4` on the cached archive fetched 0 bytes and took 73 s, the
pass included; its crops (one of them across the chunk border at x = 300) show the nuclei of the embryo's
surface. Whole planes and x-z cuts at the three timepoints show one continuous
embryo across the chunk borders, and a chunk decoded apart from the snippet equals the region read through it.
Checked against synthetic archives written by hand from numpy arrays: every timepoint and random regions
(stepped and negative slices, integer indices) against the source; edge chunks cut and whole;
`raw`/`gzip`/zlib/`bzip2`/`xz` chunks; `attributes.json` first and last; GNU and pax archives with long member
names; a gzip file of two members; zero padding behind the stream; an unwritten chunk; ranks 2 to 4, a time axis
that is not first, a channel axis; and each error above, including a truncated archive, a file that is not gzip
or not tar, and a chunk header that does not fit.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
