# png-colour-coded-instances-i324

Reads colour-coded instance mask PNGs and presents them as one `uint32` array of **instance ids**: one integer
`yx` plane per file, one file per z plane, or no z axis for a single file.

In such a mask every object is filled with one of a few colours, chosen so that two objects that touch have
different colours, and the same colour is used again for objects that do not touch. A colour is therefore not
an id: in BBBC039 three colours cover about 120 nuclei per image. The id of a pixel is the connected region of
equally coloured pixels it lies in. `image-tiles-glob` reads such a file as its R, G, B, alpha samples on a `c`
axis; `png-rgb-colour-class-ids` maps each colour to one id (and refuses RGBA), which gives one id to every
object of that colour.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. A label array bound with a glob over one folder
  pairs plane for plane with a raw array bound over a sibling folder when the two sorted name lists pair. The
  snippet cannot check that across arrays, so the binding's `reasons` must say why the names pair.
- **Files.** PNG colour type 6 (RGBA) or 2 (RGB) at bit depth 8. Anything else raises at `open_array` (first
  file) or `read` (the others), naming the colour type and bit depth found. An alpha sample must be 255 on
  every pixel; a file where it is not raises at `read` and the error lists the alpha values with their pixel
  counts. Every file of one array must have the first file's height and width; one that differs raises at
  `read`. Files of different sizes are separate arrays (one `labels` entry each).
- **Colours.** A pixel's colour is its R, G, B triple, compared exactly. Black, `[0, 0, 0]`, is the background
  and reads as 0. Every other colour is an object colour; the snippet needs no colour table and does not care
  how many colours a file uses.
- **Ids.** Within one file, every connected region of pixels of one non-black colour gets its own id. Ids run
  from 1 without gaps, in the order of the regions' first pixels (top row first, left to right within a row).
  **Ids are per file**: every plane starts again at 1, so an id means nothing across z. A file with no
  coloured pixel is an all-zero plane.
- **`connectivity`** (optional, the only param): `4` (default) or `8`; any other value raises and names the
  two. It says which pixels of one colour form one region:
  - `4`: pixels that share an edge. Every id is then one 4-connected component, which is what
    `harness describe --binding` counts (`one_component_ids`).
  - `8`: pixels that share an edge or a corner. A pixel that hangs on its object by a corner only stays with
    the object instead of becoming a tiny object of its own; two objects of one colour that meet at a corner
    become one id.

  How to choose it without any other tool: the two readings differ only where equally coloured pixels touch by
  a corner and not by an edge. Bind the masks once with each value and run `harness describe --binding` on
  both: where the number of `ids` of a plane is the same, the choice makes no difference there. Where it
  differs, `4` has more ids, and the question is whether the extra ones are objects. If they are a pixel or
  two beside a large region of their colour, they are corners cut off by a neighbour and `8` is right (this is
  BBBC039, below). If the file's colouring lets objects of one colour meet at a corner, `8` merges them and
  `4` is right. The binding's `reasons` must say what was compared.
- **Axes.** `zyx`, or `yx` with one file; never a `c` axis. **dtype** `uint32` always: the number of regions is
  not known before a file is read. **Voxel size:** `None`; a PNG's pHYs chunk describes print size.
- **Access.** `plane`: one file is one z plane. A region's id depends on all the regions before it, so the
  whole file is decoded and labelled whatever region is asked for, and `read` returns that region of it.
  `open_array` reads the first file's header only (the first 33 bytes) and no pixels; `read` fetches the file
  it needs and keeps the last file's ids, so the crops of one plane decode and label it once. A stored member
  or a Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range) raises
  `NeedsFetch` and is staged whole with `io.fetch`.
- **Cost.** Labelling is done in numpy on the runs of one colour along each row, joined to the runs below by
  union-find. It takes about 22 bytes per pixel above the decoded samples (4) and the colours (4). A 520x696
  BBBC039 mask, once staged, is decoded and labelled in about 8 ms; a 4160x5568 mask (64 BBBC039 masks side by
  side, 7,468 regions) is labelled in 1.0 s with `4` and 1.4 s with `8`.

## Known limits

- 8-bit RGBA and RGB only. A greyscale or palette PNG, a 16-bit PNG, and colour-coded JPEG or TIFF masks
  raise. Only RGBA files were read from a real dataset; the RGB path (colour type 2) was tested on files
  written for the test. Interlaced files are whatever `imagecodecs.png_decode` makes of them and were not
  tested.
- The background is black. A mask whose background has another colour is read with its background as one
  more object (or several), and black objects on it as background. There is no param for it.
- Opaque alpha only. A mask that marks its background by transparency raises; the snippet does not decide
  what a transparent pixel means.
- Exact colours only. A mask with anti-aliased or JPEG-blurred borders has in-between colours along every
  border, and each of them becomes a region of its own; nothing here detects that.
- The ids are only as good as the file's colouring. Two objects that touch and were given the same colour are
  one id, with either connectivity; the snippet cannot see a border that the file does not draw.
- No region is dropped or merged by size: specks of one pixel are ids like any other.
- Ids are not stable across files or connectivities, and not unique along z.
- Each file is read, decoded and labelled whole in memory (about 30 bytes per pixel). No pyramid levels.

## Example

`examples/bbbc039-u2os-nuclei.yaml`: BBBC039 (Broad Bioimage Benchmark Collection), 200 fields of view of
Hoechst-stained U2OS nuclei, 520x696, with one manually annotated mask each. Raw by `image-tiles-glob` over
`images.zip::images/*.tif` as `zyx` (200, 520, 696) uint16; label by this snippet over
`masks.zip::masks/*.png` as `zyx` (200, 520, 696) uint32. Both zips' members are deflated, so each file is
staged whole (a mask is about 14 kB).

What the files hold, counted over all 200 masks: colour type 6, bit depth 8, chunks IHDR, IDAT, IEND only;
four colours, `[0, 0, 0]` (80.4% of the pixels), `[1, 0, 0]` (17.1%), `[2, 0, 0]` (2.3%) and `[3, 0, 0]`
(0.2%), alpha 255 everywhere. The dataset's page says: "if two nuclei touch, they are labeled with a different
color. These annotations need to be decoded into labelled matrices". It links example code for the decoding in
a gist on `gist.github.com`, a host this job could not reach, so the gist was not read and nothing here rests
on it.

The binding sets `connectivity: 8`. Read over all 200 planes, the masks hold 23,617 regions with `4` and
23,615 with `8` (the page says around 23,000 nuclei). They differ in two places, on planes 116 and 166, and in
both the extra region of `4` is a corner of a nucleus cut off by its neighbour of another colour (`.` is
black, digits are the red sample):

```
plane 116                plane 166
1111111......            .......111111
111111.......            ........11111
111111.......            ........11111
222211.......            .......111111
2222221......            ......1222222
2222221......            .222222222222
2222222222...            2222222222222
```

With `4` the two `1` pixels that end the fifth and sixth rows of plane 116, and the `1` of the fifth row of
plane 166, are objects of their own; with `8` they belong to the 663-pixel and the 852-pixel nucleus above
them, which they touch by a corner. Those two joins
are the only ones `8` makes, so it merges no two nuclei. On these two planes one id then has two 4-connected
components.

Measured with `8`: 0 to 231 ids per plane, median 125; planes 68, 138 and 145 have no annotation and read as
all 0. Region sizes are 1 to 2,543 pixels, median 626; 892 regions are smaller than 25 pixels (59 smaller than
10, five of 1 pixel), small annotated objects and specks that the reader returns as they are.
`harness describe --binding` on planes 20, 60, 100, 140 and 180: 88, 152, 69, 119 and 128 ids, each with one
component (the same with `4`), fraction nonzero 0.14 to 0.26. The masks' names pair with the images' (the same
200 stems in the same order), and on every 20th plane the raw's mean inside the labelled pixels is 3.2 to 4.5
times its mean outside.

The labelling was checked against a flood fill written for the test on 310 planes (random colour planes, a
spiral, single rows and columns, corner-only contacts) with both connectivities: the same ids, pixel for pixel.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
