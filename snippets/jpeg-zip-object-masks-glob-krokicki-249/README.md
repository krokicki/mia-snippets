# jpeg-zip-object-masks-glob-krokicki-249

Reads the **instance masks** of JPEG images that are members of a zip, where every object has a mask file of
its own: a JPEG as large as its image, white where the object is, found by the image's file name
(`mask/m12_img_038_id110.jpg` for `img/img_038_id110.jpg`). The masks of one image are thresholded and merged
into one plane of instance ids. It is the label for a raw that `jpeg-zip-glob` reads: both take the same urls and
`glob`, so plane k of both is the k-th image. It does not read the images.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The patterns are params and not a `::<glob>` part of the URL, as in
  `jpeg-zip-glob`; a URL with two `::` raises.
- **Images** (`glob`). Only their names are used: the members of each zip matching `glob`, sorted by member name
  as strings, one plane each. This is what `jpeg-zip-glob` does with the same urls and glob.
- **Masks** (`masks`). The masks of an image are the members matching one of the patterns, with `{stem}` standing
  for the image's file name without folders and extension and `{dir}` for the folder the image is in. A mask file
  is an 8 bit JPEG, grey or three-sample (a grey mask saved as RGB), of the same height and width as every other
  mask of the array.
- **Array.** `uint16`, axes `zyx` with one plane per image; `yx` when the urls and glob choose a single image
  (`jpeg-zip-glob` has no z axis then either). Height and width are those of the first mask file, which
  `open_array` decodes; a mask of another size raises at read, naming the file and both sizes. `access` is
  `plane`; voxel size `None` (a JPEG's JFIF density is a print size).

## Label values

- A pixel belongs to a mask where the decoded value is **at least `threshold`** (128 unless the binding says
  otherwise); in a three-sample JPEG, where any sample is. JPEG is lossy, so a black and white mask decodes to
  values near 0 and near 255 and not to two values; the threshold decides the edge pixels.
- A pixel holds the **1-based place of its mask among its image's masks in natural name order**: names compared
  with their digit runs as numbers, so `m2_x` comes before `m10_x`, and `m7_x` before `m70n_x`. 0 where no mask
  covers the pixel. Ids restart in every plane and are places, not the numbers in the file names: with `m0`, `m1`,
  `m3` the ids are 1, 2, 3.
- **Where masks overlap, the mask covering fewer pixels is on top**; of two that cover equally many, the later
  in name order. A plane holds one id per pixel, so the part of a larger object under a smaller one is not in the
  array, and a mask that others cover entirely (a second file of the same object, for example) leaves no pixel:
  its id is then absent from the plane.
- **An image with no mask file is an all-zero plane**, and so is the contribution of a mask with no pixel at or
  above the threshold.

## Choosing params

`harness list <zip url>` shows the member names; the errors below show the folders too.

- `glob`: the glob of the raw array (`dataset/*/img/*.jpg`). Without it, or when it matches nothing, the error
  lists the zip's folders with the number of files and one file name of each.
- `masks`: one pattern or a list of patterns for the masks of one image.
  - `{stem}` exactly once. Wildcards may stand anywhere, before `{stem}` too: `m*_{stem}.jpg`.
  - `{dir}/` at the start is the image's folder; `..` steps out of it: `{dir}/../mask/m*_{stem}.jpg` is the
    `mask` folder beside the image's `img` folder. With it one binding covers several split folders and an image
    takes masks from its own split only. A pattern without `{dir}` is matched against the whole member name
    (`dataset/test/mask/m*_{stem}.jpg`).
  - fnmatch classes choose among kinds of masks: `m*[0-9]_{stem}.jpg` takes `m5_...` and `m12_...` and leaves
    `m70n_...` out. A list adds further patterns (`m*_ {stem}.jpg` for names with a space).
  - Checked at open, from the zip's directory alone: without `masks` the error names the first image and lists
    the folders; when no member matches for any image, the error shows the pattern as it stands for the first
    image and lists the folders; a member that fits two images raises naming both (an image name that repeats
    across folders with a pattern that does not use `{dir}`); a pattern that matches an image itself raises.
  - Not checked: masks that belong to none of the bound images are left unread without a word, and an image
    without masks is a background plane. `harness describe --binding` counts the ids on a few planes.
- `threshold`: only when the masks are not black and white (a faint mask, say). Default 128.
- `count`: the number of images from a complete listing, so a changed zip fails at open.

## Known limits

- Overlapping objects are flattened to one id per pixel (above). A consumer that needs each object whole needs
  the mask files themselves.
- Each mask is inflated and decoded whole; a plane reads all the masks of its image, whatever region is asked
  for. The last plane built is kept, so the patches of one image cost one decoding.
- Read by range, a mask costs the 1 MiB blocks it lies in, although the file itself may be 1 or 2 kB; the blocks
  are kept for the job. A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- Checked at `read`, file by file, not at `open`: that a mask is a JPEG and its height and width. Nothing checks
  that the masks are as large as the images: the harness compares the label's shape with its raw's.
- The pairing of masks and images is by name. Nothing checks that a mask shows an object of its image.
- JPEG masks only; a PNG or TIFF mask raises and says what the file starts with
  (`png-zip-canvas-instance-masks-krokicki-56` reads those, with the wildcard after the stem).
- Exercised on synthetic zips only: the `threshold` param, a single image (`yx`), an image without masks, a
  mask of another size, a file that is not a JPEG, a stored (uncompressed) zip. Not exercised at all: a nested
  zip and a server without Range, whose code is `jpeg-zip-glob`'s.

## Example

`examples/zenodo-5144802-celegans-diy-microscope-maskrcnn.yaml`: Zenodo 5144802, `dataset.zip` (3.78 GB, 54,275
deflated files), C. elegans on agar plates photographed with a Raspberry Pi camera, 3280x2464 RGB JPEGs in
`dataset/<split>/img/` and one mask JPEG per worm in `dataset/<split>/mask/`. The raw is `jpeg-zip-glob` over
the three split folders (test 366, train 1,345, val 197 images, in that order); the label is this snippet with
the same glob.

What the zip holds, from its directory (all 54,275 names):

- **1,908 images**, `img_<nnn>_id<k>.jpg`; no name repeats across the splits.
- **52,367 mask files**, 17 to 45 for an image (median 26), 1 to 66 kB each. Three kinds of prefix:
  46,459 `m<i>_` with i from 0; 4,389 `m<digits>n_` (`m70n_`, `m131n_`); 1,519 `m<i>pn_`, of which 170, all in
  the test split, have a space before the image name (`m0pn_ img_038_id114.jpg`). The numbers of the plain
  `m<i>_` masks of an image run from 0 without a gap for 454 images and have gaps for the other 1,454.
- The binding takes **all three kinds** as masks of worms, with two patterns (the second for the space). The
  Zenodo record's usage note says the masks of an image are all files of the mask folder with the image's number
  and id in their name, and does not explain the letters; the article (doi 10.3390/bios11080257) could not be
  reached from the job that wrote this snippet. `'{dir}/../mask/m*[0-9]_{stem}.jpg'` alone binds the plain kind
  (46,404 masks, 13 to 41 an image).
- **75 mask files belong to no image** and are not read: 69 in `dataset/val/mask/` name `img_038_id4` and
  `img_038_id5`, which are not among the images; `dataset/test/mask/m1pn_ Ebene 3.jpg`; and 5 in
  `dataset/train/mask/` named `m<i>pn_img_4714_id22_<n>.jpg`. Every image has masks, so no plane of this
  binding is all zero for want of a file.
- The members are in name order, so the masks of one image are spread over its split's whole mask folder
  (18 MiB for test, 122 MiB for train, 9 MiB for val): a first plane costs about one 1 MiB block for each of its
  masks, and the planes after it less and less.

Read through the snippet from `zenodo.org`:

- `harness smoke`: ok, raw `[1908, 3, 2464, 3280]`, label `[1908, 2464, 3280]`, 26.6 MB; its one warning is the
  label's dtype, `uint16` ids where the record has the mask files' `uint8`.
- Plane 18 (`dataset/test/img/img_038_id2.jpg`; 34 masks: 29 `m<i>_`, 2 `m<i>pn_ ` with the space, 3
  `m<digits>n_`) is, pixel for pixel, a separate merge of the 34 files fetched one by one as zip members: ids
  1 to 34, 13,047 labelled pixels, 96 of them under two masks and holding the smaller one's id. None of the 34
  files decodes to a value between 32 and 223, so a threshold of 128 is far from both ends. Plane 0
  (`img_038_id110`) has 34 ids of 137 to 885 pixels.
- What reading the `n` and `pn` masks as worms rests on, in that one image: its 5 `n` and `pn` masks cover 156 to
  390 pixels (the 29 plain ones 211 to 710) and lie on objects darker than their surroundings, as the plain ones
  do (mean of the image under the mask 180 to 197, in a ring of 6 pixels around it 187 to 200; under the plain
  masks 171 to 197). They are three-sample JPEGs with equal samples, where the plain masks are grey.
- `harness crop --n 4`: 4 crops of plane 929 (a train image), three with masks; each mask outlines a worm of the
  raw crop. One crop shows a worm-like object without a mask: not every such object of an image is annotated.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
