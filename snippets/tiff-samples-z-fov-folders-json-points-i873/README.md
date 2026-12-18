# tiff-samples-z-fov-folders-json-points-i873

Reads **fields of view kept one folder each**, as DeepFoci's cell-line deposit (Zenodo 5549971) keeps them:

```
<zip>::U87-MG/U87_30 min PI/IR 1Gy_30min PI/0001/data_gH2AX.tif   one page, 1010 x 1362, 50 samples per pixel
                                                 data_53BP1.tif   the same
                                                 data_DAPI.tif    the same
                                                 labels.json      {"points_53BP1": [[530, 314, 14], ...],
                                                                   "points_gH2AX": [[549, 287, 13], ...]}
```

Each channel is one **single-page TIFF whose samples per pixel are the z planes** (axes `YXS`, the way MATLAB
writes a 3D array: 50 samples = 50 optical sections), and `labels.json` holds **3D points per key**. Two things
no other snippet does: a JSON file is paired with the images **of its own folder** (every folder uses the same
four file names, so neither file name nor stem pairs them), and the channel files of a folder are presented as
one array with a `c` axis.

Urls are zip members (`<zip url>::<member>`), plain urls, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`, names may hold
spaces). Each glob stands for its matches sorted by name; urls are kept in binding order. A file's folder is
its url without the file name. A file named twice raises.

## Image form: `urls: [<channel TIFFs or globs>]`, `params.channels`

- **Array.** `czyx (C, N * nz, ny, nx)` for N folders: c is the files `channels` names, in that order; a
  folder's z planes are the samples of its files; the folders follow each other along z in the order their
  first file comes in the urls (name order under one glob). Plane `Z` is plane `Z % nz` of folder `Z // nz`.
  Values and dtype are the files' own.
- **What the run means.** Every plane of the array is one whole plane of one field of view; y and x are never
  shared between folders and nothing is fill. z is real inside a folder's nz planes; planes `k * nz - 1` and
  `k * nz` belong to different fields of view, so only a box deeper than one plane that crosses a multiple of nz
  holds two of them (as in `nifti-volumes-z-run-zip-glob-i861`). Urls that name one folder give that field of
  view alone, `(C, nz, ny, nx)`.
- **One shape and dtype per array.** `open_array` reads the listing and the first file's header. Every other
  file is checked against it when a read reaches it and raises, naming the file and both layouts, if it differs.
- **What is refused.** A TIFF that is not one page in one series with axes `YXS`, the samples of a pixel stored
  together (planar configuration 1), in strips. The error says what the file is.
- **Reading.** A box costs the strips that hold its rows in the files of its channels and folders: all z planes
  of those rows come with them (they are the samples), no other row does. The strips of one file that a read
  needs and that follow each other in the file are read in one piece, so a 256-row box of the example is one
  range of about 12 MB (16 strips of 16 rows) and not 16 requests. Decoded strips are kept (320 MiB), so the
  other planes of a box just read cost nothing. A stored zip member or a plain file is read by range; a deflated
  member is staged whole with `io.fetch`. `access` is `chunk`.
- **Voxel size** is `None`: these TIFFs carry no resolution tags.

## Label form: `urls: [<JSON files or globs>]`, `params.images`, `keys`, `order`, `first_index`

- **Pairing.** The fields of view are the folders of `params.images` (the urls of the image array, copied), in
  that order, each with the one JSON file the urls name in the same folder. An image folder without a JSON file,
  a JSON file without images beside it, or two JSON files in one folder raise at open, naming up to three.
- **Array.** `zyx (N * nz, ny, nx)` `uint8` on the grid the first image's header gives (no pixel is decoded):
  plane `Z` holds the points of folder `Z // nz` whose plane is `Z % nz`. `access` is `plane`: a plane costs
  its folder's JSON file (a few kB), so the harness can look over a whole plane for a point.
- **The file.** One JSON object; every key holds a list of `[a, b, plane]` triples of numbers (a single bare
  triple is read as one point, as MATLAB's `jsonencode` writes a list of one). Anything else raises.
- **Values.** The voxel that holds a point of key number k of `params.keys` (from 1) is k, every other voxel 0
  (bind as `semantic`). It is a points table: 0 is "no point here", not background. A key that is not listed
  is not read. A file may lack some of the listed keys (they mark nothing there); a file with none of them
  raises and lists its keys, so a misspelt key is noticed. Two points of one key in one voxel mark it once;
  of two keys, the later key's id stays, which is why keys whose points coincide are bound one label each.
- **Placement.** `order` says which of the first two values is the column; the third is always the plane.
  `first_index` is taken off all three, and a value is floored to its voxel.
- **A point outside the grid raises**, at open for the first file and when a plane of it is read for the
  others, with the file, the point and the extents of every key. `max_outside: n` lets up to n points of one
  file lie outside; they mark nothing.

## Choosing params

Everything is chosen from this snippet's own errors (`harness smoke` shows them) and `harness list`; nothing
needs `harness describe`.

- `channels` (image): bind without it and the error lists what the urls match, e.g. `The urls name 1044 file(s)
  in 348 folder(s), with the file names 'data_53BP1.tif' (in 348), 'data_DAPI.tif' (in 348), 'data_gH2AX.tif'
  (in 348)`. List the names in the order c should have.
- `images` (label): the `urls` of the raw the label pairs with, copied. It is what makes the array a label.
- `keys`, `order`, `first_index` (label): bind without them and the error states what the first file offers:

  ```
  params.keys must list the JSON keys whose points are marked, in id order ...; got None. The first JSON file,
  ...::U87-MG/U87_30 min PI/IR 1Gy_30min PI/0001/labels.json, has the keys ['points_53BP1', 'points_gH2AX'].
  The grid of its folder's images is 50 planes x 1010 rows x 1362 columns; key 'points_53BP1': 271 point(s),
  first values 246..1035, second values 182..875, third values (the plane) 13..37; points outside the grid
  under each order/first_index: column-row/0: 0, column-row/1: 0, column-row/2: 0, row-column/0: 7,
  row-column/1: 7, row-column/2: 7; key 'points_gH2AX': ...
  ```

  The order that keeps the points inside is the one where the grid is not square. `first_index` is 0 or 1 by
  the writer's convention, but check it: a choice that puts points outside in some file is wrong (the error of
  that file gives its extents), and where the extents leave two choices the pixels decide, the mean of the image
  at the points being highest for the right one. In the example it is neither 0 nor 1 but 2 (Tested on).
- `max_outside` (label): leave it out; raise it only to what an error reports for a few stray points next to
  the edge. Many points outside is a wrong `order` or `first_index`.

## Known limits

- The joint in z, above. Folder names are not exposed: the folder of plane `Z` is the `Z // nz`-th of the
  listing (`harness list <url with its glob>`).
- Files are checked against the first when read, not at open, and a label takes its grid from the first image
  alone: a folder of another shape fails when its image is read, and its label plane is on the first grid
  until then.
- Only the first JSON file is looked at when a label is opened. A point outside, a file that is not such an
  object or a file with none of the listed keys is found when a plane of it is read.
- A read of one plane decodes every sample of its rows; a whole plane decodes its whole file (137 MB in the
  example) and holds it.
- One point is one voxel; there is no disc or blob around it.
- Tested on synthetic files over a local range server only: deflated zip members, a single folder, a channel
  subset and order, strided and negative indices, `row-column`, `first_index` 0 and 1, `max_outside`, floats,
  a bare triple, a missing key, and the errors above. An HTTP directory glob and plain urls were not run.

## Tested on

`zenodo-5549971-deepfoci-cell-lines-irif` (examples/): `cell_lines_U87.zip` (348 folders) and
`cell_lines_NHDF.zip` (331), every folder with the same four files; the TIFF members are stored, not deflated.

- **Images.** Headers of 12 files in 8 folders of both zips (the 4 fields of view below, the first NHDF folder
  and the 3 other folders the crops fell in): all one page `YXS` uint16
  1010 x 1362 x 50, LZW, 64 strips of 16 rows, written by MATLAB. For U87 `IR 1Gy_30min PI/0001` (the record's
  sample) the snippet's reads equal tifffile's decode of the whole page, moved to `zyx`: a 256 x 256 box of each
  channel, a 32-plane box at the bottom right corner, a whole plane, and a strided box over two channels.
- **Annotations.** 116 of the 679 `labels.json` files were read (57 U87, 59 NHDF, spread over all 20 dose
  folders; Zenodo's rate limit ended the survey there): every one is an object with exactly `points_53BP1` and
  `points_gH2AX` (no colocalized key, in NHDF neither), no key is empty, all values are whole numbers: 26,393
  and 40,921 points. 30 points repeat a point of their key, and 660 voxels hold a point of both keys, hence one
  label per key. For the sample folder the label holds 278 marked voxels for 279 gH2AX points (one repeated)
  and 271 for 271 53BP1 points, each at `[plane - 2, row - 2, column - 2]`.
- **`order: column-row`.** The first value reaches 1362 and the second 1011 over the 116 files. On the pixels
  of 4 fields of view (U87 1 Gy 30 min 0001 and 8 Gy 8 h 0011, NHDF 2 Gy 8 h 0006 and 0.5 Gy 30 min 0003; the
  points of a key on that key's channel) the mean at the points is 130 to 228 as `[column, row]` and 97 to 109
  as `[row, column]`, the volumes' means being 94 to 103; for the sample, mirrored in rows, columns or z it is
  100 to 121 and moved 15 px 111 to 118.
- **`first_index: 2`.** Over the 116 files the values run 3..1362, 2..1011 and 2..51 on a grid of 1362 columns,
  1010 rows and 50 planes: taken as 2-based no point is outside, as 1-based (MATLAB) 287 are, as 0-based 354.
  The pixels say the same in each of the 4 fields of view: the mean at the points is 228 with 2 against 201
  with 1 and 200 with 3 (NHDF 0006, 53BP1; 185, 165, 163 for its gH2AX; 159, 144, 145 for U87 0011; 130, 118,
  118 for NHDF 0003; 156 with 2, 141 with 1, 122 with 0 for the sample's gH2AX), and the brightest voxel of the
  3x3x3 mean around a point is at value - 2 more often than anywhere else on every axis (in z for 162 to 280
  points of a file, against 15 to 81 at value - 1). The deposit does not say why its points are numbered from 2.
- **Harness.** `smoke` ok from an empty cache, 22,559,980 bytes: raw `[3, 17400, 1010, 1362]` and
  `[3, 16550, 1010, 1362]`, labels `[17400, 1010, 1362]` twice and `[16550, 1010, 1362]` twice; the only
  warnings are that the record gives the labels no dtype. `crop --n 4`: 4 of 4 made, none rejected for content
  or overlap, 89,669,834 bytes (16 to 18 MB a crop after the first: one file's header and the 16 or 17 strips of
  its rows), from folders 0, 176 and 297 of U87 and 258 of NHDF, channels DAPI and 53BP1. The two crops placed on an
  annotation hold 9 gH2AX and 12 53BP1 points, and 3 and 2; the two placed as drawn hold none (planes 22 and 27
  of fields whose points lie elsewhere). In the overlay of the first (DAPI, U87 folder 0, plane 22) the points
  lie inside the nucleus. `verify` reports one error, the same for each crop: `crop.json has no licence`; the
  issue's Record block carries no licence field. Zenodo answered most requests of these runs with 429 (its rate
  limit is per address), which `io` waits out: the crop job took 15 minutes (with other reads of mine on the
  same address).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
