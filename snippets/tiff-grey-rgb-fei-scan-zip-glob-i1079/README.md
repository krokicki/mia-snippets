# tiff-grey-rgb-fei-scan-zip-glob-i1079

Reads a set of **single-page TIFFs**, chosen by glob from the members of a zip (or from an HTTP directory index,
or listed one by one), as one array: **one file per z plane, in plain name order** (`zyx`). It is
`tiff-grey-rgb-zip-glob-i400`, which it supersedes, with one thing added: of a file that an **FEI / Thermo Fisher
electron microscope** wrote, it reads the **scan and not the data bar** below it, and states the pixel size the
microscope recorded.

| the page | what `read` returns |
|---|---|
| grey: one sample a pixel, photometric MINISBLACK | the page as stored |
| RGB: three samples a pixel | the one value the three samples share; a pixel whose samples differ raises |
| RGBA: three colour samples and one alpha (ExtraSamples 1 or 2) | the same, where the alpha is opaque; a pixel that is not opaque raises |
| any of these with an FEI header (TIFF tag 34682 or 34680) | the same, of the scan's rows only: the page's first `[Image] ResolutionY` rows |

## The data bar

An FEI microscope (Quanta, Helios, Nova, ...) saves one page that holds the scan and, below it, a **data bar**: a
strip the microscope draws, with the date, detector, voltage, magnification, spot, working distance, a micron bar
and the laboratory's name. It is text on black, not a measurement of the sample, and a crop that reaches it shows
`WD 11.1 mm` where spores should be. The file says where the scan ends: its header, ini text in TIFF tag 34682
(`FEI_HELIOS`; 34680, `FEI_SFEG`, on older instruments), gives the scan's size as `[Image] ResolutionX` and
`ResolutionY`. The page is as wide as the scan and higher by the bar.

The array is the scan: rows `0 .. ResolutionY - 1` of each page. `tiff-grey-rgb-zip-glob-i400` returned the page
as stored, bar included, and a reviewer rejected the crops that held it (issue 1079).

## The files it was written for

Zenodo 18347668 (SEM micrographs of lycoperdioid fungal spores, a Quanta 400 F), all 800 files of
`SEM_fungal_spore_images.zip::SEM_fungal_spore_images/*/*.tif` looked at:

- one page, `uint8` 943x1024, photometric RGB with three interleaved samples, uncompressed, one row a strip;
  R = G = B at every pixel of every file, the bar included;
- tag 34682 in every file, with `[Image] ResolutionX=1024`, `ResolutionY=884`, `[PrivateFei] DatabarHeight=59`
  (884 + 59 = 943) and `[Scan] PixelWidth=7.28516e-09`, `PixelHeight=7.28516e-09` (metres), the same in all 800;
- rows 884..942 are the bar in every file: row 884 is black from edge to edge, and more than nine tenths of the
  bar's pixels are 0 or 255, while the scan's last row, 883, is grey image.

So the array is `zyx (800, 884, 1024) uint8` with a pixel of 7.28516 nm, where the snippet before gave
`(800, 943, 1024)` and no pixel size.

## Params

Both have a default that fits a file as the microscope wrote it, and neither needs any tool but this snippet's
own errors to be chosen.

- **`databar`**: `drop` (default) or `keep`. `drop` leaves the rows below the scan out, where the file's header
  says there are any. `keep` makes the array the whole page. Choose `keep` only when the whole page is wanted: a
  label array was drawn on the page with the bar (its height is then the page's, and a raw without the bar would
  not match it), or `open` raised because a file's header does not fit its page and the picture, looked at, has
  no bar. The error states the page's size and the header's:

  ```
  <zip>::a/1.tif: the page is 70x64 (height x width) and has an FEI header with [Image] ResolutionX 128 and
  ResolutionY 60, [PrivateFei] DatabarHeight 10 (nan: not stated). ... `databar: keep` reads such a file as
  its whole page, stating no pixel size; look at the picture before binding it so
  ```

- **`pixel_size`**: `header` (default) or `none`. `header` states the first file's pixel size as the array's and
  holds every file to it. Choose `none` when `read` raises because a file states another pixel size (a set taken
  at several magnifications) and the files are to stay one array; the array then states no pixel size. The other
  remedy is one array per magnification, by narrower globs. The error states both sizes:

  ```
  <zip>::a/2.tif: the file states a pixel of 14.5703 x 14.5703 nm (height x width) (an FEI header with ...;
  [Scan] PixelHeight and PixelWidth in metres), the array's first file (<zip>::a/1.tif) a pixel of
  7.28516 x 7.28516 nm (height x width). ... set `pixel_size: none`
  ```

A value that is neither word raises with the two (`params.databar is 'crop'; it is one of 'drop', 'keep'`).

## What it reads

- **URLs.** `<zip url>::<glob>` over a zip's members or `<dir url>/::<glob>` over an HTTP directory index
  (`fnmatch`; `*` also crosses `/`), expanded with `io.expand` and **sorted by name as strings**; or plain and
  member URLs. Several URLs are concatenated in binding order; a file named twice raises. Anchor the glob at the
  folder and end it in the extension: a bare `*.tif` also matches macOS sidecars
  (`__MACOSX/images/._a.tif`), which raise as not a TIFF. A glob that matches nothing raises with the container's
  files counted by folder and extension.
- **Files.** One page; 8, 16, 32 or 64 bits a sample (unsigned, signed or float); one of the three layouts of
  the table, samples interleaved or one plane per sample; strips or tiles; any compression tifffile decodes
  with imagecodecs. Anything else raises, saying what the file holds: a stack of pages (`tiff-zip-member`), a
  1-bit mask (`tiff-zip-member-bilevel-i335`), a palette or MINISWHITE page, a fourth sample that is not declared
  an alpha.
- **The scan.** A file with an FEI header whose `ResolutionX` is the page's width and whose `ResolutionY` is a
  whole number from 1 to the page's height is read as its first `ResolutionY` rows. A header that does not fit
  (the picture was resized or cut after the microscope wrote it, or the header has no `[Image]` size) does not
  say where a bar is, and raises unless `databar` is `keep`. A file without the header is its whole page: the
  snippet does not look for a bar in the pixels. `[PrivateFei] DatabarHeight` is quoted in errors and not used.
- **An RGB page is one grey value a pixel, or an error.** The value returned is the one the three colour
  samples share. Where they differ the pixel is a colour and `read` raises, stating how many of the pixels it
  was asked for differ, the first such row and column with its three values, and each sample's range. Nothing is
  averaged, weighted or picked. An alpha sample is read only to see that it is opaque. Rows that are not read are
  not compared: a coloured micron bar in a dropped data bar does not raise.
- **One height, width and type per array.** They are the first file's, whose tags `open_array` reads: the height
  is the scan's, or the page's with `databar: keep` or without a header. Every other file is checked when `read`
  reaches it; one that differs raises, stating what it holds, how much of it is read and what the first file is.
  Files with a bar and files without one are one array where their scans are of one size.
- **Axes.** Always `zyx`; z is there for one file too. z is a stack of separate images, not depth. **dtype:** the
  files', in native byte order.
- **Pixel size.** `{"y": PixelHeight, "x": PixelWidth}` of the first file's header in nm, or `None` where it has
  no header, the header states no positive size, or `pixel_size` is `none`. No z. The TIFF resolution tags are a
  print size (33 pixels a cm in these files) and are not read.
- **Access.** `plane`. A stored member or a plain URL on a server with Range is read by range (`io.open`); a
  deflated member (all of this record's) raises `NeedsFetch` and is staged whole with `io.fetch`, once per job.
  Of the file, `read` decodes only the strips or tiles that hold the rows and columns asked for. `open_array`
  reads the first file's tags and no pixels.

## Known limits

- Files after the first are not looked at until `read` reaches them: a file of another size, type or pixel size,
  or one whose colours differ, raises then, in a production job possibly late. Looking at all of them at open
  would cost every deflated member whole. To know that no file of a set raises, read every plane once (as was
  done for the set above).
- Only the FEI header is understood. A bar that another make of microscope draws (Zeiss, JEOL, Hitachi, TESCAN),
  or one in a file whose header was lost in a conversion, is served as image: such a file needs a reader for its
  own header, or the rows named in a binding (`tiff-zip-member-box-i733`: `y_last`).
- The header is trusted on where the scan ends. The snippet does not test that the rows below it look like a bar,
  nor that the rows above it hold no overlay.
- The samples are compared on the pixels `read` is asked for, not on the whole page.
- What the grey value means (which detector, which contrast) is not in what the array states. A colour picture is
  not turned grey; it is another reader's (`tiff-rgb-zip-sizes-glob-i412`).
- An orientation tag is not applied and MINISWHITE files are refused, not inverted.
- Over HTTP each deflated member costs two requests (local header, compressed bytes), made when a plane of it
  is first read.

## Tested on

`zenodo-18347668-lycoperdioid-spore-sem` (`examples/`): one raw, the 800 files, `zyx (800, 884, 1024) uint8`,
pixel 7.28516 nm. `harness smoke` is ok, and `harness crop --n 4` places its crops inside the 884 rows. With the
zip taken whole, every one of the 800 planes was read through the snippet, whole and as the 256x256 box that ends
on the scan's last row (rows 628..883): each equals rows 0..883 of the file as tifffile decodes it, and none
raises. The example binding's `snippets_commit` is the commit before this snippet's own.

Files without an FEI header read exactly as with `tiff-grey-rgb-zip-glob-i400` (grey, RGB and RGBA pages mixed in
one zip, compared region by region with that snippet on made-up files).
