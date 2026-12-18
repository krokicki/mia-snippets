# coco-file-name-polygons-i780

Reads the polygon segmentations of MS COCO JSON files as instance label planes, one annotated image per z plane
(no z axis for one image), `uint16`, 0 = background, **for images whose urls do not carry their file names**:

- the **urls are the COCO files**, one or several, each a plain url or a zip member (a glob is expanded);
- **`params.file_names` names the planes**: the `file_name` of each plane's `images` entry, in the order of the
  raw array's images.

No image is read, and nothing is taken from an image's url. Every annotation is filled with its number within
its image, so a COCO category id is never painted.

Written for `github-naviiidz-mina-micro-nanoplastics-sem` (issue #780): SEM images in a Google Drive folder, each
at `https://drive.usercontent.google.com/download?id=<file id>&export=download`, and one COCO file per polymer
folder (`PE_COCO.json`, "Exported from Darwin", 336,062 bytes: 25 images, 614 annotations, one category `PE` with
the id 4258593460). The snippets that read COCO polygons fail on it in one of two ways:

- `coco-url-polygons-krokicki-30` finds an image by the last path step of its url, which here is
  `download?id=...&export=download` and not `PE/PE 1000-1.png`;
- `tiff-coco-polygons` and `svs-coco-polygons` take a file name but paint category ids, and 4258593460 does not
  fit `uint16`.

## What a plane holds

- **Which image.** Plane k is the image whose `images` entry has the `file_name` `params.file_names[k]`. The
  name is compared whole and as written (folders, spaces and case included; nothing is percent-decoded) with the
  entries of all the COCO files. Entries that no name asks for are not used, so one COCO file may be bound in
  parts, and the order of `images` in the file plays no part.
- **Which annotations.** The `annotations` of the entry's own COCO file whose `image_id` is the entry's `id` (an
  integer or a string), in file order, of the categories `categories` names (all without it). An entry without
  annotations is a background plane (2 of the 25 PE images: `PE/PE-10000X.png`, `PE/PE-5000x.png`).
- **Pixels.** `segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image, x right and y
  down, the image spanning `[0, width] x [0, height]`. Pixel (y, x) is tested at its centre (x + 0.5, y + 0.5).
  **The rings of one annotation are filled together by the even-odd rule**: the pixel belongs to the annotation
  when its centre is inside an odd number of the annotation's rings. A ring inside another is a hole, a ring
  beside it is a second part of the same annotation (the same id), and where two rings of one annotation cross,
  what they share is left out. A ring that leaves the grid is cut at its border.
- **Values.** The annotation's 1-based number among the read annotations of its image, in file order; ids
  restart in every plane. Where annotations overlap, the one covering fewer pixels is on top, of two equal ones
  the later in the file; an annotation wholly under smaller ones has no pixel. `category_id` is only looked up
  among the file's `categories` (for `categories`, and to refuse an id the file does not define), so it may be
  any integer.
- **Grid.** The `height` and `width` the entries state, one size for all the planes of an array.
- **Axes** `zyx`, or `yx` for a single name. z is a stack of independent images, not depth. **dtype** `uint16`.
  **Voxel size** `None`: a COCO file states none. **Access** `plane`: the overlap rule needs every annotation of
  a plane, so any region of a plane costs the drawing of the whole plane (under 2 ms for a 960x1280 plane of up to
  114 particles); the last plane drawn is kept.

### Rings: why even-odd, and how it differs from the other COCO snippets

`coco-url-polygons-krokicki-30` and `coco-json-polygons` fill each ring on its own and unite the rings of an
annotation, which is what `pycocotools` does. The two rules give the same pixels for an annotation of one ring and
for rings that lie apart. They differ for a ring inside another: united, the inner ring changes nothing; by
even-odd it is a hole.

`PE_COCO.json` has 10 annotations of two rings (604 have one). In 9 the second ring lies apart from the first
(their boxes are 7 to 640 pixels apart): a second blob with the same id, under either rule. In one (annotation 157 of
`PE/PE 3000X2.png`) the second ring, 57 pixels, lies wholly inside the first, 1687 pixels. A ring that changes
nothing is not something an annotation tool writes: in V7 Darwin, which exported the file, it is what erasing
inside a polygon leaves. The image agrees as far as 57 pixels can: their mean grey is 163, the rest of the
particle's 190, the unlabelled filter around it 147. So the inner ring is read as a hole. The file's own `area`
and `bbox` do not decide it: for all 10 they are those of the first ring alone. On the 25 PE planes this snippet
and the union rule differ in exactly those 57 pixels.

## Params, and how each is chosen

None needs `harness describe`: what a param may be is in the COCO files, and an error of this snippet lists it.

- **urls**: the COCO files that list the images. Several files may be given (one per folder); a name is looked
  for in all of them.
- **`file_names`** (required): one COCO `file_name` per image of the raw array this label pairs with, **in the
  order of that raw's urls**, e.g. `['PE/PE 1000-1.png']`. The names are chosen from the COCO file: bind any name
  (or none) and `harness smoke` fails with the list, e.g.

  ```
  1 of the 1 names of params.file_names are not the `file_name` of an `images` entry in [...]: ['PE 1000-1.png'];
  the files hold 25 `file_name`s: ['PE/PE 1000-1.png', 'PE/PE 1000X 2.png', ...]. A name is compared whole and
  as written, folders included. Entries with the same last path step: {'PE 1000-1.png': ['PE/PE 1000-1.png']}.
  ```

  The list holds the first 100 names and says how many more there are. Which url of the raw is which file name
  is the binding's knowledge: here the record's listing of the Drive folder (`Full_Images/COCO Format/PE/PE
  1000-1.png` is the file id `1e5h9...`). **The snippet cannot check that pairing**, because it reads no image and
  the url says nothing; see the limits. A name given twice raises.
- **`repeated`**: only when open fails with "N of the M names have more than one `images` entry" (an image
  listed twice with two ids and an annotation list each, as V7 Darwin exports of LIVECell do; `PE_COCO.json` has
  none). `first` or `last` takes that entry in the order of the urls and then of each file's `images`; the others
  are left out. The error shows each entry's id and annotation count. Bind the label once with each and compare
  the planes before choosing: entries whose masks coincide are two annotations of one image and either may be
  taken; entries whose masks lie apart are parts of one annotation, which this snippet does not merge.
- **`categories`**: the COCO category names to read, for a file of several classes that are bound as one label
  array each. A name that is not exactly one category of a file raises with that file's `(id, name)` list.
  Without it every category is read.

## What raises, at open

Everything is checked at open, for every named image, so a plane that cannot be drawn is not found only by the
crop that draws it:

- a url that is not UTF-8 text or not JSON (the error quotes how the file starts, and says so when it is a web
  page: Google Drive answers with one for a file it will not hand over without a confirmation, or over its
  download quota), or JSON without the lists `images`, `annotations` and `categories`;
- an `images` entry without `file_name` or without an integer or string `id`; a category without an integer
  `id` of its own and a `name`;
- `file_names` missing, empty, not a list of names, with a name twice, or with a name no entry has (the error
  lists the names the files hold);
- a name with several entries, without `repeated`; an entry that shares its `id` with an entry of another name;
- named images whose entries state different `height` and `width`, or none: the error gives each size and the
  number of images of it. Bind the images of each size as an array of their own;
- for an annotation of a named image: a `category_id` that is none of the file's categories; a run-length (RLE)
  `segmentation`; no polygon at all (a box-only annotation); a ring that is not an even number of 6 or more
  numbers; a coordinate that is not finite; an annotation wholly outside the image's width and height, which
  means the polygons were drawn on another frame;
- an image with more than 65535 annotations.

A faulty annotation of an image that is not named raises nothing.

## Cost

Each COCO file is staged whole once (`io.fetch`) and parsed once at open, element by element: the text is held,
one annotation at a time becomes Python objects, and the coordinates go into flat arrays. After open only the
named images' polygons are held. `PE_COCO.json` is 336,062 bytes; `harness smoke` of the example took 4 s and
92 MB of memory, download included.

## Known limits

- **The pairing of a url with a file name is not checked.** The raw's k-th url and `file_names[k]` are two
  statements of the binding, and no byte this snippet reads connects them. A wrong order gives a label of the
  right shape whose outlines lie off the objects: look at the overlays of the test crops. A COCO `height` and
  `width` that are not the image's show as a shape mismatch in smoke only when the sizes differ.
- Instance ids only. For category ids that fit `uint16`, `coco-url-polygons-krokicki-30` (`ids: semantic`),
  `tiff-coco-polygons` and `svs-coco-polygons` paint them; for one class per label array use `categories`.
- Rings of one annotation that cross lose what they share (even-odd, above). A COCO file that draws the parts
  of one object as overlapping polygons needs the union rule of `coco-url-polygons-krokicki-30`.
- An annotation of several rings that lie apart is one id on several blobs. In `PE_COCO.json` 9 annotations are
  such; the file does not say whether each pair is one particle or two.
- Polygons only: no RLE masks, no boxes, no keypoints.
- All images of one array share one height and width.
- A plane is drawn through arrays as long as the summed pixel count of its annotations: fine for images of some
  megapixels, not for whole-slide grids, for which `svs-coco-polygons` draws per region.
- Ids restart in every plane, and with `repeated` they number the chosen entry's annotations only.
- A Google Drive file that Drive serves only after a confirmation page (large files) is not read: the page
  arrives in place of the file and open says so.

## Example

`examples/github-naviiidz-mina-micro-nanoplastics-sem.yaml`: the one image the record names by url, `PE/PE
1000-1.png` (960x1280 palette PNG, read by `png-palette-glob` with `values: grey`), and its 8 particles from
`PE_COCO.json`.

- `harness smoke` passes: raw and label `[960, 1280]`, 1,302,146 bytes fetched (the two files), the one warning
  being that `uint16` is not the record's label dtype `unknown`.
- `harness crop --n 4` made 4 crops (none rejected as unlabelled) and `harness preview` puts the outlines on the
  bright particles. `harness verify` found the PNGs and boxes in order and failed on `crop.json has no licence`
  alone, which comes from the record block the test was run with, not from a reader.
- While the snippet was written, the other 24 PE images were bound as well, their urls taken from the Drive
  folder's listing (they are not in the record, so not in the example): 25 planes of 960x1280, smoke ok; all 614
  annotations have pixels of their own, the planes hold 0 to 114 ids, and every plane equals, pixel for pixel, an
  independent rasterisation of the file (a point-in-polygon test per ring, parity over the rings of an
  annotation, the same overlap rule). The outlines were looked at on `PE/PE 1000-1.png`, `PE/PE 3000X2.png` and
  `PE/PELFT 2000X.png` and lie on the particles.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
