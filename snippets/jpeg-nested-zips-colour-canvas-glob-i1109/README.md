# jpeg-nested-zips-colour-canvas-glob-i1109

Reads a set of colour 8 bit JPEG images that **differ in height and width** and lie in **zips nested in zips, to
any depth**, as one array: one image per z plane, red, green and blue along c (`zcyx`, `uint8`). It was written
for a figshare zip whose pictures are four zips down: `Dataset Cplt.zip` > `Dataset Cplt/<Family>.zip` >
`<Family>/<Genus>.zip` > `<Genus>/<class>.zip` > `<class>/<picture number>.jpg`, every level deflated and every
level with macOS sidecars.

It is `jpeg-zip-colour-canvas-glob-i726` (same canvas, same size params, same errors about sizes) with the zip
levels below the url walked by the glob. That snippet takes one zip per url and refuses more than one `::`.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

## What it reads

- **URLs.** Each names a zip that `io` can address: a plain `<zip url>`, or `<outer zip url>::<inner zip member>`
  (an outer member glob, `<outer zip url>::Dataset Cplt/*.zip`, is expanded with `io.expand`). At most one `::`:
  `io`, `harness fetch` and the raw cache know one zip level, so a url with two raises and says that the deeper
  levels go in `glob`. Several urls are concatenated in binding order; a zip named twice raises, and so does a url
  in whose zip the glob matches nothing.
- **Nested path** (`glob`). One `fnmatch` pattern per zip level below the url's zip, the levels separated by `::`
  as in a member url. Every pattern but the last is matched against the member names of the zip above it and
  chooses zips to go into; the last chooses the images. `*.zip::*.zip::*.jpg` is the JPEGs in the zips in the
  zips of the url's zip. `*` crosses `/` and never `::`, so the number of levels is the depth, exactly.
- **macOS sidecars are never matched**, at any level: members under a `__MACOSX` folder (AppleDouble files named
  as the files they belong to, `__MACOSX/120/._3186.jpg`), `.DS_Store`, and names starting `._`.
- **Images.** Each must be an 8 bit JPEG with three components (colour, decoded to RGB) or one (grey, given as
  R = G = B). A file that is not a JPEG, a 12 bit JPEG or one with four components makes open fail, naming the
  file and what it is. A member that a zip level's pattern chooses and that is not a zip raises, naming it.
- **Array.** Axes `zcyx`, c of size 3 (R, G, B); `z` is there for one image too. It is a stack of independent
  images, not depth: in order of the urls, then of the nested path, names compared as strings level by level
  (`Culex/100.zip` before `Culex/29.zip`). dtype `uint8`. `access` is `plane`. Voxel size `None`: a JPEG's JFIF
  density is a print size.

## How the zips are read

- A zip is read **through `io`** wherever `io` can address it: the url's zip, and, for a plain url, the zips that
  are its members. By range where that works (a plain url, a stored member; a zip in the raw cache is read in
  place), staged whole with `io.fetch` where it does not (a deflated member, a server without Range). Staged
  files are in the job's cache, CRC-checked by `io`, and cost their bytes once.
- A zip **nested deeper** cannot be addressed by `io`, and a deflated one cannot be read in part at all. It is
  inflated in memory from the zip around it, zipfile checking its CRC, and kept, shared by the arrays of the job,
  while the kept ones are no more than 1 GiB together (the largest are let go first, never one on the path in
  use). A read that comes back to a zip that was let go inflates it again.
- `open_array` reads the **frame header of every image** the glob chooses (the few bytes that state height, width
  and the number of components; nothing is decoded), so it walks every zip the patterns choose. The images found
  are kept for the job, so the further arrays of a binding with the same url and glob (size classes) walk nothing.
- `read` inflates and decodes the file of each plane it is asked for, and nothing for a region on the fill. The
  last image decoded is kept, so the channels and patches of one image cost one decoding.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them). `harness list` and
`harness describe` do not look into a nested zip.

- `glob`: bind without it once. The error lists what the url's zip holds, nested zips included, as patterns that
  can be given as `glob`, each with its number of files and a first file:
  `'Muscidae/Haematobia.zip::Haematobia/120/*.jpg' (4 files; e.g. ...); 'Muscidae/Haematobia.zip::Haematobia/120.zip::120/*.jpg'
  (4 files; e.g. Muscidae/Haematobia.zip::Haematobia/120.zip::120/3186.jpg)`. Where that makes more than 12
  patterns the zips' names are written `*`, then the folders' too (`'*/*.zip::*/*.zip::*/*.jpg' (646 files in 20
  zips; ...)`). Join what belongs in one array with `*`; a glob that matches nothing gets the same list.
  - The listing walks members named `.zip`. The glob itself goes into whatever its patterns choose.
  - **Look for the same pictures at two depths.** In the example `Haematobia.zip` holds its class 120 as
    `120.zip` and unzipped beside it. A glob has one depth, so it reads one of the copies; an array each would
    read every picture twice.
- `canvas`: bind without it once. The error states the sizes: `the 23 images are 477 to 758 pixels high and 1150
  to 1486 wide (...); the tallest is ...; the size classes are: [512, 2048] 3, [1024, 2048] 20. The smallest canvas
  that holds them all is canvas: [758, 1486], of which 32% would be fill`.
  - Where that canvas has a small share of fill, give it.
  - Where it is mostly fill, do not bind it: bind size classes, one array each (`canvas` + `skip_fitting` +
    `skip_larger`), as `jpeg-zip-colour-canvas-glob-i726`'s README describes; the params mean the same here. The
    class of canvas `[H, W]` is `canvas: [H, W], skip_fitting: [[H/2, W], [H, W/2]], skip_larger: true`, with one
    `skip_fitting` size at the smallest step of a side and no `skip_larger` in the class of the largest image.
- `fill`: 0 unless the images have one uniform background value, which the plane then continues.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z. A wrong count's error states the right one and the array's share of fill.

## What the fill means

- The fill is not data. An image may hold the fill value too; its extent on its plane follows from its height
  and width only (rows `(H - h) // 2` to `+ h`, columns `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas, of one channel of one plane. A crop that lies entirely on fill
  is constant and the content filter drops it.

## Known limits

- **Open costs every zip the glob goes through, whole.** A deflated zip has no part that can be read alone. For
  the example's source that is each family zip a url names: 7 MB to 2.25 GB, 2.55 GB for all six.
- **Memory.** A nested zip is held in memory inflated, with the zips between it and the one `io` reads: at most
  the largest such chain plus 1 GiB of kept zips. All six families of the example's source through one array
  peaked at 2.2 GB resident in a crop job (the largest family zip is 2.25 GB, on disk; its genus zips are in
  memory one at a time, the largest 1.65 GiB). A nested zip of more than the job's memory
  (`MIA_HARNESS_MEMORY_MB`) is a `MemoryError`.
- **A read far from the last one inflates again.** Planes in path order cost each zip once. Planes drawn at
  random cost, for each one whose innermost zip is no longer kept, the zips down to it.
- Every url must give at least one image; the classes a folder or a zip name stands for (`<class>.zip` here) have
  no representation in the binding format, and one array per class is one binding entry each.
- 8 bit only, no labels. JPEG is lossy, and the colour of a three-component file is what libjpeg's conversion
  from YCbCr gives.
- Zip encryption, and a compression other than stored or deflate that Python's zipfile does not read, raise from
  zipfile.
- Tested on real data: deflated zips three levels deep under a deflated member of a plain zip url (the example
  and the whole source). On synthetic data only: stored zips at every level, a plain url with all levels in the
  glob, a server without Range, images in the url's zip itself read by range, a grey JPEG among colour ones, a
  frame header behind a long APP1 segment, `fill`, the size params, zips let go and inflated again, and the
  error paths. Progressive JPEGs were not exercised.

## Example

`examples/figshare-24444937-diptera-wing-interference-patterns.yaml`: figshare 24444937, `Dataset Cplt.zip`
(2,549,525,035 bytes), wing interference patterns of Diptera as colour JPEGs. One raw: the two smallest family
zips, `Muscidae.zip` (6,685,467 bytes; one genus zip, one class zip, 4 JPEGs) and `Tabanidae.zip` (11,651,958
bytes; three genus zips with one class zip each, 5 + 13 + 1 JPEGs), 23 planes on a canvas of 758x1486, 32% fill.

What the source holds, measured through this snippet on all six family zips (2,549,960,571 bytes fetched):

| family zip | JPEGs under `*.zip::*.zip::*.jpg` | height | width | smallest canvas, its fill |
|---|---|---|---|---|
| Calliphoridae | 34 | 397 to 770 | 837 to 1462 | `[770, 1462]`, 37% |
| Ceratopogonidae | 28 | 392 to 694 | 1029 to 1548 | `[694, 1548]`, 43% |
| Culicidae | 646 | 224 to 566 | 748 to 1574 | `[566, 1574]`, 53% |
| Muscidae | 4 | 634 to 758 | 1280 to 1382 | `[758, 1382]`, 8% |
| Psychodidae | 1,668 | 324 to 1084 | 856 to 1600 | `[1084, 1600]`, 47% |
| Tabanidae | 19 | 477 to 596 | 1150 to 1486 | `[596, 1486]`, 18% |

- Together 2,399 JPEGs, the record's `n_items`, all at the same depth. The only other files (sidecars apart) are
  the four of `Muscidae/Haematobia.zip::Haematobia/120/*.jpg`, byte for byte the four in `Haematobia/120.zip`.
- With the url `...::Dataset Cplt/*.zip` the size classes are `[256, 1024]` 49, `[512, 1024]` 158, `[512, 2048]`
  683, `[1024, 1024]` 3, `[1024, 2048]` 1497, `[2048, 2048]` 9, and the smallest canvas is `[1084, 1600]` with
  55% fill. Whether that is one canvas or size classes is the binding's choice; the example binds the two families
  the issue names for the test.

Tested on the real zip, from `ndownloader.figshare.com`:

- All 23 planes, in a shuffled order, read through the snippet and the harness's `IO` (the whole plane with its
  three channels, a 256x256 region of one channel, and a z range) and compared with a separate walk of the two
  family zips with `zipfile` and a separate call of `imagecodecs.jpeg_decode` (the same decoder; no other is in
  the harness environment): every plane holds its file's pixels at the stated place and 0 elsewhere.
- `harness smoke` from an empty cache: ok, shape `[23, 3, 758, 1486]`, 0 warnings, 18,779,930 bytes fetched, 4 s.
- `harness crop --n 4` with three seeds made 4 of 4 crops each (0 rejected for content, 0 or 1 for overlap), and
  `harness verify` passed every crop. Verify was run with a stand-in licence added to the record (`license.spdx`):
  the issue's record block has none, and verify asks for one.
- `harness fetch` of the binding puts the two family zips in the raw cache (6,685,467 and 11,651,958 bytes), and
  the arrays then read them there: smoke, crop and `harness describe --binding` fetched 0 bytes after it.
- The whole source as one array (`...::Dataset Cplt/*.zip`, canvas `[1084, 1600]`, `count: 2399`), from a filled
  cache: `harness crop --n 16` made 16 of 16 crops in 17 s (7 draws rejected for content, 1 for overlap), 2.2 GB
  resident at most. From an empty cache, opening `Psychodidae.zip` (2.25 GB) took 75 s, download included.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
