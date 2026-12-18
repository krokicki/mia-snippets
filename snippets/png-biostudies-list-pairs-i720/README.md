# png-biostudies-list-pairs-i720

Image tiles and their annotation files, paired by the rows of one BioStudies file list: one row per z plane,
whatever folders the files lie in.

A BioStudies (BioImage Archive) submission keeps a file list per study component and per annotation set, as
`.json` and as `.tsv`. An annotation list names each annotation file under `Files` and the image it belongs to
under `source_image`:

```
Files	source_image	Annotation Type	Cohort
…/tissue_segmentation/D1970/D1970_x1266_y3858_w512_h512_mask.png	…/tissue_segmentation/D1970/D1970_x1266_y3858_w512_h512.png	semantic segmentation mask	NU (Test)
```

This snippet takes that list as its url and one of its columns as the files of the array. Two arrays that take
the same list with the same `rows` and `drop` hold the same rows in the same order, so the image column and the
annotation column pair plane for plane by the list's own word: no file names are compared and no folder is
listed.

Written for `s-biad4181-barretts-he-tissue-nuclei-cell-annotations` (issue #720): 698 tiles with their annotations in
207 slide folders below three set folders. A glob url reaches one folder (`io.expand` matches the names of one
directory index), so a binding of globs needs a url per slide folder and array, which was too large to draft;
`tiff-http-tree-glob-i514` walks such a tree but reads TIFFs, one sample of each, and pairs nothing.

## What it reads

- **url**: exactly one, the tab-separated file list (UTF-8): a first line of column names, then one line per
  file. Empty lines are skipped and a short line is filled with empty cells. The `.json` form of the list, a
  glob, a zip member or a folder raises and says what is taken. The list is fetched whole, once (15 to 123 kB
  for the example).
- **the files**: the cell of `column` is a file's path below `root`, by default the submission's `Files/` folder
  (the url of the list up to its last `/Files/`), percent-encoded by the snippet. Two kept rows that name the
  same file raise and say in which columns the rows differ (a list with two annotation files per image names
  each image twice: keep one kind with `rows`).
- **the planes**, in the list's order. `z` counts rows; it is not a depth. What a plane is depends on the params:

  | params | the file of `column` | plane |
  |---|---|---|
  | neither `grid` nor `class_map` | PNG (8 or 16 bit, grey, grey+alpha, RGB, RGBA) or single-page TIFF (`YX`, `YXS`), told apart by the first bytes | the stored values: `zyx`, or `zcyx` with the samples as `c` in file order. A palette TIFF gives its indices. The dtype is the first file's, or `dtype` |
  | `class_map`, `classes` | an instance-id mask as above (one whole number per pixel) | `zyx` `uint8`: 0 where the mask is 0, else the 1-based position in `classes` of the class under which the mask's JSON class map (`{"class name": [ids]}`) lists the pixel's id |
  | `grid`, `classes` | a CSV table of points with a first line naming `x`, `y`, `class` | `zyx` `uint8` on the height and width of the image that the `grid` column names in the same row: 0, and at the pixel holding each point (row `floor(y)`, column `floor(x)`) the 1-based position of its class in `classes` |

- `access` is `plane`: every file is fetched whole (`io.fetch`) and decoded whole when a region of its plane is
  read; the last decoded plane is kept, so the three samples of a tile are decoded once. `voxel_size_nm` is
  None: neither the list nor a PNG states a pixel size.
- `open_array` reads the list and the first row's files: the header of the first image (for points, of the
  first row's `grid` image), and for a label the first class map or table, so that `classes` is checked before
  any plane is read. Every other file is read when its plane is.

## Params, and how each is chosen

None needs `harness describe`. Bind the list with no param and the error names its columns, each with its number
of distinct cells and the first of them:

```
params.column is needed: the name of a column of …/file_lists/annotation/cell_segmentation.tsv, whose columns are
'Files' (134 distinct in 134 rows: '…/D1970/D1970_classmap.json', '…/D1970/D1970_mask.tif', …); 'source_image' (67
distinct in 134 rows: …); 'Annotation Type' (2 distinct in 134 rows: 'instance class map', 'instance segmentation
mask'); 'Cohort' (2 distinct in 134 rows: 'NU (Test)', 'MDA (Discovery)')
```

- `column` (needed): the column whose files are the planes: `source_image` for the images, `Files` for the
  annotation files.
- `rows`: `{column name: fnmatch pattern}`; only rows whose cell matches in every named column are planes
  (case-sensitive, `*` also crosses `/`). Any column may be named, so both arrays of a pair give the same
  `rows`: `{Files: '*_mask.tif'}` keeps the mask rows for the masks and for their images. Chosen from the
  columns the error above shows; a pattern that matches no row raises with the cells of the rows it was tried on.
- `drop`: `{column name: pattern or list of patterns}`; rows that match are left out, after `rows`. For a file
  of another height and width than the rest: the read of its plane raises, names the file and says to drop its
  row on this array and on each array paired with it and to bind it as an array of its own. A pattern that
  matches no row raises.
- `count`: the number of planes the array must have. Smoke's `shapes` gives it, and so does the error of a wrong
  count, with the first and last file. Set it so that a changed list fails at open instead of shifting z.
- `root`: the folder the paths lie below, when it is not the `Files/` folder the list's url names (or, for a url
  without `/Files/`, the list's own folder). A wrong root shows as a 404 on the first file at open.
- `dtype` (image files): for masks that store whole numbers in different dtypes. The read of a plane whose file
  has another dtype than the first raises and names this param with the dtype that holds both. Values are
  converted unchanged; one that does not fit raises.
- `class_map` with `classes`: `[ending of a mask's path, ending of its class map's path]`, e.g.
  `['_mask.tif', '_classmap.json']`: the class map of a mask is the JSON file at the mask's path with the first
  ending replaced by the second. The array keeps the masks' rows (`column` and `rows` as for the instance
  label), so it pairs with the same raw. An id of a mask that no class lists, or an id under two classes,
  raises; an id that a class lists and the mask does not hold marks nothing.
- `grid` with `classes`: the column that names the image each table's points lie on (`source_image`). The plane
  takes that image's height and width, from its header; an image of another size than the first row's, or a
  point outside its image, raises and names the file. Of two points in one pixel the earlier line is kept.
- `classes` (needed with `class_map` or `grid`): the class names as the files write them, in id order. Bound
  without it, the error lists the first file's classes with their counts (`'other' (78 ids), 'epithelial' (21
  ids), 'Cell' (4 ids)`; `'Epithelial' (183), 'Stroma' (45), …`). A file with a class the list lacks raises the
  same way at its plane, so every class of the dataset is named in the binding, from the dataset's description.
- `radius` (points): 0 by default, a point marks exactly its pixel. With `r`, every pixel within `r` of a
  point's pixel is marked, the nearest point winning. The tables state no size: a disc is a drawing aid.

## Failures in transit

Every fetch (the list; an image, a mask, a class map, a table) is tried again after 2, 4, 8, 16, 32, 64 and 64 s,
8 tries in all, when it fails with one of the client's transport errors (a timeout, a connection dropped or cut,
the `ProxyError` of a proxy that answers `502 Bad Gateway`), an HTTP 5xx, 429 or 408, or a body of the wrong
length. This is on top of the four tries in 21 s that `io` gives each request: the crop job of this snippet's
first head ended on `ProxyError: 502 Bad Gateway` from `ftp.ebi.ac.uk` after the arrays had opened, with no crop
written. Anything else (a 404, the byte cap, a host that is not allowed, a `ValueError` above) is raised at once.
A fetch that still fails raises `TransitFailure` with the url, the last error and the time spent. A file already
fetched is in the job's cache and is not asked for again.

## Known limits

- **The list is trusted.** No folder is listed and no file is asked for before its plane is read; `count` pins
  what the list says. A file the list names and the host does not hold fails at its plane (404).
- **Only the first row's files are seen at open.** A later file of another shape or dtype, an unreadable one, or
  a class the first file does not have shows at the read of that plane; `harness smoke` reads plane 0. For the
  example every file was checked once (below).
- **Whole files.** For tiles of up to a few MB; no pyramid levels, no reading by strips.
- **Provenance.** The harness records the validators of the bound url, the list, not those of the files read
  through it, and `harness fetch` caches the list alone.
- A palette PNG or one of 1, 2 or 4 bits raises (the decoder would replace the stored values); a palette TIFF is
  read as its indices. Multi-page TIFFs, and samples in separate planes, raise.
- A CSV's columns must be named `x`, `y`, `class`; points are pixel coordinates from 0, not fractions of the
  image. A class map must be one JSON object of lists of whole numbers above 0.
- The `.json` form of a file list is not read; BioStudies writes the `.tsv` beside it.
- A cell is matched as the list writes it. `rows` takes one pattern per column, `drop` several.

## Example

`examples/s-biad4181-barretts-he-tissue-nuclei-cell-annotations.yaml`, the three annotation lists of S-BIAD4181
(`Files/file_lists/annotation/*.tsv`) as four raws and six labels:

| raw | list | planes | labels |
|---|---|---|---|
| 0 | `tissue_segmentation.tsv` | 560 tiles, `zcyx` (560, 3, 512, 512) | the grey mask PNGs, classes 0 to 3 |
| 1 | `cell_segmentation.tsv`, mask rows without D0994 | 66 tiles, (66, 3, 257, 257) | instance ids of the mask TIFFs (`dtype: uint16`); the same nuclei by class |
| 2 | `cell_segmentation.tsv`, D0994 | 1 tile, (1, 3, 256, 256) | as raw 1 |
| 3 | `cell_classification.tsv` | 71 tiles, (71, 3, 512, 512) | the points of the CSV tables, 5 classes |

What the files hold, checked on every file of the three sets while this was written (the record probed a few):

- All 560 + 560 tissue PNGs and all 71 classification PNGs are 512x512 (RGB, grey masks), by their headers.
  The tissue masks hold the values 0 to 3 and no other; 3 (squamous epithelium) is in 40 of them. Of the 67
  cell-segmentation tiles 66 are 257x257 and `D0994` is 256x256, image and mask alike, so it is an array of its
  own.
- 65 of the 67 nucleus masks are `uint8` palette TIFFs; `D1198` and `D1497` are `uint16` greyscale with ids up to
  257 and 266. Hence `dtype: uint16` on the instance label of raw 1, and smoke's warning that the label is not the
  record's `uint8`.
- In all 67 tiles every id of the mask is listed by its class map under exactly one class; 60 class maps also
  list a few ids that their mask does not hold, which mark nothing.
- The 71 tables hold 25,518 points, the README's count, all inside their 512x512 tile; 65 of them fall in a
  pixel that an earlier line of the same table has marked.

How it was tested (the tests are not part of the pull request, which may add one snippet directory only):

- **On the host**, through the loader and the harness's `IO`, with the example binding: every plane of both
  cell-segmentation arrays (67 tiles: the image, the instance plane and the class plane; 10,021 nuclei), of the
  classification label (71 tables; 25,453 pixels marked, the 25,518 points less the 65 that share a pixel) and
  the first 216 planes of the tissue label, compared with the same files downloaded by `curl` and decoded apart
  from the snippet (tifffile, imagecodecs, the class maps and tables parsed by the test): all equal. The other
  344 tissue masks were not read through the snippet (a file took about 12 s through the job's proxy); all 560
  were decoded from the `curl` downloads and are 512x512 `uint8` with the values 0 to 3 only. The first tile of
  the tissue, nucleus and classification raws equals imagecodecs' decoding of the downloaded PNG, whole and as
  a region.
- **Synthetic files** served by a stand-in `io`: the three forms, regions and z slices, `rows`, `drop`, `count`,
  `root` and its two defaults, a path that needs percent-encoding, `dtype` over `uint8` and `uint16` masks,
  discs, two points in one pixel; and each error named above (a missing or wrong column, rows named twice, a
  pattern that matches nothing, a later file of another shape or dtype, a missing or short `classes`, an id
  under two classes or under none, a point outside its image, a palette PNG, the `.json` list, a glob url).
- **The retry**, on a stand-in `io` that raises before it serves: each transient kind (`ProxyError`, a read
  timeout, a cut connection, 502, 503, 429, 408, a body of the wrong length) is asked again at open and at a
  read with the waits above and the plane then equals the file; eight failures in a row raise `TransitFailure`
  naming the url, and the next read of that plane serves it; a 404, 403, 410, the byte cap, a host not allowed,
  a missing local file and a `ValueError` are raised at once, without a wait.
- `harness smoke` on the example, from an empty cache: ok, no errors, 2,106,298 bytes, with the one warning
  on the `uint16` label (`label 1: dtype uint16 is not the record's ['uint8', 'unknown']`).
- `harness crop` on the example (`--n 8`, and `--n 12` with another seed), then `harness verify`: 8 and 12 crops
  made, no errors, 2,866,096 and 5,739,314 bytes; verify passes all 12 (the issue's Record block carries no
  licence and verify asks for one, so the record of the verified runs had a `license.spdx` added). Every crop of
  both runs came from raw 0 and its tissue label, which the sampler draws most often. So the same was run on two
  copies of the example cut down to raws 1 and 2 with their four labels and to raw 3 with its points (`--n 8`
  each): 8 crops made and 8 verified in both, with both nucleus labels beside each nucleus crop.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
