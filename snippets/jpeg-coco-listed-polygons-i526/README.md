# jpeg-coco-listed-polygons-i526

Reads JPEG images and the polygon segmentations that one MS COCO JSON file holds for them, **making planes only
of the images the COCO file lists**. One listed image per z plane (no z axis for a single image):

- `read: image`: the JPEGs, a raw. `z[c]yx` `uint8`, a colour JPEG's samples (R, G, B) as c.
- `read: instance` or `semantic`: their polygons filled, a label. `zyx` `uint16`, 0 = background.

It was written for a deposit (issue #526) whose COCO files do not cover their image folders: `WTe2/train2019`
holds 3596 JPEGs and `instances_train2019.json` lists 309 of them, `WTe2/val2019` 916 and its file 66. Nothing
says whether an image without an entry is free of objects or was never looked at, so it must not become a
background plane. `coco-url-polygons-krokicki-30` and `coco-json-polygons` raise for an image without an entry,
and `jpeg-zip-glob` can only take a whole folder. Here one snippet reads both sides, so the planes of a raw and
of its labels are chosen and ordered by the same code.

## What it reads

- **URLs**: the COCO file and the images, in any order, the same for a raw and for its labels:

  ```yaml
  urls:
  - <zip url>::<folder>/annotations/instances_val2019.json
  - <zip url>::<folder>/val2019/*.jpg
  ```

  Each url is a zip member, a plain url or a glob (`<zip url>::<glob>`, `<dir url>/::<glob>`), expanded with
  `io.expand`. After expansion exactly one url must have a name ending in `.json`: that is the COCO file. All
  others are image files. They are named as urls and not as a param so that the harness, which fetches and
  records a binding's urls, knows the files an array is made of. Anchor a glob at the image folder: `*` also
  crosses `/`.
- **Planes**: an image file is a plane when an `images[]` entry of the COCO file has its file name. The planes
  are in the order of the image urls (binding order across urls, name order within a glob), whichever `read`
  is asked for. The order of `images[]` plays no part.
  - An image file **without an entry is left out**: no plane, never fetched.
  - An **entry without an image file raises** at open, with the number of such entries and some names: the
    urls then name the wrong folder, or a part of it.
- **Matching**: an entry's `file_name` is compared **as written** with the last path step of the url (of the
  member name for a zip member). Nothing is percent-decoded: the member
  `cjlyhoo9awjqq0714crlf57db%2F279b4ea0-...jpg` is the entry of that `file_name`, `%2F` included. A `file_name`
  with folders (`val/x.jpg`) is compared with as many last steps of the url. An entry that two image urls match
  (one name in two folders) raises: give the one folder the COCO file is about. Keys other than `file_name`,
  `id`, `height` and `width` are not read (the example's `path`, `coco_url`).
- **Grid**: the `height` and `width` the entries state, which must be one size for all listed images of the
  array. The JPEGs are checked against it: the first one's header at open, every other when it is decoded. A
  label reads no image.
- **Annotations**: the `annotations[]` whose `image_id` is the entry's `id` (an integer or a string), in file
  order. An entry without annotations is a background plane: the file lists the image and gives it no object.
  Annotations of an `image_id` that no entry has are not read.
- **Pixels of a label**: `segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image, x
  right and y down, the image spanning `[0, width] x [0, height]`. Pixel (y, x) belongs to an annotation when
  its centre (x + 0.5, y + 0.5) is inside one of the annotation's rings, each closed and filled by the even-odd
  rule; a centre exactly on a crossing counts as right of it. A ring that leaves the grid is cut at its border.
  `instance`: the annotation's 1-based number among the annotations of its image (ids restart in every plane).
  `semantic`: its `category_id`, the file's own id. Where annotations overlap, the one covering fewer pixels is
  on top, of two equal ones the later in the file; an annotation wholly under smaller ones has no pixel.
- **Axes** `zcyx` (colour) or `zyx` (grey) for images, `zyx` for labels; without `z` when one image is listed.
  z is a stack of independent images, not depth. **Voxel size** `None`: a COCO file states none and a JPEG's
  density is a print size. **Access** `plane`: any region of a plane costs decoding or drawing the whole
  plane; the last plane made is kept, so the c planes of one image cost one decode.

## Params, and how each is chosen

Neither needs `harness describe`: what a param may be is in the COCO file, and an error of this snippet says
it.

- **`read`** (required): `image` for the raw; `instance` when each annotation is one object and the label is
  the objects; `semantic` when the label is the class, the category ids being the values. A missing or unknown
  value raises with the three.
- **`repeated`**: only when a label fails to open with "N of the M listed images have more than one `images`
  entry of their file name". See below.

### Repeated file names

A COCO file should list an image once. The example's `Graphene/annotations/instances_train2019.json` lists 8 of
its 765 file names **twice**, with two ids and an annotation list each (773 entries). Painting both lists would
draw objects twice, so one entry makes the plane. Without `repeated` a label raises; the error counts the names
and shows the first five with each entry's id and annotation count. `first` and `last` take the first or last
entry of the name in the file's `images[]`, `most` the entry with the most annotations (the first of those that
have equally many). The other entries' annotations are left out.

Before choosing, look at what the entries are: the error gives the annotation counts, and binding the label
with `first` and with `last` in a scratch binding lets `harness describe --binding` compare the planes. For
the example's 8 names (all compared, as filled masks of `first` against `last`):

| entries (annotations) | names | first against last |
|---|---|---|
| 6/6, 8/8, 9/9, 2/2 | 4 | the same pixels (IoU 1.0) |
| 0/7 | 2 | first is empty, last has 9,735 and 18,707 object pixels |
| 11/9, 7/11 | 2 | different drawings of the same objects (IoU 0.62, 0.54) |

So they are repeated annotations of one image, one of them sometimes left empty, and `most` takes the
annotated one where the other is empty (`first` would make those two images background). Entries whose masks
do not overlap although both are filled would be parts of one annotation; this snippet has no param that
merges them.

The image is the same file whichever entry is taken, so `read: image` opens such a file without `repeated`
and ignores one it is given. Entries of one name that state different sizes raise for every `read`. An entry
listed again unchanged (same `id`, `file_name`, `height`, `width`) is one entry; one `id` given to two
different entries raises.

## What raises

At open, for every listed image, so a plane that cannot be made is not found only by the crop that reads it:

- urls that, expanded, do not name exactly one `.json` file and at least one other file (the error counts
  them by extension), or that name a file twice;
- a COCO url that is not UTF-8 JSON, or lacks one of the lists `images`, `annotations`, `categories`; an empty
  `images`; an entry without `file_name` or without an integer or string `id`;
- an entry without an image file among the urls, or with two;
- listed images whose entries state different `height` and `width`, or none: the error gives each size and
  the number of images of it. This snippet reads images of one size;
- for a label, an annotation of a listed image with: a `category_id` that is none of the file's categories
  (the error lists them); a run-length (RLE) `segmentation`; no polygon at all (a box-only annotation); a ring
  that is not an even number of 6 or more finite numbers; polygons wholly outside the image's width and
  height, which means they were drawn on another frame; and an image with more than 65535 annotations
  (`instance`) or a category id outside 1..65535 (`semantic`);
- for the images, a first file that is not an 8-bit JPEG of one or three samples of the stated size.

At `read`, for the image being decoded: not a JPEG, not the stated height and width, or grey where the first
file is colour (or the reverse).

## Cost

Open fetches the COCO file (`io.fetch`, into the dataset cache) and parses it whole with `json.loads`, which
takes several times the file's size in memory: fine for the example's files (0.08 to 1.4 MB) and for tens of
MB, not for COCO files of hundreds of MB, which `coco-url-polygons-krokicki-30` parses element by element.
`read: image` also fetches the first listed JPEG. Each image read is one `io.fetch` of its file, whole (a
deflated zip member cannot be read in part), then one decode. A label plane is drawn from the polygons kept
at open: 0.65 ms on average for a 1086x2040 plane of the example, 11 ms for the slowest.

`harness smoke` of the example (16 arrays, 4,400 planes each side) fetched 1,255,289 bytes in 9 s.

## Known limits

- One COCO file per array. Two files over one image folder (train and val) are two arrays, each with the
  images its own file lists.
- All images of an array have one size. No canvas, no resampling.
- Polygons only: no RLE masks, no boxes, no keypoints. No choice of categories: every category is read.
- JPEG only (8-bit, grey or three samples), decoded with `imagecodecs`; JPEG is lossy.
- A label does not open the images, so a COCO file whose `height` and `width` are wrong is found when the
  raw's plane is read, not when the label's is.
- An image is matched by file name. The COCO file's word decides what a plane is: an image listed by mistake
  is a plane, and one left out is not.
- A glob url makes `harness fetch` fetch every file it matches, the unlisted ones too (331 MB for the
  example's two WTe2 folders, of which 375 of 4512 images are used). The snippet itself fetches listed images
  only.
- Instance ids restart in every plane.

## Example

`examples/figshare-11881053-2d-materials-flakes-optical-coco.yaml`: optical microscope images of exfoliated
2D crystals (BN, graphene, MoS2, WTe2) in one 2.1 GB zip at figshare, 1086x2040 RGB JPEGs (deflated members)
in `<material>/{train,val}2019/` with a Labelbox COCO export per folder in `<material>/annotations/`. Eight
raws `zcyx` `(N, 3, 1086, 2040)` `uint8` and eight instance labels `(N, 1086, 2040)` `uint16`:

| folder | JPEGs | listed = planes | planes with objects | annotations in the file |
|---|---|---|---|---|
| BN/train2019 | 1465 | 1465 | 295 | 374 |
| BN/val2019 | 333 | 333 | 58 | 82 |
| Graphene/train2019 | 765 | 765 (773 entries) | 673 | 3719 |
| Graphene/val2019 | 196 | 196 | 183 | 1093 |
| MoS2/train2019 | 1006 | 1006 | 458 | 685 |
| MoS2/val2019 | 260 | 260 | 110 | 154 |
| WTe2/train2019 | 3596 | 309 | 264 | 844 |
| WTe2/val2019 | 916 | 66 | 54 | 209 |

Every entry has a file in its folder, every `segmentation` is one ring, and all entries state 2040x1086.

What the unlisted WTe2 images are, from the zip directory: 3238 of the 3287 in `train2019` and 785 of the 850
in `val2019` have the name and the CRC of a JPEG in the BN, Graphene or MoS2 folders. The WTe2 folders hold a
copy of every image of the deposit's `Ensemble_G_BN_WTe2_MoS2` folders, and WTe2's COCO files list the WTe2
images among them. The other 49 and 65 are WTe2 images that the other WTe2 file lists: 114 WTe2 file names are
in both folders (equal CRCs), 65 listed by the train file and 49 by the val file, none by both. So an unlisted
image here is another material's image, read with its own labels by that material's arrays, and no image is a
plane twice within WTe2. The eight COCO files list 4398 file names, the ones the Ensemble's two files list.

Tested while it was written:

- `harness smoke` passes; its only warnings are that `uint16` is not the record's label dtype `unknown`.
- `harness crop --n 24` made 24 crops (raws 0, 1, 2, 3, 5 and 6) that `harness verify` accepts, and
  `harness preview` puts the outlines on the flakes. The record block the issue gives has no licence, which
  verify requires of a crop, so the crops were made with a copy of the record that names one.
- All 4,400 label planes were drawn once. The label planes of BN, Graphene and MoS2 (4,025 planes, `instance`
  and `semantic`, Graphene train with `repeated: first`) were compared with `coco-url-polygons-krokicki-30`'s:
  no pixel differs.
- All 66 planes of WTe2/val2019 and 13 planes spread through each other raw were decoded (157 planes, each
  3x1086x2040); the plane of the record's sample image equals that member decoded directly, and its five
  annotations fill the rows and columns of their `bbox` with about their `area` in pixels. The other JPEGs
  were not read: figshare answers a member a second.

The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
