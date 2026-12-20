# tiff-zstacks-osf-folder-numbered-i1296

Numbered grey z stacks, one multi-page TIFF per stack (pages = z), that lie in the folders of an OSF project
(osf.io), presented one after another along z as one `zyx` array. The files are found through the OSF API's
listing of the project's storage, which is a JSON:API document and not an HTML index: `harness list` finds no
entry in it, so no glob url can stand for the files. The url bound is the page of the project's storage on osf.io;
the snippet asks the API for the listing.

Written for `osf-jg4de-diffusion-synthetic-ctc-tribolium-3d` (issue #1296): 200 synthetic image stacks
`images/synthetic_CTCTRIC_<n>.tif` (uint8) and their 200 instance masks `masks/simulated_CTCTRIC_<n>.tif`
(uint16), each 13 pages of 2450 x 1700, 54 MB and 108 MB a file. The existing readers of OSF folders
(`tiff-osf-folder-canvas-mixed-dtypes-i1069`, `tiff-osf-folder-canvas-krokicki-109`) take files of one page and
pair by a name ending inside one folder; `tiff-zstacks-canvas-glob-i918` reads such stacks but from an HTTP
directory index, in the order of the names as text.

## What it reads

- **url**: one, the page of a project's storage, `https://osf.io/<node>/files/<provider>` (`<provider>` is
  `osfstorage` for the files kept on OSF itself; `https://osf.io/jg4de/files/osfstorage`). A binding's urls are on
  the record's hosts, which for an OSF record is `osf.io`, not `api.osf.io`. The page lists nothing: it is the OSF
  web app, the same few kB for every project. The snippet reads `<node>` and `<provider>` from the url and asks
  the API at `https://api.osf.io/v2/nodes/<node>/files/<provider>/`, the listing of that storage's root. It
  fetches the page as well, so that the harness records the bound url's validators and keeps it in the dataset
  cache. The project's own page (`https://osf.io/<node>/`) is not taken: it names no storage, and the error says
  which urls are. The API's listing is taken as the url too, of the storage or of one folder
  (`https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/`), for a record whose hosts include
  `api.osf.io`; it is then fetched as given. No `::`: the pattern for the files goes in `glob`.
- **the listing**: every page of it is read (`links.next`). A subfolder is listed through its
  `relationships.files` link, 100 entries a page, when a path in it can match `glob` or `partner`: when its path
  begins as one of them does before its first wildcard. A file's path is its names below the bound folder, which
  for the storage page is the storage's root: `images/synthetic_CTCTRIC_0.tif`.
- **the order**: by the number that ends each file's name before its extension, as a whole number:
  `synthetic_CTCTRIC_2.tif` before `synthetic_CTCTRIC_10.tif`. The names as text are not that order (`_10` sorts
  before `_2`), and the listing's own order is none (this project's begins `_2`, `_4`, `_0`). The number is the
  last digits of the name in front of its extensions (`stack_12.tif`, `stack_12.ome.tif`: 12; `007` is 7). A
  matched file without one raises, and so do two matched files of one number (`a_1.tif` and `b_01.tif`): a
  number names one stack.
- **the pairing**: `partner` is the glob of the array this one pairs with. A file is kept only when the partner
  glob matches a file of the same number, whatever else differs: the folder (`images/`, `masks/`) and the text
  before the number (`synthetic_CTCTRIC_`, `simulated_CTCTRIC_`). Both arrays, each given the other's glob, then
  hold the same numbers in the same order, so stack k of the labels is the mask of stack k of the raw.
- **the files**: one grey z stack each, read through tifffile: one series of single-sample pages with the axes
  `ZYX`, `YX` (depth 1) or pages the file gives no axis (`QYX`, as tifffile's own `{"shape": [13, 2450, 1700]}`
  description gives, or `IYX`). A file with channels, time points or colour samples (`CYX`, `TYX`, `YXS`) or
  several series raises an error that states its axes and shape; it is not a z stack. Classic TIFF or BigTIFF,
  either byte order.
- **the array**: `zyx`, `(files x depth, height, width)`, depth, height and width being the first file's. Stack
  k (the file with the k-th smallest number) is the z planes `k * depth` to `(k + 1) * depth - 1`, its voxels
  unchanged. Every file must have the first file's shape and dtype; one that differs raises when it is read,
  naming both. Nothing is padded, cropped or resampled.
- **reading**: `open_array` reads the listing and the IFDs of the first file (its first and last 1 MiB block).
  A read opens the file a plane lies in (its IFDs: every page's own offsets, not the first page's taken for all)
  and, where every page of the file is one uncompressed run of bytes (strips that follow each other, whole-byte
  samples, no predictor), asks the host for the rows of the region alone, by range; the bands of several planes
  of one file are asked for in one call (`io.read_many`, where the harness has it). `access` is then `chunk`.
  A file with a compressed, tiled or bit-packed page is decoded page by page by tifffile and `access` is
  `plane`. A host that serves no ranges has the file staged whole (`io.fetch`), and `access` is `file`. The file
  last read stays open.
- **voxel size**: from an ImageJ header that names a unit of length (y and x from `YResolution` and
  `XResolution`, z from `spacing`), else None. The files this was written for state none (resolution 1/1, no
  unit, tifffile's own writer).

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each:
  `the folder has images/ (200 files: synthetic_CTCTRIC_0.tif, ...), masks/ (200 files: simulated_CTCTRIC_0.tif,
  ...)`. Choose a pattern that takes the files of one array and begins with their folder
  (`images/synthetic_CTCTRIC_*.tif`); the folders it cannot match in are then not listed. A glob that matches
  nothing gets the same list.
- `partner` (optional): the glob of the other array of a raw and its labels, in the same syntax:
  `masks/simulated_CTCTRIC_*.tif` on the images and `images/synthetic_CTCTRIC_*.tif` on the masks. Give it on
  both. Without it the array holds every file `glob` matches, and only equal counts tie it to another array.
  A partner that shares no number with the glob raises, stating how many files each matches and their numbers.
- `count` (optional): the number of files (stacks) the array must have, after `partner`; z is `count x depth`.
  Open fails on another number: `params.count is 6, but the array has 5 files: params.glob 'images/*.tif'
  matches 6 files, numbered 0..3, 10..11; params.partner 'masks/*.tif' matches 6, numbered 0, 2..4, 10..11; 5
  numbers are in both (0, 2..3, 10..11)`. Take it from the record's file count, or from smoke's `shapes`
  (z over the depth of one file).

## Known limits

- **z is not depth across files.** Within a file's planes, neighbours in z are neighbours in the sample; the
  last plane of a file and the first of the next belong to different stacks. A reader of the array as a volume
  cuts it every `depth` planes. The harness draws a plane crop on one plane, which never mixes files; a crop
  with a size along z can.
- **Stack k is a file's number only where the numbers are 0, 1, 2, ... without a gap** (as in this project,
  0..199). With gaps, or with files a partner lacks, stack k is the k-th smallest number kept; `count`'s error
  spells the numbers out.
- **One shape, one dtype.** Stacks that differ in depth, height or width are not put on a canvas: the file that
  differs raises when it is read (the first file's header alone is read at open). The number of files, not their
  shapes, is what `count` pins.
- **The number is the one that ends the name.** A name whose number is elsewhere (`img_3_mask.tif`) has none
  for this snippet and raises; the order is not taken from any other part of the name or from the listing.
- **Requests.** A file costs its storage host a HEAD and, by range, two requests a read (the storage url
  redirects to the object store): about 1.3 s each from `files.de-1.osf.io` while this was written, so a crop of
  one plane of a raw and its label takes 10 to 20 s. No request was refused while this was written (a few
  hundred to the storage host); `tiff-osf-folder-canvas-mixed-dtypes-i1069` met 429s from `files.osf.io` after
  100 to 190 requests in 5 minutes, which the harness waits out. Open asks `api.osf.io` for one listing page per 100 files of
  each folder the globs can match (5 pages for this project, shared by the raw and the label of one job).
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.<region>.osf.io/v1/resources/<node>/providers/<provider>/<id>`; `files.de-1.osf.io` for
  this project), which is where `links.download` (`https://osf.io/download/<id>/`) redirects to; an entry without
  it is read from `links.download`. The job needs the hosts `osf.io` (the bound page), `api.osf.io`, the storage
  host and the object store it redirects to.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- **Voxel size from ImageJ headers only.** OME-XML and other metadata are not read for a pixel size.
- Grey stacks only: no channels, time points, colour, pyramid levels or multi-file OME sets. One url, one folder
  tree; at most 200 listing pages.

## Tested on

`examples/osf-jg4de-diffusion-synthetic-ctc-tribolium-3d.yaml`: raw `zyx (2600, 2450, 1700) uint8` and labels
`zyx (2600, 2450, 1700) uint16`, both `access: chunk`, voxel size None.

- The files of both arrays, as opened: `images/synthetic_CTCTRIC_<k>.tif` and `masks/simulated_CTCTRIC_<k>.tif`
  for k = 0..199 at stack k, compared name by name with the 400 entries of the listing read apart.
- File 10 of each array (z 130..142; in text order it would be the third file) was downloaded whole from its
  other address, `https://osf.io/download/<id>/`, and decoded with tifffile: the planes 0, 6 and 12 of the
  stack read whole through the snippet, a box of 7 planes, a stepped and reversed region, a corner and a single
  row are equal to it (image 0..255; mask ids 0..2565, 2,541 distinct values, 5% of the voxels labelled).
- Files 57 and 199: pages 0, 7 and 12 of each image and mask, decoded by tifffile from the download url, equal
  the snippet's 256 x 256 reads of z = 13 n + page in the middle and at the last rows.
- A box of 6 planes across the boundary of files 10 and 11 reads from both files.
- `harness smoke`: ok, no warnings, 3.9 MB fetched. `harness crop --n 4`: 4 crops (z = 758, 907, 1198, 2058;
  one draw without a label rejected), 35.8 MB fetched in 92 s; `harness preview` draws each mask's outlines on
  its image's nuclei. `harness verify` finds the PNGs, boxes and checksums right and reports `crop.json has no
  licence` for each crop, which is the record block of the issue, which carries no licence.
- Synthetic files through the loader over the harness's range server (not part of the repository: a pull
  request adds one snippet directory and nothing else): a listing of several pages in shuffled order with a
  folder no glob matches (not listed); 12 pairs in two folders read whole and by region (stepped, reversed,
  empty, across files) against numpy; rows by range (a 256 x 256 box of a 24 MB file costs under 5 MB); numbers
  missing on one side under `partner`; every error above; a file of another depth or dtype raising when read;
  deflate and tiled files (`plane`), big-endian, BigTIFF, several strips a page, pages not stored one after
  another, ImageJ with a voxel size; a host that ignores Range (`file`); a harness without `io.read_many`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
