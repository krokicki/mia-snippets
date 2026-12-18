# png-rgb-http-dirs-canvas-glob-i1026

8-bit RGB PNG pictures of differing height and width that an HTTP server holds one file each, in any number of
directories, one picture per z plane (`zcyx` uint8, R, G, B as c) on a canvas the binding gives: each picture
unchanged in the centre of its plane, 0 around it. The files are chosen by globs over the server's directory
indexes, one glob per directory, taken one after another.

Written for `s-biad595-tara-oceans-marquesas-protists-confocal` (issue #1026): about 105,000 RGB composites of
single plankton particles, each of its own height and width, as plain files in 142 class folders of EBI's HTTP
directory index (`.../images_dir_eHCFM/images/<category>/S..--i01.png`). The two readers of PNGs in HTTP
directories (`image-tiles-glob-i403`, `png-yolo-boxes-http-dirs-i793`) require one shape for all files of an
array, and every reader with a canvas takes a zip, tar, rar, 7z, OSF or S3 listing.

## What it reads

- **urls**: any number, of two forms, taken in binding order:
  - `<dir url>/::<glob>`: the files directly in a directory whose names match the glob (`fnmatch`, case
    sensitive), sorted by name, as `io.expand` gives them. The directory is an HTTP directory index (an Apache
    or nginx listing, what `harness list <dir url>/` prints). A glob does not reach into the folders below a
    directory: each folder is a url of its own. A folder's name is written as the index gives it,
    percent-encoded (`.../images/Thalassiosira%20cf/::*.png`), and so are the file names it lists.
  - the plain url of one PNG file.

  A url that names a zip member, a directory without a glob, a glob with a `/`, and a file that two urls name
  raise.
- **the files**: PNGs of 8-bit R, G, B samples (colour type 2), interlaced or not. A grey, palette, 16-bit or
  alpha PNG, an RGB PNG with a transparency chunk and a file that is no PNG raise when their plane is read (the
  first file at open) and say what the file is; such a file is left out with a narrower glob.
- **the array**: `zcyx`, `(files, 3, canvas height, canvas width)`, `uint8`, c = R, G, B as stored. File k (in
  the order of the urls, each glob's files sorted by name) is plane k, unchanged in the centre of its plane: its
  top left corner is at row `(height - h) // 2` and column `(width - w) // 2`, and the rest of the plane is 0.
  Nothing is cropped, resampled or blended.
- `access` is `plane`: a PNG's rows are one deflate stream, so any region of a picture costs the whole file.
  `voxel_size_nm` is None: a PNG states no pixel size (a `pHYs` chunk is a print density, and the files this
  was written for have none).

Every file is a request of its own, and `io` hands a plain file on whole (it reads in blocks of 1 MiB, more
than one of these pictures), so a header cannot be read apart from its file. The snippet therefore asks for
nothing before it is needed:

- `open_array` with `canvas` reads the directory indexes (two requests a directory, one after another) and
  fetches the first file for its header. No other file is touched.
- `read` fetches the file of each plane it is asked for, checks its header against the canvas, decodes it and
  returns the region asked for. The last plane is kept, so the three channels and the patches of one picture
  cost one request and one decoding.

## Params, and how each is chosen

Neither needs `harness describe`: bind without them and the error of `harness smoke` says what the files offer.

- `canvas` (needed): `[height, width]` of every plane. Bound without it, open reads PNG headers and fails with
  what they state, ending `canvas: [H, W]`:
  - an array of 1000 files or fewer: every file's header. E.g. for one folder of 79 files: `the headers of the
    79 file(s) of the array state 8-bit RGB x79, 156 to 1724 pixels high and 235 to 1120 wide, in 79 different
    sizes (height x width); the tallest is .../Haslea/S122--D0--R27--G100010237--A130820--P70917--L03357--i01.png
    (1724x409), the widest .../Haslea/S122--D1--R27--G100010241--A130821--P70916--L00731--i01.png (472x1120);
    the smallest canvas that holds them all is canvas: [1724, 1120]`;
  - a larger array: at most 1000 headers, the same number of evenly spaced files of every url (the first and
    the last among them) and every file of a url that has no more. The error says how many files it read of how
    many, and that a file it did not read may be larger. Its `canvas: [H, W]` then holds the files read, not
    certainly all: bind the urls whose pictures are largest alone (or a few together, up to 1000 files) to
    measure them whole, and give a canvas with a margin where the array is too large to measure.

  The measure fetches each file it reads (two requests a file, four in flight): about 3 files a second from
  EBI, so half a minute for 79 files and some minutes for 1000. The files stay in the job's cache, so the
  planes read afterwards cost nothing more, and a measure that a dropped connection ended goes on from there
  when it is run again. With `canvas` given nothing is measured: a file larger than the canvas raises when its
  plane is read, naming the file, its plane, its size and the smallest canvas that holds it and the present
  one, and nothing is cropped.

  A canvas is as large as the largest picture of its array, so most of a plane of a small picture is 0, and
  the harness's content filter drops the boxes that land there. Pictures of very different sizes are
  therefore better bound as several raws, each of folders with pictures of like size and with its own canvas,
  than as one (see the dataset below).
- `count`: the number of z planes, i.e. the files the urls name. `shapes` in smoke's output gives it. Open
  fails on another number and says how many files the urls name (and which urls name most), so a changed
  directory is noticed instead of shifting z.

Other errors that list what is there: a glob that matches nothing names the directory's number of files, its
first names, their name endings and its folders (`142 folder(s), each bound by a url of its own`), which is
how the folders of a dataset are found from its `images/` url.

## The dataset it was written for

What testing showed of `s-biad595-tara-oceans-marquesas-protists-confocal`, for whoever binds more of it than
the example does (two folders, 131 files, canvas measured whole):

- **Sizes.** The headers of 52,791 of its files (half, read by range request outside the harness while
  testing) were all 8-bit RGB, not interlaced, 56 to 3030 pixels high and 67 to 5230 wide, with a median
  height of 144 and a median width of 196 (99th percentiles: 960 and 1309). One canvas for all 142 folders is
  therefore at least
  `[3030, 5230]`, of which a picture of median size fills 0.2%: about 1.5% of the 256x256 boxes drawn on such
  planes hold any picture (35% on the planes of the example). The largest pictures are in `Lioloma/`,
  `aggregates/`, `setae/`, `shells_pennate/` and `Pseudo-nitzschia_chain/`.
- **Listings.** The index pages of the large folders did not list the same files at every request: all 142
  listed 104,953 files at one time and 104,915 an hour later (`detritus/` 24,329 and 24,360, `eHCFM_01/`
  10,232 and 10,228, one of its files listed as a folder), against 104,985 in the record. An array over those
  folders has no number of planes that holds, and `count` then fails its open, as it is meant to. The small
  folders listed the same files every time.
- **Open.** The 142 indexes are 31 MB and about 300 requests: four minutes at each open with an empty cache.

## Known limits

- The canvas of an array of more than 1000 files is not measured whole: see `canvas`. A file larger than the
  canvas fails its own plane's read, not the open.
- 8-bit RGB PNGs only. No grey, palette, 16-bit or alpha pictures, no JPEG or TIFF, no zip members.
- The files directly in each directory only; a glob does not descend, and the index must be an HTML listing
  that `io.list` reads (no S3 or JSON listing).
- No label: the class of a picture in a class folder (its folder's name) is not presented as a mask.
- Two requests per directory at every open, one after another, and one file fetched per plane read. A
  directory index that changes between two opens changes the planes; `count` notices a changed number, not
  one file replaced by another.
- z is a stack of separate pictures, not a volume.
