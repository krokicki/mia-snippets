# png-yolo-boxes-biostudies-json-list-i974

Grey PNG frames that a BioStudies JSON file list names, one per z plane, or the **YOLO box tables** of those
frames painted as a label array, for a deposit whose only index is its file lists.

Written for `s-biad3980-celfdrive-mitotic-stages` (issue #974): 33,543 PNG frames of time-lapses and 16,469
box tables in 22 acquisition folders. The folders of the record's download url
(`https://ftp.ebi.ac.uk/pub/databases/biostudies/S-BIAD/980/S-BIAD3980/Files/`) list nothing and its files
answer 404, and the files service (`https://www.ebi.ac.uk/biostudies/files/S-BIAD3980/<path>`) has no directory
index, so no glob url there can stand for them. The submission's own file lists
(`bia_submission/file_lists/filelist_*.json`) name every file. About half the frames have no table (a frame
without a mitotic cell), which `png-yolo-boxes-http-dirs-i793` refuses, and
`jpeg-yolo-boxes-optional-tables-i564` reads such a set only from urls it can list.

**Which address to bind.** A binding's urls must be on the record's hosts, here `ftp.ebi.ac.uk` only, and the
worker refuses one that is not (`host 'www.ebi.ac.uk' is not one of the record's hosts ['ftp.ebi.ac.uk']`: the
test crops of this snippet's first example, which named the lists at the files service). The files service
redirects every file to `https://ftp.ebi.ac.uk/biostudies/fire/S-BIAD/980/S-BIAD3980/Files/<path>`, on the
record's host, so the lists are bound there:
`https://ftp.ebi.ac.uk/biostudies/fire/S-BIAD/980/S-BIAD3980/Files/bia_submission/file_lists/filelist_<…>.json`.
The frames and tables are then fetched below the same `Files/` folder (the default `root`), and the job reaches
no other host.

A file list is one JSON array, a file per entry:

```json
{"path": "10xLLSMfinder/20231110/whole_images/20231110_P01_t030.png", "size": 2306018, "type": "file",
 "attributes": [{"name": "width", "value": "1920"}, {"name": "height", "value": "1200"},
                {"name": "pixel_size_x_um", "value": "0.4450"}, {"name": "pixel_size_y_um", "value": "0.4450"}, ...]}
```

and an entry of the annotation list names the frame its table belongs to:

```json
{"path": "10xLLSMfinder/20231110/whole_labels/20231110_P01_t030.txt", "size": 82, "type": "file",
 "attributes": [{"name": "source_image", "value": "10xLLSMfinder/20231110/whole_images/20231110_P01_t030.png"}, ...]}
```

## What it reads

- **urls**: plain urls of `.json` file lists; a glob, a zip member, a folder or the `.tsv` form raises and says
  what is taken. Each list is fetched whole at open (2 to 22 MB for the example).
  - **Raw**: one url, the list that names the frames.
  - **Label** (`boxes`): two urls, the raw's image list and the annotation list, in either order. They are told
    apart by what they hold: an annotation list is one whose every entry has a `source_image` attribute.
- **the frames**: the entries of the image list whose `path` matches `files`, in **natural name order**: runs
  of digits compare by value, everything else as text, so `_t2` comes before `_t10` and the frames of a
  position follow each other in time. Each path is taken below `root`, percent-encoded (a space becomes `%20`).
  A frame is a PNG of one grey sample, 8 or 16 bits, read as stored: `zyx`, `uint8` or `uint16`. Colour, alpha
  or palette PNGs and TIFFs raise. `z` counts frames; it is not a depth.
- **the label planes**, on the same frames in the same order (`zyx`, `uint16`). Plane k is the box table that
  names frame k as its `source_image`: one row per box, `class x_center y_center width height`, the class an
  integer id from 0 and the four numbers fractions of the frame's width and height. No file names are compared.
  - A box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel boundaries; an edge
    within 1e-6 px of a boundary is on it (the tables write their numbers in full).
  - `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane);
    `boxes: semantic` fills it with its class id + 1. 0 is background. Where boxes overlap the smaller one is on
    top, and of two of one size the later row.
  - A frame that no entry of the annotation list names is an **all-background plane**; nothing is fetched for
    it. `images_without_table` says how many there are. An empty table is a background plane too.
- `voxel_size_nm`: y and x from the list's `pixel_size_y_um` and `pixel_size_x_um` when every chosen frame states
  the same size, else None. A PNG states none.
- `access` is `plane`: a frame or a table is fetched whole (`io.fetch`) and decoded whole when a region of its
  plane is read; the last plane is kept.
- `open_array` reads the lists, the first frame (its header gives the array's height, width and dtype) and, for
  a label, the first table, so that a class id past `classes` or a file that is no box table shows at open.
  Where the list states `width` and `height`, the chosen frames must agree with each other and with the first
  frame's header.

## Params, and how each is chosen

None needs `harness describe`. Bind the image list with no param and the error lists its folders:

```
params.files is needed: an fnmatch pattern (case-sensitive, `*` also crosses `/`) over the paths of
…/filelist_10x_finder.json, e.g. '<folder>/*.png' for the frames of one folder. The list names 6476 files:
10xLLSMfinder/20231110/tifs/ (10 .tif: '20231110_P01.tif' to '20231110_P10.tif');
10xLLSMfinder/20231110/whole_images/ (610 .png: '20231110_P01_t001.png' to '20231110_P10_t061.png'); …
```

- `files` (needed): the pattern of the array's frames, e.g. `10xLLSMfinder/20231110/whole_images/*.png` for an
  acquisition folder or `…/whole_images/20231110_P01_t*.png` for one position. All frames of an array have one
  size: a pattern over frames of several sizes raises with the sizes the list states, and a later frame whose
  header differs from the first raises at its plane. A label array takes its raw's pattern.
- `count`: the number of planes the array must have. Smoke's `shapes` gives it, and so does the error of a
  wrong count, with the first and last path. Raw and labels get the same.
- `root`: the folder the paths lie below. Not needed for a list below `…/Files/` (the FTP tree) or
  `https://<host>/biostudies/files/<accession>/` (the files service), where it is that folder; a list at
  another address raises and asks for it. A wrong root shows as a 404 on the first frame at open.
- `boxes` (makes the array a label): `instance` or `semantic`, see above.
- `classes` (needed with `boxes`): the class names in id order, the first is id 0. The tables hold ids only,
  so the names come from the dataset's description. Bound without it, the error states the ids that the
  annotation list's `classes_present` attributes name (`[0, 1, 2, 3, 4, 5]` for the example). A row whose id is
  past the list raises.
- `images_without_table`: leave it out first. Open then raises `N of the M frame(s) that params.files … chooses
  are named by no table of …, e.g. …. Set it to N when the set leaves out the table of a frame without
  objects`. Set it to that N when the dataset's description says so; otherwise the annotation list is another
  set's. The number is checked at every open, so a table that leaves the list is noticed.
- `overhang`: 0 by default, and a box that reaches past the frame raises at the read of its plane with how far
  (`… pixels x 962..1049, y 20..186; that is 9 px past the edge and params.overhang allows 0`). Set it to the
  largest overhang reported; such a box is clipped to the frame.

## Failures in transit

Every fetch (a list, a frame, a table) is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8 tries in all, when
it fails with one of the client's transport errors (a timeout, a connection dropped or cut, the `ProxyError`
of a proxy that answers `502 Bad Gateway`), an HTTP 5xx, 429 or 408, or a body of the wrong length. This is on
top of the tries `io` gives each request: while this was written the job's proxy answered 502 for the EBI hosts
many times (725 times in 16,469 `curl` downloads), as it did for `png-biostudies-list-pairs-i720`. Anything else
(a 404, the byte cap, a host that is not allowed, a `ValueError` above) is raised at once. A fetch that still
fails raises `TransitFailure` with the url, the last error and the time spent.

## Known limits

- **The lists are trusted.** No folder is listed and no file is asked for before its plane is read; `count` and
  `images_without_table` pin what the lists say. A file a list names and the host does not hold fails at its
  plane (404). The entries' `size` is not checked.
- **Only the first frame and the first table are seen at open.** A later frame of another size, a later table
  with a box outside its frame or a class past `classes` shows at the read of that plane; `harness smoke` reads
  plane 0. For the example every table was checked (below).
- **A label plane does not fetch its frame**: it is painted on the array's grid, the first frame's. The raw
  plane of the same frame checks that frame's size.
- **Whole files**, one per plane: a PNG cannot be read by region. No TIFFs: the deposit's time-lapse TIFFs
  (`tifs/<stem>.tif`, page i = time point i + 1) are single plain urls for a multi-page TIFF reader; the labels of
  `files: '<folder>/whole_images/<stem>_t*.png'` are in their page order.
- **Natural order is not the list's order**, which is plain name order: a position `…_P2` comes before
  `…_P10` here and after it in the list (5 of the example's 22 folders differ this way). Text is compared
  before the digits that follow it, so of `P2_t1` and `P 1_t1` the first comes first. Raw and labels always
  share the order.
- **Boxes, not outlines.** A box is filled; a box wholly under smaller ones leaves no pixel (one such box in the
  example's 34,535).
- **Provenance.** The harness records the validators of the bound urls, the lists, not those of the files read
  through them.
- The address the example binds, `https://ftp.ebi.ac.uk/biostudies/fire/S-BIAD/980/S-BIAD3980/Files/` (the
  redirect target of the files service), did serve directory indexes while this was written, so a snippet that
  globs folders may read the files there too. This snippet does not use the indexes: the lists say which frames
  there are, their sizes and pixel sizes, and which of them have a table.

## Example

`examples/s-biad3980-celfdrive-mitotic-stages.yaml`: the 22 acquisition folders as 22 raws (33,543 frames), each
with an instance and a semantic label.

| raws | list | frames | grid | nm per pixel |
|---|---|---|---|---|
| 0-9 | `filelist_10x_finder.json` | 6,395 in 10 folders | 1200 x 1920 | 445 |
| 10-17 | `filelist_20x_finder.json` | 4,053 in 8 folders | 2048 x 2048 | 225 |
| 18-19 | `filelist_40x_sdc.json` | 20,988 in 2 folders | 944 x 688 | 229 |
| 20-21 | `filelist_40x_widefield.json` | 2,107 in 2 folders | 1040 x 1040 | 161.25 |

What the files hold, checked while this was written:

- **The lists** (all five, downloaded with `curl`): every table's `source_image` is a frame of an image list,
  no frame is named twice, each folder's frames state one `width`, `height` and pixel size, and each PNG's
  `parent_file` and `timepoint` agree with its name. 17,074 frames have no table.
- **All 16,469 tables** (downloaded with `curl`): 34,535 boxes, every row five fields, class ids 0 to 5, sizes
  as the list states, row counts and classes as the list's `n_boxes` and `classes_present` state; no empty
  table. Each was painted with the snippet's own code on its frame's size: one box leaves its frame (row 2 of
  `40xWidefield/20231102_06_07/whole_labels/MAX_20231102_ON_mc191_ndc80gfp02_06_R3D_t068.txt`, 9 px past the right
  edge), hence `overhang: 9` on that folder's labels and none elsewhere. Every 20th table (824), in both modes,
  equals an independent painter that tests each pixel square against each box.
- **PNG headers**: the last frame of each of the 225 positions (33 bytes by range) is 8-bit grey of the size its
  list entry states.

How it was tested (the tests are not part of the pull request, which may add one snippet directory only):

- **On the host**, through the loader and the harness's `IO`, with the lists at the files service
  (`www.ebi.ac.uk`, the example's first address, which redirects to the files now bound): 17 planes of raws 0, 7,
  10, 12, 18, 19, 20 and 21 and of their labels, compared with the same files downloaded by `curl` and decoded
  apart from the snippet (imagecodecs; the independent painter): all equal, whole and as a region. Among them
  `20231110_P01_t030.png` with its table, then `20231110_P01_t031.png` and `_t032.png`, which have none and read
  as background; a frame with a space in its name; and the frame with the overhanging box.
- **At the address now bound** (`ftp.ebi.ac.uk/biostudies/fire/…/Files/`), with `ftp.ebi.ac.uk` the only host
  allowed: raw 0 and its two labels opened as the example binds them; `20231110_P01_t030.png` (plane 29) and then
  `20231110_P01_t031.png` (plane 30) equal their `curl` copies, whole and as a region; the labels of plane 29
  hold the one box of `20231110_P01_t030.txt` (class 5: instance 1, semantic 6; 28 x 58 pixels) and those of
  plane 30, whose frame has no table, are all background.
- **Synthetic files** over the harness's range server (27 tests): natural order, regions and z slices, 16-bit
  frames, both modes, overlapping boxes, an edge on a pixel boundary, a frame without a table, an empty table,
  `count`, `images_without_table`, `overhang`, `root` and its two defaults, a path with a space, pixel sizes
  that differ or are missing; each error named above; and the retry on a stand-in `io` (each transient kind
  asked again with the waits above, eight failures raising `TransitFailure`, a 404 raised at once).
- `harness smoke` on the example, from an empty cache and with `MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk`: ok, no
  errors, 105,862,472 bytes, with the warning `dtype uint16 is not the record's ['unknown']` on each label (the
  record gives a box table no dtype).
- `harness crop` on the example (`--n 4`), same host only: 4 crops made, no errors, 110,474,708 bytes, each
  with both labels and 445 nm per pixel. They came from one plane each of raws 0 (z 226) and 3 (z 590): per
  plane one crop placed on a box (instance 1, semantic 5) and one where the sampler drew it (background only).
  `harness verify` was not run: the issue's Record block carries no licence, which verify asks for.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
