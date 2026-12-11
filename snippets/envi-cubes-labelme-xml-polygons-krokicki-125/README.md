# envi-cubes-labelme-xml-polygons-krokicki-125

Reads two things that come together in hyperspectral microscopy sets annotated with the MIT LabelMe web tool:

- **ENVI image cubes**: a flat binary data file (`<stem>.raw`, or `.img`, `.dat`, `.bsq`, ... the extension is
  free) with a text header `<stem>.hdr` beside it. One cube per z plane, the bands as c: `zcyx` (`cyx` for a
  single file).
- **LabelMe XML annotations** of the same scenes (`<stem>.xml`): the polygons that are not deleted, filled on
  the grid the file declares. One file per z plane: `zyx` uint16 (`yx` for a single file).

What the urls name decides which: `.xml` files give the labels, any other files give the cubes. The urls are
zip members chosen by glob (`<zip url>::L/L/hyper/*-roi*.raw`), listed one by one, or plain urls. Header files
are never named in the urls: each cube's header is found beside it.

## Planes, order and pairing

A plane is a **scene**: a file's name without folder and extension, **letter case ignored**. The planes are in
scene order, runs of digits compared as numbers (`roi2` before `roi10`). The cubes and the labels use the same
rule, so two arrays over the same scenes have them in the same order.

`pair_urls` names the files of the other form (the `.xml` files in a cube entry, the data files in a label
entry). The planes are then only the scenes that have a file in both lists. Set it on both entries of a pair,
each naming the other's urls: both then hold the same scenes, plane for plane. It opens no file. Without it,
every file the urls name is a plane.

Letter case is ignored because such sets are written on Windows: the set this was written for has
`030406C_2-20x-roi1.raw` beside `030406c_2-20x-roi1.hdr` and `030406c_2-20x-roi1.xml`.

## The cubes

Everything about a cube comes from its ENVI header (the line `ENVI`, then `key = value`, a value in braces may
run over lines):

| header key | use |
| --- | --- |
| `samples`, `lines`, `bands` | x, y and c size |
| `data type` | 1 uint8, 2 int16, 3 int32, 4 float32, 5 float64, 12 uint16, 13 uint32, 14 int64, 15 uint64 (6 and 9, complex, raise) |
| `interleave` | `bsq`, `bil` or `bip`, all three read |
| `byte order` | 0 least significant byte first, 1 most; absent is read as 0 |
| `header offset` | bytes skipped before the first sample; absent is 0 |
| `file type` | must start with `ENVI` when present |
| `file compression` | anything but 0 raises |

Values are returned as stored (the dtype in native byte order): no scaling, no blank-reference division.

A zip member's header is `<stem>.hdr` or `<name>.hdr` (`cube.raw.hdr`) in the same folder, letter case
ignored, looked up in the zip's listing. A plain url's header is `<stem>.hdr` and is not looked up first.

`open_array` reads the first plane's header, which gives the array's shape and dtype. Each other cube's header
is read when the cube is read: it must give the same samples, lines, bands and data type (interleave, byte
order and header offset may differ from file to file), and the data file must be exactly `header offset +
bands x lines x samples x bytes per sample` long. Either raises otherwise, naming the file.

**`header`** is for data files that have no header in the zip. Without it they raise at open, and the error
lists them. With it, such a file is read by the header the param names. That is an assumption: the length
check catches a header of another size, but not another interleave, byte order or data type of the same
size. Set it when the files were written by one instrument and export, and say in the binding what shows that.

What a read fetches: a deflated zip member cannot be read in part, so the first read of a cube stages the whole
member (`access` is `plane`: the harness then takes its crops of a plane from one read). A stored member or a
plain url is read by range: for `bsq`, the lines from the first to the last row asked for, of each band asked
for; for `bil` and `bip`, those lines of all bands, 64 MiB at a time.

## The labels

A LabelMe XML is `<annotation>` with `<imagesize><nrows>`, `<ncols>` and one `<object>` per outline:
`<name>`, `<deleted>` and `<polygon>` with `<pt><x>`, `<y>` vertices in pixel coordinates.

- An object with `<deleted>1</deleted>` is left out: the tool keeps what the annotator removed.
- A polygon covers the pixels whose centres lie inside it (even-odd rule; pixel (row i, column j) has its
  centre at x = j + 0.5, y = i + 0.5). Vertices outside the grid are fine, the fill is cut to the grid.
- Where polygons overlap, the smaller one is on top (document order breaks ties).
- A polygon of fewer than 3 points encloses no pixel and paints nothing (in `instance` it keeps its number).
- **`polygons: instance`** fills each polygon with its 1-based number among the objects of its file that are
  not deleted. Ids restart in every file.
- **`polygons: semantic`** fills each polygon with its class id from **`classes`**: the object names in class
  id order. An entry is one name or a list of names that are spellings of one class:
  `classes: [[tumor, tumour, tummor]]` is one class with id 1. Names are compared as written, white space
  around them removed.
- An `<object>` with a `<segm>` mask instead of a polygon raises: its pixels are in a separate image file.
- A Pascal VOC file (also `<annotation>`, with `<size>` and `<bndbox>`) and a CVAT file (`<annotations>`)
  raise, saying what they are.

`open_array` reads the first XML. Every other file is read when its plane is read, and checked then: its
`<imagesize>` must equal the array's, and with `classes` every object name must be listed. The error for an
unlisted name gives the names that file has, with counts.

**`nrows`, `ncols`** are for files whose `<imagesize>` is empty (the tool writes it that way for some
collections). Such a file raises when it is read unless both are set; with them set, a file that states
another size raises. Take them from the image the polygons were drawn on: for a cube, `lines` and `samples`
of its header.

## How the params are chosen

No tool has to know either format. Open with the urls alone and follow the errors:

1. A glob that matches nothing lists the zip's folders with their files by extension
   (`'L/L/hyper/' (.hdr 423, .raw 421, .sta 2)`), which shows the cube and annotation folders.
2. Cubes: data files without a header are listed by the open error; decide on `header` from that.
3. Labels: `polygons` must be set; with `semantic`, start `classes` from the record's class names.
4. `pair_urls` whenever the two folders do not hold exactly the same scenes; compare the two shapes without
   it to see.

Limits of following errors: only the first file is read at open, so a spelling of a class name or an empty
`<imagesize>` in a later file shows only when that plane is read (`harness describe --binding` reads a few
planes; a crop run reads more). Reading every XML at open would be one request per file, and the host of the
set this was written for refuses a client after a few hundred requests in a row. A binding for a large set
should record what a full pass found (see the example).

## Known limits

- `voxel_size_nm` is always None. ENVI's `pixel size` and `map info` are in map units (metres, degrees) for
  remote sensing and are not read; a LabelMe XML has no pixel size.
- `wavelength`, `fwhm`, `bbl`, `data ignore value`, `x start` / `y start` are not read. The c axis is the band
  index.
- Complex data types, compressed data files and ENVI headers that describe a file of another format are
  refused.
- `header` is trusted for interleave, byte order and data type (see above).
- Scenes are matched by file name only. `<filename>` inside the XML is the name the image had in the
  annotator's LabelMe collection and is not used: in the set this was written for it differs from the file's
  own name in 127 of 439 files.
- Instance ids are per file; nothing links an object in one scene to one in another.
- The half-pixel convention (centres at +0.5) is the web tool's continuous image coordinates. The LabelMe
  Matlab toolbox puts centres on whole numbers; the two differ by half a pixel along outlines.
