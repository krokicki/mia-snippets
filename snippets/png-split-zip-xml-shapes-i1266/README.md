# png-split-zip-xml-shapes-i1266

Reads RGB PNG images that are members of a **split (multi-part) zip** and the shapes drawn on them, one XML per
image in a **second zip of one part**, where an image and its XML are **paired by name**. The same urls are
bound twice with the same params but for `read` (and `classes`):

- `read: image`: the images, one per z plane, `zcyx`, c = red, green, blue, `uint8` (or `uint16` for 16-bit
  PNGs);
- `read: label`: the shapes of the item names in `classes`, one plane per XML, `zyx`, `uint16`: each shape
  filled with the 1-based number of its `<item>` in its file, 0 where no shape is.

Both arrays hold the same pairs in the same order, because each of them works out the pairs from both patterns.

## The XML

It is not Pascal VOC (the `png-voc-*` snippets refuse it). It looks like the XML export of the labelling tool
精灵标注助手 (Colabeler); the deposit does not name its tool.

```xml
<doc>
  <path>1656bj007\0000.png</path>            <!-- slide, backslash, number: not the member's name -->
  <outputs><object>
    <item><name>异常</name><bndbox><xmin>1016</xmin><ymin>1268</ymin><xmax>1121</xmax><ymax>1391</ymax></bndbox></item>
    <item><name>异常</name><polygon><x1>1343.01</x1><y1>949.01</y1><x2>1420.99</x2><y2>952.02</y2>...</polygon></item>
    <item><name>异常</name><cubic_bezier><x2>..</x2><y2>..</y2><x2_c1>..</x2_c1><y2_c1>..</y2_c1><x2_c2>..</x2_c2>
          <y2_c2>..</y2_c2><x1>..</x1>...</cubic_bezier></item>
  </object></outputs>
  <time_labeled>1576585317690</time_labeled><labeled>true</labeled>
  <size><width>2048</width><height>2048</height><depth>3</depth></size>
</doc>
```

One `<item>` is one shape with a class `<name>` and one of three kinds of outline:

- `<bndbox>`: `xmin`, `ymin`, `xmax`, `ymax`;
- `<polygon>`: corners `x1`, `y1`, `x2`, `y2`, ... (fractions occur), closed from the last to the first;
- `<cubic_bezier>`: anchors `xN`, `yN`, each with a control point before it (`xN_c1`, `yN_c1`) and after it
  (`xN_c2`, `yN_c2`), written from the last anchor to the first. The curve from anchor N to anchor N+1 is the
  cubic through N, N's `c2`, (N+1)'s `c1`, N+1, and it is closed from the last anchor to the first. It is drawn
  as 16 straight pieces per curve. Which control point is which is not documented anywhere I could read; it was
  taken from the example's 26 curves: of the control points 5 pixels or more from their anchor, 68 of 69 `c2`
  point to the next anchor and 68 of 68 `c1` to the one before, and every curve is shorter this way round than
  the other.

**Open reads every XML** (they are small: 3.7 MB for 8,037) and raises one error that names each thing it does
not read with the number of files and the first twelve names: a root other than `<doc>`, `<labeled>` other than
`true`, more than one `<outputs>` or `<object>`, an `<item>` without a `<name>` or without exactly one of the
three shapes, a coordinate that is missing or no number, a `<path>` that names another file than the XML's own
(`<slide>\<number>.png` for `<slide>_<number>.xml`, or the file's own name), a missing `<size>`. A `<size>`
that is not the first image's height, width and 3 raises with every size and its file count. An XML without
items is an empty plane. An XML with a DOCTYPE or an entity declaration is refused.

## A split zip

A zip made with `zip -s` (or WinZip, 7-Zip, WinRAR "split to volumes") is several files: `name.z01`, `name.z02`,
... and last `name.zip`. The `.zip` is not a zip on its own. It holds the archive's directory and the end of the
data; the members' bytes are in all the parts. The directory gives, for each member, the number of the part its
local header is in and the offset within that part, and a member's bytes run on into the next part where a part
ends. Python's `zipfile`, and with it `io.list`, `<zip>::<member>` urls and every other zip snippet, refuses
such an archive (`BadZipFile: zipfiles that span multiple disks are not supported`).

This snippet parses the directory itself (the end record, the zip64 records, the directory entries with their
part numbers and zip64 fields), reads each member by range from the part or parts that hold it, inflates it and
checks its length and CRC against the directory. A zip of one part is read the same way, which is how the
annotations' zip is read, and an images' zip of one part works too. The transport is that of
`jpeg-split-zip-mask-pairs-krokicki-277`, which reads JPEGs and JPEG masks.

## Urls and params

- **Urls.** The parts of the images' zip **in order** (`.z01`, `.z02`, ..., then the `.zip` that ends them), and
  after them the annotations' zip, which is the last url. Each url is a plain file url; a `::member` part
  raises. How many parts there are is in the `.zip`: given the `.zip` and the annotations' zip alone, open
  raises with the number (`... is part 16 of the images' zip, which is split into 16 parts, and 1 url was given
  for it. Give all 16 in order: the files beside it named .z01 to .z15, then this one`). File ids on a host need
  not be in part order (figshare's are not): the order is that of the names.
- **`images`**, **`annotations`**: member name patterns with exactly one `*` and no other wildcard, e.g.
  `JPEGImages/*.png` and `anno_copy/*.xml`. The `*` stays inside one folder. The text the `*` stands for is the
  pair's name. **Without a pattern, or when one matches nothing, open raises and lists the zip's folders** with
  the number of files of each extension and one file name (`JPEGImages/ (8037 .png, e.g.
  1654bj005_0021.png)`). A matched file without a partner raises and names the files.
- **`read`**: `image` or `label`; anything else raises naming the two.
- **`classes`** (with `read: label`, required): the item names whose shapes the array draws, e.g. `["异常"]`.
  Blanks around a name in the XML are dropped (`' 异常'` is `异常`); nothing else is folded, so a name that
  joins two (`异常，菌群失调`) is a name of its own. Items of other names are not drawn. **Without it, or with
  a name no XML uses, open raises and lists every name** with its items, its files and its kinds of shape:
  `'异常' (12991 items in 7506 files: 11939 bndbox, 1026 polygon, 26 cubic_bezier); '滴虫' (1428 items in 405
  files: 1413 bndbox, 15 polygon); ...`. One label array per group of classes; `classes` with `read: image`
  raises.

Choosing them: bind the urls with `read` only and run `harness smoke`. The error lists the folders of the
images' zip; add `images` and it lists those of the annotations' zip; add `read: label` and it lists the class
names. Nothing here needs `harness describe` or `harness list`, which cannot read a split zip.

## What the arrays are

- **Planes.** The pairs, in the **natural order** of the `*` part: runs of digits compare as numbers
  (`a_2` before `a_10`). z is the order of independent images, not depth.
- **Images.** 8- or 16-bit RGB PNGs as `imagecodecs.png_decode` returns them, `(Z, 3, Y, X)`. The first
  image's header (size, bit depth, colour type) is read at open, from the start of its member, and it must be
  RGB: grey, palette and alpha raise, saying what the file is. **Every other image is checked against it when
  it is read**, not at open: a header is at the start of a deflated member, and `io` reads in 1 MiB blocks, so
  reading 8,037 headers would fetch 8 GB. A file of another size, depth or colour type raises, naming it;
  nothing is padded, cropped or converted.
- **Label ids.** The number of the `<item>` in its file, counted from 1 over all items, drawn or not, so an id
  is found in the XML by counting. Ids are per plane, not across planes, and are not consecutive where `classes`
  leaves items out.
- **Which pixels a shape covers.** Pixel (row, column) is the square from (column, row) to (column + 1,
  row + 1) in the XML's x and y, and it belongs to a shape when its centre lies inside the outline. A box of
  whole numbers therefore fills rows `ymin` to `ymax - 1` and columns `xmin` to `xmax - 1`, the convention of
  the catalog's VOC snippets. A polygon or curve that crosses itself is filled even-odd. The part of a shape
  beyond the image is no pixel (817 boxes of the example reach up to 60 pixels over an edge). **A shape that
  covers no pixel centre draws nothing**: a box without height or width, a polygon of one or two corners.
  Whether the tool counts x from a pixel's edge or its centre is not known; the difference is half a pixel.
- **Overlap.** A pixel carries one id: the shapes of a plane are painted from the one of most pixels to the
  one of fewest, so the smaller of two is on top; of two of one size the later item is.
- **Size.** That of the first image, which every XML's `<size>` must state (checked at open).
- **Voxel size:** `None`. The example's PNGs have a pHYs chunk of 11,811 pixels per metre, which is 300 dpi, a
  print density.
- **Access.** `plane`: a file is read and decoded whole whatever the region; the last plane decoded is kept, so
  the three c planes of an image cost one decode. A read fetches the member's bytes by range from one part, or
  two where the member crosses a part's end. A label plane costs no bytes: the XMLs are held from open. A part
  whose server answers no Range is staged whole with `io.fetch`.
- **Open** reads the two directories, every XML and the first 1 MiB of the first image's member. It decodes no
  image. Each array does this, and the blocks stay in the job's cache.

## Known limits

- The other images' headers are checked when read, not at open (above).
- The order of the parts is the binding's. A part left out, repeated or out of place is found when a member is
  read: there is no local header at the place the directory names, or it is another member's, or the bytes fail
  to inflate or fail the CRC. Each raises saying that the urls must be the archive's parts, complete and in
  order. Only the number of parts is checked at open.
- One folder per array (one `*`, which does not cross `/`), one images' zip and one annotations' zip; the
  annotations' zip is not split; no nested zips; stored and deflated members only; no encrypted members.
- Shapes are filled, not outlined, and there are no class ids: an array is the instances of the classes it is
  given. A box is the annotator's rectangle about a cell, not the cell's outline.
- Shape kinds other than the three raise at open (the tool can draw more; the example has none).
- The per-entry zip64 fields (a member of 4 GiB or more) are parsed but met no file.

## Example

`examples/figshare-27901206-cervical-cytology-abnormal-cells.yaml`: 8,037 patches of ThinPrep cervical cytology
slides, figshare article 27901206.

- `JPEGImages.zip` is the last of 16 parts (`.z01` to `.z15` of 2,684,354,560 bytes, `JPEGImages.zip` of
  751,502,500). Its directory lists 8,037 PNGs, all deflated (214 kB to 6.3 MB, most 5.7 to 5.9 MB), 140 to 589
  in each part; 15 of them cross a part's end. The four PNGs decoded are 2048x2048, 8-bit RGB, not interlaced.
- `Annotations.zip` (3,683,110 bytes): `anno_copy/<slide>_<NNNN>.xml`, 8,037 files, each with its PNG.
- **The XMLs hold more than the issue and the record say.** All 8,037 have one `<object>`, `labeled` true,
  `<size>` 2048x2048x3 and a `<path>` that agrees with their name. They hold 15,793 items (1 to 23 per file):
  14,696 boxes, 1,071 polygons and 26 curves, under six names: `异常` (abnormal; 12,991 with the 98 written
  ` 异常`), `滴虫` (trichomonas; 1,428), `菌群失调` (flora imbalance; 1,309), `放线菌` (actinomyces; 32),
  `念珠菌` (candida; 30) and `异常，菌群失调` (abnormal, flora imbalance; 3). The English is my reading of the
  names; the deposit describes "annotations of abnormal cervical cells" only. The record's 15,761 boxes is 32
  fewer than the items; I could not tell which 32 it leaves out (the `放线菌` items are 32, and so are the
  shapes of the example's label that draw nothing).
- Bound as one raw `(8037, 3, 2048, 2048)` and one label `(8037, 2048, 2048)` with `classes: [异常,
  异常，菌群失调]`: 12,994 items, of which 32 draw nothing (27 polygons of one or two corners, 3 boxes without
  height, 2 curves whose anchors are one point). 7,508 planes have a shape and 529 are all 0; ids reach 23;
  shapes overlap on 306 planes and none is hidden whole.

What was tested, from ndownloader.figshare.com through the harness's `io`:

- `harness smoke`: ok, the shapes above, 11.7 MB, 17 s. `harness crop --n 4`: 4 crops, 21.2 MB, 10 s;
  `harness preview` draws the boxes about cells. `harness verify`'s one error, `crop.json has no licence`, is
  the record block of the issue, which carries no licence.
- Images, read whole through the snippet and compared with a PNG decoder written for the test (zlib and the
  five filters): `1656bj007_0000` (an ordinary one), then `1654bj005_0021` (the archive's first member, at byte
  45 of part 1, on which the earlier rounds' reads ended), then two that cross a part's end:
  `1657bj008_0301` (starts at byte 2,679,132,145 of part 1) and `1741bj080_0211` (the last 10,170 bytes of part
  8, the rest in part 9). All four are equal, as are regions and c and z ranges of them. A plane costs 4 to 6
  MiB and 1 to 9 s.
- Labels: every one of the 8,037 planes equals a rasterisation written another way for the test (the XMLs
  extracted by other code, boxes as slices, each pixel centre tested against each edge).
- Synthetic archives made with Info-ZIP `zip -s 512k` (deflated and stored, 8 images over 4 or more parts,
  members crossing parts) and served by the harness's test range server: every plane of both arrays, the
  natural order, boxes cut at the image's edge, a box inside a box, a quarter-circle curve, shapes that draw
  nothing, the class choice; an images' zip of one part on a server that ignores Range; a 16-bit RGB set; and
  each error named above (no `read`, no pattern, no match, a file without a partner, too few urls, the `.zip`
  not last, parts out of order, no `classes`, an unknown class, each XML fault, a grey first image, and an
  RGBA image, a smaller image and a JPEG met at read).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
