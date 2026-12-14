# bmp-palette-tiles-glob-krokicki-549

Reads a set of one-image **uncompressed Windows BMP** files, **8 bits per pixel with a colour table** or
**24 bits per pixel**, as one array: one file per z plane. It was written for a zip of microscope photographs
in which 125 of 141 BMPs are 8-bit; the other BMP readers (`jpeg-bmp-tiles-glob`,
`png-bmp-zip-canvas-glob-krokicki-74`) take 24-bit files only and raise on the first 8-bit one.

An 8-bit BMP stores one byte per pixel, an index into a colour table that precedes the pixels. What the file
holds is therefore read **from its colour table**, never from its name or its bit depth alone:

| file | plane | values |
| --- | --- | --- |
| 8-bit, every table entry grey (blue = green = red) | `(Y, X)`, array `zyx` | the grey the table gives each pixel. Under the usual table (256 entries, entry i = grey i) that is the stored byte itself |
| 8-bit, any table entry coloured | `(3, Y, X)`, array `zcyx`, c = R, G, B | each pixel's table entry |
| 24-bit | `(3, Y, X)`, array `zcyx`, c = R, G, B | the stored B, G, R bytes, reordered |

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`; spaces and parentheses in names are literal). A glob is expanded with
  `io.expand` and sorted by name as strings; several URLs are concatenated in binding order, and a file named
  twice raises.
- **Params.** None. There is nothing to choose: the first file's header and colour table decide the array's
  axes and plane shape, and every other file must give the same plane.
- **One plane shape per array.** A file whose plane differs from the first file's (grey against colour, another
  height or width) raises at `read`, naming the file, what its header and table say, and the first file, e.g.
  `...g/0.bmp: 8 bits per pixel with a grey colour table of 256 entries (entry i = grey i), 1080x1920 (height x
  width), is a plane of (1080, 1920), but the first file of the array, ...c/0.bmp (24 bits per pixel (B, G, R
  samples)), is a plane of (3, 1080, 1920) ...`. Bind the files of each kind and size as an array of their own
  (one glob per folder or per name pattern). Grey files are not widened to R, G, B and colour files are not
  reduced to grey, so an array never holds samples its files do not.
- **Files.** By the first bytes `BM`. A header of 40 bytes (`BITMAPINFOHEADER`) up to 124 (`BITMAPV5HEADER`),
  one plane, compression 0 (`BI_RGB`), 8 or 24 bits per pixel, bottom-up (positive height, the usual kind) or
  top-down (negative height). The colour table of an 8-bit file starts right after the header and has the
  number of entries the header states, 256 when it states 0. Anything else raises, naming the header size, width
  and height, bits per pixel and compression: RLE, 1-, 4-, 16- and 32-bit files and an OS/2 core header are not
  read. A file that is not a BMP raises with its first bytes.
- **Grey or colour.** Decided from every entry of the table, whether or not a pixel uses it: one coloured entry
  makes the file colour. A grey table that is not entry i = grey i (an inverted one, or one with fewer than 256
  entries) is applied, so the values are the greys a viewer shows, not the stored bytes. A pixel whose byte is
  past the end of a short table has no value and raises at `read`.
- **Reading a region.** A BMP's rows are stored whole, uncompressed, one after another, each padded to a
  multiple of 4 bytes, the bottom row first when the height is positive. `read` seeks to the stored rows that
  hold the region's y range and reads those rows only, then cuts x (and c) from them; row 0 of a plane is the
  top of the picture. Nothing else of the file is decoded.
- **Access.** `plane`: one file is one z plane. A stored zip member, or a plain URL on a server with Range, is
  read by range through `io.open` (the header, then the rows asked, in `io`'s 1 MiB blocks). A deflated member
  (or a server ignoring Range) raises `NeedsFetch` and is staged whole with `io.fetch`, once; rows are then read
  from the staged file. `open_array` reads the first file's header and colour table only; the other files are
  opened when `read` asks for them, and each file's header is kept after its first read.
- **Axes.** `zyx` or `zcyx`; `z` is there for one file too. The z axis is a stack of independent images in name
  order, not depth.
- **dtype.** `uint8`. **Voxel size:** `None`. A BMP header's pixels per metre are a print size (3779 or 3780,
  96 dpi, in the example's files), not the size of a pixel in the specimen.

## Known limits

- Plane shape and kind are checked against the first file at `read`, file by file, not at open: opening every
  file would stage every deflated member. A folder that mixes kinds or sizes raises at the first file that
  differs, naming it.
- Only the BMP kinds named above. A set with RLE, 1-, 4-, 16- or 32-bit BMPs, or with other formats under the
  same names (`jpeg-bmp-tiles-glob`, `png-bmp-zip-canvas-glob-krokicki-74`), needs another snippet.
- A deflated member is staged whole whatever the region (0.8 to 4.5 MB per file in the example); only the
  reading of rows is by region. Reading a z range stacks the regions of that many files.
- A whole stored row is read for every row of the region, whatever its x range.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour file yields single-sample
  crops.
- No labels: this snippet reads images only. A class given by the folder or file name (the example) has no
  representation in the binding format.
- Coloured tables, grey tables other than entry i = grey i, top-down files, longer headers, stored members, HTTP
  directory globs and plain URLs were exercised on synthetic data only (against `imagecodecs.bmp_decode` where
  it reads the file); the example is bottom-up files with a 40-byte header, 8-bit ones with the table entry i =
  grey i, in deflated zip members.

## Example

`examples/zenodo-16683629-candida-antifungal-brightfield.yaml`: brightfield photographs of *Candida* cells
exposed to antifungal drugs (Zenodo 16683629), one zip of 1.27 GB with 466 TIFFs, 336 JPEGs and 141 BMPs. The
TIFFs and JPEGs are read by `image-tiles-glob-krokicki-9` (raw 0 to 3, the issue's draft, which passed smoke).
The BMPs are this snippet's, three arrays by plane shape:

| raw | files | what the headers say | array |
| --- | --- | --- | --- |
| 4 | 16: `ATCC 6258/MCF_6258_6H/Piece1/` (4), `ATCC 90028/MCF_90028_1-24h/{1h,2h,6h}/` (12) | 24-bit, 1920x1080 | `zcyx` `(16, 3, 1080, 1920)` |
| 5 | 121: `ATCC MYA574/MCF/Piece{1,2,3}/` (40), `Isolate 363/MCF/piece{1,2,3}/` (49), `PU 332/MCF/Piece{1,2}/` (32) | 8-bit, table entry i = grey i, 1920x1200 | `zyx` `(121, 1200, 1920)` |
| 6 | 4: `Isolate 368/MCF_368_6h/piece2/` | 8-bit, table entry i = grey i, 1920x1080 | `zyx` `(4, 1080, 1920)` |

The header and colour table of all 141 BMPs were read: every 8-bit file has the same grey table, and no folder
mixes bit depths or sizes. All 141 files were then read whole through the snippet, and a 256x256 region of each
on its own; every plane and region equals `imagecodecs.bmp_decode` of the same member.

`harness smoke` on the binding (all seven arrays, the 24-bit BMP array opened before the 8-bit ones):

```
ok: true
shapes.raw: [36,3,1200,1920] [141,3,1080,1920] [289,1080,1920] [336,1080,1920] [16,3,1080,1920] [121,1200,1920] [4,1080,1920]
warnings: []   errors: []   bytes_fetched: 17244845
```

`harness crop --n 16` made 16 of 16 crops, none rejected, 4 of them from raw 4 and 4 from raw 5 (31 MB
fetched). `harness verify` found one fault in each, `crop.json has no licence`, because the issue's record
excerpt has no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
