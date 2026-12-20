# jpeg-zip-binary-masks-coco-sizes-i1487

Reads **binary masks kept as grey JPEGs**, one per image and named after it (`<image name>_mask.jpg`), from a
zip, for images that **differ in height and width** and that an MS COCO JSON lists. The masks of the images of
one size are one array, `zyx` `uint8`, one mask per z plane: 1 where the stored grey is 128 or more, 0 elsewhere.

With `array: image` the array is **those images themselves**, colour JPEGs in a zip of their own, `zcyx`
`uint8` with R, G, B as c: the raw that the masks pair with. It is for a record that holds masks only, whose
images are another deposit on another host (here the masks are a Mendeley deposit and the images a Zenodo
record). **A binding's urls are on the record's hosts**, and the worker refuses one that is not, so the images'
zip and their COCO file cannot be urls and a reader that takes them as urls cannot be bound: the one url is the
masks' zip, and the COCO file (`coco`) and the images' zip (`images`) are params. Both are read through `io`
like a url, so the job's host allowlist and byte cap hold for them, and the job must be granted their host.

The sizes and the plane order are those of `jpeg-coco-boxes-zip-sizes-i486`, which reads such images from
their zip as one array per size when the zip is a file of the record: given the same COCO file and `size`,
**plane k of the masks is the mask of the image in plane k**, of that reader's array and of this snippet's
`array: image`, whose planes are equal to that reader's (same header checks, same libjpeg decode).

Other readers each do part of it. `jpeg-zip-binary-masks-glob-krokicki-416` takes every mask at the first
mask's size and has no `size`; `jpeg-zip-binary-masks-canvas-i688` puts all sizes on one canvas and reads the
frame header of every picture at open (13,200 requests to a host that limits them);
`png-rgba-jpeg-mask-pairs-zip-krokicki-210` wants the pictures as PNGs in the masks' zip;
`jpeg-png-zip-sizes-glob-i565` returns the stored greys as pictures in name-as-text order.

**Open fetches no JPEG.** `open_array` reads the masks zip's directory and the COCO JSON (`images[]`:
`file_name`, `height`, `width`), and for `array: image` the directory of the images' zip. A mask or an image is
fetched when its plane is read, as one zip member in one request. No picture's header is read at open, which
matters on a host that limits requests (Zenodo).

- **URLs.** One or two, in this order:
  1. the zip of the masks, a plain url. Its members are named by `masks`, not by a `::<glob>` url, which raises:
     the harness's `fetch` fetches every binding url, and the zip is one download where a member glob is one
     request per file.
  2. the COCO JSON that lists the images, when it is a file of the record: a plain url, or
     `<zip url>::<member>` (whole member name, no glob) for a file inside a zip. Otherwise leave it out and give
     `coco`. Both, or neither, raises.
- **`coco`**: the COCO JSON's url in the same two forms, when it is not the second url.
- **`array`**: `mask` (default) or `image`. A raw entry and its label entry differ in `array` and `images`
  only; everything else is the same, and so are their planes.
- **`images`** (with `array: image`, needed there; with `mask` it raises): `<url of the images' zip>::<fnmatch
  pattern over its member names>`, `*` also crossing `/`, e.g.
  `https://zenodo.org/records/15866298/files/Chula-ParasiteEgg-11_test.zip::test/data/*.jpg`. A member is the
  `images[]` entry that has its base name. The matches must be exactly the listed images: a listed image that
  is not matched and a match that is not listed raise with their names, as do two matches of one base name.
- **`masks`** (needed by every array): a mask's member name with one `*` where the file name of its image
  stands, without the image's extension: `Masks/*_mask.jpg` names `Masks/0033_mask.jpg` as the mask of the
  `images[]` entry `0033.jpg`. Everything but the one `*` is literal, and `*` does not cross `/`. Image names
  are taken without folders (`data/a.jpg` and `C:\data\a.jpg` are `a.jpg`), and the extension is what follows
  the last dot (`Taenia spp. egg_0110.jpg` -> `Taenia spp. egg_0110_mask.jpg`).
- **`size`**: `[height, width]`. The array holds the masks of the images for which `images[]` state that size.
  Needed when the images differ in size; may be left out when they have one.
- **Images and masks pair one to one, or open raises.** Every `images[]` entry of the COCO file, of whatever
  size, must have its mask in the zip, and every member that `masks` names must be the mask of a listed image.
  The error counts and names the images without a mask and the masks without an image. Two entries with one
  file name raise, as do two that differ in their extension only, and an entry without a whole-number `height`
  and `width`.
- **Planes.** The images of the array's size in the natural order of their file names (digit runs compare as
  numbers: `image2.jpg` before `image10.jpg`), the same key `jpeg-coco-boxes-zip-sizes-i486` sorts by. Masks
  and images are one list: `array: image` pairs the listed images with their masks first, exactly as
  `array: mask` does, and then takes each plane's image in place of its mask. Beside
  `jpeg-coco-boxes-zip-sizes-i486` as the raw (a record that holds the images' zip): that reader's array holds
  the listed images of the size that its zip has and this one all the listed images of the size, so with equal
  plane counts, which the harness requires, they hold the same images in the same planes.
- **Values.** A mask is a grey (one-sample) 8-bit JPEG, decoded by libjpeg (`imagecodecs`); a pixel is 1 where
  the grey is 128 or more. JPEG ringing around 0 and 255 is thereby removed. `uint8`, 0 background. An image is
  a three-sample 8-bit JPEG, its stored pixels as libjpeg decodes them, `uint8`, c = R, G, B.
- **Checked when a plane is read:** the mask's or image's height and width are those of the image's `images[]`
  entry (a mask of another size does not lie on its image pixel by pixel, so it raises instead of being
  resized), and it is 8-bit. A mask has one sample (a colour JPEG raises). An image has three, and an Exif
  orientation other than 1 raises: the stored pixels are then turned against the picture as shown, and no file
  says which of the two the mask was drawn on.
- **Access.** `plane`: a mask or image is decoded whole whatever the region, and the last plane decoded is
  kept.
- **Transport.** `io.list` for a zip's directory, `io.fetch` for the COCO file and for each mask or image as
  `<zip>::<member>`: the harness asks for the member's own bytes in one request, inflates it and checks its
  CRC. Stored and deflated members read alike. Where a server gives no range (`NeedsFetch`), the zip is staged
  whole once and read from there. `harness fetch` stages a binding's urls only, so it takes the masks' zip and
  neither `coco` nor the images' zip; those are fetched by the reads.
- **Voxel size:** `None`; COCO states none and a JPEG's density is a print size.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `masks`: leave it out and the error lists what the zip holds as ready patterns with file counts, keeping the
  ending the names of a folder share, e.g. `'Segmented-Chula-ParasiteEgg-11/Test_Masks/*_mask.jpg' (2200),
  'Segmented-Chula-ParasiteEgg-11/Train_Masks/*_mask.jpg' (11000)`. Take the folder of the split the COCO file
  lists. A pattern that names nothing gives the same list. A pattern or a COCO file that does not fit (the
  training file with the test masks, a pattern without the `_mask` ending) gives the pairing error, with the
  first unpaired names of both sides and the member name the pattern expects for an image.
- `size`: leave it out and, when the images differ, the error lists every `[height, width]` that `images[]`
  state with the number of images of each, most images first. Bind one label per size, with the `size` of the
  raw it pairs with. A size that no image has gives the same list.
- The COCO file (second url or `coco`): the one that lists the images of the masks with their sizes; raw and
  label take the same. No file of the masks' zip names it when it is in another deposit: take it from what the
  record or the issue says about where the images are. Another COCO file that lists the same images with the
  same sizes gives the same array (the example's `test_labels_SPoly.json`, a 73 MB member of the masks' zip
  and so a possible second url, gives the planes of the 442 kB `test_labels_200.json`), but the whole JSON is
  parsed at open by every array, so prefer the small one.
- `array`: `image` for a raw entry when the images are not among the record's files; left out for a label.
- `images`: the images' zip from the same source as the COCO file. Give the zip's url alone (no `::`) and the
  error lists what the zip holds as patterns with file counts, e.g. `'test/data/*.jpg' (2200),
  'test/data/irfanview/*.ini' (1)`; append `::` and the pattern of the listed images. A pattern that matches
  nothing gives the same list, and one that matches other files than the listed images names them.

## Known limits

- The COCO file must list exactly the images that have masks. A file that lists more images than the zip has
  masks for, or a zip with masks of images the file does not list, raises; there is no param to take a part.
- The plane order is that of `jpeg-coco-boxes-zip-sizes-i486`. Beside another reader of the images, check
  that reader's order against this one before pairing them: equal lengths do not show it.
- With `array: mask` the images' zip is not read, so that an image exists there is not checked by a label;
  `array: image` checks it at open.
- `coco` and `images` are urls in params: the harness's `fetch` does not stage them, the record does not list
  them, and a job without their host cannot read them. They are for a record whose files do not include them;
  a COCO file of the record is the second url, and images of the record are read by
  `jpeg-coco-boxes-zip-sizes-i486` from their own url.
- An array of images is the images only: no boxes (`jpeg-coco-boxes-zip-sizes-i486` paints them), three-sample
  JPEGs only, no Exif turn.
- Grey 8-bit JPEG masks only: no colour or 12-bit JPEG, no PNG or TIFF masks, no class or instance ids (every
  mask is 0/1). One threshold, 128, not a param.
- Exif is not read: a mask is taken as its stored pixels (the example's masks carry no Exif block).
- Each mask is decoded whole; reading a z range stacks that many planes in memory.
- The whole JSON is parsed at open by every array that names it.
- The zip is a plain url: a zip nested in another zip is not read.
- Stored members, images named with folders or backslashes, a mask of another size than its image and a colour
  mask were exercised on synthetic zips only, and unpaired names by giving the example's masks the wrong COCO
  file or pattern; the example is deflated grey baseline JPEGs that pair with their COCO files without
  exception.
- `array: image` was read on the example's hosts for two planes and compared with
  `jpeg-coco-boxes-zip-sizes-i486` pixel by pixel; the other 13,198 planes were compared by member name. Its
  errors (no pattern, a pattern too wide or too narrow, `images` on a mask, `coco` with a second url) were
  raised with the example's files; an image with an Exif turn or one sample was not met.

## Example

`examples/mendeley-d3wt5ynm7n-dt4peis-parasite-egg-masks.yaml`: DT4PEIS, masks of the parasite eggs in the
Chula-ParasiteEgg-11 microscope photographs (ICIP 2022 challenge), made automatically (SAM, per the record).

- Masks: one Mendeley zip (114.6 MB, on S3) with `Segmented-Chula-ParasiteEgg-11/Test_Masks/<NNNN>_mask.jpg`
  (2,200) and `Segmented-Chula-ParasiteEgg-11/Train_Masks/<species>_<NNNN>_mask.jpg` (11,000; names with spaces
  and a dot, `Taenia spp. egg_0110_mask.jpg`), and two COCO files with polygons, which are not bound.
- Images: not in the deposit. They are the Zenodo record 15866298: `Chula-ParasiteEgg-11_test.zip` with
  `test_labels_200.json`, and `Chula-ParasiteEgg-11.zip` with its member `labels.json`. The binding's first
  version bound them with `jpeg-coco-boxes-zip-sizes-i486` by their own urls, and the test crops refused it
  ("host 'zenodo.org' is not one of the record's hosts"), so every array's url is now the masks' zip, with the
  Zenodo files in `coco` and `images` and the raws read by this snippet (`array: image`).

The test images have 9 sizes and the training images 13, so the binding has 22 raws and one mask label for
each. All 13,200 masks were read in full for this test: each is a grey 8-bit baseline JPEG of exactly the height
and width its image's `images[]` entry states, and the names pair one to one with both COCO files. See the
binding's `reasons` for what was read from the hosts and compared.
