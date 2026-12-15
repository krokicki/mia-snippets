# tiff-http-tree-glob-i514

Single-page TIFFs of one height, width and dtype that lie in folders below one HTTP folder, one file per z plane
(`zyx`), values unchanged; of a file with several samples per pixel (RGB, RGBA) one sample is the plane. A glob
url reaches one folder only: `io.expand` matches `<dir url>/::<glob>` against the names of that folder's index, so
`Files/normal/::*/*.tif` matches nothing, and a dataset of 572 folders would need 572 urls. This snippet takes the
folder, or a list of its files, as the url and the glob as a param.

Written for `s-biad1989-colopola-colorectal-polarimetry` (issue #514): `Files/{normal,cancer}/<slice>/<state>.tif`
on the BioImage Archive, 572 slice folders of 36 polarization-state images each (35 in one), 1024x1280 RGBA
`uint8`, LZW, beside the submission's file list `Files/full_list2.tsv`.

## What it reads

- **url**: where the names of the files come from, one of two kinds (several urls are concatenated in binding
  order):
  - **a folder**, a url ending in `/`: its HTTP directory index (`io.list`), walked one folder level per `/` of
    `glob`. `*/*.tif` lists the folder and then every subfolder; `NCL01*/*.tif` only the subfolders of that
    name. Each folder listed costs the host a HEAD and a GET, one after another. A folder on the way whose
    index names nothing raises.
  - **a file list**, any other url: a text file (UTF-8) with one file per line, named by its path below the
    folder the list lies in, in the first tab-separated cell. A first line whose first cell is `Files` is taken
    as the header of a BioStudies file list (`Files<TAB>Label`). Empty lines are skipped, a path named on two
    lines is one file, and a line that is no path below the folder (`..`, an empty segment, a scheme) raises.
    The list is fetched whole, once, whatever the number of folders. The files are taken on the list's word: one
    that the list names and the folder does not hold fails when its plane is read (404).
  - A glob url (`<dir url>/::*/*.tif`) raises, naming the two kinds: the harness expands glob urls itself
    (`harness fetch`, `harness list`), over one folder, and would find no file for it.
- **the files**: single-page TIFFs whose first page has the axes `YX` or `YXS` (samples stored with each pixel).
  More pages, or samples in separate planes, raise and name the file.
- **the array**: `zyx`, `(files, height, width)`, the files' dtype: height, width, dtype and samples are the first
  file's. Plane z is file z in the order of the paths, compared name by name: folder names first, then the file
  name (`NCL0103/VV.tif` before `NCL0103.2/HH.tif`; plain string order, so `CLC23024.10` comes before
  `CLC23024.2`). A file of another height, width, dtype or sample layout raises when its plane is read, naming
  the file and the first one. `access` is `plane`; `voxel_size_nm` is None (a TIFF's resolution tags give a
  print size: 96 dpi in the files this was written on).

`open_array` reads the listing and the header of the first file (fetched whole, so that a job without the host
can open the array from the dataset cache). `read` fetches the file of each plane it is asked for, whole, and
decodes the strips that hold the rows asked for; a tiled page, or one with JPEG strips, is decoded whole. The
files this was written on hold one LZW strip each, so a plane of them is decoded whole.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder or the list offers.

- `glob` (needed): fnmatch pattern over the paths below the folder, one segment per folder level. `*`, `?` and
  `[...]` stay inside one name, unlike a glob url's, so the pattern's number of `/` says how deep the files lie
  and which folders are listed. Names of an index are matched as the index gives them (percent-encoded); paths
  of a file list as the list writes them. Bound without it, open fails and says what there is: for a folder,
  `the folder holds 284 folders (CLC11001/, CLC11002/, ...) and 0 files (); CLC11001/ holds 0 folders () and 36
  files (HH.tif, HL.tif, HM.tif, ...)`, following the first folder of each level down to one with files; for a
  file list, `the list names 20591 files in 572 folders (at its top: cancer/, normal/), the first of them
  normal/NCL0101/ (36 files: HH.tif, HL.tif, ...); ...`. A glob that matches nothing gets the same.
- `sample` (needed for files with several samples per pixel): the 0-based sample that makes the plane. Bound
  without it, open fails and lists the first file's samples: `0 (red), 1 (green), 2 (blue), 3 (unassociated
  alpha)`. Which one holds the image is read from the data (`harness describe --binding` on a binding of each
  sample, or the record's per-sample ranges); the binding's `reasons` say why. Files without a sample axis take
  no `sample`.
- `count` (optional): the number of planes the array must have. Smoke's `shapes` gives it, and so does the error
  of a wrong count, with the first and the last file. Set it so that a listing that changes fails at open
  instead of shifting z.

## Known limits

- **A folder walk costs a listing per folder.** On ftp.ebi.ac.uk through the job's proxy a listing took 2 to 4 s
  (40 folders in 177 s, all 572 in 1325 s, a quarter of the requests dropped and asked again), and a request
  that is dropped four times ends the open. Use the walk for a few folders and a file list for many, where the dataset has one.
- **A listing can arrive without its entries.** Of the 572 slice folders listed once while this was written,
  three (`normal/NCL2204/`, `normal/NCL312.304/`, `cancer/CLC23030.7/`) came back as an index that names nothing;
  asked again from an empty cache, each named its 36 files. `io.list` cannot tell such a page from an empty folder and keeps it in the
  dataset cache. The walk therefore raises on a folder whose index names nothing, and names the folder; a page
  that arrives with some of its entries would pass, which `count` is there to catch.
- **A file list is trusted.** The snippet does not ask the host whether each file it names exists; `count` pins
  what the list says, not what the folder holds. For the example the two were compared once, by hand: the
  indexes of all 572 slice folders hold the 20591 files that `full_list2.tsv` names, and no other.
- **Provenance.** The harness records the validators of the bound url, which is the folder's index or the file
  list, not those of the TIFFs read through it. `harness fetch` caches the bound url alone, so a job without the
  host finds only the files that an earlier job read.
- **One sample or none.** No `c` axis: a colour image is not offered as channels, and nothing is converted to
  grey.
- **Whole files.** Every file is fetched whole (`io.fetch`), so it suits files of a few MB; no pyramid levels.
- No zip members and no `**`: the depth of the files is the glob's.

## Example

`examples/s-biad1989-colopola-colorectal-polarimetry.yaml`: two raw arrays from the one file list, the healthy
slices (`normal/*/*.tif`, 10368 planes) and the cancer slices (`cancer/*/*.tif`, 10223 planes), sample 0 of each
RGBA file. The list has 20592 rows; `cancer/CLC12007/MH.tif` stands twice, once in its own place and once where `HM.tif` would,
and that folder's index holds 35 files, no `HM.tif`. The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
