# jpeg-png-s3-list-class-canvas-i791

The RGB pictures of one folder of an S3 bucket, one file per z plane (`zcyx`, R, G, B as c) on a canvas the
binding gives, and the class that the folder's name stands for as a label on the same planes (`zyx`). The files
are JPEGs and PNGs whatever their names end in, and they are found through the bucket's ListObjectsV2 listing:
the bucket has no directory index (a GET of the folder is 403), so `harness list` and a glob url cannot stand
for them, and the listing has no Content-Length, so it is not read by range.

Written for `gigadb-100883-multistage-malaria-cell-crops` (issue #791): 31,333 single-cell crops of Giemsa
blood smears in class folders (`.../test/ring/a1011_28.tif`), every file named `.tif` and none a TIFF, each
of its own height and width, with the folder's name as the only label. `image-tiles-glob-i403` reads such a
file but cannot list a folder, has no canvas and makes no class label; `jpeg-tiles-canvas-glob-krokicki-58` is
JPEG only, reads every file's header at each open and needs every url written out.

## What it reads

- **url**: one, the listing of a folder:
  `https://<host>/<bucket>/?list-type=2&prefix=<folder path>/&max-keys=1000` (a record's `download_url`
  `https://<host>/<bucket>/<folder path>/` split into the bucket's endpoint and the prefix). It must hold
  `list-type=2`, and its prefix must be a folder's path, ending in `/`. No `::`.
- **the listing**: an XML document (`ListBucketResult`) of at most 1000 keys a page, sent chunked. Each page is
  taken whole with `io.fetch`; while a page says `IsTruncated`, the next is the url with
  `&continuation-token=<NextContinuationToken, percent-encoded>`, up to 200 pages. A listing whose keys are
  encoded (`encoding-type=url`) and one cut short without a token (ListObjects v1) raise.
- **the files**: the keys directly in the folder (none in a folder below it) that `glob` matches, sorted; file
  k is plane k. A file's url is the listing's url up to its `?`, then the key, percent-encoded. Each file is
  fetched whole when a plane of it is read (they are a few kB) and told apart by its first bytes:
  - a JPEG of 3 components, 8 bits: its R, G, B samples as the decoder gives them;
  - an RGB PNG, 8 bits: its samples as stored;
  - an RGB PNG with alpha, 8 bits: its R, G, B samples as stored. The alpha sample is left out; nothing is
    blended against a background.

  Anything else raises and says what the file is: a grey or CMYK JPEG, a grey, palette or 16-bit PNG, a file
  that is neither.
- **the raw** (no `classes`): `zcyx`, `(files, 3, canvas height, canvas width)`, `uint8`. Plane k is file k
  unchanged at the top left of its plane, rows 0 to h-1 and columns 0 to w-1, and 0 beyond.
- **the label** (`classes` given): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k holds the id
  that `classes` gives the folder's name over the height x width of file k and 0 beyond. The size is read from
  the file's header (the JPEG frame header, the PNG IHDR); the label decodes nothing.
- `access` is `plane`; `voxel_size_nm` is None (neither format states a pixel size: JFIF density and pHYs are
  print densities).

`open_array` reads the listing and the header of the first file, nothing else: no other file is touched until
its plane is read. `read` returns the region it is asked for; a JPEG or PNG is decoded whole, and the last
plane is kept, so the three channels and the patches of one picture cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error of `harness smoke` says what the folder
offers.

- `canvas` (needed): `[height, width]` of every plane. Bound without it, open fetches every file of the array,
  reads its header and fails with e.g. `the 100 files of the array (49 JPEG, 51 PNG) are 70 to 191 pixels high
  and 60 to 250 wide, in 57 different sizes (height x width); the tallest is a427_17.tif (191x187), the widest
  a797_107.tif (154x250); the smallest canvas that holds them all is canvas: [191, 250]`. That measure costs
  two requests a file, and the harness sends four at a time: about 4 files a second from this host (27 s for
  100 files), so half an hour for a folder of 6,890. With `canvas` given nothing is measured: a file larger
  than the canvas raises when its plane is read (the first file at open), naming the file, its plane and its
  size. A raw and its label take the same canvas.
- `classes` (on a label): folder name -> class id, 1 to 255. The folder is the last part of the listing's
  prefix (`ring` for `.../test/ring/`), which is where a deposit of class folders keeps a picture's class.
  Give the same mapping on the label of every folder; the snippet takes the id of the folder its own url
  lists, and a folder the mapping does not name raises with the folder's name and the names it holds. Leave
  it out on a raw. The label takes the url, `canvas`, `glob` and `count` of the raw it pairs with.
- `glob` (optional, default `*`): fnmatch pattern over the names directly in the folder. Needed only where a
  folder holds something else beside its pictures; a file that is no picture names itself when it is read. A
  glob that matches nothing lists the folder: the number of files, the first names, the name endings.
- `count` (optional): the number of planes the array must have; open fails on another number with the same
  list. smoke's `shapes` gives it.

A url whose prefix is a folder of folders holds no file itself: the error lists the folders below it with the
number of files under each, e.g. `below it are the folders gametocyte/ (100 files), leukocyte/ (100 files),
...`, each of which is bound by a url of its own.

## What the example was tested on

Every image file of the deposit was read while the snippet was written (headers, and a decode of each):

| | files | what they are |
|---|---|---|
| all `1_multistage_malaria_classification/` and `3_babesia_classification/` folders but the leukocyte ones | 9,890 | baseline JPEG, 3 components |
| `1_multistage.../{train,test}/leukocyte` | 207 | 103 JPEG, 104 RGB PNG with alpha (`cell_original_*.png_<uuid>.tif`) |
| `2_Unseen_Malaria_classification/test/{Parasitized,Uninfected}` | 13,780 | RGB PNG |
| `2_Unseen_Malaria_classification/train/{Parasitized,Uninfected}` | 7,456 | copies of the files of `1_multistage.../{train,test}/*/` (same names, same ETags) |

The example binds 18 folders, each as a raw and its label, with these canvases (largest height, largest width
of the folder) and counts:

| folder | files | canvas |
|---|---|---|
| `1_multistage.../train/` gametocyte, leukocyte, red_blood_cell, ring, schizont, trophozoite | 44, 107, 5000, 253, 79, 1373 | [194, 184], [212, 232], [187, 207], [240, 196], [217, 211], [255, 231] |
| `1_multistage.../test/` gametocyte, leukocyte, red_blood_cell, ring, schizont, trophozoite | 100 each | [185, 181], [191, 250], [153, 180], [178, 169], [199, 190], [185, 201] |
| `2_Unseen.../test/` Parasitized, Uninfected | 6890, 6890 | [385, 364], [235, 238] |
| `3_babesia.../train/` RBCell, babesia_ours | 600, 600 | [311, 376], [559, 534] |
| `3_babesia.../test/` RBCell, babesia_ours | 500, 500 | [278, 300], [478, 489] |

Not bound, and read by the snippet all the same: `2_Unseen.../train/Parasitized` (2149, [255, 231]) and
`train/Uninfected` (5307, [212, 250]), whose pictures are the multi-stage ones over again, and
`1_multistage.../difficult` (441, [212, 240]), which has no class.

Read back and compared with a separate download and decode of the same file: `test/ring/a1011_28.tif` (JPEG,
127x117, the record's sample), the tallest, widest and last file of that folder; `test/leukocyte/a1042_52.tif`
(JPEG, 119 high x 95 wide, plane 0) and two RGBA PNGs of that folder, one of them partly transparent; and planes
0, 999, 1000, 3456 and 6889 of `2_Unseen.../test/Parasitized` (PNG; the listing of 7 pages). Each label plane
held the folder's id over the file's height x width and 0 beyond.

## Known limits

- **The 0 beyond a picture is not data.** A plane is as large as the largest picture of its folder, and most
  pictures are much smaller: in `2_Unseen.../test/Parasitized` (canvas 385x364) the median picture is 133x133
  and fills 13% of its plane, in `test/ring` (178x169) 51%. A 256x256 crop of such a plane is mostly 0. The
  label says where the picture is: it is nonzero exactly over the file's height x width.
- **The label is a class of the whole picture**, painted as a rectangle. It outlines no cell: the corners of a
  crop around a round cell, and the black surround of the NLM pictures, carry the id too.
- **The folder's name is the class.** `classes` maps the last part of the prefix and nothing else; a deposit
  that keeps the class elsewhere (a table, a part of the file name) needs another snippet.
- **Alpha is dropped.** Of the deposit's 104 RGBA PNGs, 78 are opaque throughout; 26 have alpha below 255 on
  up to 15% of their pixels, and where alpha is 0 the stored colour is black, which is what the raw shows.
- **Sizes are checked plane by plane.** With `canvas` given only the first file's header is read at open; a
  file that is larger, or of a kind the snippet does not read, raises when its plane is read. The measure made
  without `canvas` fetches every file of the folder (about 4 a second), which the dataset cache then holds.
- **JPEG samples are the decoder's.** A JPEG is lossy and its R, G, B come from libjpeg's colour conversion;
  nothing else is done to them.
- **One listing, read at open.** The planes are the listing's keys at the time of the open; `count` notices a
  folder that changed. A listing of more than 200 pages (200,000 keys) raises.
- **One folder per array.** Files in folders below the bound one are never planes; each class folder is an
  array of its own.
