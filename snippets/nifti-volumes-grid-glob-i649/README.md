# nifti-volumes-grid-glob-i649

Reads a **set of single-file NIfTI-1 volumes of one shape, one independent 3D volume per file** (`.nii.gz` or
`.nii`), and presents the set as one array: the files tiled side by side in y and x into a grid, z kept as each
file's own z. Written for a set of 17,470 gzip patches of 300 x 300 x 300 `uint16` in 30 folders
(SELMA3D 2026, BioStudies S-BIAD3281), which `nifti-http` reads one file at a time.

**This snippet arranges voxels, and adds some the files do not hold.** The files are not z planes of one stack
and their voxel sizes differ between sets, so they are never joined along z; one array per file would be one
binding entry and one header read per file. So the files of an array share one grid, with seams between the
tiles and 0 in the tiles after the last file. See *What the grid means*.

- **URLs.** Three kinds; the files they name are concatenated in binding order, and a file named twice raises.
  - a NIfTI file;
  - `<dir url>/::<glob>`, every matching file of an HTTP directory index, sorted by name (`io.expand`). One
    folder per url; a pattern that matches nothing raises with the folder's file counts by suffix and its
    subfolders, each of which is bound with its own url;
  - with `params.glob`: a **text file list**. Every url is then a list that names one file a line, in its first
    tab-separated cell, as a path below the list's own folder (a BioStudies file list,
    `<study>/Files/<name>.tsv`), and `glob` chooses among those paths, sorted by path. One fetch per list
    whatever the number of folders, with the list's validators in the provenance, and no directory index is
    read. Rows that name the same path count once.
- **Files.** Single-file NIfTI-1 (`n+1`), parsed by the snippet with numpy and the standard library (nibabel is
  not on the allowlist): `sizeof_hdr` for the byte order, `dim`, `datatype`, `bitpix`, `pixdim`, `vox_offset`,
  `scl_slope`, `scl_inter`, `xyzt_units`. uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32 and
  float64, either byte order, returned in native order. Whether a file is gzip is decided by its first bytes,
  not its name. Every file of one array has the first file's shape, returned dtype and voxel size; one that
  differs raises when a read reaches it, naming the file and both layouts.
- **Layout.** NIfTI stores x fastest, so a file is a C-order `(z, y, x)` block of shape
  `(dim[3], dim[2], dim[1])` = `(nz, ny, nx)`, in the file's own voxel order (nibabel shows the transpose;
  qform/sform are not applied). With N files and `columns` tiles a row, file k is the tile at row
  `k // columns`, column `k % columns`: its voxel `[z, y, x]` is the array's
  `[z, row * ny + y, column * nx + x]`. There are `ceil(N / columns)` rows; the tiles of the last row after file
  N - 1 are 0 on every plane.
- **Axes.** `zyx` `(nz, rows * ny, columns * nx)`; `yx` for files with `dim[0] = 2`. One file gives the file
  itself, `(nz, ny, nx)`.
- **Values.** As `nifti-http`: a header scaling (`scl_slope` finite, not 0, not the identity 1, 0) gives
  `stored * scl_slope + scl_inter` as float32 (float64 for stored types wider than 16 bits or float64), each
  file with its own slope; without one the stored numbers and dtype. `stored_values: true` turns scaling off.
- **Voxel size.** `pixdim[1..3]` times the unit in `xyzt_units` (m, mm, µm), in nm, from the first file; `None`
  when the header leaves the unit unset (code 0), which is the case for the example dataset, or a pixdim is not
  positive. It holds inside a tile.
- **Access.** `chunk` for a grid: a read costs the files under its box, and nothing else is fetched. A gzip
  stream cannot be read by range, so the first read that touches a gzip tile stages that file whole with
  `io.fetch` (kept in the dataset cache) and inflates it as a stream up to the planes asked for; the planes it
  inflates stay in memory (up to 32 MiB per file, the 8 files read last stay open), so further boxes on them
  cost nothing, and an earlier plane inflates again from the start of the file. A plain `.nii` is read by row
  range (rows `y0..y1` of each plane, one range). A lone gzip file is `file`. `open_array` reads the lists or
  indexes and the first file's header (its first 1 MiB block) only.
- **Retries.** A step that fails in transit is tried again by the snippet, on top of `io`'s own tries of each
  request. See *Retries*.

## What the grid means

- z is real: plane z of the array is plane z of every file, and a z run of a tile is the file's own. y and x
  are real inside a tile only. Which tile a file got is the order of the urls and names (names sort as strings:
  `patchvolume_1000` before `patchvolume_999`); neighbours in the grid are not neighbours in the specimen, and
  there is a seam at every multiple of ny and nx.
- **The harness draws crops anywhere on a plane, not on the tile grid.** With 300 x 300 tiles, a 256 x 256 crop
  lies inside one tile only when it starts in the first 45 rows and columns of it: about 2% of uniformly drawn
  crops; the others show parts of two or four unrelated patches of one z plane with a seam between them, and
  cost as many files (about 30 MB each here). Coarser pyramid levels of a stage span more tiles still. This is
  the price of one array per set; a use that must not see seams binds files one per array (below) or needs
  crops placed on the tile grid, which is the harness's decision, not a reader's.
- The fill is not data. It is at most `columns - 1` tiles at the end of the last row, and its 0 cannot be told
  from a real 0 by value; its place follows from N and `columns`.
- One array is one set: a stain, a folder, a sample. Tiles are not labelled, so sets that differ (in voxel size,
  in what they show) are separate arrays.
- **Separate volumes.** An array bound to one file url is that file alone, `zyx (nz, ny, nx)`, with no seam and
  no fill, read as `nifti-http` reads it. A binding that lists some files as one raw each gets seamless crops
  of those files; every such array costs one header read at open.

## Retries

A crop of this grid costs up to four files, each staged whole in 8 MiB pieces, so a crop job of 8 crops makes
some 150 requests to one host, and one request that fails for good ends the job. `io` tries each request four
times, 1, 4 and 16 s apart. `ftp.ebi.ac.uk`, reached through the job's proxy, fails for longer than those 21 s
at times: of two runs of one crop job here (8 crops, one seed), the first ended on `ProxyError: 502 Bad Gateway`
after 4 crops and 444,354,923 bytes, the second made all 8 (951,417,358 bytes). The first crop round of this
snippet's pull request ended the same way after 1 crop and 138,549,948 bytes, which is the lists, the seven
first blocks and the four files of one crop; its error was not shown, so that it was a 502 is a guess.

So every step of this snippet that makes requests is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8 tries
and 190 s of waiting in all, when it fails **in transit**: one of the client's transport errors (a timeout, a
connection refused, dropped or cut inside a body, the `ProxyError` of a proxy that answers 502), an HTTP 5xx,
429 or 408, or a body of the wrong length. The steps are: a file list; a directory index; the first file's
header at open; and, in a read, one tile (its staging or open, the check of its header, its voxels). A step is
repeated whole: a staging that failed keeps nothing, so the pieces of the file that had arrived are fetched
again and count against the byte cap twice (at most one file's size per failed try). Anything else is
raised at once: a 404 or 403, the byte cap, a host that is not allowed, and every `ValueError` of this snippet
(a file of another shape, a damaged gzip stream). A step that still fails raises `TransitFailure` with the
url, the last error and the seconds spent.

## Choosing params

No tool but this snippet and `harness list` is needed.

- **Which url form.** If the publisher ships a file list (BioStudies: `<study>/Files/*.tsv`, shown by
  `harness list <study>/Files/`), bind the list and set `glob`: the set is then what the list says, the same
  in every job. A directory index is read anew by every job, and on the host of the example dataset
  (`ftp.ebi.ac.uk`) it was seen to change between requests (see *Known limits*), which moves every tile after
  a missing name.
- `glob` (file lists only): start with `'*.nii.gz'`. A pattern that matches nothing raises with every folder
  the list names and its file counts by suffix, e.g. `.../cell_nucleus/sample1/ (800 .nii.gz; the first: ...)`;
  narrow the pattern to one set (`'*/cell_nucleus/sample1/*.nii.gz'`) when the list mixes sets. A list bound
  without `glob` raises `not a NIfTI-1 file ...: it is text that starts '...'. If it is a file list, set
  params.glob`.
- `columns`: leave it out unless a fixed width is wanted. The default is the smallest square that holds the
  files, `ceil(sqrt(N))` (50 for 2,500 files, 74 for 5,400 with 2 tiles of fill). `columns` of N or more gives
  one row and no fill. Smoke's `shapes` shows the result: `rows * ny` by `columns * nx`.
- `stored_values`: only with a reason (integer labels whose header scaling is known to be wrong, or a set where
  some files carry a scaling and others do not, which raises naming this param).
- Whether the files are what one array assumes is checked by the snippet: the first file at open, the others
  at read, with an error that names the file and both layouts.

## Known limits

- The grid, above: positions across tiles mean nothing, most crops of tiles near the crop size cross a seam,
  and up to `columns - 1` tiles are fill.
- **Directory indexes of `ftp.ebi.ac.uk` are not stable.** While this snippet was tested (2026-12-15) the index
  page of one folder (`.../c-Fos_brain_cells/sample8_selected/`) listed 300 files, and later the same hour 298,
  as a complete page, four times in a row; another (`.../cell_nucleus/sample4/`) listed 0 and minutes later
  400; the file lists say 300 and 400. A `<dir url>/::<glob>` url takes what the index says, so on such a host
  the number of tiles and the place of every tile after a missing name can differ between jobs. The example
  binding therefore uses the file lists. On hosts with a stable index the glob urls were tested on synthetic
  files only.
- Files are checked against the first when they are read, not at open, so a set that mixes shapes fails at the
  first read that touches the odd file. A file a list names that the host does not have fails the same way.
- A host that stays away makes a read wait up to 190 s a tile before it fails (*Retries*); a job's time limit
  is not known to the snippet.
- A gzip tile is fetched whole even for one plane (about 30 MB a file here), and planes read in descending z
  order beyond what is kept in memory restart the stream (CPU, not bytes).
- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs and ANALYZE are refused, and so are time or vector
  dimensions larger than 1, RGB, complex, binary and float128 data.
- Orientation is not normalised and the affine is not reported; only `pixdim` reaches `voxel_size_nm`, and only
  when the header states its unit (there is no `pixdim_unit` param as in `nifti-http`).
- No labels were tested. A label set of the same file names reads as an array with the same layout when it is
  bound with the same list and a glob that matches the same number of files in the same order; nothing else
  pairs tile k of one array with tile k of another.
- File names are not exposed; tile k is the k-th url of the expanded, sorted list.
- Tested on synthetic files only: plain `.nii` (access `chunk`), big-endian files, 2D files, scaling, voxel
  size, mixed gzip and plain files, directory-index globs, and the retries (a local server answering 503 or
  cutting bodies for longer than `io` asks, and an `io` raising the client's errors). Zip members are untested. File lists in JSON are
  not read.

## Example

`examples/s-biad3281-selma3d-2026-isolated-patches-unannotated.yaml`: the seven BioStudies file lists of
S-BIAD3281, one array per structure, 17,470 files in all. TH_neurons: 2,500 files, `zyx (300, 15000, 15000)`,
50 x 50 tiles, no fill, `uint16`, voxel size `None`. On it, a 256 x 256 box of plane 150 over the corner of
four tiles, a 32-plane box over the same corner, a whole plane of two tiles read after a later one, and one
whole tile were compared with the same files inflated whole and cut with numpy: equal. Tile 0 is the record's
sample (`patchvolume_10016.nii.gz`): 0 to 11025, mean 106.8, median 41, p99 482, as the record says.
`harness smoke` is ok at 38,947,089 bytes (the seven lists, seven first blocks and one tile). `harness crop
--n 8` with the retries made 8 of 8 crops, none rejected, 963,679,886 bytes (30 files) in 15 minutes on a slow
host; a HEAD sent to the host beside that run got the proxy's 502 once in four. Whether a retry of the snippet
was used in that run is not recorded. The
example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
