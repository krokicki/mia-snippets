# png-xml-objects-bbox-zip-i1439

Reads the **object boxes** of the PNG images in one zip, from one XML per image, and rasterises each image's
boxes on that image's z plane: as object numbers (`boxes: instance`) or as class ids (`boxes: semantic`).

The XMLs look like Pascal VOC and are not:

```xml
<annotation>
  <filename>1</filename>
  <size><width>2112</width><height>1584</height><depth>24</depth></size>
  <segmented>1</segmented>
  <objects>
    <object>
      <id>142</id>
      <name>Gomphonema drutelingense</name>
      <bbox><xmin>554</xmin><xmax>712</xmax><ymin>1110</ymin><ymax>1577</ymax></bbox>
    </object>
  </objects>
</annotation>
```

The objects lie in one `<objects>` element (VOC: directly in `<annotation>`), the box is a `<bbox>` (VOC:
`<bndbox>`), and each object has a numeric class `<id>` beside its `<name>`. The catalog's VOC readers
(`png-voc-zip-sizes-i483` and the others) find no object in such a file. This snippet reads this layout only; a
VOC file raises here, with what its `<annotation>` holds.

It gives **the boxes only**. The images are read by a snippet for PNGs in a zip
(`png-zip-threshold-masks-glob-i440` in the example), and the boxes pair with its array plane by plane.

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params; a `::<glob>` url raises.
- **`images`, `annotations`** (both needed). `fnmatch` patterns over the zip's member names (`*` also crosses
  `/`) for the images and for the XMLs. They must match the same file names (without folder and extension): an
  image without XML or an XML without image raises at open and is named. Pairing is by member name; the XML's
  `<filename>` is not read. One folder per pattern: two matches of one file name raise.
- **Planes.** One per image, **in the order of the image member names as strings** (`images/1.png`,
  `images/100.png`, `images/1001.png`, ...). That is the order in which a reader that sorts a glob's matches
  presents the images (`png-zip-threshold-masks-glob-i440`, `io.expand`), so with `images` set to that reader's
  glob, plane k of the boxes belongs to plane k of the images. The order is by the whole member name, not by the
  name without extension (`a-b.png` comes before `a.png`).
- **Plane size.** Every XML states its image's `<size>`; all matched XMLs must state one size, which is the
  planes' height and width. XMLs of several sizes raise with each size, its file count and its first image, and
  the patterns must then choose the files of one size. **No image is read**, so that a host that limits requests
  is not asked for a header per file: that an image has the size its XML states is not checked here. The harness
  refuses a label whose planes are not its raw's size.
- **A box** covers the rows `ymin..ymax` and the columns `xmin..xmax`, **both ends included**, 0-based: `<bbox>`
  gives the first and the last pixel column and row of the object. This is what the example's files show (see
  *Example*), and it is one row and one column more than the `[min, max)` of the catalog's VOC snippets.
  - A box that reaches past its image is cut to it. A box that keeps no pixel (`xmin > xmax`, or wholly
    outside) raises, as does a corner that is not a whole number.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost; a box that others cover completely is not in the plane at all.
  - An empty `<objects>` is an all-background plane.
- **`boxes: instance`** fills each box with its object's 1-based number in its XML, in file order. Ids restart
  on every plane.
- **`boxes: semantic`** fills each box with its class id, which `classes` chooses:
  - `classes: id`: the object's `<id>`, the files' own class number. Open checks over all matched XMLs that it
    is one: a whole number from 1 to 65535, one `<id>` per `<name>` and one `<name>` per `<id>`; otherwise it
    raises and names the conflict. The ids need not be consecutive.
  - `classes: [name, ...]`: the position of the object's `<name>` in the list, from 1. Every name the XMLs use
    must be in it; it may hold names they do not use. `<id>` is not read then.
- **Array.** `zyx`, `uint16`, 0 where no box is. Voxel size `None`: the XMLs state none.
- **The labels are boxes, not masks.** A plane says where a rectangle was drawn around an object, not where the
  object's outline is. Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access and cost.** `open_array` reads the zip's directory and every matched XML, and keeps the boxes; `read`
  paints the region it is asked for and reads nothing. `access` is `plane`, as the images of these planes are a
  file each. The zip is read by range through `io.open`, in few requests:
  - the last MiB of the zip in one read (the directory is there, and small members stored last);
  - then the XMLs in runs of members that lie less than 1 MiB apart (8 MiB at most a run), one read a run, so
    adjacent 1 MiB blocks are one request and no block is asked for that holds no XML. Blocks the job already
    holds cost nothing: a second array of the same zip, or the directory another snippet read, is free.
  - The example's zip (9.4 GB on Kaggle, XMLs stored last) opens with three requests in all: the refused HEAD,
    the one-byte GET that gives the size, and one read of 1.4 MB. A second box array of the job costs none.
  - A server that ignores Range, or a deflated inner zip, raises `NeedsFetch` and the whole zip is staged with
    `io.fetch`.
  - The members are inflated here from the bytes of a run and checked against the directory's size and CRC; a
    member that is not plainly stored or deflated, or does not check, is handed to `zipfile`, whose refusal is
    the error.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files; each error lists the choices:

- `images`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts: `'annotations/*.png' (2197), 'images/*.png' (2197), 'xmls/*.xml' (2197)`. A pattern that matches
  nothing gives the same list. `images` is the glob of the raw the boxes pair with.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is (a box per object; a class per
  box). Left out, the error names the two. Both can be bound, as two labels.
- `classes` (with `semantic`): leave it out and the error lists every `<name>` the matched XMLs use, sorted, with
  its `<id>` and its object count: `'Achnanthidium biasolettianum' (<id> 77, 60 objects), ...`. Where each name
  shows one `<id>`, `classes: id` keeps the dataset's own numbers, and that list is what the ids mean (copy it
  into the binding's reasons). Where a name shows two ids or none, or the ids are not wanted, give the names as a
  list in the id order the record asks for.
- `count`: the record's number of images, as for the raw, so that a changed archive fails at open.
- The array's shape, which `harness smoke` prints, shows the planes and the size the XMLs state.

## Known limits

- This XML layout only: `<annotation>` with `<size>` (`<width>`, `<height>`) and `<objects>`; no Pascal VOC, no
  polygons. `<filename>`, `<segmented>` (in the example the number of objects) and `<depth>` are not read.
- No images: a raw comes from another snippet, and nothing here checks an image against its XML's `<size>` or
  that the other snippet's planes are in this order. Both readers ordering the same glob's matches by member
  name is what pairs them; `count` on both pins the number.
- One size per array. Images of several sizes need one array per size (patterns that choose them) and a raw
  reader that does the same.
- Open reads and parses every matched XML for each array (from the blocks the job holds, after the first) and
  keeps every box in memory.
- XMLs that are spread through the zip between large members cost a request per run of them, up to one per XML.
- More than 65,535 objects in one file, class ids above 65,535, and XMLs with a `DOCTYPE` or entity declaration
  raise.
- Boxes cut to the image, several sizes, a name list, a nested zip, stored members, a server without Range and
  the refusals were exercised on synthetic zips only; the example is deflated XMLs in a plain zip URL, none of
  whose boxes reaches past its image.

## Example

`examples/kaggle-huseyingunduz-diatom-dataset.yaml`: the Kaggle diatom dataset, one zip of 9,356,771,056 bytes
(all members deflated) with `images/<n>.png` (2,197 RGB photographs of 2112 x 1584), `annotations/<n>.png`
(black and white masks) and `xmls/<n>.xml`. The XMLs hold 3,027 objects (0 to 7 per image, 13 images with
none) of 68 species; `<id>` and `<name>` map one to one (ids 1..143, not consecutive). Bound as the raw and the
binary mask through `png-zip-threshold-masks-glob-i440`, plus this snippet's `instance` boxes and `semantic`
boxes with `classes: id`.

What was checked on the real files:

- **The box convention.** The first 3 MiB of the zip hold 975 of the annotation PNGs. In each of the 682 of
  them whose XML has one object, the smallest and largest white column and row of the mask equal the XML's
  `xmin`, `xmax`, `ymin`, `ymax` exactly (682 of 682); the 5 whose XML has no object are all black. So the
  corners are 0-based and both inside the box.
- **Every plane.** All 2,197 XMLs, taken from the zip by range and put into a local zip with the real member
  names and order: each `instance` plane, each `semantic` plane with `classes: id` and each with a list of the
  68 names, read through the snippet, equals a separate whole-plane rasterisation (`ElementTree`, numpy
  slices). No box reaches past its image or is empty; 118 pairs of boxes overlap, in 99 images, and all 3,027
  boxes keep pixels of their own in the `instance` planes.
- **The pairing with the other reader**, over the network by range: planes 0..959 of this snippet's `instance`
  and `semantic` arrays against the same planes of `png-zip-threshold-masks-glob-i440`'s mask array (the masks
  of those planes are the zip's first 3 MiB). 5 planes have no object and an all-black mask; on each of the
  other 955 the extent of the boxes equals the extent of the mask's white pixels, and no white pixel lies
  outside a box. So plane k of the boxes is the image of plane k of the other reader.
- **`harness smoke`** on the binding opens the four arrays (raw `zcyx [2197, 3, 1584, 2112]`, three labels
  `zyx [2197, 1584, 2112]`) and reads a patch of each for 6.6 MB in 5 ranged requests, of which the two box
  arrays need the first two (the size and the zip's end) and no other.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
