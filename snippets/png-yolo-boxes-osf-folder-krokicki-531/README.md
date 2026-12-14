# png-yolo-boxes-osf-folder-krokicki-531

8-bit PNG images of one size that lie in a folder of an OSF project (osf.io), one image per z plane, and the YOLO
box tables that belong to them in a sibling folder, filled as boxes on the pixel grid of their images. The files
are found through the OSF API's listing of the folder, which is a JSON:API document and not an HTML index:
`harness list` finds no entry in it, so no glob url can stand for the files, and the record of such a dataset
holds the url of a sample only. The binding's url is the page of the project's storage on osf.io, the record's
`download_url`, from whose address the snippet finds the API's listing.

Written for `osf-fp2xe-apacc-pap-cell-classification` (issue #531): the APACC Pap smear slices,
`dataset_full/smear-slices/{train,test}/images/<slide>_<x>_<y>.png` (RGB, 1984x1984; 17,387 and 3,984 files) with
`labels/<slide>_<x>_<y>.txt` beside `images/`, in a project of about 100,000 files.

## What it reads

- **url**: one, with no `::` and no query, in one of two forms:
  - **the page of the project's storage in the OSF web app**, `https://osf.io/<node>/files/<provider>` (with or
    without a last `/`), which is a record's `data.download_url`; its folder is the storage root. A binding's
    urls are on the record's hosts, and for a record that names this page those are `osf.io` alone, so this is
    the form to bind. The page is the web app's shell: the same 4,207 bytes at every address of osf.io, filled
    in the browser from the API, so nothing is read from it. The project and the provider are taken from the
    address, and the root is listed at `https://api.<the page's host>/v2/nodes/<node>/files/<provider>/`. That
    rule is the OSF's and is written into this snippet (the record's provenance names the listing it gives for
    this project, `https://api.osf.io/v2/nodes/fp2xe/files/osfstorage/`). The page is fetched all the same, as the binding gives it, so
    that the harness holds the validators of the url it records for a crop.
  - **the API's listing of a folder**, `https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/`, or of
    the storage root, `https://api.osf.io/v2/nodes/<node>/files/osfstorage/`, ending with `/`: for a record whose
    urls are on `api.osf.io`. It is read once as given (its first page), which checks that it is a listing.

  Any other address raises with the two forms. The web app has no page for a folder (its
  `<node>/files/<provider>/<id>` is a file's), so a folder further down is named by `folder`, not by the page.
- **the listings**: only the images' folder (`folder`) and, for labels, the tables' folder (`tables`) are listed,
  and on the way to them the subfolders of each folder of the path (`filter[kind]=folder`). No tree is walked. A
  folder's files are asked for sorted by name, 100 a page (the API's largest), with the text of `glob` as a name
  filter, and the pages (`links.next`) are read only as far as `count` needs.
- **images**: the folder's files whose name ends `.png` and matches `glob`; 8-bit, grey (`zyx`) or RGB / RGB +
  alpha (`zcyx`, c = the samples in file order), `uint8`. All images of an array have the size and samples of
  the first; one that differs raises when its plane is read, naming the file and its size. Palette, 16-bit and
  grey + alpha PNGs raise.
- **box tables** (`tables` given): `zyx`, `uint16`, the shape of the images. Plane k is the table `<stem>.txt` of
  image k (`<stem>.png`): text rows `class x_center y_center width height`, the four numbers as fractions of the
  image's width and height (CRLF or LF, blank lines skipped). A box's edges, `(centre -+ size / 2) * image size`,
  are moved to the nearest pixel boundaries and clipped to the image; the box is filled with its 1-based row number
  (`boxes: instance`) or its class id + 1 (`boxes: semantic`). 0 is background. The largest box is painted
  first, so the smaller of two overlapping boxes is on top. A table without rows is an all-background plane (one
  the listing gives as 0 bytes is not even asked for). A row that is not five fields, or a box that keeps no
  pixel of its image, raises.
- `access` is `plane`; `voxel_size_nm` is None (neither a box table nor these PNGs, which have no pHYs chunk,
  state a pixel size).

`open_array` reads the listings and the PNG header of the first image (the file is fetched whole for it: its
plane needs all of it). `read` fetches the file of each plane it is asked for, whole, from its storage url
(`links.upload` of its listing entry); the last plane is kept, so the channels and patches of one image cost one
decoding. A label plane fetches its table and, when the table has rows, its image for the size in its header.

## Params, and how each is chosen

None needs `harness describe`: bind the url without a param and the errors say what the folders offer.

- `folder`: the images' folder as its path below the url's folder: from the storage root, which is a page's
  folder, `dataset_full/smear-slices/train/images`; below an API url of the folder above it, `images`. Left out,
  the url's folder itself. Bound without it on a folder that holds no `.png`, open fails with the folders of
  that folder (`its folders are dataset_full/, dataset_sample/` for the page here); a wrong name fails with the
  folders of the folder before it (`dataset_full/smear-slices/ has no folder 'tests'; its folders are test/,
  train/`), so a path is found level by level from the errors. Each name of the path costs one listing of
  subfolders; the listings that the arrays of a binding share are read once a process.
- `glob`: fnmatch pattern over the file names (no `/`), e.g. `21123_17_*.png`. Its longest plain text before its
  last dot (`21123_17_`) is sent to the API as a filter (it keeps the names that contain it, whatever their
  case), so a glob that begins with text reads only the pages of its matches. Left out, every `.png` is taken. A
  glob that matches nothing fails with the folder's number of files and first names.
- `count`: the array is the first `count` matches in name order. A folder of thousands of files needs it (or a
  narrow glob): without it, a listing of more than 2000 files (20 requests) is refused, and the error gives the
  number of files, the first names and a glob for the first of them. Open fails when fewer files match.
- `tables` (label arrays): the tables' folder, as a path like `folder` (`labels`). A label array takes the
  `folder`, `glob` and `count` of its raw, so it holds the same images in the same order; the tables are looked
  up by stem in the folder's listing, read with the same filter until every image has its table. An image
  without a table fails at open, with the names.
- `boxes` (label arrays, needed): `instance` or `semantic`. Bound without it, open fails and says which class ids
  the first 8 tables with rows use and how many boxes each has, e.g. `0 (16 boxes), 1 (7 boxes), 2 (2 boxes),
  3 (2 boxes)` for the train tables here. `instance` needs
  no class names.
- `classes` (with `boxes: semantic`, needed then): the class names in class id order from 0. No file beside the
  tables names them, so they come from the dataset's description; a row whose class id has no name raises when
  its plane is read, with the class ids of its table.

## Known limits

- **Requests.** The API lists 100 names a request and limits the requests of a client (its documentation gives
  100 an hour for a client that is not logged in), and each listing page costs two (the HEAD and the GET of
  `io.fetch`). A job on the example binding reads 9 listings, 18 requests: the subfolders of the root, of
  `dataset_full/`, of `smear-slices/`, of `train/` and of `test/`, and the first page of the files of the two
  `images/` and the two `labels/` folders (each read once, whichever array asks first). An API url of the
  folder above `images/` would spare the three listings on the way down, but is not on the record's hosts. So an array is at most the 2000 names of 20 pages, and a whole folder of 17,387 files cannot be
  one array; bind parts of it by `glob` and `count`. A file costs files.osf.io two requests (HEAD and GET, the
  GET redirected to the object storage); tiff-osf-folder-canvas-krokicki-109 met 429 there after about 190
  requests in 5 minutes. The harness waits and asks again. While this snippet was tested (a few dozen listing
  and file requests in half an hour) no request was refused.
- **Order and subset by the server.** `count` takes the first names of the listing the API sorts (`sort=name`);
  the planes are then ordered by name as Python compares strings. The filter is the API's (`filter[name]`,
  contains, case-insensitive): the snippet matches `glob` itself on what comes back, and only the plain
  characters `A-Z a-z 0-9 _ . -` of a glob are sent.
- **Whole files.** Every file is fetched whole (`io.fetch`) and a PNG is inflated whole, so it suits images of
  some MB (these are 0.1 to 8 MB). The dataset cache keeps them, and a job without the hosts reads the listings
  and the files from there.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One size per array: no canvas. Tables are paired by stem with `.png` images only, the table's extension is
  `.txt`, and a table with more than five fields a row (polygons) raises. The fractions are taken as of the PNG
  as stored.
- The job needs the hosts `osf.io` (the page), `api.osf.io`, the files host of the project's region
  (`files.de-1.osf.io` here) and the object storage it redirects to. With `osf.io` alone, `host_not_allowed`
  names `api.osf.io`.
- **The validators of a page say nothing of the data.** `crop.json` records those of the binding's url, which
  are the web app's shell's (4,207 bytes; its ETag and Last-Modified are those of the app's build on the server
  that answers: requests of the one address minutes apart got different pairs). A changed file of the project is
  noticed where it is read (the harness asks the file's own storage url for its validators), not through the
  page. The step from the page to the API is knowledge of one site, the OSF: should it move its API or its
  page addresses, open raises (the API's answer is checked to be a listing), and the API url form remains.

## Tested on

`examples/osf-fp2xe-apacc-pap-cell-classification.yaml`: two raws `zcyx (100, 3, 1984, 1984) uint8` (the first
100 slices of train and of test) and their labels `zyx (100, 1984, 1984) uint16`.

- Train planes 0, 1 and 99 read as RGB slices with one box each (`10030_18_16000_138000` ...).
- Test planes 0 and 1 (`11363_16_10000_68000`, then `11363_16_10000_70000`, a second pair after an ordinary one):
  each raw plane equals the file downloaded with curl and decoded apart from the snippet, and each label plane
  the boxes of its table (in `labels/`, the sibling of `images/`) painted by a separate implementation: 4 boxes,
  ids 1..4, and 2 boxes, ids 1..2.
- The above was first tested with the API urls of `train/` and `test/` and `folder: images`,
  `tables: labels`, and again with the example as it is now, on the page `https://osf.io/fp2xe/files/osfstorage`
  with the paths from the root: `harness smoke` ok (the four shapes above); test planes 0 and 1 compared anew, the
  raw planes with the curl download decoded by pypng, the label planes with the separate painter; the page with
  a last `/` and the API url of `test/` with `folder: images` give the same first files.
- `folder: dataset_full/smear-slices/test/images`, `tables: dataset_full/smear-slices/test/labels` and
  `glob: 669_15_36000_7*.png` from the API's storage root: 4 images and their 4 tables, plane 3 with ids 1..11.
- `harness crop --n 4` on the page url: 4 crops, two of them placed on an annotation, and `crop.json` holds the
  page's validators. `harness verify` then finds one fault per crop, `crop.json has no licence`: the record block
  of the issue has no `license` section (the crops are otherwise as verify wants them). An overlay of
  `test/images/11363_16_34000_98000.png` shows its ten boxes on the stained cells.
- The page without `folder` (the root's folders are listed), a misspelt folder, the project's page
  `https://osf.io/fp2xe/`, a download url, a query, a `::` glob and two urls each raise as described; a job
  granted `osf.io` alone reports `host_not_allowed` for `api.osf.io`.
- An empty table, a table of blank lines, clipped and overlapping boxes, the semantic mode and every error were
  tested on an in-memory folder tree (no table of the first 100 of either split is empty).
