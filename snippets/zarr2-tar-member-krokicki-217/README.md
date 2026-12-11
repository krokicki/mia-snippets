# zarr2-tar-member-krokicki-217

Reads one Zarr v2 array that is a directory inside a plain, uncompressed tar at an HTTP(S) URL: a tar of Zarr
stores in which `.zarray`, `.zattrs` and every chunk are members of their own (`data.tar` holding
`data/epi/volume_1.zarr/raw/.zarray`, `data/epi/volume_1.zarr/raw/3.2.5`, ...). The array part is
`zarr2-http-krokicki-37`'s (same metadata, decoding, voxel size and `grid`); what is new is finding the members.

- **URL and array.** Exactly one URL, the tar's own, and `params.array`, the array's directory in the tar. The
  array is not written `<tar>::<path>`: the harness reads `::` as a zip member (`harness fetch` and a crop's
  provenance split the URL there), so such a URL is refused with a message that says so.
- **Finding a member.** A tar has no index; a member is found by reading the member headers from the tar's first
  byte, each saying how far the next one is. The snippet walks them with the standard library's `tarfile` (ustar,
  GNU and pax headers, long names included) through `io.open`, and keeps what it passes as
  `{name: (offset, length)}`.
  - **Once, and shared.** There is one walk per tar and process. Every array opened from the tar, a `grid`
    array included, uses the same index, so a binding with many arrays of one tar walks it once.
  - **Only as far as needed.** The walk stops at the member it was asked for and goes on from there for the
    next. An array costs the tar's bytes up to its last member that is read, not the tar: the example's pair lies
    in the first 236 MB of 3,896 MB.
  - **What a header costs.** `io` reads in 1 MiB blocks, and the members of such a tar are small (median 35 kB
    here), so nearly every block holds a header: walking a stretch of the tar costs about that stretch. The walk
    asks for windows that double from 1 MiB to 32 MiB (four 8 MiB range requests side by side); a member longer
    than the window is stepped over unread. The chunks read later come from the same blocks at no further cost.
  - **Absence is known at the end.** That a member is not in the tar (an unwritten chunk, an array without
    `.zattrs`, a wrong `array`) is known only when the walk has reached the tar's end, so the first such
    question costs the rest of the tar, once.
  - **Left out.** Members whose file name starts with `._` (the AppleDouble files macOS tar writes beside each
    file, 163 bytes each here) are not members of the store. Directories, links and sparse members are not
    indexed.
- **Metadata.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the
  array reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `blosc`
  (any inner codec, lz4 here), `zstd`, `zlib` or `gzip`. `dimension_separator` `.` (the default) and `/` are
  both read. Anything else raises at open, naming what was found.
- **Access.** Always `chunk`. `open_array` reads headers, `.zarray` and `.zattrs` (and the grid array's two),
  and no chunk. `read` reads the chunk members its region intersects, each whole at its offset in the tar, and
  decodes them; a chunk cannot be decoded in part. Decoded chunks are kept, most recently used first, up to
  1 GiB over all the arrays a process has open.
- **Missing chunks.** A chunk that has no member reads as `fill_value` (`null` reads as 0), as in Zarr.
- **Axes.** By rank, in storage order: 2 → `yx`, 3 → `zyx`, 4 → `czyx`. Other ranks or orders need `params.axes`.
- **Voxel size and offset.** `.zattrs` `voxel_size` (funlib.persistence; `resolution` as daisy wrote it is read
  too, and a file whose two disagree is treated as saying nothing) and `offset` are lists of numbers in world
  units. One number per dimension is taken as it stands; a shorter list holds the spatial dimensions only: those
  `axis_names` does not mark as channels with a trailing `^` (`["c^", "z", "y", "x"]`) when the list has that
  many numbers, otherwise the last dimensions. The voxel size is those numbers on z, y and x, read as nanometres;
  `None` when a spatial axis has no number, a number is not positive, or `.zattrs` `units` names a unit other
  than nm. No other convention (OME-NGFF `multiscales`) is read.
- **A tar that is whole in the cache** (`harness fetch`, or a server that states no length) is walked and read
  in place, with no request.

## Params

None of them needs anything but the binding and this snippet's own errors to be chosen.

- `array` (needed): the array's directory inside the tar, as its members are named, e.g.
  `data/epi/volume_1.zarr/raw`. A leading `./`, slashes around it and a trailing `/.zarray` are ignored; `.` is
  the tar's root. It must hold a `.zarray`: a group (`data/epi/volume_1.zarr`) is not an array. When it is
  missing or names no array, open raises and lists **every Zarr v2 array of the tar with its dtype and shape**
  (`data/epi/volume_1.zarr/raw (uint8 320x960x1000), ...`), which is what there is to choose from. That listing
  reads the tar to its end (here 3.8 GB fetched, about 7 minutes); a right `array` does not.
- `grid` (optional): the directory of another Zarr v2 array **in the same tar**, written as `array` is; normally
  the raw a label pairs with. The two arrays may differ in rank and in channels; they must have the same spatial
  axes. The opened array then has the **grid array's size on z, y and x** and its own size on `c`, if it has
  one. Its voxel 0 sits at index `(offset − grid offset) / voxel size` per spatial axis, from both arrays'
  `.zattrs`; inside its own extent it returns its stored voxels, everywhere else its `fill_value`, and a part
  that sticks out of the grid is not reachable. Both arrays need an offset and a voxel size for every spatial
  axis, the voxel sizes must be equal, the shift a whole number of voxels, and the array must touch the grid;
  otherwise open raises, quoting each array's shape and the `.zattrs` it has (`axis_names`, `voxel_size`,
  `resolution`, `offset`, `units`). A read wholly outside the array's extent reads no chunk. Use it for a label
  that is one annotated section or an offset crop of its raw, and also for a label that already has the raw's
  shape, so that the offsets are checked instead of assumed. Give the reason in the binding.
- `axes` (optional): one `czyx` letter per array dimension, in storage order, when the default by rank is wrong.
  An array of another rank, or a value that does not fit, raises with the array's shape, its `axis_names` and
  the default. Give the reason in the binding.
- `grid_axes` (optional): the same for the array `grid` names; normally the `axes` that array is bound with as a
  raw. Give the reason in the binding.

## Known limits

- **A job pays for the tar up to its furthest array.** The index lives in the process and `io`'s blocks in the
  job, so each job walks again. The last store of this tar costs 3.8 GB of its 3.9 (about 7 minutes at the
  12 MB/s Zenodo gave over four connections); a job whose byte cap is below the tar's size cannot reach it. A snippet cannot
  keep an index between jobs; a tar fetched whole into the dataset cache is the way to pay once.
- **A name written twice is its first entry.** tar extraction would keep the last, but looking for a later entry
  of every name would take every read to the tar's end. A tar written in one pass has no name twice, and this one has none.
- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers one section
  or one block of its raw returns `fill_value` (0) on the rest of the raw grid, and a harness crop drawn there
  gets an empty label although the structure may be present in the raw. Restricting crops to the annotated part
  is the harness's or the plan's job, not this reader's.
- **Only the tar is in the binding's `urls`**, so provenance names the tar (its size and Last-Modified; Zenodo
  sends no ETag), and the array through the binding's params.
- A plain tar only: a `tar.gz`, a zip, or a tar inside another archive raises, quoting the file's first bytes.
  A tar that is cut off or holds an unreadable header raises with the byte the walk stopped at.
- Zarr v2 only: no `zarr.json` (v3), no shards, no groups or consolidated metadata, no filters, no structured,
  string or object dtypes, no `lz4`/`bz2`/`lzma` compressors (blosc with lz4 inside is read).
- No pyramid: one array is one resolution level.

## Example

`examples/zenodo-21223591-bootstrapper-sparse-2d-to-3d.yaml`: the Bootstrapper datasets on Zenodo, one file
`data.tar` (3,896,176,640 bytes; 9,686 store members, 5,223 `._` files and no name twice). It binds the
tar's first store, `data/epi/volume_1.zarr`: `raw` (uint8 320 × 960 × 1000, chunks 40 × 120 × 250) with `labels`
(uint64, same shape, chunks 20 × 120 × 125), both blosc-lz4 with `.` keys, `.zattrs` `axis_names [z, y, x]`,
`units nm`, `voxel_size [235, 75, 75]`, `offset [0, 0, 0]`.

The tar holds 58 arrays in 17 stores, in this order (where each store's members end, in MB of the tar: what an
array of it costs a job at most): epi/volume_1 236, epi/volume_2 321, cremi_clefts 386, harris15/volume_1 633,
harris15/volume_2 718, cremi_c 748 and 779, prism 3,320, fib 3,485 and 3,654, fluo 3,681, cremi_a 3,711 and
3,741, cremi_b 3,770 and 3,800, mitoem 3,887, liconn 3,896. Each `volume_1.zarr` has `raw`, `labels` and
`sparse_labels`, most a `sparse_labels_mask`; a `volume_2.zarr` has `raw` and `labels`. Several labels are
offset crops of their raw and need `grid`: harris15/volume_1 `labels` 101 × 901 × 928 in a raw of
194 × 2007 × 1886, prism `labels` 200 × 500 × 500 in a `czyx` raw of 18 × 300 × 650 × 650, and the one-section
`sparse_labels` (epi 1 × 960 × 946 at offset `[57810, 0, 1425]` nm, which is z plane 246 and columns 19–964 of
its raw).

Tested on that data:

- `harness smoke` on the example: ok, raw and labels `zyx` 320 × 960 × 1000, 267 MB fetched, about a minute;
  `harness crop --n 4` (234 MB), `harness verify` and `harness preview`: four crops whose only verify finding is
  the licence the test record lacks, and label outlines that follow the cell walls of the raw.
- One chunk of `raw` and one of `labels` (7.3.2) decoded with numcodecs' Blosc from the member's bytes equal
  what `read` returns for that box, strided and reversed selections included.
- `sparse_labels` with `grid` = the raw reads as 320 × 960 × 1000 with its own 673 ids on plane 246, columns
  19–964, and 0 elsewhere; on its annotated pixels the ids equal those of `labels`, and no id lies outside
  `sparse_labels_mask`.
- A binding of four raws (epi, harris15, prism, cremi_a) and five labels with `grid` (harris15 `labels` and
  `sparse_labels`, prism `labels`, epi and cremi_a `sparse_labels`) smokes ok: every label takes its raw's zyx
  shape.
- Open without `array`: the error lists the 58 arrays, after a walk to the tar's end (3.78 GB fetched from an
  empty cache, about 7 minutes).

`.` keys, `/` keys (the sparse arrays), blosc-lz4, uint8 and uint64, `._` members and three-number attributes on
a `czyx` array are met on this data. `zstd`, `zlib`, `gzip` and uncompressed chunks, `F` order, big-endian
dtypes, unwritten chunks, ustar / GNU / pax tars and `./` names, a member longer than the window, a name written
twice, a cut-off and a damaged tar, a tar whole in the cache, and every error above were checked against arrays
written by zarr-python, tarred and served by the harness's range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
