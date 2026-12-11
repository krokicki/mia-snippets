# tiff-osf-folder-canvas-krokicki-109

Single-page grey TIFF files of differing height and width that lie in a folder of an OSF project (osf.io), one
file per z plane (`zyx`), each on a canvas the binding gives. The files are found through the OSF API's listing
of the folder, which is a JSON:API document and not an HTML index: `harness list` finds no entry in it, so no glob
url can stand for the files, and the record of such a dataset holds the urls of a sample only.

Written for `osf-xmury-omnipose-worm-combined` (issue #109): the Omnipose worm set, `test/` and `train/` with
`<name>.tif`, `<name>_masks.tif` and (train only) `<name>_flows.tif`, 120 image/mask pairs of 54 different sizes.

## What it reads

- **url**: one, the API's listing of a folder, `https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/`
  (the record's `download_url`). No `::`: the pattern for the files goes in `glob`.
- **the listing**: the url is fetched as given and every page of it read (`links.next`). A subfolder is listed
  through its `relationships.files` link, 100 entries a page, when a path in it can match `glob`: when its path
  begins as the glob does before its first wildcard. A file's path is its names below the bound folder,
  `test/celegans_bbc010_73.tif`.
- **the files**: single-page TIFFs with one sample per pixel (YX), any dtype and compression tifffile reads; all
  files of an array have one dtype, the first file's. A file with several pages or with colour samples raises.
- **the array**: `zyx`, `(files, canvas height, canvas width)`. Plane z is file z: its pixels unchanged in the
  centre of the plane, at row `(height - h) // 2` and column `(width - w) // 2`, and 0 around them. Nothing is
  cropped or resampled. `access` is `plane`, `voxel_size_nm` is None (the files carry only a 72 dpi print size).

`open_array` reads the listing and the header of the first file. `read` fetches the file of each plane it is asked
for, whole, and decodes it; the last plane is kept.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each, e.g.
  `test/ (120 files: c_elegans_wormpose_1.tif, c_elegans_wormpose_11.tif, c_elegans_wormpose_11_masks.tif, ...)`.
  Choose a pattern that takes one kind of file: `*[0-9].tif` for images whose names end in a digit,
  `*_masks.tif` for their masks, `test/*_masks.tif` for one subfolder. A glob that matches nothing gets the same
  list.
- `pair` (optional): `[this, other]`, the name ending of this array's files and that of their partners:
  `['.tif', '_masks.tif']` on the images, `['_masks.tif', '.tif']` on the masks. A file `<stem><this>` is kept
  only when `<stem><other>` is in the same folder, and the planes are ordered by `<stem>`. Give it on both arrays
  of a raw and its labels: they then hold the same stems in the same order. Without it the planes are ordered by
  path, and the order of an image array and a mask array differs (`a_1.tif` sorts before `a_11.tif`,
  `a_1_masks.tif` after `a_11_masks.tif`). With `pair`, a plane is read only when its file and its partner have
  one height and width (the partner's header is read for it), since each is centred by its own size.
- `canvas` (needed): `[height, width]` of every plane. Bound without it, open fetches every file of the array,
  reads its header and fails with the range of the heights and widths, the tallest and the widest file, and
  `canvas: [H, W]`, the smallest canvas that holds them all. A raw and its labels take the same canvas. A file
  larger than the canvas raises when its plane is read (the first file at open), with the same statement.
- `count` (optional): the number of planes the array must have; open fails on another number. smoke's `shapes`
  gives it.

## Known limits

- **Rate limits.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET is
  redirected to the object storage). While this snippet was written, files.osf.io answered 429 after about 190
  requests and went on doing so for about 5 minutes; the harness waits and asks again, so reading all 120 files
  of one array (the measurement without `canvas`) took 6 minutes. A job that reads a few planes does not meet
  it. Files are fetched one after another for this reason.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. This spares
  osf.io a request per read: osf.io has a limit of its own and answered 429 for some ten minutes after the
  headers of 190 files had been read through it. The job needs the hosts `api.osf.io`, `files.osf.io` and the
  storage host the latter redirects to.
- **Whole files.** Every file is fetched whole (`io.fetch`), so it suits files of a few MB at most. The dataset
  cache keeps them, and a job without the hosts reads the listing and the files from there.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. Partners are told by name ending in one folder, not by
  folder (`images/` and `masks/`).
- No colour, no multi-page files, no fill value other than 0. The 0 around a file is not data.

## Tested on

`examples/osf-xmury-omnipose-worm-combined.yaml`: raw and labels `zyx (120, 350, 350) uint16`. Every plane of
both arrays was compared with the file read by tifffile and centred on 350x350, and every image with its mask's
size (all 120 equal). `test/celegans_bbc010_73` is plane 58: 331x150, raw 70..65057, mask ids 1..6.
