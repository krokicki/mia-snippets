# asap-xml-polygons-binary-tiff-grid-i1369

Reads the polygons of one **ASAP annotation XML** file (the annotation format of the ASAP slide viewer) as a
**binary mask** on the full-resolution pixel grid of the **TIFF slide** they were drawn on: 1 inside any polygon
of the file, 0 elsewhere. Written for Zenodo record 17549031 (TAB annotations of 73 CAMELYON16 tumour slides):
`xml_files/{Tissue_xml/T_,Background_Tissue_xml/B_,Artefact_xml/A_}tumor_NNN.xml` in the deposit's zip, each
drawn on `CAMELYON16/images/tumor_NNN.tif`. There the file says the class (its folder and prefix), so every
polygon of a file is filled with 1 and the binding makes one binary label of each file.

It also reads **the slide itself** (`array: slide`), as the raw those labels pair with, for a record like this
one: it holds annotations only, the slides are on a host that is not the record's, and a binding's urls must be
on the record's hosts. So the binding's url is the annotation file and the slide is named in `params.slide`;
`tiff-pyramid-tiles`, which reads the same pixels, takes the slide's own url and cannot be bound that way.

`asap-xml-class-polygons-svs-i1239` reads the same XML format as class ids by `Name`, on an Aperio SVS only, and
refuses a file with groups; this snippet takes any TIFF, ignores names and groups, and has no `classes`.

## Binding

An array is exactly two files, the slide and the annotation file drawn on it, given in one of two forms. Both
give the same arrays.

    urls: [<annotation>.xml]                    # the form of the tested binding
    params: {slide: <the slide's url>}

    urls: [<slide>.tif, <annotation>.xml]       # in any order
    params: {}

Plain urls or zip members (a glob url is expanded and must leave the one or two files). Which file is which is
told by the first bytes (`II`/`MM` = TIFF, `<` = XML), not by the names. Nothing in the XML names its slide: the
binding pairs them (the `tumor_NNN` stem in the tested dataset).

**Which of the two to bind:** a binding's urls must be on the record's hosts, and the worker refuses one that is
not (`host 'camelyon-dataset.s3.us-west-2.amazonaws.com' is not one of the record's hosts ['zenodo.org']`). Where
the slide's host is one of the record's, bind the two urls, with the raw on `tiff-pyramid-tiles`. Where it is
not, and the record says which slides the annotations were drawn on and the job is granted their host (the issue
names the hosts a job may reach), bind the annotation file alone and name the slide in `slide`, with the reason,
on the labels and on the raw. The snippet reads the slide through `io` either way, so the job's host allowlist
and byte cap hold for it: a job that is not granted the host fails with `host_not_allowed` naming it.

- **`slide` (optional).** The slide's url, for the first form. Anything that is not a url, `slide` together with
  two urls, one url without it, or a `slide` that is the XML file is refused, the error saying which forms there
  are. **How it is chosen:** it is the url the record or the issue gives for the slide of the annotation file's
  stem; no file names it.
- **`array` (optional): `mask` or `slide`.** `mask`, the default, is the label: the file's polygons filled on the
  slide's grid. `slide` is the slide's first page itself. **How it is chosen:** `slide` on a raw entry, nothing
  on a label entry. A raw is needed from this snippet only in the first form; any other value is refused with the
  two that exist. The url of a raw entry is one annotation file of its slide (in the tested dataset the `T_` file,
  which every slide has): it is read and must lie on the slide, as for a label, but a file with a `Spline` is
  taken (nothing of it is filled).

### The two files and the arrays

- **The slide gives the grid.** For a label only the tags of its first TIFF page are read: `ImageLength` and
  `ImageWidth` are the `yx` shape. The first page must be the slide's full-resolution level, which is the page a reader of
  the slide opens by default (`tiff-pyramid-tiles` with `level` 0); a first page marked as a reduced copy
  (`NewSubfileType`) is refused. TIFF and BigTIFF both; the tested slides are BigTIFF.
- **The annotation file** is

  ```xml
  <ASAP_Annotations>
    <Annotations>
      <Annotation Name="_2" Type="Polygon" PartOfGroup="_1" Color="#F4FA58">
        <Coordinates>
          <Coordinate Order="0" X="533" Y="95983" />
          ...
    </Annotations>
    <AnnotationGroups>
      <Group Name="_1" PartOfGroup="_0" Color="#64FE2E"> ...
  ```

  Every `<Annotation>` under `<Annotations>` is read, its coordinates in the order their `Order` gives.
  `Name`, `PartOfGroup`, `Color` and `<AnnotationGroups>` are not used.
- **The label** (`array: mask`) is `yx` `uint8` with values 0 and 1, access `chunk`. A file without annotations
  is a valid all-zero label (`A_tumor_057.xml` of the tested dataset).
- **The raw** (`array: slide`) is the slide's first page: `cyx` for an RGB page (c the three samples, as stored
  after tifffile's decoding: JPEG with the page's shared JPEGTables, YCbCr to RGB), `yx` for a grey one, in the
  page's dtype (`uint8` here), access `chunk`. It is what `tiff-pyramid-tiles` reads from the slide's own url
  with `level` 0. A tile the file does not store (byte count 0: the unscanned part of a CAMELYON16 slide) reads
  as the page's nodata value, 0, as in tifffile. A page with separate sample planes is refused.
- **Voxel size** is `None` for both: an ASAP file states none, and a TIFF's resolution tags describe print size.

### How a polygon is filled

The fill is ASAP's own (`AnnotationToMask`, which the deposit's `code/tab_xml2mask.py` calls with
`label_map {_0: 1, _1: 1, _2: 1}`), as far as the deposit's three sample masks show it: the rule below gives
their every pixel (see "Tested on").

- **Coordinate frame.** `X` is the column and `Y` the row, in pixels of the slide's first page, and **an integer
  coordinate is a pixel centre**: the pixel in row `r` and column `c` is tested at the point `(c, r)`.
- **A polygon holds a pixel** when its closed outline (the last coordinate joined to the first) winds around
  that point, in either direction and any number of times (winding number not 0). Polygons of one file are their
  union: a polygon drawn inside another makes no hole.
- **A point exactly on the outline** (common here, the coordinates being whole numbers) is inside on an edge
  whose inside lies at smaller `x` and outside on one whose inside lies at larger `x`; of a horizontal edge the
  upper one (smaller `y`) is inside and the lower one outside. One exception, which the sample masks show: a
  pixel on the bounding box of its polygon is never filled, so a horizontal edge that is the polygon's top and
  its rightmost corner stay 0.
- Outlines are clipped to the grid. A polygon wholly outside it raises at open: the annotation file was then not
  drawn on this slide's full-resolution level.
- A polygon with fewer than 3 coordinates fills nothing.

### Cost

- **Open** reads the annotation file whole and the slide's header and first-page tags by range; a file that
  cannot be read by range (`NeedsFetch`: a deflated zip member, as every XML of the tested zip) is staged whole,
  which for a short member is one request of the zip. The raw array of the same slide reads the same header and
  the same annotation file, and the harness cache holds them once. A step that makes requests is tried up to 4 times when the transport fails (a
  timeout, a 5xx answer, a zip directory that did not arrive whole: Zenodo does this now and then), and the
  plain url is read before the zip member.
- **Access `chunk`.** A read fills only the requested rows and columns (a step is honoured without filling what
  it skips), and for each polygon only the part of them inside the polygon's bounding box, in bands of at most
  about 4 million pixels. Opening the largest file of the dataset (`B_tumor_101.xml`, 13.3 MB, 253,461
  coordinates) takes 0.6 s of parsing; a 256 x 256 read on an outline takes 0.7 ms (2 ms at most), a 2048 x 2048
  read 30 ms (65 ms at most), a whole slide at a step of 32 takes 0.04 s. No whole plane (21.6 GB) is ever built
  unless one is asked for.
- **A read of the raw** (`array: slide`) asks by range for the tiles (or strips) that hold a requested row and a
  requested column and decodes each once; a step is honoured without decoding the tiles it skips (rows 0 and 200
  and columns 0 and 300 of a page of 64 x 128 tiles: 4 of its 30 tiles). The page's tags are read again for each
  read, from the harness cache. A 256 x 256 read of a CAMELYON16 slide (512-pixel JPEG tiles) costs 1 to 4 tiles,
  under a second when they are not cached. A slide that cannot be read by range would be staged whole, against the
  job's byte cap (a CAMELYON16 slide is 1 to 3 GB); the tested host serves ranges.

### Refused, with the reason

- files that are not exactly one TIFF and one XML file, in one of the two forms; an `array` other than `mask`
  and `slide`; a TIFF whose first page is a reduced copy; with `array: slide`, a first page that is neither grey
  nor RGB with interleaved samples; XML that is
  not well-formed, has a DOCTYPE or entity declaration, or whose root is not `<ASAP_Annotations>`; an
  `<Annotation>` outside `<ASAP_Annotations>/<Annotations>`.
- **A file with an annotation whose `Type` is not `Polygon`**, with the counts by type and each such annotation's
  number, name, group and number of coordinates. No annotation is left out silently, so such a file has no label
  from this snippet and is left out of the binding (as the url of a raw it is taken). See "Known limits" for the
  7 files of the tested dataset.
- A coordinate without finite numeric `X` and `Y`, or whose `Order` is missing, not a whole number or repeated
  within its annotation.

## Known limits

- **`Spline` annotations are not filled: 7 of the dataset's 208 files are refused.** 13 of its 2,382 annotations
  are of Type `Spline`: `A_tumor_046.xml` (1), `B_tumor_037.xml` (4), `B_tumor_038.xml` (1), `B_tumor_041.xml`
  (2), `B_tumor_042.xml` (2, the same coordinates as those of `B_tumor_041.xml`), `B_tumor_049.xml` (2) and
  `T_tumor_038.xml` (1). A spline is 16 to 139 control points up to 10,918 pixels apart, which ASAP draws as a
  smooth curve; whether its converter fills that curve or the straight-sided polygon through the control points
  is not shown by any file of the deposit (the three sample masks are of `tumor_034`, which has polygons only),
  and ASAP's source could not be read while this was written. The two readings differ by hundreds of pixels
  where control points lie thousands apart. A reader that fills them supersedes this one; until then
  these 7 files get no label, and their 201 siblings are read.
- `Dot`, `PointSet`, `Rectangle` and measurement annotations are refused likewise; the dataset has none.
- The on-outline rule and the bounding-box exception are fitted to three masks whose coordinates are whole
  numbers. For fractional coordinates the same rule is applied (a pixel centre strictly inside the bounding
  box); no file checks it.
- The class is not in the label: every polygon is 1 whatever its `Name` and `PartOfGroup` (the dataset's files
  use `_0`, `_1` and `_2` for both without a pattern that follows the class). A dataset whose groups are its
  classes needs another reader.
- The label is as coarse as the annotation: hand-drawn regions of tissue, with a coordinate every pixel in some
  files and every few hundred pixels in others.
- **The source a crop records is the annotation file's** in the `slide` form: the harness records the validators
  of a binding's urls, here the zip's, not the slide's. A slide replaced on its host is not noticed through them
  (a read of the raw refuses a first page whose shape or dtype changed since open).
- With `array: slide` only the first page is read; a reduced level of the pyramid is not offered (no `level`).
- A slide whose every annotation file has a `Spline` has no label from this snippet and so no place in a binding
  (`tumor_038` of the tested dataset: `T_` and `B_` have one each and there is no `A_`).
- `harness describe` is not needed: `slide` is a url the record or the issue gives, and `array` says whether the
  entry is the raw or a label.

## Tested on

`zenodo-17549031-camelyon16-tab-context-annotations` (examples/): slides `tumor_034.tif` and `tumor_002.tif`
(BigTIFF, first page 221184 x 97792 and 219648 x 97792) as raws, each bound by its `T_` file with the slide in
`slide` and `array: slide`, with `T_`, `B_` and `A_tumor_034.xml` and `T_` and `B_tumor_002.xml` as labels (the
zip has no `A_tumor_002.xml`), each with the slide of its stem in `slide`.

**Against the deposit's sample masks, every pixel.** `sample_masks/*/{T,B,A}_tumor_034_mask.tif` are the
deposit's own ASAP rasters of the three `tumor_034` files (221184 x 97792 uint8, values 0 and 1, 512-pixel LZW
tiles). Each was compared at full resolution, tile by tile over the whole plane, with the same region read
through this snippet's parser and fill:

| file | polygons | pixels of 1 in the mask | in the snippet's label | pixels that differ |
|---|---|---|---|---|
| `T_tumor_034.xml` | 10 | 1,126,342,630 | 1,126,342,630 | 0 |
| `B_tumor_034.xml` | 11 | 287,527,578 | 287,527,578 | 0 |
| `A_tumor_034.xml` | 2 | 1,722,562 | 1,722,562 | 0 |

What the masks decide: with an integer coordinate read as a pixel corner instead of a centre, about 4,500,
111,000 and 177,000 pixels differ (A, B, T); with the outline one pixel further along x or y, about 4,300 to
282,000; with X and Y exchanged nothing fits. With the centre frame and a point on an edge counted the other way round 379 pixels of
the A mask differ, and without the bounding-box exception 2 (A), 4,409 (B) and 4,336 (T), all of them on a top
horizontal edge or a rightmost corner.

**Against the slides.** Each slide's own page 6 (the slide at 1/64) was read through `tiff-pyramid-tiles` (from
the slide's own url, outside any binding) and
compared with the label read at every 64th row and column. Of the pixels of the `T_` (tissue) label, 81.2%
(`tumor_034`) and 85.5% (`tumor_002`) are stained tissue (neither glass nor unscanned black), against 0.9% and
1.0% of the pixels outside it; with the label mirrored in x, in y or in both, 8.3%, 29.7% and 0.0% (`tumor_034`)
and 12.2%, 20.2% and 28.8% (`tumor_002`). So the frame is the first page's, without mirror or transpose. (The
`B_` label marks pale background tissue, fat for the most part, which this test does not tell from glass.)

**The dataset's other annotation files.** All 208 XML files of the zip were read through the snippet's parser:
root `<ASAP_Annotations>` in each, 2,382 annotations (2,369 `Polygon`, 13 `Spline`), `PartOfGroup` `_0` (653),
`_1` (428) or `_2` (1,301), 6,704,220 coordinates, every `X` and `Y` a whole number and none negative, `Order`
`0..n-1` in file order, at least 3 coordinates per annotation and 65,986 at most. 201 files open (2,318
polygons; `A_tumor_057.xml` has none) and 7 are refused for their splines (above).

**The fill** was compared with an independent point-in-polygon test (the rule above, edge by edge over the whole
grid) on synthetic polygons: integer and fractional coordinates, both drawing directions, rectangles (edges
through pixel centres), a polygon inside another, an outline that crosses itself, a 3,000-coordinate outline
with sub-pixel edges, repeated coordinates and polygons over the grid's corners. Equal on every pixel for the
whole plane and for 200 random regions each (integer indexes, slices with steps 1, 2, 3, 5 and 32 and negative
steps) with bands of 7, 1,000 and 4 million pixels.

**The raw against `tiff-pyramid-tiles`.** `tumor_034.tif` and `tumor_002.tif` were opened as `array: slide`
(both forms) and through `tiff-pyramid-tiles` from the slide's own url: the same axes, shape and dtype, and
equal pixels on 13 regions of each slide (256 to 1200 pixels on a side on tissue, glass and the slide's last
rows and columns; one channel, channels reversed, steps of 3, 5 and 512, negative steps, integer indexes, an
empty slice). On the same regions the label is the same in the two forms.

**The raw on synthetic slides** over the harness's range server, against `tifffile.imread` of the same file:
RGB JPEG tiles, YCbCr JPEG tiles in a BigTIFF, RGB LZW tiles (64 x 128), grey `uint16` deflate strips and grey
uncompressed tiles, with sizes that are no multiple of the tile; the whole page and 150 random regions each
(integer indexes, slices with steps up to 200, negative steps, a channel index or slice), as a plain XML and as a
deflated zip member. The refusals above were raised on them, and a `slide` on a host the job is not granted
fails with `HostNotAllowed` naming the host.

**Through the harness**: `harness smoke` on the example binding passes (raws `[3, 221184, 97792]` and
`[3, 219648, 97792]`, five labels of the raws' rows and columns, 9,836,144 bytes fetched; its two warnings are
that the record gives no dtype for a raw), and `harness crop --n 4` makes four crops with their labels (40 draws
without a label pixel and 2 without content were drawn again). The binding's every url is on `zenodo.org`.

**The whole dataset, in the `slide` form** (through the harness's loader and `io`, not a binding): each of the
73 slides was opened as `array: slide` by its `T_` file with `slide: .../CAMELYON16/images/tumor_NNN.tif`, and
each of the 208 XML files as a label with the slide of its stem. 73 raws open, all `cyx` `uint8` with the axes,
shape and dtype `tiff-pyramid-tiles` gives the slide's own url (47 different shapes, 19 slides of 221184 x 97792,
others wider than high such as 107520 x 147456); 201 labels open with their raw's rows and columns and the 7
files with a `Spline` are refused; no file has an annotation wholly outside its slide. On 72 slides a 256 x 256
patch of the raw at the middle of the largest polygon's bounding box is equal to the same patch through
`tiff-pyramid-tiles` (`tumor_038` has no label to place one by, see "Known limits"). No error; about 40 minutes,
most of it Zenodo's throttled member downloads.

**The whole dataset, in the two-url form.** With this snippet's first version, `harness smoke` passed on a
binding of the full extent, which is not the example: all 73 slides as raws (`tumor_NNN.tif` for the 73 stems of
the zip, through `tiff-pyramid-tiles`) and the 201 XML files without a spline as labels, each as
`urls: [<slide>, <annotation>]` with the slide of its stem. Every label opened with its raw's rows and columns
(the slides have 12 or more different shapes, 19 of them 221184 x 97792, some wider than high such as 100352 x
131072) and no file has a polygon wholly outside its slide. No error; the 73 warnings are the raw dtype again.
Zenodo throttled the member downloads: the run took about an hour. Such a binding is refused by the worker for
this record (the slides' host is not the record's), which is why the example has the `slide` form.
