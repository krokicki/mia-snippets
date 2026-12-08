# tiff-palette-nested-zip-canvas-krokicki-75

Reads a set of single-page 8-bit grey TIFF files of differing height and width that are members of one zip, one
file per z plane (`zyx`). The zip may itself be a member of another zip. It is for an archive of cut-outs, one
object per file, whose files are **palette TIFFs** (photometric 3) with a grey colormap, and whose sizes are
stated nowhere but in the files.

**This snippet adds pixels the files do not hold** when the files of an array differ in size: an array has one
shape, so every plane is a canvas with the file's pixels unchanged at its top left and 0 beyond them. See *What
the fill means*; `canvas`, `oversize` and `larger_than` exist to keep it small.

- **URL.** One url, the zip that holds the TIFF files: a plain url, or `<outer zip url>::<inner zip member>` for a
  zip nested in another. No glob and no third `::` in the url: the files in the zip are chosen by `members`. A
  stored inner zip (and a plain zip) is read by range; a deflated inner zip raises `NeedsFetch` and is staged
  whole with `io.fetch` (inflated and CRC-checked by the harness), once per dataset cache. `harness fetch` stages
  the same url, so an offline job finds everything.
- **`members`** (needed). An fnmatch pattern over the zip's member names (case-sensitive, `*` also crosses `/`),
  e.g. `unmasked/*.tif`. It must match the TIFF files of the array and nothing else. Left out or matching
  nothing, the error lists what the zip holds as patterns with their file counts (`'unmasked/*.tif' (3319)`).
- **Order.** The matched names sorted as strings are the z planes; z index k is the k-th name left after
  `larger_than` and `oversize`.
- **Files.** Every file is one page with one sample per pixel, and all files of an array have one dtype. A file
  is either grey (MINISBLACK), returned as stored, or a **palette** file with 256 entries whose colormap is the
  grey ramp: the high byte of the red, green and blue of entry i is i (the entries are 16-bit; `i * 257` and
  `i * 256` are both written). Then index i is shown as grey level i, and the stored indices are returned as the
  grey values. Any other colormap (colours, an inverted or stretched ramp, another number of entries) raises
  with its first entries: this snippet applies no colormap and has no `c` axis. MINISWHITE, RGB and multi-page
  files raise too. The check is made on every matched file at open and again on each file when it is read.
- **Measured at open.** `open_array` reads every matched member (inflated, its CRC checked) and parses its TIFF
  header: height, width, dtype, pages, photometric and colormap. No pixel is decoded. The arrays of one binding
  that share a url and `members` share one pass.
- **`canvas: [height, width]`.** The shape of every plane. A file of `h x w` occupies rows `0..h-1` and columns
  `0..w-1`, so pixel (y, x) of a plane is pixel (y, x) of its file, and every other pixel is 0. Left out, the
  canvas is the largest height and the largest width among the array's files. Given, a file taller or wider than
  it raises at open; nothing is cropped.
- **`oversize: skip`** (needs `canvas`) and **`larger_than: [height, width]`**. They divide the files of one zip
  by size, so that each array's canvas is close to its files. `oversize: skip` leaves out the files that do not
  fit the canvas instead of raising. `larger_than` leaves out the files that fit in the given box (height <= its
  height and width <= its width). A chain of arrays, each with `larger_than` the previous one's canvas and all
  but the last with `oversize: skip`, holds every file exactly once when the canvases grow in both directions;
  the last array may leave `canvas` out and take the largest file's. Add up the `count`s to see that no file is
  left out.
- **`count`.** The number of planes after `members`, `larger_than` and `oversize`. Open fails on another number,
  so a zip that changed is noticed instead of shifting z.
- **Axes.** `zyx`, always with a z axis, also for one file. **Voxel size:** `None`: the resolution fields of
  such cut-outs give a print size (96 dpi in the example's files), not the optics.
- **Access.** `plane`: one file is one z plane and any region of it costs the whole file (LZW strips are decoded
  whole). The last plane built is kept.

## What the fill means

- The 0 beyond a file's height and width is not data: black that the image does not hold. A file may hold real
  0 pixels too (3 of the example's 3,319 do), so fill cannot be told from data by its value.
- The harness draws crops anywhere on the canvas, so a crop near the bottom or right edge of a plane can show a
  file's edge with black beside it, and its intensity stretch then includes the fill. An array whose canvas is
  smaller than the crop size is cropped whole, fill included.
- Keep each canvas tight by dividing the files by size. In the example the files cover 80% of their canvases on
  average (72% to 84% per array, 37% for the smallest file). One canvas for all of them would be 2027 x 2027,
  of which the files cover 6%.
- The planes are independent images. z is the order of the names, not depth.

## Choosing params

No param needs `harness describe`:

- `members`: smoke the url without it; the error lists the zip's folders and extensions with their file counts.
- Sizes: smoke with `members` alone. It opens with the canvas of the largest file, so the shape tells the
  number of files and the largest height and width. To see how the sizes are spread, give a `canvas` that is too
  small (`[1, 1]`) or a wrong `count`: the error states the smallest and largest height and width and their
  quartiles. Choose canvases that grow by about a quarter per step, give all but the last `oversize: skip`, and
  every one after the first `larger_than` the canvas before it. Each array's `count` is its first shape number
  when it is opened without `count`; the counts must add up to the number of files.
- A palette that is not the grey ramp, or a file that is not single-page 8-bit grey, is an error at open that
  names the file: such a zip needs another snippet.

## Known limits

- The fill, above.
- Open costs the whole zip when it is a deflated inner zip (staged once per dataset cache; 491 MB in the
  example) and one pass over every matched member's bytes to reach its header, which lies at the end of these
  files (3 s for 3,319 files, 491 MB, from the local zip). A stored zip is read by range, but the pass still
  reads every matched member.
- One zip per array, nested one level at most; the TIFF files are members of that zip, not of a zip inside it.
- Grey 8-bit palette files and grey files of any one dtype only: no colour, no colormap applied, no multi-page
  files, pyramid levels, PNG or JPEG.
- Each file is decoded whole into memory, and each plane is a full canvas.
- `crop.json` and the stage's provenance name the zip (with its validators), the binding's params and the plane
  index, not the member; the file of plane k is the k-th selected name in string order.
- A file replaced by another of the same shape is noticed only by the zip's validators.

## Example

`examples/pangaea-914544-southern-ocean-diatoms.yaml`: PANGAEA 914544 (Kloster et al. 2020), 3,319 brightfield
cut-outs of Southern Ocean diatoms, one frustule per file, as `unmasked/<slide>.anId_<id>.x_<x>.y_<y>.tif` in
`unmasked.zip` (490.8 MB, deflated), itself a deflated member of the series' one archive
`KlosterM-etal_2020.zip` (667 MB). The binding reads all 3,319 as 13 raw arrays by size. Every cut-out is square,
with sides from 78 to 2,027 px.

Why the nested zip and not the single files. The issue asked for the cut-outs by their plain urls
(`.../KlosterM-etal_2020/unmasked/<name>.tif`), named by the CSV tables in the nested `data.zip`. That was
tried first, through `io`:

- `hs.pangaea.de` limits requests to the single files: of 120 files asked for with `io.fetch_all`, 37 arrived in
  3 minutes, the rest answered 503 with `Retry-After: 7` each time (the transport waits as told, so nothing
  fails, but 3,319 files would take hours). The archive is not limited that way: the inner zip (490.8 MB) came in 7 s, in
  range requests of 8 MiB.
- 185 of the 1,943 names in `data.B.100p.*.csv` (`Tx.PS103.st1-ANT43-2-B+A...`) answer 404 as plain urls,
  written with `+` or `%2B`: the server spells them `...B-A...`, as the zips do.
- The tables hold no shape, so tight canvases would need every file's header at every open: 3,319 requests.

The inner zip gives the names, the sizes and the pixels in one staged file. The sample file of the record,
fetched by its plain url, has the bytes of its member in `unmasked.zip`.

What was checked on the data, through the snippet and the harness's `io`:

- All 3,319 members of `unmasked.zip` and all 3,319 of `masked.zip`: one page, `uint8`, LZW, photometric
  PALETTE, and a colormap of 256 entries that is exactly `i * 257` in red, green and blue. The same file names
  and shapes in both zips.
- All 3,319 planes of the binding were read and compared with the member decoded apart by libtiff
  (`imagecodecs.tiff_decode`): the same pixels at the top left, nothing but 0 beyond them, every file in
  exactly one array.
- The record's sample `unmasked/Tx.PS103.st9-ANT43-16-B.anId_4986469.x_0013256.y_0001919.tif` is plane 543 of
  raw 6, read after plane 542: 437 x 437, `uint8`, 61 to 255, median 182, as the record says.
- `harness smoke` (below), `harness crop --n 8` and `--n 4` (all made, none rejected for content), and
  `harness verify` (its one complaint is the licence, which the issue's record block does not carry). The same
  params with `masked.zip` and `masked/*.tif` smoke as well.
- Synthetic files over the harness's range server: stored and deflated inner zips, a plain zip, grey files, the
  `i * 256` ramp, colour, inverted and one-entry-off palettes, a 16-bit palette, RGB, multi-page, MINISWHITE and
  mixed-dtype files, a member that is not a TIFF or not a zip, every param error, and a server answering 503
  to some requests (retried by the transport).

`harness smoke` from an empty cache: `ok: true`, shapes `[82, 128, 128]`, `[171, 160, 160]`, `[191, 200, 200]`,
`[302, 256, 256]`, `[512, 320, 320]`, `[666, 400, 400]`, `[552, 512, 512]`, `[338, 640, 640]`, `[257, 800, 800]`,
`[183, 1024, 1024]`, `[50, 1280, 1280]`, `[11, 1600, 1600]`, `[4, 2027, 2027]`, no warnings, no errors,
491,019,234 bytes, 15 s.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
