# tiff-zstacks-osf-folder-numbered-i1199

A set of independent grey z stacks of one shape, one multi-page TIFF per stack (pages = z), that lie in a folder
of an OSF project (osf.io), presented as one `zyx` array: the stacks follow each other along z in the order of the
number in their file names. The files are found through the OSF API's listing of the folder, which is a JSON:API
document and not an HTML index: `harness list` finds no entry in it, so no glob url can stand for the files.

It joins what two snippets each do half of. `tiff-osf-folder-canvas-mixed-dtypes-i1069` reads the same listing
but files of one page only ("a TIFF of 35 pages ... this snippet reads files of one grey page (YX) only");
`tiff-zstacks-canvas-glob-i918` joins stacks along z but takes its files from an HTTP directory index, in the
order of their names as text. It supersedes neither.

Written for `osf-yb29n-diffusion-synthetic-ctc-celegans-3d` (issue #1199): `images/synthetic_CTCCE_<n>.tif`
(uint8) and `masks/simulated_CTCCE_<n>.tif` (uint16 instance ids), n = 0..199, every file 35 pages of 512 x 708
written by tifffile, uncompressed. An image and its mask share the number `<n>` and nothing else of the name.

## What it reads

- **url**: one. The OSF API's listing of a project's storage or of one folder in it,
  `https://api.osf.io/v2/nodes/<node>/files/<provider>/` or `.../<provider>/<folder id>/` (`<provider>` is
  `osfstorage` for the files kept on OSF itself), fetched as given. Or the page of that storage in the OSF web
  app, `https://osf.io/<node>/files/<provider>`, for a record whose hosts are `osf.io` alone: the page lists
  nothing (it is the web app's shell), so the snippet reads `<node>` and `<provider>` from the url, asks the API
  for the listing of the storage's root, and fetches the page too, so that the harness records the bound url's
  validators. No `::`: the pattern for the files goes in `glob`.

  **Which of the two to bind:** a binding's urls must be on the record's hosts, and the worker refuses one that
  is not (`host 'api.osf.io' is not one of the record's hosts ['osf.io']`). A record that names OSF by its pages
  or download urls (`https://osf.io/download/<id>/`) has `osf.io` alone: bind the page of the storage. Bind the
  API's listing where `api.osf.io` is one of the record's hosts, or for a folder below the root, which the page
  url cannot name. Both read the same files; the job needs `api.osf.io` either way.
- **the listing**: every page of it (`links.next`). A subfolder is listed through its `relationships.files`
  link, 100 entries a page, when a path in it can match `glob` or `pair`: when its path begins as one of them
  does before its first wildcard. A file's path is its names below the bound folder:
  `images/synthetic_CTCCE_17.tif`.
- **the order**: a file's number is the last run of digits in its name before the extension, read as a number
  (`synthetic_CTCCE_17.tif`: 17; `a_007.tif`: 7). The stacks are ordered by it. The listing itself has no order
  (it begins `synthetic_CTCCE_1`, `_4`, `_0`, `_2`), and names sorted as text put `_10` before `_2` and
  `simulated_` apart from `synthetic_`; the number is what the source says about which mask belongs to which
  image. Every file the glob matches must have a number, and no two the same one: both raise, naming the files.
- **the files**: TIFFs of one series of single-sample pages (tifffile axes `ZYX`, or pages the file names no
  axis for, `QYX`/`IYX`), or of one page (a stack of depth 1). Channels, time points, colour samples and files of
  several series raise. A stack whose planes lie uncompressed one after another (tifffile's `dataoffset`: what
  tifffile and ImageJ write, either byte order, classic or BigTIFF) is read by byte offset, only the rows a
  region asks for; any other (compressed, a predictor, planes not in one run) is decoded page by page through
  tifffile, the last page kept.
- **the array**: `zyx`, `(files * depth, height, width)`, where `[depth, height, width]` is `shape`, or the
  first file's without it. Stack k (the file with the k-th smallest number) is the planes `k * depth` to
  `k * depth + depth - 1`, its voxels unchanged; plane z is page `z % depth` of stack `z // depth`. Nothing is
  padded, cropped or resampled: a file of another shape raises when it is read, stating its shape, as does a file
  of another sample type than the first file's. `access` is `plane` (a region costs the 1 MiB blocks its rows lie
  in), or `file` where the host serves no ranges and the first file had to be staged whole.
- **voxel size**: from an ImageJ header that names a unit of length (`unit`, X/YResolution, `spacing`), the
  first file's; a file that states another raises. Any other file's resolution tags are a print size: None. The
  files this was written for state none.

`open_array` reads the listing and the header of the first file, whatever the params; a file's header is read
when a plane of it is first asked for. The stacks are independent samples: z runs across them only because an
array has one shape, and a box of several planes that crosses `k * depth` holds planes of two unrelated stacks.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the bound folder; `*` also crosses `/`. Bound
  without it, open fails and lists the folders with the number of files and the first names of each
  (`images/ (200 files: synthetic_CTCCE_0.tif, ...), masks/ (200 files: ...)`); a glob that matches nothing gets
  the same list. Choose a pattern that takes one folder and one kind of file, and begin it with the folder's
  path: the folders no glob can match in are then not listed.
- `pair` (optional): the other array's glob, `masks/simulated_CTCCE_*.tif` on the images and
  `images/synthetic_CTCCE_*.tif` on the masks. A file is kept only when a file `pair` matches has its number, so
  the two arrays, each ordered by number, hold the same numbers in the same order whatever the folders hold.
  Give it on both arrays of a raw and its labels. Without it the array is every file `glob` matches. It must
  match no file `glob` matches, and with no number in common open fails, stating both ranges of numbers.
- `count` (optional): the number of files the array must have (the files `glob` matches and `pair` keeps); open
  fails on another number and states how many files there are, their numbers and how many have a partner.
  smoke's shape along z over the depth of a file gives it.
- `shape` (optional): `[depth, height, width]` every file must have. Without it the first file's shape is the
  stack's, and smoke's `shapes` shows `[files * depth, height, width]`. Give it (the record's shape of one file)
  to pin the layout: a first file that changed then fails at open instead of moving every later stack.

## Known limits

- **One shape.** The files of an array have one depth, height and width; a set whose stacks differ needs a
  canvas and a list of depths, which this snippet does not have (`tiff-zstacks-canvas-glob-i918` has them, for
  HTTP directory indexes). The error names the first file that differs when it is read; open reads the first
  file's header only, so a file of another shape, type or voxel size further on is found at its first read.
- **The number is the last run of digits before the extension.** Names that end in something else numbered
  (`stack_12_v2.tif`) give every file the same number and raise; a set that is ordered by anything but one
  number in the name is not read.
- **A file's header costs its first block and, where the IFDs of the later pages lie behind the pixels (as
  tifffile writes them), the block that holds them**: here 1 MiB + 110 kB (images) or 215 kB (masks) per file
  touched, beside the rows read. A stack decoded page by page costs the whole page for any region of it.
- **Rate limits.** A file is read from the `links.upload` url of its listing entry (its storage url,
  `https://files.de-1.osf.io/v1/resources/<node>/providers/<provider>/<id>` for this project), which is where
  `links.download` (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from
  `links.download`. Each block read is a request there, redirected to the object storage, and OSF's file hosts
  refuse requests (429) after a few hundred in some minutes; the harness waits and asks again. A job that
  touches many files is slowed by it. The job needs the hosts `api.osf.io`, the files' host (`files.de-1.osf.io`),
  the storage host it redirects to, and `osf.io` for the web page url or an entry without `links.upload`.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. No colour, no channels, no time axis.

## Tested on

`examples/osf-yb29n-diffusion-synthetic-ctc-celegans-3d.yaml`: raw `zyx (7000, 512, 708) uint8`, labels
`zyx (7000, 512, 708) uint16`, both `access: plane`, 200 stacks of 35 planes each.

The example binds `https://osf.io/yb29n/files/osfstorage`, the page of the component's storage: the record's
hosts are `osf.io` alone, and the test crops refused the binding that had the API's listing
(`host 'api.osf.io' is not one of the record's hosts ['osf.io']`).

- `harness smoke`: `ok`, no warnings, 3,246,561 bytes (the page, the listings, and the first and last block of
  stack 0 of each array). Bound as `https://api.osf.io/v2/nodes/yb29n/files/osfstorage/` instead, smoke gives
  the same shapes (3,242,353 bytes).
- The listing: both folders hold the numbers 0..199, each once; every image is 12,693,260 bytes and every mask
  25,380,620 (256 + 35 x 512 x 708 samples + the IFDs). Stack k of both arrays is number k.
- The stacks 0, 7 and 199 of both arrays (z 0..34, 245..279, 6965..6999) were fetched whole by curl, decoded by
  tifffile and compared with the snippet's reads: a box of 8 planes x 256 x 256, a whole plane, one row with a
  step along x, and a region with negative steps, all equal; also the planes on both sides of the join between
  stacks 0 and 1, the last plane, an empty z range and an index past the end. In each of the three pairs the raw
  is bright inside the mask's ids and dark outside (mean 106 / 3, 136 / 3, 108 / 3), so mask k is image k's.
  The box of 8 planes cost 3 to 5 MiB of an image and 6 to 7.5 MiB of a mask.
- `harness crop --n 4` (on the page url): four crops with labels, 11.5 MB fetched; `harness verify` of
  them reports one error per crop, `crop.json has no licence` (the record block the issue gives has no licence
  field), and nothing about the pixels. `harness describe
  --binding --planes 3`: the label planes z=1166 and z=5833 hold 22 and 7 ids, each one connected component;
  z=3500, the first plane of stack 100, is empty.
- Synthetic files through the loader, over a local server that answers as the API does (not part of the
  repository: a pull request adds one snippet directory and nothing else): a listing of several pages in no
  order with numbers 0..11, `pair` with a file missing on either side, every error above, a file of another
  shape and of another dtype, stacks that are zlib and LZW+predictor compressed (page by page), big-endian,
  ImageJ, BigTIFF and in strips of 7 rows (by offset), pages written one by one with their IFDs between them
  (page by page), float32 ImageJ stacks with a voxel size, single-page files, an RGB file, a file that is no
  TIFF, and a host that ignores Range (staged whole, `access: file`).
