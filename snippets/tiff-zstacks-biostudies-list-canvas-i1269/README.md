# tiff-zstacks-biostudies-list-canvas-i1269

Reads a set of **independent grey z stacks**, one multi-page TIFF per stack (pages = z, never joined across
files), as one `zyx` array, where each stack lies in a folder of its own somewhere below a deposit's file folder
(`experimentA/<ID>/<ID>_8bit_lynEGFP.tif`). The files are named by the deposit's **BioStudies JSON file lists**
and chosen by a glob over their paths, so no directory index is read: a `<dir>/::<glob>` url reaches one folder
level only, and a deposit's index pages are not all served. A stack and the file beside it (its segmentation)
are paired by the list, and the stacks may differ in depth, height and width.

**This snippet adds voxels the files do not hold.** An array has one shape, so the stacks follow each other along
z, each with its own planes, on a canvas as high and as wide as the largest of them: a stack's voxels unchanged at
the canvas origin, 0 beyond its height and width. See *What the layout means*.

- **URLs.** One or more file lists: JSON arrays of `{"path": ..., "size": ..., "type": "file"}` (other keys are
  ignored, entries of another `type` are skipped). A path is taken below `root`: by default the list's url up to
  and including its last `/Files/`. Several lists are read as one. A url that is not such a list is refused from
  its first bytes.
- **`glob`** chooses the files: an fnmatch pattern over the whole path as the list writes it (`*` also crosses
  `/`), or a list of patterns of which a file matches any. **`drop`** (a pattern or a list) leaves out files the
  glob keeps.
- **Order.** The stacks are the kept files in the order of their paths **as text**.
- **`partner: [ending, partner's ending]`** keeps, of those files, the ones whose path has the first ending and
  beside which the lists name the same path with the second ending in its place: `['.tif', '_seg.tif']` keeps
  `<ID>_8bit_lynEGFP.tif` where `<ID>_8bit_lynEGFP_seg.tif` is listed. A file without a partner is left out.
  **`take: partner`** makes the array of the partners instead. A raw and its label bound with the same `glob`,
  `drop` and `partner`, the label with `take: partner`, therefore hold the same stacks in the same order by
  construction, whatever else the folders hold and however the names would sort by themselves.
- **`shapes: [[depth, height, width], ...]`**, one entry per stack in that order. File k is the z planes from
  `start = shapes[0][0] + ... + shapes[k-1][0]`, `shapes[k][0]` of them; its voxel (p, y, x) is array voxel
  (`start + p`, y, x). The array is (sum of the depths, largest height, largest width); no plane is fill only.
  - **A file that is not its entry raises** when it is read (the first file at open), naming the file, its shape
    and the entry. A list of another length than the files raises at open.
  - **Several files without `shapes` raise** an error that gives the list: `96 files (...) and params.shapes is
    missing. By their headers ... the files are [109, 788, 1584] to [176, 816, 1636] (depth, height, width),
    dtype uint8, voxel size nm {...}. 72 of the files count their planes as time points ... zyx [13388, 816,
    1636]. Give this array, and the array of its partners ..., shapes: [[156, 816, 1636], [134, 816, 1636], ...]`. It reads the
    first 1 MiB block of every file (several at once), so `shapes` is chosen by running smoke once without it.
  - **One file needs no `shapes`**: the array is that file at its own shape, without fill.
- **One voxel size and one dtype per array.** The first file decides both; a file of another raises when it is
  read. The measuring error says which voxel sizes the files state and which folders hold each (`{'z': 224.5,
  'y': 99.2, 'x': 99.2} nm in 96 files of '20200220-ftp/experimentA/' (24), ...; {...} in 20 files of
  '20200220-ftp/experimentB/' (20)`): each goes into an array of its own, by a glob over its folders.
- **`frames: z`.** An ImageJ stack saved without its z dimension set has a description with `frames=N` and no
  `slices` (tifffile reads it as `TYX`). Such a file raises an error that states what its header says (the count,
  the voxel size, whether it has a z spacing) and names this param; with `frames: z` its planes are read as z.
  It is for a record that says the files are 3D stacks and not a time series. Files that count slices need
  nothing, and one param serves a set that mixes both. A file with slices and frames, or with channels, always
  raises: this snippet reads no time series and no hyperstack.
- **A file its host does not hold.** The list's `size` is checked against the file when it is opened. A
  difference (an empty folder or an index page at the url, a replaced file) raises an error that names the file
  and the `drop` pattern that leaves it out; measuring names all such files at once.
- **Files.** One grey stack per file.
  - An **ImageJ stack** (classic TIFF, either byte order, uncompressed, 8/16/32-bit integers or floats, a
    description with `images=N` planes along one dimension and no channels) is read as ImageJ reads its own
    files: from the first IFD, with the planes one after another from the first strip offset. Only the rows asked
    for are read.
  - **Any other TIFF** is opened with tifffile: one series of single-sample pages, axes `YX` (depth 1), `ZYX`,
    pages the file gives no axis (`QYX`, `IYX`), or `TYX` with `frames: z`; any compression tifffile decodes. A
    plane is then decoded whole.
  - Values are the stored ones, in native byte order.
- **Axes.** `zyx`, always.
- **Voxel size.** From an ImageJ header that names a unit of length: y and x are `unit / YResolution` and
  `unit / XResolution`, z is `spacing` when the description has it (else no z); a file without a unit gives `None`.
- **Access.** `chunk` for ImageJ stacks read by range (a box costs the 1 MiB blocks its rows lie in), `plane` for
  files decoded through tifffile, `file` where the host serves no ranges and files are staged whole. `open_array`
  reads the lists and the first block of the first file. The file last read stays open.
- **Transit failures** (timeouts, cut connections, a proxy's 502, 5xx, 429) are tried again, 8 times over about
  three minutes, for the lists, the opening of a file and each plane read.

## What the layout means

- **z is not depth across files.** Within a file's planes, neighbours in z are neighbours in the sample; the last
  plane of a file and the first of the next belong to different samples. A reader of the array as a volume must
  cut it at the running sums of the depths in `shapes`. A plane crop lies on one plane and never mixes files; a
  crop with a size along z can.
- **The fill is not data.** The 0 beyond a file's height and width is black the image does not hold; in a label
  it reads as background. Which part of a plane is the file is rows `0..shapes[k][1]-1` and columns
  `0..shapes[k][2]-1`.
- **Pairing is by the list and by `shapes`.** The same `glob`, `drop` and `partner` give a raw and its label the
  same stacks; the same `shapes` put them at the same planes, rows and columns, and each array checks every
  file it reads against its entry.
- To have no fill at all, bind one file per array (a glob that keeps one file, no `shapes`).

## Choosing params

None needs `harness describe`; each is read from the snippet's own errors and the record.

1. Bind the list with no params: the error says what it holds, e.g. `491 files ... Names (<folder> where a name
   starts with its folder's): '<folder>_8bit_lynEGFP.tif' (165), '<folder>_8bit_lynEGFP_seg.tif' (145), ...
   Folders: '20200220-ftp/experimentA/' (48), ...`. Write `glob` from the names and folders, and `partner` from
   the record's pairing rule (which file segments which).
2. Run smoke without `shapes`. The error names files the host does not hold (`drop`), then gives the shapes,
   the voxel sizes with their folders (one array each: narrow the glob and measure again) and how many files
   count frames (`frames: z` when the record says 3D).
3. Copy `shapes` into the raw and, with `take: partner`, into its label. If the partners' shapes differ, the
   label's own open or read says so, and it is measured the same way.

## Known limits

- The fill and the stacking along z, above.
- Measuring costs 1 MiB per file (the harness's block size), once, when the binding is written: 96 files took
  90 s from `ftp.ebi.ac.uk`. An open with `shapes` reads the lists and one file's first block.
- `shapes` is long: three numbers per file, in every array that takes it.
- A wrong entry, a file of another voxel size or dtype, a frames header without `frames: z` and a file the host
  does not hold are noticed when that file is read, unless it is the first (or the files are measured).
- A list without `size` gives no check that the host holds the file as listed.
- The partner rule replaces one ending by another in the same folder. Partners elsewhere are not found.
- Grey stacks only: no channels, time series, colour, pyramid levels or OME multi-file sets; no zip members.
- A file read through tifffile is opened with all its first IFD's tags and its page chain, and its planes are
  decoded whole.

## Example

`examples/idr0079-zebrafish-lateral-line-cell-segmentation.yaml`: BioStudies S-BIAD599 (IDR0079) on
`ftp.ebi.ac.uk`, 584 big-endian uncompressed ImageJ stacks (membrane uint8, segmentation uint16, a second label
uint8) of 196 samples, each in `20200220-ftp/experiment[A-K]/<ID>/`, named by two file lists (experiments A-J
and K). The binding reads 582 of them as 9 raws and 4 labels: the membranes that have a segmentation and their
segmentations as four pairs, one per voxel size the headers state (A, C, F, I, J; D, E, G, H; B; K), the second
labels the same way, and experiment B's membranes before unmixing. 528 files have the frames header. One listed
membrane file (`experimentC/2BDB74A7D6/2BDB74A7D6_8bit_lynEGFP.tif`) is an empty folder on the host, so that
sample is dropped from raw 0 and label 0: 195 pairs.

Tested on the data:

- `shapes` are the lists the snippet's error gave for each of the 13 arrays (the first block of 582 files); the
  list of each raw and of its partners is equal in all four pairs. The first try over all membranes of list 1
  named the file the host does not hold. A separate survey of the first 4 kB of all 584 files with curl gave the
  same shapes, voxel sizes and header kinds.
- `experimentA/22DF2AE1A0`: the membrane (slices header) and then its `_seg.tif` (frames header, tifffile `TYX`)
  were downloaded whole and decoded with tifffile; raw 0 and label 0 hold exactly those voxels at the stack's
  planes (z 696..804): a whole plane, two 256 x 256 boxes on the first and last plane, and a stepped z range.
  The planes before and after belong to the neighbouring stacks, and rows 788.. of a 788-row stack are 0 in both.
- `experimentE/02ED8CA0B9` (frames header in raw and label): plane 70 of the membrane and of the segmentation,
  fetched by byte range with curl, equal raw 1 and label 1 at z 1560.
- `harness smoke` on the example binding passes (9 raws, 4 labels, no warnings, 14.3 MB fetched); `harness crop
  --n 4` made 4 crops (30 MB fetched, access `chunk`).
- The other layouts, the errors, region reads, both byte orders, the files tifffile reads, a host without ranges
  and the retries were exercised on synthetic files over the harness's range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
