# coco-file-name-polygons-category-names-i1533

Reads the polygon segmentations of MS COCO JSON files as instance label planes, one annotated image per z plane
(no z axis for one image), `uint16`, 0 = background, **the planes named by COCO `file_name`**:

- the **urls are the COCO files**, one or several, each a plain url, a zip member or a glob of them (one COCO
  file per image, for example);
- **`params.file_names` names the planes**: the `file_name` of each plane's `images` entry, in the order of the
  raw array's images;
- **`params.categories` chooses classes by name**, and the COCO files need not agree on their category lists.

No image is read, and nothing is taken from an image's url. Every annotation is filled with its number within
its image, so a COCO category id is never painted.

Supersedes `coco-file-name-polygons-i780`. For every binding that snippet reads it presents the same array
(axes, shape, dtype, voxel size, access, values) and keeps its three params. Three things differ, all about
what a file's `categories` may be:

1. **A name stands for every category id that carries it.** A COCO file may list one name under several ids;
   the annotations of all of them are that one class. `coco-file-name-polygons-i780` raises on such a file
   (`params.categories names 'non_germinated_grain', which is the name of 2 categories`).
2. **A file that does not list a name has no annotation of it**: its plane is background for that class.
   `coco-file-name-polygons-i780` wants every name in every file. A name that **none** of the planes' files
   lists still raises, with the names those files do list.
3. A category listed twice with the same `id` and `name` is one category (i780 raises); one `id` under two
   names raises.

And one error says more: a `file_names` name that no `images` entry has is shown beside the entries that differ
from it only by folder or extension.

Written for `zenodo-21794641-cucurpollen-cucurbit-pollen-germination` (issue #1533): `CucurPollen.zip` holds
3,089 images of pollen germination assays and, for 122 of them, one COCO file each, `annotations/<stem>.json`,
"Exported from Pixnormous". What these files are like, from reading all 122:

- **one `images` entry each, `file_name` `<stem>.jpg` whatever the image is**: the image of
  `annotations/A23_CUC_LEI_P10_BQ1_2_4.json` is `images/2023/cucumber/A23_CUC_LEI_P10_BQ1_2_4.png`, that of
  `A24_MEL_LEI_M1_BQ6_2_3.json` a `.tif`. So `coco-url-polygons-krokicki-30`, which finds an image by its url's
  file name, does not find them, and the planes are named by `file_names`;
- **category ids mean something else from file to file**: `pollen_tube` is 0 in one file, 1 in a second and 2 in
  a third. The 89 files that list the three names once each do so in all six orders (28, 23, 23, 8, 6 and 1
  files). A class is its name, never its id;
- **32 of the 122 files do not list all three names**: 31 list only `pollen_tube` and `germinated_grain` (in
  both orders), and `annotations/A23_WAT_AXC_S30_BQ6_3_2.json` lists only `non_germinated_grain`. A file lists
  the classes its image has annotations of;
- **one file lists a name under two ids**: `annotations/A23_PUM_LEI_CM10_BQ1_1_3.json` has
  `[(0, 'pollen_tube'), (1, 'non_germinated_grain'), (2, 'germinated_grain'), (3, 'germinated_grain'),
  (4, 'non_germinated_grain')]`, and its annotations use all five (22, 58, 15, 9 and 2 of them). The
  annotations of ids 3 and 4 outline grains on the image like those of ids 2 and 1;
- **two image sizes**: 38 Leica DMS1000 images of 1944x2592 and 84 Zeiss Axiovert images of 1038x1388, so two
  arrays;
- 11,801 polygon annotations, all with `segmentation` as a list of rings; 76 of them have several rings
  (below).

## What a plane holds

- **Which image.** Plane k is the image whose `images` entry has the `file_name` `params.file_names[k]`. The
  name is compared whole and as written (folders, extension and case included; nothing is percent-decoded) with
  the entries of all the COCO files. Entries that no name asks for are not used, so the same urls may be bound
  in parts (here: once per image size and class), and the order of the files plays no part.
- **Which annotations.** The `annotations` of the entry's own COCO file whose `image_id` is the entry's `id` (an
  integer or a string), in file order, of the categories `categories` names (all without it). An entry without
  such annotations is a background plane.
- **Which categories.** Per COCO file, the ids of that file's `categories` whose `name` is one of
  `params.categories`, compared whole and as written: one id, several, or none. An annotation whose
  `category_id` is none of its file's categories raises, so a file that does not list a name cannot hold an
  annotation of it.
- **Pixels.** `segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image, x right and y
  down, the image spanning `[0, width] x [0, height]`. Pixel (y, x) is tested at its centre (x + 0.5, y + 0.5).
  **The rings of one annotation are filled together by the even-odd rule**: the pixel belongs to the annotation
  when its centre is inside an odd number of the annotation's rings. A ring inside another is a hole, a ring
  beside it is a second part of the same annotation (the same id), and where two rings of one annotation cross,
  what they share is left out. A ring that leaves the grid is cut at its border.
- **Values.** The annotation's 1-based number among the read annotations of its image, in file order; ids
  restart in every plane, and with `categories` they number the chosen classes' annotations only. Where
  annotations overlap, the one covering fewer pixels is on top, of two equal ones the later in the file; an
  annotation wholly under smaller ones has no pixel. `category_id` is only looked up among the file's
  `categories`, so it may be any integer.
- **Grid.** The `height` and `width` the entries state, one size for all the planes of an array.
- **Axes** `zyx`, or `yx` for a single name. z is a stack of independent images, not depth. **dtype** `uint16`.
  **Voxel size** `None`: a COCO file states none. **Access** `plane`: the overlap rule needs every annotation of
  a plane, so any region of a plane costs the drawing of the whole plane (under 30 ms for a 1944x2592 plane of
  106 annotations here); the last plane drawn is kept.

### Rings: even-odd, and what CucurPollen says about it

`coco-url-polygons-krokicki-30` and `coco-json-polygons` fill each ring on its own and unite the rings of an
annotation, which is what `pycocotools` does. The two rules give the same pixels for an annotation of one ring
and for rings that lie apart. They differ for a ring inside another: united, the inner ring changes nothing; by
even-odd it is a hole.

CucurPollen has both cases. 76 of its 11,801 annotations have more than one ring (70 have two, 6 have three; 73
are `pollen_tube`, 3 `germinated_grain`), and they are exactly the annotations with `iscrowd` 1:

- **In 51 a ring lies inside another, and the files say it is a hole.** The annotation's own `area` is the first
  ring's area less the others': annotation 31 of `A23_CUC_LEI_P8_BQ1_1_1.jpg` has rings of 6756.5, 1060.0 and
  727.5 square pixels and states `area` 5008 (the difference is 4969, the sum 8544). The pixels this snippet
  paints for these 51 number within 36 of the stated `area` (11 on average, which is what counting pixel centres
  differs from a polygon's area: 8 on average for annotations of one ring); the union of the rings is 505 pixels
  more on average, 25,692 in all. The holes are the gaps a pollen tube encloses where it loops or crosses.
- **In 25 the rings share no pixel**, and both rules paint the same: every ring, under one id. The stated `area`
  is the first ring's less the others' there as well, and `bbox` is the first ring's box, so the exporter counts
  every further ring as a hole wherever it lies; for these annotations its `area` is not that of anything
  drawn. Their further rings were looked at on the image for annotation 59 of `A23_WAT_AXC_S34_BQ5_2_2.jpg`,
  149 of `A23_WAT_AXC_S5_BQ1_1_2.jpg` and 59 of `A23_WAT_AXC_S15_BQ3_1_3.jpg`: in the first two the ring lies
  on the same tube, beyond a crossing with other tubes or where it meets its grain; in the third it lies
  140 pixels away on another dark strand, and the image does not say whose it is. 16 of the 25 have a second
  part of more than 20 pixels (11,281 pixels in all); this snippet paints them as part of their annotation.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files, and an error of this snippet lists it.

- **urls**: the COCO files that list the images. Several files may be given, and a glob stands for its matches
  (`CucurPollen.zip::annotations/*.json`); a name is looked for in all of them.
- **`file_names`** (required): one COCO `file_name` per image of the raw array this label pairs with, **in the
  order of that raw's urls**. The names are chosen from the COCO files: bind any name (or none) and
  `harness smoke` fails with the list, e.g.

  ```
  1 of the 2 names of params.file_names are not the `file_name` of an `images` entry in the 122 COCO files
  (https://zenodo.org/records/21794641/files/CucurPollen.zip::annotations/A23_CUC_LEI_P10_BQ1_2_4.json, ...):
  ['A23_PUM_LEI_CM12_BQ2_1_1.tif']; the files hold 122 `file_name`s: ['A23_CUC_LEI_P10_BQ1_2_4.jpg', ...,
  ... and 22 more. A name is compared whole and as written, folders included. Entries with the same last path
  step, its extension apart: {'A23_PUM_LEI_CM12_BQ2_1_1.tif': ['A23_PUM_LEI_CM12_BQ2_1_1.jpg']}.
  ```

  The list holds the first 100 names and says how many more there are. Which url of the raw is which file name
  is the binding's knowledge: here the stem, which the image `images/<year>/<crop>/<stem>.<ext>`, its COCO file
  `annotations/<stem>.json` and the `file_name` `<stem>.jpg` share. **The snippet cannot check that pairing**,
  because it reads no image; see the limits. A name given twice raises.
- **`categories`**: the COCO category names to read, for files of several classes that are bound as one label
  array each. The names are chosen from the files: a name that none of the planes' COCO files lists raises with
  what they list, e.g.

  ```
  params.categories names ['pollen tube'], which is the name of no category in the 38 COCO files the planes
  come from; their categories are (name: number of those files that list it) {'germinated_grain': 38,
  'non_germinated_grain': 36, 'pollen_tube': 38}. A name is compared whole and as written.
  ```

  The count beside a name says in how many of the planes' files it is a category; in the others its planes are
  background. Two spellings of one class (`Pollen_tube` in some files) would show there as two names: name both
  in one array. Without `categories` every category is read.
- **`repeated`**: only when open fails with "N of the M names have more than one `images` entry" (an image
  listed twice with two ids and an annotation list each, as V7 Darwin exports of LIVECell do; CucurPollen has
  none). `first` or `last` takes that entry in the order of the urls and then of each file's `images`; the others
  are left out. The error shows each entry's id and annotation count. Bind the label once with each and compare
  the planes before choosing: entries whose masks coincide are two annotations of one image and either may be
  taken; entries whose masks lie apart are parts of one annotation, which this snippet does not merge.

## What raises, at open

Everything is checked at open, for every named image, so a plane that cannot be drawn is not found only by the
crop that draws it:

- a url that is not UTF-8 text or not JSON (the error quotes how the file starts, and says so when it is a web
  page), or JSON without the lists `images`, `annotations` and `categories`;
- an `images` entry without `file_name` or without an integer or string `id`; a category without an integer
  `id` and a `name`, or one `id` under two names;
- `file_names` missing, empty, not a list of names, with a name twice, or with a name no entry has (the error
  lists the names the files hold);
- a name with several entries, without `repeated`; an entry that shares its `id` with an entry of another name;
- named images whose entries state different `height` and `width`, or none: the error gives each size and the
  number of images of it. Bind the images of each size as an array of their own;
- `categories` that is not a list of distinct names, or with a name that none of the planes' files lists;
- for an annotation of a named image: a `category_id` that is none of the file's categories; and, for one of a
  chosen category, a run-length (RLE) `segmentation`; no polygon at all (a box-only annotation); a ring that is
  not an even number of 6 or more numbers; a coordinate that is not finite; an annotation wholly outside the
  image's width and height, which means the polygons were drawn on another frame;
- an image with more than 65535 read annotations.

A faulty annotation of an image that is not named raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`) and parsed once at open, element by element: the text is held,
one annotation at a time becomes Python objects, and the coordinates go into flat arrays. After open only the
named images' polygons are held. Every array bound to a glob opens all the files the glob matches, also those
whose images it does not name: for CucurPollen that is 122 files, 93,336,459 bytes, parsed in 0.5 to 0.8 s per
array once they are staged.

## Known limits

- **The pairing of a url with a file name is not checked.** The raw's k-th url and `file_names[k]` are two
  statements of the binding, and no byte this snippet reads connects them. A wrong order gives a label of the
  right shape whose outlines lie off the objects: look at the overlays of the test crops. A COCO `height` and
  `width` that are not the image's show as a shape mismatch in smoke only when the sizes differ.
- **A class is a name as written.** Files that spell one class in two ways are two names to this snippet; a
  file that does not list a name gives background without a word, as long as another of the planes' files lists
  it. The error of an unknown name shows every name with its number of files, which is where a second spelling
  would be seen.
- Instance ids only. For category ids that fit `uint16` and mean the same in every file,
  `coco-url-polygons-krokicki-30` (`ids: semantic`), `tiff-coco-polygons` and `svs-coco-polygons` paint them;
  for one class per label array use `categories`.
- Rings of one annotation that cross lose what they share (even-odd, above). A COCO file that draws the parts
  of one object as overlapping polygons needs the union rule of `coco-url-polygons-krokicki-30`.
- An annotation of several rings that lie apart is one id on several blobs.
- Polygons only: no RLE masks, no boxes, no keypoints.
- All images of one array share one height and width.
- A plane is drawn through arrays as long as the summed pixel count of its annotations: fine for images of some
  megapixels, not for whole-slide grids, for which `svs-coco-polygons` draws per region.
- Ids restart in every plane, and they number the read annotations only: the same object has another id in the
  array of another class, and none of them is the COCO annotation `id`.

## Example

`examples/zenodo-21794641-cucurpollen-cucurbit-pollen-germination.yaml`: the 122 annotated images as two raw
arrays by size (`image-tiles-glob-i403`: 38 Leica images, 84 Zeiss JPEGs) and three label arrays for each, one
per class, all over `CucurPollen.zip::annotations/*.json`. `A23_PUM_LEI_CM10_BQ1_1_3.jpg`, whose file lists
`germinated_grain` and `non_germinated_grain` under two ids each, is plane 13 of raw 0 and is read after the
ordinary `A23_PUM_LEI_CM10_BQ1_1_2.jpg`, plane 12.

- `harness smoke` passes: raw `[38, 3, 1944, 2592]` and `[84, 3, 1038, 1388]`, labels `[38, 1944, 2592]` three
  times and `[84, 1038, 1388]` three times, no errors; the warnings are that `uint16` is not the record's label
  dtype `unknown`. It took 33 s and 234 MB with the COCO files already in the cache (8,963,654 bytes fetched, the
  raws'); the 122 COCO members are 93,336,459 bytes more on a first run. Zenodo answered most requests of the
  test with 429 and the harness waited as asked, so staging the 122 members took about 25 minutes.
- `harness crop --n 4` made 4 crops (none rejected), all on plane 2 of raw 0 (`A23_CUC_LEI_P24_BQ3_3_1.png`,
  whose COCO `file_name` ends `.jpg`), and `harness preview` puts the outlines on a grain and a tube of that
  image. `harness verify` found the PNGs and boxes in order and failed on `crop.json has no licence` alone,
  which comes from the record block the test was run with, not from a reader.
- All 122 files were read while the snippet was written. Every plane of the six label arrays equals, pixel for
  pixel, an independent rasterisation of the files (a point-in-polygon test per ring, parity over the rings of
  an annotation, the same overlap rule): 5,591 annotations on raw 0 (2,060 tubes, 1,545 non-germinated and
  1,986 germinated grains) and 6,210 on raw 1 (2,818, 612 and 2,780), which is all 11,801, each with pixels of
  its own. Plane 13 of raw 0 holds 22 tubes, 60 non-germinated grains (ids 1 and 4: 58 + 2) and 24 germinated
  grains (ids 2 and 3: 15 + 9). Background planes: 2 of raw 0 and 29 of raw 1 for `non_germinated_grain`, one
  of raw 1 for each of the other two classes.
- For `pollen_tube` on raw 0, whose 38 files each list that name once, `coco-file-name-polygons-i780` opens the
  same binding and gives the same planes; for the other five arrays it raises (a name of 2 categories, or of 0).
- Outlines were looked at on `A23_PUM_LEI_CM10_BQ1_1_3.jpg` (annotations of ids 3 and 4) and on three Zeiss
  JPEGs, and lie on the grains and tubes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
