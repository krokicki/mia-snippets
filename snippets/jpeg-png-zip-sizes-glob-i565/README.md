# jpeg-png-zip-sizes-glob-i565

Reads a set of colour pictures that **differ in height and width** and are **JPEG or PNG**, members of a zip, as
arrays of one picture per z plane with red, green and blue as the c axis (`zcyx`, `uint8`). An array has one
shape, so the binding says which pictures an array holds:

- **`size: [height, width]`** makes the array the pictures of exactly that size, each plane exactly its file.
  **Nothing is added.** A set with a few sizes is bound as one array per size.
- **`canvas: [height, width]`** makes the array every picture, each unchanged in the centre of a plane of that
  size with 0 around it. **This adds pixels the files do not hold** (see *What the fill means*) and is for sets
  where nearly every file has its own size.

It supersedes `jpeg-png-zip-canvas-glob-krokicki-65`, which had `canvas` only. Bound with a canvas of
4096x4096 to a set of 28 pictures of that size, 159 of 1024x1024 and one of 512x512, that snippet gave an array
that was 80% fill, and a reviewer was shown a crop with 38 rows of picture above 218 rows of 0. With `canvas`
this snippet returns the same planes as the one it supersedes; `size` is what is new, and so are `staged` and
the errors that say which sizes a set has.

- **URLs.** Each URL names one zip that holds pictures: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::*/images.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. Several URLs are concatenated in binding order, and a
  zip named twice raises.
- **`glob`** picks the pictures inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`),
  matches sorted by name within a zip, as strings (`image10` before `image2`). Folder entries are left out. The
  pattern is a param and not a `::<glob>` part of the URL so that the URL is the zip: the harness's `fetch` and
  `stage` fetch every binding URL, and one zip is one download, where a member glob would be one request per
  picture. A URL with two `::` raises with that explanation. Anchor the pattern at the picture folder: zips made
  on macOS carry `__MACOSX/.../._name.jpg` sidecars that a bare `*.jpg` matches, and those raise (`neither a
  JPEG nor a PNG`). **Without `glob`, or with one that matches nothing, open raises and lists the zip's
  folders** with the number of files of each extension in them, the `__MACOSX` folders last. Folders that differ
  only in their numbers are one line with each number written `#`:
  `.../SHG_images/#day/mice#/ (188 .png in 38 folders)`. The pattern is chosen from that list.
- **`size: [height, width]`**. The array is the matched pictures whose header states exactly this size, in
  name order; a plane is its file and nothing else. Open reads the header of every matched file (a PNG's IHDR,
  a JPEG's frame header; the member's first bytes are inflated, never the picture). **Where the matched
  pictures differ in size and neither `size` nor `canvas` is given, open raises with what the files offer**:
  every size with its number of files and its first file, the most frequent size first (at most 12 sizes), and
  the canvas that would hold them all with the share of it that would be fill:
  `the 188 files matched have 3 different sizes [height, width]: [1024, 1024] has 159 (the first is ...);
  [4096, 4096] has 28 (...); [512, 512] has 1 (...). The canvas that holds them all is [4096, 4096], of which
  80% would be fill`. A `size` that no file has raises with the same list. Bind one array per listed size, with
  the same urls and glob: the counts add up to the number of files matched, so no picture is left out. Where all
  matched pictures have one size the array is all of them and `size` may be left out.
- **`canvas: [height, width]`**, instead of `size` (both together raise). The shape of every plane: the largest
  height and the largest width among the array's pictures, as the error above names it. A picture of `h x w`
  occupies rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. A
  picture higher or wider than the canvas raises when `read` reaches it, naming the file and its size: nothing
  is ever cropped. With `canvas`, open reads the zip's directory and no header.
- **`staged: true`** takes the zip whole with one `io.fetch` at open, and every header and picture is then read
  from that local file. By default the zip is read by range, and the headers that `size` needs cost one request
  and one 1 MiB block per matched file (`io` reads in 1 MiB blocks), one after another. On a host that limits
  requests that is slow: zenodo.org answered about two of three requests with 429 during the tests and served
  11 to 36 a minute. The whole zip costs its size once per job, counted against the byte cap, in few requests
  (`io` asks for a long file in 8 MiB pieces, four at a time; the example's 1.07 GB zip came in 6 and in 9
  minutes, where its 709 headers are 709 requests). Give `staged: true` where the array's files are more
  requests than the host serves in good time and the zip fits the cap. It changes no pixel. Once the zip is in
  the raw cache (the harness's `fetch` and `stage` put it there) neither way costs a request.
- **Files.** Told apart by their first bytes, whatever the name:
  - JPEG (`FF D8 FF`), baseline or progressive, three samples as `imagecodecs.jpeg_decode` returns them (YCbCr
    is converted to RGB by libjpeg), or one sample (grey). A four-sample (CMYK) or 12-bit JPEG raises.
  - PNG, 8 bit: RGB, RGBA, grey or grey+alpha. **Alpha is dropped only when it says nothing:** a PNG whose
    alpha is 255 at every pixel gives its colour samples; one with any other alpha value raises at read, naming
    the file and the minimum, because its transparent pixels would be read as if they were picture. An RGB PNG
    with a transparent colour (`tRNS`) decodes with an alpha sample and is treated the same way. Palette, 16-bit
    and 1/2/4-bit PNGs raise, at read and wherever open reads headers.
  - **A grey picture is given as R = G = B**: the grey value in each of the three c planes, as every viewer
    shows it. A set of colour pictures can hold a few grey files, and the array has one c axis.
  - Anything else raises, with the file's first bytes.
- **Axes.** Always `zcyx`, c = 0, 1, 2 for red, green, blue; `z` is there for one picture too. The z axis is a
  stack of independent pictures in name order, not depth. **dtype** `uint8`. **Voxel size:** `None`; a JPEG's
  JFIF density and a PNG's `pHYs` are print sizes.
- **Access.** `plane`: a picture is decoded whole whatever the region. The last plane built is kept, so the
  three c planes of one picture cost one decode. A zip that `io.open` can read by range (a plain URL, a stored
  member of an outer zip) is read that way unless `staged` is true: its directory at open, each picture's bytes
  when `read` asks, deflated members included, which `zipfile` inflates and CRC-checks. A deflated inner zip, or
  a server ignoring Range, raises `NeedsFetch` and the whole zip is staged with `io.fetch` at open.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip offers.

1. Bind the zip's URL with no params and run `harness smoke`: the error lists the zip's folders and the files in
   them. Choose `glob` from it, one kind of picture per array, anchored at the folder.
2. Run smoke again with `glob` only: where the pictures have one size it passes and that is the binding. Else
   the error lists the sizes with their counts, and the canvas with its share of fill. This reads the header of
   every matched file: by range that is about one request and one 1 MiB block per file, up to the bytes the
   matched files span, counted against the job's byte cap. Where that is too many requests for the host, add
   `staged: true` (the zip's size, once).
3. **A few sizes** (all are listed, i.e. at most 12): bind one array per size, each with `size` and the same
   urls, glob and `staged`. Every array reads the headers again, from the job's cache. **Too many sizes for
   that**: give the canvas the error names as `canvas`, and say in `reasons` how much of the array is fill.
   A canvas that is too small cannot give a wrong plane, only an error naming the first picture that does not
   fit.

## What the fill means (`canvas` only)

- The 0 around a picture is not data. A picture may hold real 0 pixels too, so the fill cannot be told from data
  by its value; the picture's extent can be recomputed from its height and width only.
- The harness draws crops anywhere on the canvas. A crop therefore shows a picture, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no picture pixel is constant and the
  harness's content filter drops it; a crop that holds a strip of picture above or beside the fill passes.
- Pictures far smaller than the largest one make most of the array fill: a 1024x1024 picture covers 6% of a
  4096x4096 plane. That is the case `size` is for.
- The planes are independent pictures. z is the order of the member names, and position on the canvas means
  nothing.

## Known limits

- With `size`, every open reads every matched file's header, and the arrays of several sizes over one glob each
  read all of them (the same blocks, from the job's cache after the first). Sizes are not taken from file names
  or from member sizes in the zip's directory, which do not state them.
- With `size`, the planes of one array are not consecutive files: z counts the files of that size in name
  order. Which file a plane is can be recomputed from the names and the sizes only.
- With `canvas`, the fill, above; and nothing is checked at open: a picture larger than the canvas, a file that
  is neither JPEG nor PNG, or a PNG of a kind not read raise when `read` reaches them, not before.
- A PNG with a non-opaque alpha is refused, not interpreted, and alpha values are not in a header: such a file
  raises at read under either param.
- JPEG is lossy: values carry compression noise. An EXIF orientation is not applied (pixels are as stored).
- Each picture is decoded whole and each plane is in memory (`3 x height x width` bytes); reading a z range
  stacks that many planes.
- `staged: true` fetches the whole zip even for one picture; a deflated inner zip is fetched whole at open
  either way.
- No labels: this snippet reads pictures only. Classes given by folder names or by a table of file names have
  no representation in the binding format.
- Grey and RGBA PNGs, grey JPEGs, a PNG under a `.jpg` name and the reverse, palette and 16-bit PNGs (refused),
  nested zips, a server without Range and `canvas` were exercised on synthetic data only. The example holds
  8-bit RGB PNGs and baseline three-component JPEGs in one plain zip URL with deflated members.

## Example

`examples/zenodo-22161880-wound-healing-collagen-mt-shg.yaml`: the Wound-Healing Collagen Fiber Imaging Dataset
(Zenodo 22161880), one zip of 1,068,027,527 bytes with 521 Masson trichrome JPEGs and 188 SHG PNGs in
`<group>/mice<n>/` folders. Five arrays, one per size, which together hold every picture once:

| raw | glob | `size` | array | files |
| --- | --- | --- | --- | --- |
| 0 | `.../MT_images/*/*/*.jpg` | [1088, 1920] | `(481, 3, 1088, 1920)` | 481 of 521 JPEGs |
| 1 | `.../MT_images/*/*/*.jpg` | [792, 1424] | `(40, 3, 792, 1424)` | 40, all of `14day/mice1` and `14day_delay/mice1` to `mice3` |
| 2 | `.../SHG_images/*/*/*.png` | [1024, 1024] | `(159, 3, 1024, 1024)` | 159 of 188 PNGs |
| 3 | `.../SHG_images/*/*/*.png` | [4096, 4096] | `(28, 3, 4096, 4096)` | 28, all of `0day/mice1` to `mice3` and `7day/mice1` to `mice4` |
| 4 | `.../SHG_images/*/*/*.png` | [512, 512] | `(1, 3, 512, 512)` | `3day/mice11/3day_mice11_image9.png` |

What the files hold, from a decoding of all 709 that does not use this snippet (`imagecodecs` on the downloaded
zip):

- No picture has a row or a column that is 0 throughout. The 0 rows of the rejected crop are therefore not in
  any file. Read with the superseded snippet and the rejected binding (canvas 4096x4096), the plane of
  `3day/mice1/3day_mice1_image1.png` (1024x1024) is non-zero in rows and columns 1536 to 2559 only, and a
  256x256 box at row 2522 has picture in its rows 0 to 37 and 0 in the 218 rows below: the crop the reviewer
  doubted, and canvas fill, not a decode cut short. 80% of that array was fill (4% of the MT array).
- 163 of the 188 SHG PNGs (all 160 of 1024x1024 and 512x512, and 3 of 4096x4096) hold their signal in the
  green sample only: red and blue are 0 at every pixel. 25 of the 4096x4096 pictures have all three. The c axis
  returns the samples as stored; c = 1 is the SHG signal.

What was tested:

- All 709 planes of the five arrays were read through the snippet from the downloaded zip and compared with
  that decoding: no difference, and each glob's files are in its arrays exactly once (521 = 481 + 40, 188 = 159
  + 28 + 1). A plane of the 1024x1024 array equals the picture inside the superseded snippet's canvas plane.
- The errors on the real zip: no params lists the zip's folders (`.../MT_images/#day/mice#/ (340 .jpg in 47
  folders); .../SHG_images/#day/mice#/ (188 .png in 38 folders); ...`); the SHG glob alone gives the three sizes
  quoted above with `[4096, 4096], of which 80% would be fill`; the MT glob alone gives `[1088, 1920] has 481;
  [792, 1424] has 40` with `[1088, 1920], of which 4% would be fill`; `size: [2048, 2048]` gives `no matched
  picture has params.size [2048, 2048]` and the same list.
- From zenodo.org through the harness's `io`, in an empty workspace: `harness smoke` of the example binding,
  `staged: true` on every array: ok, the five shapes above, no warning, 1,068,027,527 bytes fetched (the zip,
  once for the five arrays) in 9 minutes. Reading the 709 headers by range was not timed on zenodo.org; the
  issue reports about 40 minutes for the 188 PNG headers alone.
- `harness crop --n 24` on the example binding from the cached zip: 24 crops (16 of raw 0, 4 of raw 2, 4 of
  raw 3), none with a row or a column of 0; 16 boxes were rejected for content and 1 for overlap. A red or blue
  plane of a green-only SHG picture is constant, which the content filter drops.
- Synthetic zips over the harness's range server cover the rest: three sizes of PNG and JPEG under names that
  lie, grey and RGBA files, regions, a set of one size without `size`, `canvas` against the superseded snippet
  (equal planes, the directory only at open), every error and its list, `staged` (one download, no request at
  read) against by range, nested zips stored and deflated, a server without Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
