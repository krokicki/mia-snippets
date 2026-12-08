# jpeg-png-zip-canvas-glob-krokicki-65

Reads a set of colour pictures that **differ in height and width** and are **JPEG or PNG**, members of a zip, as
one array: one picture per z plane, red, green and blue as the c axis (`zcyx`, `uint8`). It is
`jpeg-zip-canvas-glob` (a canvas for pictures of many sizes, JPEG only) with the format rule of
`jpeg-png-zip-rgb-glob` (JPEG or PNG by the first bytes, RGBA with an opaque alpha read as RGB, but one size per
array). It is for sets where nearly every file has its own size and the names do not tell sizes or formats apart
(UUIDs).

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane; the rest of the
plane is 0. See *What the fill means*.

- **URLs.** Each URL names one zip that holds pictures: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::*/images.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. Several URLs are concatenated in binding order, and a
  zip named twice raises.
- **`glob`** picks the pictures inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`),
  matches sorted by name within a zip, as strings. Folder entries are left out. The pattern is a param and not a
  `::<glob>` part of the URL so that the URL is the zip: the harness's `fetch` and `stage` fetch every binding
  URL, and one zip is one download, where a member glob would be one request per picture. A URL with two `::`
  raises with that explanation. Anchor the pattern at the picture folder: zips made on macOS carry
  `__MACOSX/.../._name.jpg` sidecars that a bare `*.jpg` matches, and those raise at read (`neither a JPEG nor a
  PNG`). **Without `glob`, or with one that matches nothing, open raises and lists the zip's folders** with the
  number of files of each extension in them (`pubmed_set/images/ (3272 .jpg, 37 .png); ...`, the `__MACOSX`
  folders last), which is what the pattern is chosen from.
- **`canvas: [height, width]`**. The shape of every plane: the largest height and the largest width among the
  array's pictures. A picture of `h x w` occupies rows `(height - h) // 2` to `+ h` and columns
  `(width - w) // 2` to `+ w`; every other pixel is 0. A picture higher or wider than the canvas raises when
  `read` reaches it, naming the file and its size: nothing is ever cropped. **Without `canvas`, open measures
  it**: it reads the header of every matched file (a PNG's IHDR, a JPEG's frame header; the member's first bytes
  are inflated, never the picture) and raises with what it found: the number of files, the range of heights and
  widths, the highest and the widest file, and the canvas that holds them all, e.g. `... so the canvas that
  holds them all is [1068, 1050]`. Put that in the binding; with `canvas` given, open reads the zip's directory
  and nothing else.
- **Files.** Told apart by their first bytes, whatever the name:
  - JPEG (`FF D8 FF`), baseline or progressive, three samples as `imagecodecs.jpeg_decode` returns them (YCbCr
    is converted to RGB by libjpeg), or one sample (grey). A four-sample (CMYK) or 12-bit JPEG raises.
  - PNG, 8 bit: RGB, RGBA, grey or grey+alpha. **Alpha is dropped only when it says nothing:** a PNG whose
    alpha is 255 at every pixel gives its colour samples; one with any other alpha value raises at read, naming
    the file and the minimum, because its transparent pixels would be read as if they were picture. An RGB PNG
    with a transparent colour (`tRNS`) decodes with an alpha sample and is treated the same way. Palette, 16-bit
    and 1/2/4-bit PNGs raise, at read and at measuring.
  - **A grey picture is given as R = G = B**: the grey value in each of the three c planes, as every viewer
    shows it. A set of colour figures can hold a few grey files (4 of 3,272 JPEGs in the example), and the array
    has one c axis.
  - Anything else raises, with the file's first bytes.
- **Axes.** Always `zcyx`, c = 0, 1, 2 for red, green, blue; `z` is there for one picture too. The z axis is a
  stack of independent pictures in name order, not depth. **dtype** `uint8`. **Voxel size:** `None`; a JPEG's
  JFIF density and a PNG's `pHYs` are print sizes.
- **Access.** `plane`: a picture is decoded whole whatever the region. The last plane built is kept, so the
  three c planes of one picture cost one decode. A zip that `io.open` can read by range (a plain URL, a stored
  member of an outer zip) is read that way: its directory at open, each picture's bytes when `read` asks (in
  `io`'s 1 MiB blocks), deflated members included, which `zipfile` inflates and CRC-checks. A deflated inner
  zip, or a server ignoring Range, raises `NeedsFetch` and the whole zip is staged with `io.fetch` at open.

## What the fill means

- The 0 around a picture is not data. A picture may hold real 0 pixels too, so the fill cannot be told from data
  by its value; the picture's extent can be recomputed from its height and width only.
- The harness draws crops anywhere on the canvas. A crop therefore shows a picture, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no picture pixel is constant and the
  harness's content filter drops it; so is a crop whose picture covers less than 5% of it. Pictures sit in the
  centre so that a box drawn at random is likely to reach one.
- In the example 78% (books) and 73% (pubmed) of the array is fill. Of 600 boxes of 256x256 drawn at random per
  array, 45% (books) and 82% (pubmed) passed the content filter, and about three in four of those reach into the
  fill (74% and 81%): most crops of such a set show a black frame the pictures do not have.
- Keep the canvas tight: the largest height and the largest width, no more. One large picture makes every other
  plane mostly fill. The glob is the only way to split a set, so pictures of very different sizes can be bound
  as several arrays only where the member names tell them apart.
- The planes are independent pictures. z is the order of the member names, and position on the canvas means
  nothing.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip offers.

1. Bind the zip's URL with no params and run `harness smoke`: the error lists the zip's folders and the files in
   them. Choose `glob` from it, one folder per array, anchored at the folder.
2. Run smoke again with `glob` and no `canvas`: the error gives the sizes found and the canvas. This reads the
   header of every matched file, and since `io` reads in 1 MiB blocks that is about one block per file, up to
   the bytes of the whole zip, counted against the job's byte cap, and one request after another (the example:
   all 478.8 MB of `pubmed_set.zip` for 3,309 files in 2 min 54 s, and 3.59 GB of the 5.28 GB `books_set.zip`
   for 4,270 files in 24 min 22 s). The blocks stay in the job's cache.
   A file the snippet cannot read (a palette PNG, a sidecar) raises here, naming it.
3. Give `canvas` and run smoke a third time. A canvas that is too small cannot give a wrong plane, only an
   error naming the first picture that does not fit.

## Known limits

- The fill, above. A set whose pictures share one shape belongs to `jpeg-png-zip-rgb-glob`, which adds nothing.
- With `canvas` given, nothing is checked at open: a picture larger than the canvas, a file that is neither JPEG
  nor PNG, a PNG with a non-opaque alpha or of a kind not read raise when `read` reaches them, not before. The
  measuring open (no `canvas`) checks sizes and PNG kinds of every file, but not alpha values, which are not in
  a header.
- A PNG with a non-opaque alpha is refused, not interpreted. No file of the example has one (all 2,614 RGBA
  files were decoded: alpha is 255 everywhere), so what such pixels should be was not decided on data.
- JPEG is lossy: values carry compression noise. An EXIF orientation is not applied (pixels are as stored).
- Each picture is decoded whole and each plane is a full canvas in memory (`3 x height x width` bytes); reading
  a z range stacks that many canvases.
- Read by range, a picture costs the 1 MiB blocks it lies in (1 to 5 MiB per picture in the example); reading
  every plane costs the zip's size.
- A deflated inner zip is fetched whole at open even when one picture is wanted.
- No labels: this snippet reads pictures only. Captions, classes given by folder names and the like have no
  representation in the binding format.
- Grey and grey+alpha PNGs, `tRNS`, progressive JPEGs, JPEGs whose metadata is longer than 64 KiB, nested zips
  and a server without Range were exercised on synthetic data only. The example holds 8-bit RGB and RGBA PNGs
  and baseline JPEGs with three components or one, in plain zip URLs with deflated members.

## Example

`examples/warwick-arch-histopathology-captions.yaml`: the ARCH histopathology image-caption dataset (University
of Warwick, TIA), figure panels from textbooks and PubMed articles in two zips, 7,579 pictures.

- raw 0, `books_set.zip` (5.28 GB), `books_set/images/*.png`: 4,270 PNGs, 1,693 RGB and 2,577 RGBA, 201x345 to
  1627x1865 (height x width), 2,459 different sizes; array `(4270, 3, 1627, 1865)`.
- raw 1, `pubmed_set.zip` (478.8 MB), `pubmed_set/images/*`: 3,272 JPEGs (4 of them grey) and 37 RGBA PNGs,
  134x179 to 1068x1050, 1,439 different sizes; array `(3309, 3, 1068, 1050)`.

What was tested:

- Both zips were downloaded and all 7,579 members decoded separately (`imagecodecs`, and every PNG of pubmed and
  every 25th of books also with `pypng`): formats, sizes, and alpha, which is 255 at every pixel of all 2,614
  RGBA files. The canvases are the maxima of that decoding.
- The snippet's measuring open, run with `harness smoke` on a binding without `canvas` against warwick.ac.uk,
  names the same two canvases: `[1068, 1050]` for pubmed (478,791,695 bytes fetched) and `[1627, 1865]` for
  books (3,593,835,209 bytes fetched, under the 5 GB cap of the job).
- All 7,579 planes were read through the snippet from the downloaded zips and compared with that decoding: each
  holds its file's pixels at rows `(H - h) // 2`, columns `(W - w) // 2` and 0 elsewhere (grey files as
  R = G = B), with no difference.
- From warwick.ac.uk through the harness's `io`: `harness smoke` (ok, both shapes), `harness crop --n 4` twice (4
  crops each, 3 and 7 boxes rejected for content), and nine named files compared with the downloaded copy, among them
  `0011f470-...jpg` (477x600, the first pubmed member), `a97abc1d-...jpg` (450x600, the record's sample), a
  grey JPEG, an RGBA PNG among the JPEGs, `books_set/images/00046229-...png` (814x1089 RGBA) and the highest and
  the widest picture of each array. Opening both arrays cost 3.1 MB (the two directories).
- Synthetic zips over the harness's range server cover the rest: every kind of file on one canvas, regions, the
  errors and their lists, nested zips, a server without Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
