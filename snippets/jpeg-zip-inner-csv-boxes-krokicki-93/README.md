# jpeg-zip-inner-csv-boxes-krokicki-93

Reads **JPEG tiles of one size**, members of one zip, and the **boxes that a CSV table inside the same zip gives
for them, one row per box**. An array is either

- **the images** (`glob` alone): one tile per z plane, a colour JPEG's samples as the c axis; or
- **the boxes** (`glob`, `table` and `boxes`): the rows of each tile filled on that tile's plane, with the box's
  number among its tile's rows (`boxes: instance`) or with the id of its cell type (`boxes: semantic`).

The zip may be reached **through a download API**: the url is then the address of a JSON document whose `url` is
the zip, as the UQ RDM answers, with a link that is signed for one hour; or it is **the dataset's page in the UQ
RDM web app**, the address a record gives, from which the snippet goes to that API.

It exists because `jpeg-zip-csv-box-rows-krokicki-29`, the closest reader, wants the zip and the table as two
plain urls and the header `NAME,x1,y1,x2,y2,class`. Here the durable addresses are the dataset's page and the
API's, the table is a member of the zip, its header is `img,celltype,xmin,xmax,ymin,ymax`, and a quarter of its rows give a pair of
edges in reverse order.

## What it reads

- **URL.** Exactly one, plain (no `::`). It is read as a zip; when what is there is no zip, its first 64 KiB
  say what it is. So the same snippet reads
  - the zip itself: a plain url, or a `manual://<record>/<name>.zip` that a person dropped;
  - a JSON document whose `url` (an http(s) address) is the zip: the API address
    `https://api.rdm.uq.edu.au/datasets/<uuid>/download`;
  - **a dataset's page of the UQ RDM web app**, `https://rdm.uq.edu.au/files/<uuid>`, which is a record's
    `download_url`. The page is recognised by the `<meta name="uqrdm-app" ...>` in its head. It is an empty shell
    that the app fills in the browser, the same 1,925 bytes for every address of the site, so it names no file:
    the dataset is the `<uuid>` of the url, and the document is asked from the API of the same site,
    `https://<host>/files/<uuid>` becoming `https://api.<host>/datasets/<uuid>/download`. That rule is the UQ
    RDM's and is written into this snippet: the record's notes give the API's route, and the page's own
    script names the host (`https://api.rdm.uq.edu.au/auth`). A page of the app whose address is not
    `/files/<uuid>` raises and says so.

  A url that is none of the three raises and says what it starts with. A document without such a `url` raises
  and shows what the document says (`canDownload`, `packagingStatus`). A zip is read by range when the server
  allows it, otherwise staged whole with `io.fetch`. The job needs the hosts of all the addresses it passes:
  the page's, the API's and the store's (`rdm.uq.edu.au`, `api.rdm.uq.edu.au`,
  `uq-rdm-datasets.s3.ap-southeast-2.amazonaws.com`); one that is not granted is `io`'s `HostNotAllowed`, which
  names it.
- **`glob`** picks the tiles: an `fnmatch` pattern over member names (`*` also crosses `/`), every match one z
  plane, sorted by member name as strings (`_cropped_1-10` before `_cropped_1-2`).
- **Tiles.** Baseline or progressive JPEG, three-sample `(Y, X, 3)` or grey `(Y, X)`, as
  `imagecodecs.jpeg_decode` returns it (YCbCr becomes RGB in libjpeg). The first tile is decoded at open and its
  height, width and dtype are the array's. **Nothing is padded, cropped or resampled**: a tile that decodes to
  another size raises at `read`, naming the file and both sizes.
- **`table`** is the member name of the CSV. UTF-8 (a BOM is dropped), comma-separated, parsed with Python's
  `csv`. The header must name `img`, `celltype`, `xmin`, `xmax`, `ymin`, `ymax`, each once, in any order; other
  columns are ignored and cells are stripped of spaces. One row is one box:
  - `img` is the file name (no folder) of a tile the glob matches. A row that names no tile of the array raises
    at open, with examples, so a table is bound with the glob of its own tiles; a tile no row names is an
    all-background plane. Two matched members with one file name raise.
  - `xmin`, `xmax` are positions along the columns and `ymin`, `ymax` along the rows of the tile, in pixels from
    0 at the top left corner, written as decimals. They are **edges, not pixel indices**: they run from 0 to
    the width and the height inclusive (`xmax` is 2048.0 in 141 rows of the example's Train table and `ymax`
    1536.0 in 375).
  - **The two values of a pair come in either order, and the snippet puts them in order.** In the example
    1,749 of the 6,897 Train rows and 668 of the 3,291 Test rows have `xmin > xmax` or `ymin > ymax` (the x pair
    in 1,718 and 665 of them, the y pair in 186 and 30): a rectangle dragged leftwards or upwards. Drawn in
    order, they lie on the cells (see *Example*).
  - A box fills **every pixel it touches**: columns `floor(lower x)` to `ceil(upper x) - 1`, rows likewise
    (870 Train and 214 Test rows have a value that is not whole, e.g. 1393.43).
  - **A box without area** (`xmin = xmax` or `ymin = ymax`) touches no pixel and fills none; it keeps its
    number. The example's tables have no such row (the record expected some).
  - A value that is no finite number, or a box that reaches outside the tile (below 0, beyond the first
    tile's width or height), raises at open, naming the table line: nothing is clipped, so a table bound to
    the wrong tiles is noticed. The example has no such row.
- **`boxes`**: `instance` fills each box with its 1-based number among the rows of its tile, in table order
  (ids restart in every plane). `semantic` fills it with the 1-based position of its `celltype` in `classes`.
  Background is 0. Boxes are painted largest first, so where two overlap the smaller one is on top (of two
  boxes of one area, the later row).
- **`classes`** (with `boxes: semantic`): every value of the `celltype` column in class id order. A value the
  table uses that is not listed raises, so no box is dropped unseen; a listed value without rows is allowed.
- **Axes.** Images: `zcyx` (c = R, G, B) for colour, `zyx` for grey. Boxes: `zyx`. z is a stack of independent
  tiles in member-name order, not depth.
- **Access.** `plane`: a tile is decoded whole whatever the region; the last plane built is kept, so the c
  planes of one tile cost one decode. A box plane decodes nothing and reads nothing: the table is read at open.
- **dtype.** Images: what the decoder returns (`uint8`). Boxes: `uint16`. **Voxel size:** `None`: neither the
  table nor these JPEGs give one.

## The link, and what `io` does with it

Measured on `rdm.uq.edu.au` and `api.rdm.uq.edu.au` while testing; this is what a reviewer of the transport
should know.

- The page `https://rdm.uq.edu.au/files/<uuid>` answers 1,925 bytes of HTML and ignores `Range` (200 with the
  whole body), so `io.open` raises `NeedsFetch` and the snippet takes it with `io.fetch`. Its `ETag` and
  `Last-Modified` were the same in every answer of the test (`Last-Modified` that day, so they look like the web
  app's build), and a dataset cache keeps the page for as long as they stay. Nothing but the app's mark is read
  from it.
- The API answers a 542-byte JSON document `{id, uuid, packagingStatus, accessType, canDownload, url}`. It
  ignores `Range` (200 with the whole body), so `io.open` raises `NeedsFetch` and the snippet takes the document
  with `io.fetch`. Every answer carries another link and another weak `ETag`, so **each process gets a fresh
  link**: `io` asks for the validators again, the cache key differs, the document is fetched again. A process
  costs the API three requests (HEAD, the ranged GET whose body is not read, GET), whether the binding's url is
  the API's or the page.
- The link is signed for 3600 s (`X-Amz-Expires`) on `uq-rdm-datasets.s3.ap-southeast-2.amazonaws.com`, which
  serves it by range; `io` reads its size and validators as for any file.
- **Within one process the document is read once.** `io` keeps a url's validators, and what it fetched under
  them, for the life of a process: a second `io.fetch` of the API address returned the same file with the same
  link (checked), and nothing in `io`'s interface asks a url again. A snippet could only get another link by
  changing the address (a query added to defeat the cache), which this one does not do: that would work around
  the harness, and the issue leaves the matter to a person. **So a process reads for as long as its link lasts,
  one hour from its first open.** A read that S3 then refuses (403; `io` asks once more after 16 s) raises a
  `RuntimeError` that says so, names the link without its signature and when it was signed, and names the two
  ways on: a new process, or the zip itself as the url. All four arrays of the example share the one link.
- The zip is read as `ZipFile(io.open(<link>))`: its directory lies in the last 3.1 MB of the file (14,637 entries),
  read once per process into the job's block cache; every member is deflated, so `zipfile` inflates it and
  checks its CRC. A tile (0.4 MB on average, 0.7 MB at most) costs the 1 MiB blocks it lies in. `io.list` and `<link>::<member>`
  are **not** used on purpose: they store the directory (2.1 MB) and the members in the dataset cache under a
  key made from the signed link, which no later process can find again (one dead 2.1 MB entry per process when
  tried).
- What is left for a person to decide:
  - with a writable dataset cache, `files.json` gains one row per process for that process's signed link (`io`
    records the validators of every url it asks; read from `io`'s code, the test's cache was not writable).
    The rows are small and never matched again;
  - `crop.json` records the validators of the binding's url, which are the page's (1,925 bytes, which say
    nothing of the data) or, with the API address as the url, the document's (542 bytes, an ETag that changes with every
    answer), not the zip's (`"791bb50fd2df34a83ba564d29afdfb4d-6678"`, Last-Modified
    28 Sep 2023, 56,015,923,675 bytes);
  - `harness fetch` of the example stores the page, not the zip, so a job without the hosts (a stage from
    the raw cache) finds a host it may not ask (the API's). For that, and for jobs that read for more than
    an hour, the zip is dropped as `manual://uq-afac7f6-snpgram21-gram-stain-wsi/2197f423c591158b_SNPGRAM21_A7984.zip`
    (56 GB) and the binding's url becomes that; params stay as they are.

## Choosing params

Nothing here needs `harness describe`: what the zip offers is in the snippet's errors, which `harness smoke`
reports. `glob` is needed by every array but declared optional in `snippet.yaml`, because the loader refuses a
binding that lacks a required param before the snippet can answer it.

- `glob`: left out (or matching nothing), open fails with the zip's folders of `.jpeg`/`.jpg` members and their
  file counts, e.g. `'2197f423c591158b_SNPGRAM21_A7984/data/Tiles/Train/images/' (10920 files)`. One folder of
  tiles of one size is one array.
- `table`: with `boxes` but no `table` (or a name that is no member), the error lists the zip's `.csv`
  members. A table belongs to the tiles its rows name; bound with another folder's glob, the error says how
  many rows name files outside it, with examples of both.
- `boxes`: both fills are of the same boxes; which a binding uses, or both as two labels, follows from the
  record. With `table` but no `boxes`, the error names the two values.
- `classes`: the record's class ids in the record's order. Left out, or lacking a value, the error lists the
  table's values with their row counts, e.g. `e (292 rows), l (2999 rows)`.

## Known limits

- The step from a dataset's page to the API is knowledge of one site, the UQ RDM: the app's mark in the page and
  the two address forms. Should the site change either, open raises (the page is then no longer recognised, or
  the API's answer is shown); the API address or the zip itself as the url still read.
- One link per process, above: reads more than an hour after the first open fail, with an error that says why.
  Waiting an hour for a link to run out was not part of the test; the refusal was exercised on a mock server,
  and S3 was seen to answer 403 to a link whose signature was altered.
- The labels are boxes, not outlines: a box holds the cell and whatever lies beside it, and a box may lie
  inside another (a leukocyte on an epithelial cell; the smaller one is on top). In the tiles looked at, many
  cells of both kinds carry no box, so background 0 is "not boxed", not "no cell". Whether a binding may call
  the fill `instance` or `semantic` is a human's decision.
- A box that lies wholly under smaller boxes leaves no pixel (none in the example).
- Tiles of one size only. The same zip's `data/WSI/images/*.jpeg` (100 slides of about 20164x11821, sizes
  differ) are not for this snippet: a slide is decoded whole (about 715 MB) for any region, and the second
  size raises.
- The header names are fixed, the delimiter is a comma. Other box tables (corners as `x1,y1,x2,y2`, centre
  and size, fractions of the image) are not read. The table is a member of the zip, not a second url.
- The size and dtype of a tile are checked when it is read (the first tile at open); a box array never
  decodes its tiles beyond the first, so a box row of a tile of another size is found only by the image array.
- JPEG is lossy. CMYK JPEGs are refused. No nested zips, no member globs in the url.
- Grey tiles, a document served by range, a server without Range for the zip, the refusals, a page that is no
  dataset's and an API host that is not granted were exercised on synthetic data only (the last also on the
  real page, with a job granted `rdm.uq.edu.au` alone: `host_not_allowed` names `api.rdm.uq.edu.au`).

## Example

`examples/uq-afac7f6-snpgram21-gram-stain-wsi.yaml`: SNPGram21 (University of Queensland), one BagIt zip of
56 GB behind the RDM download API. The binding's url is the dataset's page,
`https://rdm.uq.edu.au/files/f0062280-5d1e-11ee-80c8-11dcca6dca16`, the record's `download_url`: a binding's
urls are on the record's hosts, and `api.rdm.uq.edu.au` is not one of them. Bound are its 2048x1536 RGB `uint8` tiles of Gram-stained smears and their
box tables: `data/Tiles/Train/images/*.jpeg` (10,920 tiles; `Annotations.csv` with 6,897 rows on 3,908 of
them, 5,732 `l` and 1,165 `e`, up to 11 a tile) and `data/Tiles/Test/images/*.jpeg` (3,600 tiles; 3,291 rows on
1,403 of them, 2,999 `l` and 292 `e`, up to 14 a tile). Raws are `zcyx` (10920, 3, 1536, 2048) and
(3600, 3, 1536, 2048); the labels `zyx` on the same planes, the boxes by class (1 = `l`, leukocyte; 2 = `e`,
epithelial cell).

While testing, in one process and Train before Test: every label plane of both splits, instance and semantic
(14,520 planes each), was read through the snippet and compared with a separate reading of the tables (for
every pixel, the box of the smallest area that touches it): no difference, all 7,012 and 2,197 planes without
rows are 0, and each of the 10,188 boxes has at least one pixel of its own. Twelve image planes of each split
(the first, the last and ten drawn at random) equal a separate decode of their members. That the boxes are
`x` = column, `y` = row, and that a reversed pair is the same box written backwards, was checked on the pixels:
boxes drawn on three tiles, four in the given order and four reversed, lie on the stained cells (small boxes on
leukocytes, large ones on epithelial cells), and so do the boxes on the harness's preview of two of four crops.
`harness crop --n 4` and `harness verify` passed but for the licence, which the issue's copy of the record
does not carry. That was with the API address as the url. With the page as the url, as the example now has it,
`harness smoke`, `harness crop --n 4` and `harness verify` gave the same (smoke: the four shapes above, 8.3 MB
fetched), and the box of a preview lies on its cell.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
