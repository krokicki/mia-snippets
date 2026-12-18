# png-osf-folder-canvas-i767

Grey PNG files of differing height and width that lie in the folders of an OSF project (osf.io), one file per z
plane (`zyx`), each on a canvas the binding gives, values unchanged. The files are found through the OSF API's
listing of a folder, which is a JSON:API document and not an HTML index: `harness list` finds no entry in it, so
no glob url can stand for the files, and the record of such a dataset holds the urls of a sample only.

Written for `osf-xmury-omnipose-worm-high-res` (issue #767): the Omnipose high-resolution worm set, `train/` and
`test/` with `<n>.png`, `<n>_masks.png` and (train only) `<n>_flows.tif`, 59 image/mask pairs of 59 different
sizes. It is `tiff-osf-folder-canvas-krokicki-109` for PNG, with the listing and the `pair` of
`png-osf-folder-glob-i470`, which reads files of one size only and raised on every plane that differs from its
array's first file.

## What it reads

- **url**: one, the API's listing of a folder, `https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/`
  (the record's `download_url`), or of a whole storage, `.../files/<provider>/`. The page of a project's storage
  in the OSF web app, `https://osf.io/<node>/files/<provider>`, is taken too, for a record whose `download_url`
  is that page: it lists nothing itself (the same 4 kB for every project), so the snippet takes `<node>` and
  `<provider>` from it and asks the API for the storage's listing; the page is fetched once an open, since the
  harness records the validators of a bound url. No `::`: the pattern for the files goes in `glob`.
- **the listing**: every page of it is read (`links.next`); an API url is fetched as it is given, and the API
  sends 10 entries a page unasked, so a folder that holds many entries itself is bound with `?page[size]=100`
  at the end of such a url. A subfolder is listed through its `relationships.files` link, 100 entries a page,
  when a file the array needs can lie in it: when its path begins as `glob`, or the partner side of `pair`, does
  before its first wildcard. A file's path is its names below the bound folder, `train/50_masks.png`.
- **the files**: PNGs of one grey sample per pixel, 8 or 16 bits (PNG colour type 0). Colour, alpha, a palette, a
  transparent grey (tRNS) and 1-, 2- and 4-bit files raise, as does a file that is no PNG, each naming the file
  and what it is. All files of an array have one bit depth, the first file's.
- **the array**: `zyx`, `(files, canvas height, canvas width)`, `uint8` or `uint16`. Plane z is file z: its
  pixels unchanged in the centre of the plane, at row `(height - h) // 2` and column `(width - w) // 2`, and 0
  around them. Nothing is cropped, resampled or renumbered: a mask's values are the file's (ids stored as 127 and
  255 stay 127 and 255). `access` is `plane`; `voxel_size_nm` is None (nothing in such a file states a pixel
  size; a pHYs chunk, when there is one, is a print density).

`open_array` reads the listing and the header of the first file (the file is fetched whole for it, so that a job
without the hosts can open the array from the dataset cache). `read` fetches the file of each plane it is asked
for, whole, decodes it whole (a PNG's rows are one deflate stream, each filtered against the row above) and
returns the region asked for. The last plane is kept, so the patches of one image cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error of `harness smoke` says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each, e.g.
  `test/ (23 files: .DS_Store, 0.png, 0_masks.png, 11.png, ...), train/ (145 files: .DS_Store, 13.png,
  13_flows.tif, 13_masks.png, ...)`. Choose a pattern that takes one kind of file: `train/*[0-9].png` for images
  whose names end in a digit, `train/*_masks.png` for their masks. A glob that matches nothing gets the same list
  (of the folders it could match in; the others are named as not listed).
- `pair` (optional): `[this, other]`, the form of this array's files and that of their partners: two paths with
  one `*` each, which stands for the stem that a file and its partner share. `['train/*.png',
  'train/*_masks.png']` on the images and `['train/*_masks.png', 'train/*.png']` on the masks pair by name
  ending; `['Images/*.png', 'Masks/*.png']` pairs by folder; both may differ. Every file the glob matches must be
  of the form `this`; it is kept only when the listing holds `other` with the same stem, and the planes are
  ordered by stem (as strings). Give it on both arrays of a raw and its labels: they then hold the same stems in
  the same order. Without it every match of the glob is a plane, ordered by path, and the order of an image
  array and a mask array differs (`4.png` sorts before `44.png`, `4_masks.png` after `44_masks.png`). With
  `pair`, a plane is read only when its file and its partner have one height and width (the partner's header is
  read for it), since each is centred by its own size. A `pair` that fits no file, or finds no partner, says so
  with the first file and the partner it looked for.
- `canvas` (needed): `[height, width]` of every plane. Bound without it, open fetches every file of the array,
  reads its header and fails with the range of the heights and widths, the tallest and the widest file, and
  `canvas: [H, W]`, the smallest canvas that holds them all, e.g. `the 11 files of the array are 393 to 1915
  pixels high and 948 to 2048 wide, in 11 different sizes (height x width); the tallest is test/26.png
  (1915x948), the widest test/16.png (1666x2048); the smallest canvas that holds them all is canvas: [1915,
  2048]`. A raw and its labels take the same canvas. A file larger than the canvas raises when its plane is read
  (the first file at open), with the same statement.
- `count` (optional): the number of planes the array must have; open fails on another number and says how many
  files the glob matches and how many `pair` keeps. smoke's `shapes` gives it.

## Known limits

- **The 0 around a file is not data.** A plane smaller than the canvas has a border of zeros, in the raw and in
  its labels alike; a crop near the border shows it (the smallest file of the example, test/76.png of 393x1282,
  fills 13% of its 1915x2048 plane). Nothing in the array says where a file ends: it is found from the file's
  size and the placement rule above.
- **Sizes are checked plane by plane.** With `canvas` given, only the first file's header is read at open;
  another file's size, bit depth and partner are checked when its plane is read.
- **Rate limits.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET is
  redirected to the object storage), and the host allows a number of requests in a time:
  `tiff-osf-folder-canvas-krokicki-109` met its 429 after about 190 requests, for about 5 minutes. The harness
  waits and asks again. The example's files, fetched one after another, took 1 to 3 seconds each (87 of the 118
  were timed: 123 s together, none waited for); a job that reads a few planes takes seconds. Files are fetched
  one after another for this reason.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. This spares
  osf.io a request per read. The job needs the hosts `api.osf.io`, `files.osf.io` and the storage host the
  latter redirects to, and `osf.io` for a storage page url or a file whose entry has no `links.upload`.
- **Whole files.** Every file is fetched whole (`io.fetch`) and decoded whole, so it suits files of a few MB
  (the example's largest is 3.4 MB, 2048x2048). The dataset cache keeps them, and a job without the hosts reads
  the listing and the files from there.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. A partner is looked for in the same listing: in the bound
  folder's tree, not in another project or storage provider.
- Grey only: no colour or alpha samples, no palette, no bit depth below 8, no fill value other than 0.
- Ids are not made consecutive. The example's masks store the worms of an image spread over 1..255 (two worms as
  127 and 255), and some leave a step out (train/5_masks.png holds 64, 191 and 255); each value is one worm.

## Tested on

`examples/osf-xmury-omnipose-worm-high-res.yaml`: raw and labels of train/ `zyx (48, 2048, 2048) uint8`, of test/
`zyx (11, 1915, 2048) uint8`. Every plane of the four arrays was read and compared with its file decoded by pypng
and centred on the canvas, whole and as the box the file fills: all 118 equal. All 118 files are 8-bit grey PNGs
with no chunk but IHDR, IDAT and IEND, and every image has its mask's height and width. train/50.png (1653x1316)
is plane 24 of the first raw, after train/13.png (616x1500) as plane 0: rows 197 to 1849 and columns 366 to 1681
of its plane, its mask holding 0, 127 and 255. `harness smoke`, `harness describe --binding ... --planes 4` (each
id of the 8 label planes it reads is one connected component) and `harness crop --n 4` with `harness verify` pass
on it, and the overlays show the mask outlines on the worms of their images.
