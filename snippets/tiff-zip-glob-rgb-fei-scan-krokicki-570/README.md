# tiff-zip-glob-rgb-fei-scan-krokicki-570

Reads a set of single-page TIFF tiles with `tifffile` and presents it as one array: one file per z plane
(`zyx`), or `yx` for a single file. Each file's sample axis (the `S` of an RGB TIFF) is collapsed to one plane.
It supersedes `tiff-zip-glob-rgb` and reads what that snippet read, with one difference: **a micrograph saved by
an FEI / Thermo Fisher electron microscope is read without its data bar.**

## The data bar

FEI software saves a scan with a bar of text below it: date and time, detector, voltage, magnification, spot,
working distance, a scale bar, a label. The bar is drawn into the picture as pixels. `tiff-zip-glob-rgb` returned
the whole page, so crops from the bottom of a picture showed the bar (the review that this snippet answers: "text
'det', 'HV', 'ETD', '30.00 kV', read as image pixels").

The file says where the scan ends. Tag 34682 (`FEI_HELIOS`; 34680 `FEI_SFEG` in older files) holds the
microscope's settings as INI text, which tifffile parses into sections:

```
[Image]       ResolutionX=1024   ResolutionY=884     the scan: columns and rows
[PrivateFei]  DatabarHeight=59                       rows of the bar below it
[Scan]        PixelWidth=7.28516e-09   PixelHeight=7.28516e-09     metres
```

and the page has `ResolutionY + DatabarHeight` rows (884 + 59 = 943 in the example). For a file with one of the
two tags the snippet takes `ResolutionY` as the number of rows of its plane and never reads the rows below; row
indices are the page's, from 0. A file whose `ResolutionY` is the page's length has no bar and is read whole. A
TIFF with neither tag is read whole, as `tiff-zip-glob-rgb` read it.

The metadata must fit the page: `ResolutionX` equal to the page's width, `ResolutionY` at most its length, and,
when `DatabarHeight` is stated, the difference either 0 or `DatabarHeight`. A file where it does not (a picture
resized or cut by other software that kept the tag) raises at open or at the read of that file, and the error
states the page's size and the three values. Nothing is guessed from pixels.

## What it reads

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order. Two arrays bound with globs over sibling directories (`images/*.tif` and
  `labels/*.tif`) pair plane for plane when the two directories hold the same file names. The snippet cannot
  check that across arrays, so the binding's `reasons` must say why the names pair.
- **Files.** Every file must be a single-series, single-page `YX` or `YXS` TIFF. All must have the same dtype,
  width, number of samples and number of rows after the data bar is left out; a file that differs from the first
  raises when it is read and names both. Files with and without a bar may share an array when their scans have
  the same size. Multi-page stacks belong to `tiff-zip-member`.
- **Array.** `zyx` (z = the files in order, a list of pictures, not depth) or `yx` for one file. dtype is the
  file's, except `onehot`, which is `uint8`.
- **Voxel size.** For FEI files `y` = `[Scan] PixelHeight` and `x` = `[Scan] PixelWidth`, metres as nm, from the
  first file; no `z`. A later file whose pixel size differs from the first's by more than 0.1 % raises when it
  is read, since the array reports one voxel size: bind the files of each pixel size as one array. `None` for
  files without FEI metadata (plain TIFF resolution tags describe print size, not pixels) and for an FEI file
  whose metadata does not fit its page.
- **Access.** `plane`: one file is one plane. A stored member or a Range-capable plain URL is read through
  `io.open`; a deflated member (or a server ignoring Range) raises `NeedsFetch` and is staged whole with
  `io.fetch`. `open_array` reads the first file's header and no pixel; the other files are opened when `read`
  asks for their planes. `read` reads the rows from the first to the last of the region: by byte offset where
  the strips are uncompressed (one read), strip by strip where they are compressed. A tiled page is decoded
  whole.

## Choosing params

Each can be chosen from the record and this snippet's own errors (`harness smoke` shows them); none needs
`harness describe`.

- **`samples`** / **`sample`**: how the sample axis becomes one plane. A `YX` file needs neither. For a `YXS`
  file bound without them, open fails, names the choices and says what the first file's pixels are, e.g.
  `the file has 3 samples per pixel (photometric RGB); set params.samples (grey or onehot) or params.sample (one
  of 0..2) to collapse them to one plane. In this file the samples are equal at every pixel: samples: grey fits`
  (or `the samples differ (means 12.1, 0, 30.4) and no pixel is non-zero in more than one sample: samples: onehot
  fits`).
  - `samples: grey`: the samples are identical copies (a grey image saved as RGB). Sample 0 is returned; a
    region whose samples differ raises when it is read, so a colour image is not silently reduced to its red
    channel.
  - `samples: onehot`: each pixel is non-zero in exactly one sample. Returns `uint8` class ids `1..S` in sample
    order (argmax + 1), `0` where no sample is set; a pixel set in several samples raises. The class names
    behind the ids come from the record, not the file.
  - `sample: <k>`: one sample plane, e.g. one class's one-hot plane for a `binary` label. Exclusive with
    `samples`; a `k` the file does not have raises with the range.
- **`databar`**: leave it out. The default, `exclude`, is what the section above describes, and for files
  without FEI metadata it changes nothing. `keep` returns every page whole, bar included, and is meant for two
  cases only: the error about metadata that does not fit the page, when a look at the picture shows that the
  page has no bar; and a label array drawn on the whole page, where the raw it pairs with must keep the page's
  rows too. Say which in `reasons`.

## Known limits

- The bar is found from the file's own FEI metadata only. A picture with a bar and no FEI tag (exported to
  another format and back, or from another maker's microscope) is read whole, bar included.
- The files after the first are checked when they are read, not at open: a file of another size, another pixel
  size or with metadata that does not fit raises in the middle of a job.
- Only the rows of a region are spared; all columns of those rows are read. A tiled page is decoded whole (once
  while its file stays open).
- A `samples: grey` or `onehot` check covers the region that is read, not the whole file.
- Over HTTP each deflated member costs two requests (local header, compressed bytes), made lazily per plane. A
  job that reads every plane of a large set makes many small requests.
- `onehot` tests `!= 0`; a soft (probability) mask is not one-hot and raises when several samples are set.
- No pyramid levels and no tiles larger than memory.
- Read from real deposits: FEI files with tag 34682, uncompressed one-row strips, deflated zip members (the
  example), and plain RGB tiles (the superseded snippet's example). Tag 34680, files without `DatabarHeight`,
  stored members, compressed strips (zlib, LZW with predictor, JPEG), tiles, big-endian files, an HTTP directory
  glob and the error paths were exercised on synthetic files only.

## Example

`examples/zenodo-18347668-lycoperdioid-spore-sem.yaml`: `SEM_fungal_spore_images.zip` on Zenodo (811.5 MB), 800
SEM micrographs of fungal spores from a Quanta FEG, 160 in each of five species folders, bound as one array with
`SEM_fungal_spore_images/*/*.tif` and `samples: grey`: `zyx` 800 x 884 x 1024 `uint8`, voxel size y = x =
7.28516 nm. Every member is deflated in the zip, so a plane costs its whole file (about 1 to 2 MB compressed);
inside, the TIFF is uncompressed RGB in 943 one-row strips.

Tested from `zenodo.org` under a job cap of 5 GB:

- `harness smoke` passes with no warning and no error (1,965,354 bytes: the zip's directory and the first file).
- 16 files were read through the snippet, whole and as patches: the first, a middle and the last of each of the
  five folders, and `1_002.tif`. Each states `ResolutionX=1024`, `ResolutionY=884` on a 943-row page, and
  each plane equals rows 0 to 883, sample 0, of a separate decoding of the same member (`tifffile`, the whole
  page). In each, page row 884 is black from end to end, the top edge of the bar, and the bar's text is in rows
  885 to 942; the three samples are equal throughout. The 16 files state pixel sizes within the 0.1 % that one
  array allows. **The other 784 files were not read**: each states its own `ResolutionY` and pixel size when it
  is read, and one that differed would raise.
- `harness describe --binding --planes 5` passes (plane 400: min 18, p50 38, p99 159, max 255), and
  `harness crop --n 12` made 12 of 12 crops from four files (0 draws rejected for content, 2 for overlap); the
  lowest covers rows 621 to 876 and none shows the bar. `harness verify` has one objection to each, `crop.json has no
  licence`: the Record block of the issue, which the test used as the record, has no `license` section.
- The superseded snippet's example (`zenodo-5553771-detecdiv-yeast-trap-segmentation`, plain RGB tiles, `samples:
  grey` and `samples: onehot`) was read by both snippets: axes, shape, dtype and 24 planes of each array, whole
  and as patches, are equal.

The record gives the array as 943 rows, the page; the array here has the 884 rows of the scan, which its
`alignment_notes` name as the image.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
