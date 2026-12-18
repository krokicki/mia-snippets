# png-tiff-jpeg-zip-mask-sized-canvas-i1181

Reads a set of grey 8 bit pictures that **differ in height and width and in format**, members of a zip, and the
**binary mask file of each**, as arrays of one picture per z plane (`zyx`, `uint8`): the pictures with `array:
pictures`, their masks on the same planes with `array: masks`.

It was written for seven folders of TEM micrographs of nanoparticles in one 3.8 GB zip on Zenodo, in which every
file is named `<n>.png` and the pictures are PNGs, TIFFs of both byte orders and JPEGs, grey or with three equal
colour samples, 1024x1024 to 4096x4096; the masks beside them are grey PNGs and grey, RGB, RGB-with-alpha and
grey-with-alpha TIFFs. It is for sets that the other canvas readers refuse or cannot open in time:

- **PNG, TIFF or JPEG by the first bytes, never by the name**, mixed in one array, pictures and masks alike.
  `png-zip-canvas-mixed-masks-krokicki-324` and `png-zip-canvas-stem-paired-masks-i947` read PNGs only;
  `tiff-jpeg-png-zip-colour-canvas-glob-i966` reads no masks and no grey files.
- **Open reads the masks' headers and no picture's.** The readers above read the header of every picture at open:
  one request per picture, and a deflated TIFF whole. On a host that limits requests (Zenodo answered `429` to
  most requests while this was written) a folder of 100 pictures took 10 minutes or did not open at all. Masks
  are small and lie together in a zip, so here a folder opens in one or two requests (see *What open costs*).

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given; always 0 in a mask). Nothing is cropped or resampled.

**`array: masks` does not return the masks' stored values.** It returns 0 and 255, decided by a threshold.

**A picture's size is taken from its mask.** A picture that turns out to be of another size raises when it is
read, not at open (see *Known limits*).

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>`. Several URLs
  are concatenated in binding order; a zip named twice raises. The picture pattern is a param and not a
  `::<glob>` part of the URL, so that the URL is the zip. A URL with two `::` raises with that explanation.
- **Pictures** (`glob`): members whose name matches, stored or deflated in the zip, in the order of their whole
  member names with digit runs as numbers (`9.png` before `10.png`). What a file is is decided by its first
  bytes when it is read:
  - PNG: 8 bit grey or RGB, with alpha or without.
  - TIFF (`II*\0`, `MM\0*`, BigTIFF): one page, 8 bits a sample, grey (MINISBLACK; 1 sample, or 2 with alpha)
    or RGB (3 samples, or 4 with alpha), the samples together or in separate planes, any compression `tifffile`
    and `imagecodecs` decode.
  - JPEG: 8 bit, one component or three (decoded to RGB by libjpeg).

  The array is grey: **a file with colour samples is read where R, G and B are equal on every pixel**, as that
  one value (a grey micrograph saved as RGB), and a file with alpha where the alpha is 255 on every pixel.
  Otherwise the read raises and says how many pixels differ and by how much: this snippet mixes no colours into a
  grey value and does not guess what a transparent pixel is. 16 bit files, palette PNGs, MINISWHITE and
  multi-page TIFFs raise when read, with what the file is.
- **Masks** (`masks: [old, new]`): the mask of a picture is the member whose name is the picture's with `old`
  replaced by `new` (`['/image/', '/label/']`). The same formats as the pictures, and grey PNGs of 1, 2 or 4 bits
  (scaled to 0..255 by the PNG decoder). A mask is brought to one value a pixel as a picture is (equal R, G, B;
  opaque alpha; a mask whose colours differ, i.e. colours that stand for classes, raises), and **a pixel is 255
  where that value is at least `threshold` (128 unless given), else 0**. The header of every mask is read at
  open: a file that is not such a mask makes open fail, and one error names them all (the first 20).
- **Pairs.** Every array, pictures or masks, holds the pictures that have a mask, so plane k of a raw and of its
  label are one pair. A picture without a mask makes open fail and is named, unless `unpaired: skip` leaves it
  out of both. A mask without a picture is never read.
- **Array.** Axes `zyx`; `z` is there for one picture too. It is a stack of independent pictures in name order,
  not depth. dtype `uint8`, the samples as stored (a JPEG's as libjpeg decodes them); no orientation tag and no
  colour profile is applied. `access` is `plane`. Voxel size `None`: the files of one array need not share a
  pixel size (see *Known limits*).

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); none needs `harness
describe`. A raw and its label take the same params except `array` (and `fill` / `threshold`).

- `array`: `pictures` for a raw, `masks` for its label. Without it the error states the two.
- `glob`: the pictures of one array, anchored at their folder (`set/Au@Ge/image/[0-9]*.png`; `*` also crosses
  `/`, letters match in their own case). The extension says nothing about the format. Where a folder holds macOS
  sidecars (`._1.png`), a pattern for the file name's first character (`[0-9]*`) leaves them out. Without `glob`,
  or when it matches nothing, the error lists the zip's folders, each with its number of files per extension and
  a first file; where there are more than 30, levels are written `*` from the deepest up, the last one keeping
  its name (`EM_data/nanoparticles/*/image/ (822 .png in 9 folders; e.g. EM_data/nanoparticles/Au@C/image/._1.png)`,
  `EM_data/nanoparticles/*/label/ (821 .png in 9 folders; ...)`).
- `masks`: from that list: the piece of a picture's name that differs from its mask's, and what stands there in
  the mask's (`['/image/', '/label/']`). `old` must occur exactly once in each picture's name.
- `unpaired`: leave it out. Give `skip` only after open failed naming files without a mask that are pictures the
  deposit left unannotated.
- `canvas`: bind without it once. The error lists the sizes, for the example's Au@SiN folder: `the 83 pictures
  with a mask have, by their masks' headers (83 PNG by their first bytes), 2 [height, width]: [1920, 1792] 15
  (e.g. .../image/69.png), [4096, 4096] 68 (e.g. .../image/1.png). The smallest canvas that holds them all is
  canvas: [4096, 4096], of which 14% would be fill` (the share over the whole array: the 15 smaller pictures
  would each be 80% fill).
  - One size, or a small share of fill: give that canvas.
  - Otherwise **bind one array per size** (or group of sizes), so that no plane is mostly fill, which the
    harness's content filter drops: `canvas: [H, W], skip_larger: true` for the pictures that fit `[H, W]`, and
    `canvas: [H2, W2], skip_fitting: [H, W]` for the larger ones (with `skip_larger: true` too where a still
    larger class follows; `skip_fitting` takes a list of sizes as well). Every picture is then in exactly one
    array. A class that holds no picture raises `no picture is left`.
- `count`: the number of planes, from the first open (smoke's `shapes`) or from the size list, so a changed zip
  fails at open instead of shifting z.
- `threshold`: leave it out for black and white masks. 128 also reads a mask that went through a JPEG (values
  0..9 and 246..255, as 15 of the example's) as the nearer of black and white. Give 1 where every nonzero pixel
  is foreground (a mask stored as 0/1).
- `fill`: 0 unless the pictures have one uniform background value, which the plane then continues.

## What open costs

Open reads the zip's directory (once per job: `io` keeps the blocks it read) and the first 4096 bytes of each
mask, a TIFF mask whole (its tags may follow its pixels). Members closer together than 1 MiB are read in one
piece, so the masks of one folder, stored one after another, are one read of their part of the zip: 0.2 to 5.6 MB
for a folder of the example, one or two requests. The label array then opens from the job's blocks without a
request. A read costs the picture's member (0.4 to 12 MB in the example), and a mask's nothing more when its
folder was read at open.

The price is that the pictures' formats and sizes are not checked at open; see the first known limit.

## Known limits

- **A picture is as high and wide as its mask, unchecked until it is read.** A pair of two sizes raises when a
  region that meets the picture is read, naming both files and sizes: in the middle of a crop job, not at open.
  Such a pair is not on one grid and is left out by `glob`. The same holds for a picture that is not a grey 8 bit
  picture this snippet reads. Before binding a new dataset, read some planes of every folder
  (`harness describe --binding` reads a few).
- Masks that lie far apart in their zip (not folder by folder) cost a request each at open, as pictures do.
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the patches of
  one plane cost one decoding. A region that lies on the fill reads nothing.
- Grey only. A picture with real colour raises; `tiff-jpeg-png-zip-colour-canvas-glob-i966` reads colour
  pictures (without masks). Masks are binary: class colours and class ids are other snippets'.
- A mask with alpha below 255 anywhere raises: the alpha is not taken as the mask.
- `threshold` is one number for the array; a mask of 0/1 among masks of 0/255 would need two arrays.
- **No voxel size**, also where a file states one. 43 of the example's 93 Au@Ge pictures and 63 of its 96 Pd@C
  pictures are ImageJ TIFFs with a resolution in pixels per micron or per nm (12,134 per micron, 0.0824 nm a
  pixel, in all of them); the other TIFFs of those folders state 72 per inch, a print resolution, or nothing. An array has
  one voxel size and its files need not share one, so none is given.
- JPEG is lossy; a JPEG's EXIF orientation and a TIFF's Orientation tag are not applied.
- The fill is not data and cannot be told from data by its value; a picture's extent on its plane follows from
  its height and width only. The planes are independent pictures: z is the order of the names.
- `harness crop` draws an array in proportion to its crop positions, so most crops of a binding with size classes
  come from the arrays with the largest canvases.
- Nested zips (`outer::inner`), several URLs and a server without Range take the code of
  `tiff-jpeg-png-zip-colour-canvas-glob-i966` and were not run here.

## Example

`examples/zenodo-18340508-emseek-stem-tem-masks.yaml`: Zenodo 18340509, `EM_data.zip` (3.8 GB, every member
deflated). The binding is the match agent's draft (raws and labels 0 to 8, read by other snippets, unchanged) plus
raws and labels 9 to 18, read by this snippet: the 804 nanoparticle pairs of seven folders that no other snippet
reads, one array per folder and size.

| folder | pairs | pictures (first bytes) | masks | arrays (canvas: planes) |
|---|---|---|---|---|
| Au@C | 328 | three-component JPEG | grey PNG | 2048x2048: 20, 4096x4096: 308 |
| Au@Ge | 93 | grey TIFF: 50 little-endian with their tags after the pixels, 43 big-endian (ImageJ) | TIFF: 49 grey, 41 RGB, 2 RGB with alpha, 1 grey with alpha | 2048x2048: 93 |
| Au@SiN | 83 | 68 three-component JPEG, 15 grey PNG | grey PNG, 15 of them with 16 to 19 values, 0..9 and 246..255 | 1920x1792: 15, 4096x4096: 68 |
| Au@zeolite | 121 | RGB TIFF, LZW, tags after the pixels | grey PNG | 1024x1024: 121 |
| CdSe@C | 11 | three-component JPEG | grey PNG | 4096x4096: 11 |
| Pd@C | 96 | grey TIFF: 78 big-endian (ImageJ), 18 little-endian with their tags after the pixels | grey TIFF, 94 with their tags after the pixels | 2048x2048: 96 |
| PtSn@Al2O3 | 72 | RGB PNG | grey PNG | 1024x1024: 6, 2048x2048: 66 |

Measured outside the snippet (zipfile, `imagecodecs`, `tifffile` on the members):

- **All 804 masks** were decoded: the sizes and formats of the table; every one has two values, 0 and 255,
  except 15 of Au@SiN (1920x1792), which hold 16 to 19 values, all in 0..9 or 246..255 (up to 6% of a mask's
  pixels are neither 0 nor 255, none lies in 10..245), and read as black and white at the default threshold. Every RGB mask is black
  and white, every alpha 255. In the zip's directory every picture of the seven folders has its mask and every
  mask its picture; the only other file is the sidecar `Au@C/image/._1.png`, which the globs' `[0-9]*` leaves
  out (the README's "image without a label" is that file).
- **Pictures**: **all 804 pictures** were decoded: the formats of the table, every one of 8 bits a sample and of exactly its mask's
  height and width, and in every file with colour samples (the 407 JPEGs, the 121 RGB TIFFs, the 72 RGB PNGs)
  R, G and B are equal on every pixel. No picture has alpha. So no read of the example raises for a size or a
  colour.

Tested on the real zip, from `zenodo.org`:

- The issue's test, through the loader and the harness's `IO` from an empty cache, each plane compared with a
  separate decoding of its member: the 8 pairs of `Fe3O4` (grey PNGs, 668x1002), then `Au@Ge/image/1.png` (a
  little-endian TIFF, its mask a big-endian one), `Pd@C/image/1.png` (a big-endian TIFF, its mask little-endian),
  `Au@SiN/image/1.png` and `CdSe@C/image/1.png` (three-component JPEGs of 4096x4096), and
  `PtSn@Al2O3/image/1.png` (an RGB PNG of 1024x1024, on a 2048x2048 canvas), each with its mask and a region
  with a step: all equal. Opening a folder's two arrays took 2 to 9 s and 2 to 6 MiB (27 s for the first, with
  the zip's directory); 48,370,599 bytes in all.
- `harness smoke` on the example binding from an empty cache: ok, 19 raws and 19 labels, 0 warnings,
  171,053,991 bytes fetched, 4 min 25 s (most of it waiting on the host's rate limit). The shapes of raws and
  labels 9 to 18: `[20, 2048, 2048]`, `[308, 4096, 4096]`, `[93, 2048, 2048]`, `[15, 1920, 1792]`, `[68, 4096,
  4096]`, `[121, 1024, 1024]`, `[11, 4096, 4096]`, `[96, 2048, 2048]`, `[6, 1024, 1024]`, `[66, 2048, 2048]`.
- `harness crop` was not run here; the mia-data worker runs it on the pull request.

Synthetic zips over the harness's local range server covered what the example does not hold: RGB-with-alpha
PNG pictures and masks, a grey JPEG picture, a JPEG mask, a 1 bit PNG mask, stored members, `unpaired`, `fill`,
`threshold: 1`, `skip_fitting` with two sizes, regions with steps, and the refused files (a picture with colour, a
mask that is not opaque, a pair of two sizes, 16 bit, two pages, a mask in colours, a file that is no picture).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
