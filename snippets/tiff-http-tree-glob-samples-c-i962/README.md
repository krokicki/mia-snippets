# tiff-http-tree-glob-samples-c-i962

Single-page TIFFs of one height, width, dtype and number of samples that lie in folders below one HTTP folder,
one file per z plane, with the samples of a colour file kept as a `c` axis: `zcyx`, values unchanged. Files
without samples give `zyx`.

Written for `s-biad1538-cellbindb-cell-segmentation` (issue #962): the 305 H&E patches of CellBinDB on the
BioImage Archive, `Files/CellBinDB/HE/<patch>/<patch>-img.tif`, one folder per patch, each a 512x512 RGB `uint8`
image in one uncompressed strip, beside the deposit's file lists `Files/CellBinDB_Archive.tsv` and `.json`. Two
snippets came close and neither reads them as one colour array:

- `tiff-http-tree-glob-i514` reaches the files through the list and a path glob, and has no `c` axis: it returns
  one sample of an RGB file and drops the other two.
- `tiff-biostudies-filelist-size-i591` keeps the samples as `c`, and holds the files of one byte size per array.
  The 305 files are of two sizes, 786,831 B (295 files) and 786,780 B (10 files), and of one pixel layout: of
  the one file of each size looked at, the smaller has no resolution tags (strip offset 348 against 399). Split
  by size, the raw would be two arrays, and no glob splits the label files the same way.

This snippet takes the urls and the glob of i514, orders the files as i514 does, and keeps the samples.

## What it reads

- **url**: where the names of the files come from, one of two kinds (several urls are concatenated in binding
  order):
  - **a folder**, a url ending in `/`: its HTTP directory index (`io.list`), walked one folder level per `/` of
    `glob`. `*/*-img.tif` lists the folder and then every subfolder; `HH79*/*-img.tif` only the subfolders of
    that name. Each folder listed costs the host a HEAD and a GET. A folder on the way whose index names nothing
    raises.
  - **a file list**, any other url, fetched whole and once whatever the number of folders. It names the files
    by their paths below the folder the list lies in, and is one of
    - a text file (UTF-8), one file per line, the path in the first tab-separated cell. A first line whose
      first cell is `Files` is taken as the header of a BioStudies file list (`Files<TAB>Type<TAB>...`);
    - a BioStudies JSON file list: an array of `{"path": ..., "type": "file", ...}` objects (told by the `[` it
      starts with). Entries of another `type` (directories) are skipped.

    Empty lines are skipped, a path named twice is one file, and a path that does not lie below the folder
    (`..`, an empty segment, a scheme, a backslash) raises. The files are taken on the list's word: one that the
    list names and the folder does not hold fails when its plane is read (404).
  - A glob url (`<dir url>/::*/*.tif`) raises, naming the two kinds: the harness expands glob urls itself, over
    one folder, and would find no file below a second folder level.
- **the files**: single-page TIFFs whose page tifffile reads as `YX` (grey), `YXS` (samples stored with each
  pixel) or `SYX` (samples stored as planes). More pages raise and name the file.
- **the array**: `zcyx`, `(files, samples, height, width)`, for files with samples, and `zyx` for grey files, in
  the files' dtype (native byte order). Every stored sample is a channel, in file order: an RGB file gives `c`
  0 red, 1 green, 2 blue, and an RGBA file a fourth channel with its alpha. Height, width, dtype and samples are
  the first file's; a file that differs raises when its plane is read, naming the file and the first one. The
  files' sizes in bytes are not compared: files of one shape with other metadata or another compression are one
  array.
- **the order of the planes**: plane z is file z in the order of the paths, compared name by name: folder names
  first, then the file name (plain string order, so `x10` comes before `x2`). This is the order of
  `tiff-http-tree-glob-i514`, so a label array which that snippet (or this one) reads from the same list or
  folder, with one file per folder under each glob, has plane k where the raw has it.
- `access` is `plane`; `voxel_size_nm` is None (a TIFF's resolution tags give a print size; the files this was
  written on have no ImageJ unit and either resolution 1 with no unit or no resolution tags).

`open_array` reads the listing and the header of the first file (fetched whole, so that a job without the host
can open the array from the dataset cache). `read` fetches the file of each plane it is asked for, whole, and
reads the rows asked for: of an uncompressed strip their own bytes, of a compressed strip (LZW, deflate, with or
without a predictor) the strips that hold them. A page that is tiled, has JPEG strips or keeps its samples as
separate planes is decoded whole. The rows last read are kept, so the channels of a plane, which the harness
asks for one by one, cost one read.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder or the list offers.

- `glob` (needed): fnmatch pattern over the paths below the folder, one segment per folder level. `*`, `?` and
  `[...]` stay inside one name, unlike a glob url's, so the pattern's number of `/` says how deep the files lie
  and which folders are listed. Names of an index are matched as the index gives them (percent-encoded); paths
  of a file list as the list writes them. Bound without it, open fails and says what there is. For a file list:
  `the list names 2532 files in 844 folders: CellBinDB/DAPI/ holds 203 folders with 609 files, CellBinDB/HE/
  holds 305 folders with 915 files, CellBinDB/mIF/ holds 60 folders with 180 files, CellBinDB/ssDNA/ holds 276
  folders with 828 files; the first folder, CellBinDB/DAPI/Y96476T7-x16940_y8120_w256_h256/, holds 3 files:
  Y96476T7-x16940_y8120_w256_h256-img.tif, ...-instancemask.tif, ...-mask.tif` (the folders that hold folders
  of files, six of them at most, and the first folder's names). For a folder: `the folder holds 305 folders
  (...) and 0 files (); HH79.../ holds 0 folders () and 3 files (...)`, following the first folder of each level
  down to one with files. A glob that matches nothing gets the same.
- `count` (optional): the number of planes the array must have. Smoke's `shapes` gives it, and so does the error
  of a wrong count, with the first and the last file. Set it so that a list that changes fails at open instead
  of shifting z against the labels.

There is no param for the samples: all of them are returned. A binding that wants one sample of a colour file
as a grey plane uses `tiff-http-tree-glob-i514` and its `sample`.

## Known limits

- **A file list is trusted.** The snippet does not ask the host whether each file the list names exists;
  `count` pins what the list says, not what the folders hold.
- **Pairing is by order.** Nothing checks that plane k of a label array is the patch of plane k here. It holds
  where the raw and the label globs each match one file in the same folders; a folder that lacks one of the two
  shifts every later plane, which `count` on both arrays catches when the numbers then differ. For the example
  the list was compared once, by hand (below).
- **A folder walk costs a listing per folder**, a few seconds each on ftp.ebi.ac.uk through a job's proxy (issue
  #514 measured 572 listings in 1325 s, and three that arrived without their entries). Use the walk for a few
  folders and a file list for many, where the deposit has one. The walk raises on a folder whose index names
  nothing.
- **Files are compared when read, not at open.** Only the first file's header is read at open; a file of another
  shape, dtype or sample layout among the others raises at the read of its plane.
- **Extra samples are channels.** An alpha sample is returned as the last channel, not dropped and not applied.
- **Whole files.** Every file is fetched whole (`io.fetch`), so it suits files of a few MB; no pyramid levels,
  no multi-page stacks, no zip members and no `**`: the depth of the files is the glob's.
- **Provenance.** The harness records the validators of the bound url, which is the file list or the folder's
  index, not those of the TIFFs read through it. `harness fetch` caches the bound url alone, so a job without
  the host finds only the files that an earlier job read.
- No retry of its own: a request that fails in transit is asked again by `io` as for any host, and what still
  fails ends the read.

## Example

`examples/s-biad1538-cellbindb-cell-segmentation.yaml`: four raw arrays from the one file list, one per stain
folder. The 305 H&E patches (`CellBinDB/HE/*/*-img.tif`) are read by this snippet as `zcyx` (305, 3, 512, 512)
`uint8`; the grey DAPI, mIF and ssDNA patches and the two label kinds of every stain (`*-instancemask.tif`,
`*-mask.tif`) by `tiff-http-tree-glob-i514` from the same list. Checked while this was written:

- the TSV and the JSON list name the same 2,532 paths; under each of the three globs of a stain they name the
  same patch folders (203, 305, 60, 276), and every file's name starts with its folder's name, so the three
  arrays of a stain have the same folder at every plane;
- the planes of two H&E files, one of each byte size, equal what tifffile reads from the downloaded files;
- on four H&E planes the pixels under the instance label are darker than those outside (mean grey 104.6
  against 142.5 on plane 0), and the difference goes when a plane is put under another plane's label (121.6
  against 125.1): the labels lie on their own images;
- the folder walk (`Files/CellBinDB/HE/` with `HH799998676GI_X7-x1[01]*/*-img.tif`) gives the same files in the
  same order as the list.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
