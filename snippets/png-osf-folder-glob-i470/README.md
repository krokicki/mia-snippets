# png-osf-folder-glob-i470

Grey PNG files of one height and width that lie in the folders of an OSF project (osf.io), one file per z plane
(`zyx`), values unchanged. The files are found through the OSF API's listing of the project's storage or of a
folder in it, which is a JSON:API document and not an HTML index: `harness list` finds no entry in it, so no glob
url can stand for the files, and the record of such a dataset holds the urls of a sample only. The url bound is
the page of the project's storage on osf.io, the record's `download_url`; the snippet asks the API for the listing.

Written for `osf-rjndg-ti64-fractography-sem-defects` (issue #470): SEM images of Ti-6Al-4V fracture surfaces,
`Images/<name>.png` (16-bit grey) and `Masks/<name>.png` (8-bit grey, 0 and 255), 100 pairs of 1024x1024, beside
`Models/unet.h5` and `Scripts/*.py`. It is `tiff-osf-folder-canvas-krokicki-109` for PNG, with two differences:
partners are told by folder as well as by name ending, and there is no canvas, since an array of files of one
size needs none and a file of another size is an error here.

## What it reads

- **url**: one, the page of a project's storage, `https://osf.io/<node>/files/<provider>` (`<provider>` is
  `osfstorage`): what a record of such a dataset gives as its `download_url`. A binding's urls must be on the
  record's hosts, and for such a record that is `osf.io`, not `api.osf.io`. The page lists nothing: it is the OSF
  web app, the same 4 kB for every project, which asks the API for the files in the browser. So the snippet
  takes `<node>` and `<provider>` from the url and asks the API for
  `https://api.osf.io/v2/nodes/<node>/files/<provider>/`, the listing of the same storage. It fetches the page
  as well, once an open: the harness records the validators of a bound url as the array's source, and `harness
  verify` wants them. The API's address is taken as the url too, for a storage or for one folder
  (`.../<provider>/<folder id>/`), for a record whose `download_url` is that listing. No `::`: the pattern for the files goes
  in `glob`, which also chooses a folder (`Images/*.png`), so the storage page serves for any folder of it.
- **the listing**: every page of it is read (`links.next`), 100 entries a page; an API url is fetched as it is
  given, and the API sends 10 entries a page unasked, so a folder that holds many entries itself is bound with
  `?page[size]=100` at the end of such a url. A subfolder is listed through its `relationships.files` link, 100
  entries a page, when a file the array needs can lie in it: when its path begins as `glob`, or the partner side
  of `pair`, does before its first wildcard. A file's path is its names below the bound folder,
  `Images/001-Overview-EP04V24.png`.
- **the files**: PNGs of one grey sample per pixel, 8 or 16 bits (PNG colour type 0). Colour, alpha, a palette, a
  transparent grey (tRNS) and 1-, 2- and 4-bit files raise, as does a file that is no PNG, each naming the file
  and what it is.
- **the array**: `zyx`, `(files, height, width)`, `uint8` or `uint16`: height, width and bit depth are the first
  file's. Plane z is file z, its values as stored (a 0/255 mask stays 0/255). A file of another height, width or
  bit depth raises when its plane is read, naming the file and the first one: nothing is padded, cropped,
  resampled or converted. `access` is `plane`; `voxel_size_nm` is None (nothing in such a file states a pixel
  size; a pHYs chunk, when there is one, is a print density).

`open_array` reads the page, the listing and the header of the first file (the file is fetched whole for it, so that a job
without the hosts can open the array from the dataset cache). `read` fetches the file of each plane it is asked
for, whole, and decodes it whole: a PNG's rows are one deflate stream, each filtered against the row above. The
last plane is kept, so the patches of one image cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each, e.g.
  `Images/ (100 files: 001-Overview-EP04V24.png, 001-Overview-EP04V6X.png, 003-Overview-EP04V24.png,
  003-Overview-EP04V65.png, ...), Masks/ (100 files: ...), Models/ (1 files: unet.h5), Scripts/ (2 files: ...)`.
  Choose a pattern that takes one kind of file: `Images/*.png`, `Masks/*.png`. A glob that matches nothing gets
  the same list (of the folders it could match in; the others are named as not listed).
- `pair` (optional): `[this, other]`, the form of this array's files and that of their partners: two paths with
  one `*` each, which stands for the stem that a file and its partner share. `['Images/*.png', 'Masks/*.png']` on
  the images and `['Masks/*.png', 'Images/*.png']` on the masks pair by folder; `['*.png', '*_mask.png']` and its
  reverse pair by name ending; both may differ. Every file the glob matches must be of the form `this`; it is
  kept only when the listing holds `other` with the same stem, and the planes are ordered by stem. Give it on
  both arrays of a raw and its labels: they then hold the same stems in the same order, whatever else the folders
  hold. Without it every match of the glob is a plane, ordered by path, which pairs two folders only when they
  hold the same names. A `pair` that fits no file, or finds no partner, says so with the first file and the
  partner it looked for.
- `count` (optional): the number of planes the array must have; open fails on another number and says how many
  files the glob matches and how many `pair` keeps. smoke's `shapes` gives it.

## Known limits

- **One size.** The files of an array have one height, width and bit depth. A folder of files of differing size
  needs a snippet that places them on a canvas (as `tiff-osf-folder-canvas-krokicki-109` does for TIFF).
- **Sizes are checked plane by plane.** Only the first file's header is read at open; another file's size is
  known when its plane is read. A label array is paired with its raw by the two arrays' shapes, so a pair whose
  image and mask both differ from their arrays' first files fails on whichever is read first.
- **Rate limits.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET is
  redirected to the object storage), and the host allows a number of requests in a time:
  `tiff-osf-folder-canvas-krokicki-109` met its 429 after about 190 requests, for about 5 minutes. The harness
  waits and asks again. All 200 files of the example, fetched one after another, came in under 6 minutes; a job
  that reads a few planes takes seconds. Files are fetched one after another for this reason.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. This spares
  osf.io a request per read. The job needs the hosts `osf.io` (the bound page, and a file whose entry has no
  `links.upload`), `api.osf.io`, `files.osf.io` and the storage host the latter redirects to.
- **Whole files.** Every file is fetched whole (`io.fetch`) and decoded whole, so it suits files of a few MB.
  The dataset cache keeps them, and a job without the hosts reads the listing and the files from there.
- **The source's validators are the page's.** The validators recorded for the bound url are those of the web
  app's page (its ETag changes when OSF deploys the app, not when the project's files do). What tells a changed
  folder is `count`, the listing itself, and the size and bit depth checks of each plane.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. A partner is looked for in the same listing: in the bound
  folder's tree, not in another project or storage provider.
- Grey only: no colour or alpha samples, no palette, no bit depth below 8.

## Tested on

`examples/osf-rjndg-ti64-fractography-sem-defects.yaml`: raw `zyx (100, 1024, 1024) uint16`, labels
`zyx (100, 1024, 1024) uint8`. Every plane of both arrays was read and compared with its file decoded by pypng,
and each file's bytes with the sha256 its listing entry states: all 200 equal, every image a 16-bit and every
mask an 8-bit grey PNG of 1024x1024 with no chunk but IHDR, IDAT and IEND. The masks hold 0 and 255 only; the
defect covers 0 to 25.7% of a mask (median 2.7%), and 6 masks are empty (planes 4, 12, 29, 40, 42 and 63, the
five `*-Overview-EP04V84.png` and `EP05-V63-2_25.png`). The images span 0 to 65535. `harness crop --n 4` and
`harness verify` pass on it, and the overlays show the mask outlines on the pores of their images.
