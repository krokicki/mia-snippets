# jpeg-png-osf-folder-krokicki-346

Greyscale 8-bit JPEG and PNG files of one height and width that lie in a folder of an OSF project (osf.io), one
file per z plane (`zyx`, uint8). The files are found through the OSF API's listing of the folder, which is a
JSON:API document and not an HTML index: `harness list` finds no entry in it, so no glob url can stand for the
files, and the record of such a dataset holds the urls of a sample only. `threshold` reads a mask whose edges hold
values between 0 and 255 as 0 and 1.

Written for `osf-uzxpc-al-wire-pitting-corrosion-xct` (issue #346): `Images/` and `Masks/` with 100 files each
under the same names, X-ray CT slices of an aluminium wire and the masks of its corrosion pits, from two scans
whose slices differ in width.

## What it reads

- **url**: one, without `::` (the pattern for the files goes in `glob`). Either
  - the page of a project's storage, `https://osf.io/<node>/files/<provider>`, e.g.
    `https://osf.io/uzxpc/files/osfstorage`: what a record gives as `download_url`, and the one to bind, because
    a binding's urls must be on the record's hosts and `api.osf.io` is seldom one of them. The snippet fetches the
    page (so the validators of a crop's source are the bound url's), sees that it is an HTML document, and asks
    the API of its host for the listing: `https://<host>/<node>/files/<provider>` is
    `https://api.<host>/v2/nodes/<node>/files/<provider>/`. The page is the same document for every project (the
    web app fills it in the browser), so the node and the provider are read from the url, and a node or provider
    that does not exist is the API's 404; or
  - the API's listing of a folder: `https://api.osf.io/v2/nodes/<node>/files/<provider>/` for all files of a
    project's storage, or `.../<provider>/<folder id>/` for one folder, where the record's hosts include the
    API's.
- **the listing**: the API url is fetched and every page of it read (`links.next`; the API sends 10 entries a
  page). A subfolder is listed through its `relationships.files` link, 100 entries a page, when a path in it can
  match `glob` or `partner`: when its path begins as one of them does before its first wildcard. A file's path
  is its names below the bound folder, `Images/1100Al_s060_98RH03_02Jy20_1f_165.jpg`.
- **the files**: what a file is its first bytes say, not its name. A JPEG of one 8-bit component (baseline or
  progressive) or a greyscale 8-bit PNG (colour type 0) is decoded to `(height, width)` uint8. A colour, palette,
  alpha or 16-bit file raises, saying what it is; so does a file that is neither format.
- **the array**: `zyx`, `(files, height, width)` uint8, the height and width being `size`. Plane z is file z,
  its pixels unchanged; nothing is padded, cropped or resampled, so a file of another size raises when its plane
  is read. `access` is `plane`, `voxel_size_nm` is None (a JFIF density is a print size, and the PNGs carry
  none).

`open_array` reads the listing and the first file (for its header). `read` fetches the file of each plane it is
asked for, whole, and decodes it; the last plane is kept, so the patches of one image cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each, e.g.
  `Images/ (100 files: 1100Al_s060_98RH03_02Jy20_1f_165.jpg, ...), Masks/ (100 files: ...)`. Choose a pattern
  that takes one kind of file: `Images/*.jpg` for the images, `Masks/*.jpg` for their masks. A glob that matches
  nothing gets the same list.
- `partner` (optional): the glob of the other array of a raw and its labels, whose files have the same names in
  another folder: `Masks/*.jpg` on the images, `Images/*.jpg` on the masks. A file is kept only when the partner
  glob matches a file of the same name (the last part of the path), and the planes are ordered by name (as
  strings). Give it on both arrays, each with the other's glob: they then hold the same names in the same order,
  whatever one folder holds that the other does not. The two globs must have no file in common, and neither may
  match two files of one name; each raises, naming the files. Without it the planes are every match of the glob,
  ordered by path.
- `size` (needed): `[height, width]` that every file of the array has. Bound without it, open fetches every
  file of the array, reads its header and fails with each height and width found, the number of files that have
  it and their first names:
  `the 100 files of the array have 2 sizes (height x width): 1014x992 (57 files: Images/1100Al_s060_98RH03_02Jy20_1f_165.jpg, ...); 1014x988 (43 files: Images/1100Al_s060_98RH03_29Jn20_2g_190.jpg, ...)`.
  An array has one shape, so files of several sizes are bound as several arrays, each with a glob that takes the
  files of one size; the names in the error show what tells them apart (here the scan: `Images/*_1f_*.jpg` and
  `Images/*_2g_*.jpg`). When all files have one size the error ends `size: [H, W]`. A raw and its labels take
  the same size. A file of another size raises when its plane is read (the first file at open), with the same
  statement of sizes.
- `threshold` (optional): a whole number from 1 to 255, for a mask. A pixel is read as 1 where the file's decoded
  value is at least the threshold and as 0 elsewhere, so the array holds 0 and 1 only. Give it when the record
  says the mask is binary (two classes, e.g. 0 and 255) but holds more values: a mask that was smoothed, resized
  or saved as JPEG has values between its two along the edges of its objects, and every one of them would
  otherwise be read as an id of its own. 128, the middle of 0 and 255, puts each on the nearer side. Without it
  the decoded values are returned unchanged, as a raw image needs them.
- `count` (optional): the number of planes the array must have; open fails on another number, so a changed
  folder is noticed instead of shifting z. smoke's `shapes` gives it.

## Known limits

- **Requests.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET is
  redirected to the object storage), in every job that reads it, cached or not. Files are fetched one after
  another. A page url costs osf.io two requests a process (the page's HEAD and, when it is not cached, its
  GET). While this snippet was written files.osf.io answered some 600 requests in 8 minutes and refused none;
  `tiff-osf-folder-canvas-krokicki-109` met its limit (429 after about 190 requests, for about 5 minutes), which
  the harness waits out. The measurement without `size` and a job that reads every plane are the ones that could
  meet it; a job that reads a few planes does not.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. This spares
  osf.io a request per read. The job needs the hosts `api.osf.io`, `files.osf.io` and the storage host the
  latter redirects to, and `osf.io` for a page url: whatever the binding's url, the listing and the files are
  on these hosts, and a job without one of them fails with `host_not_allowed` naming it.
- **The page url is a project's storage only**: `https://<host>/<node>/files/<provider>`, with or without a
  final `/`. One folder of it is chosen by a `glob` that begins with the folder's path (the other folders are
  then not listed); the address of a folder's or a file's own page is not read. The page's ETag is that of the
  web app's build, not of the project's files, so it says nothing about a changed folder: `count` and `size` do.
- **Whole files.** Every file is fetched whole (`io.fetch`) and decoded whole: neither format can be read by
  region, and it suits files of a few MB at most. The dataset cache keeps them, and a job without the hosts
  reads the listing and the files from there.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- **z is the file's place in the name order**, not a depth: the files of a folder need not be neighbouring
  slices, or of one scan.
- One url, one folder tree; at most 200 listing pages. Partners are told by file name in two folders, not by
  name ending in one folder (`<stem>.tif` and `<stem>_masks.tif`).
- One height and width per array: nothing is padded, cropped or resampled, and a folder of several sizes takes
  an array for each. The measurement without `size` fetches every file of the array. No colour, no 16-bit
  files.
- `threshold` gives 0 and 1 for one cut; a mask of several classes is not read by it.

## Tested on

`examples/osf-uzxpc-al-wire-pitting-corrosion-xct.yaml`: one raw and one label array per scan, `zyx
(57, 1014, 992)` and `(43, 1014, 988)` uint8, bound by the storage page `https://osf.io/uzxpc/files/osfstorage`
(the record's `download_url`; the first binding named the API's listing, and the test crops refused it:
`host 'api.osf.io' is not one of the record's hosts ['osf.io']`). Every plane of the four arrays was read and
compared with the decoded file, each file's sha256 with the one its listing entry states, and every label plane
holds 0 and 1 only, with 78 to 812 pixels of 1.

What the files turned out to be, against the record (which sampled one pair):

- **Two sizes.** The 57 files of scan `02Jy20_1f` are 1014x992, the 43 of scan `29Jn20_2g` 1014x988, images and
  masks alike; hence `size`, and one array per scan.
- **PNG masks named `.jpg`.** All 100 images are JPEG. The 57 masks of scan `1f` are greyscale 8-bit PNGs named
  `.jpg` (`Masks/1100Al_s060_98RH03_02Jy20_1f_165.jpg`, 1542 bytes, starts `\x89PNG`); the 43 of scan `2g` are
  JPEGs. Hence the format is read from the first bytes.
- **Masks of more than two values.** Each mask holds 18 to 55 values, those between 0 and 255 on the edges of
  the pits: stored in the PNGs, from the decoding in the JPEGs. The sample mask holds 45 values, 337 pixels of
  255, 87 from 128 to 254 and 106 from 1 to 127 (the record's counts), and reads with `threshold: 128` as 424
  pixels of 1 and 0 elsewhere.
