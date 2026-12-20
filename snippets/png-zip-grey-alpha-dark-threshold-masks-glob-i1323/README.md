# png-zip-grey-alpha-dark-threshold-masks-glob-i1323

Reads the PNG images of the folders a glob chooses in a zip as one array, one image per z plane, and the mask
file of each of those images as a binary mask on the same planes. The binding says which side of a threshold
is the object (`foreground: dark` or `bright`), and, for mask files that carry an alpha sample that is not
opaque, what that alpha must be (`alpha: complement` or `ignore`).

Why it exists: in `zenodo-22658479-testis-epithelium-histology` the masks are 8-bit grey+alpha PNGs. The
epithelium is drawn opaque and black (grey 0, alpha 255) on a transparent white ground (grey 255, alpha 0), so
the file holds the mask twice and the object is on the dark side of the grey sample.
`png-zip-dark-threshold-masks-glob-i1114` makes the dark side the foreground but refuses a file with an alpha
sample; `png-zip-grey-glob-krokicki-92` with `alpha: ignore` opens the files but returns the grey sample as
stored, 255 on the background. This snippet is the reader of i1114 with one more param, `alpha`, for the masks;
without an alpha sample in the masks it reads what i1114 reads, the same way.

## What it returns

| form | chosen by | array |
|---|---|---|
| image | no `masks` | the stored samples: a grey file is one plane (`zyx`), an RGB file's R, G and B are the c axis (`zcyx`); `uint8` or `uint16` |
| mask | `masks`, `threshold` and `foreground` | `zyx`, `uint8`: 255 on the foreground, 0 elsewhere |

- **URLs.** Each url is a zip (a plain url). `glob` chooses the images among its members; every match is one z
  plane, sorted by name as strings, the zips in binding order. z counts independent pictures, not depth.
- **Pairing.** The label takes the raw's urls, `glob`, `skip` and `count`, and `masks: [old, new]`: the mask of
  an image is the member whose name is the image's with `old` replaced by `new`. Plane k of the label is
  therefore the mask of plane k of the raw. An image without a mask fails at open, which names it. What else
  lies in the masks' folder (here a `Thumbs.db`) is never looked at.
- **A mask pixel.** `threshold` parts the stored colour values: below it a pixel is dark, at or above it bright.
  `foreground: dark` makes the dark pixels 255 and the bright ones 0; `foreground: bright` the other way round.
  A grey file's pixel is its grey value. An RGB file's pixel is dark when its three samples are all below the
  threshold and bright when all are at least it; a pixel whose samples fall on both sides raises at `read`,
  unless `rgb` says how such pixels are read. Grey and RGB masks, with and without alpha, may be mixed in one
  array.
- **A mask's alpha sample** (grey with alpha, RGB with alpha, or the alpha the decoder makes from a transparent
  colour named by a `tRNS` chunk). The mask is read from the colour samples in every case; the alpha is never
  the mask. An alpha that is opaque on every pixel says nothing and is left out without a param. One that is
  not raises at `read` unless `alpha` is given:
  - `complement`: on every pixel the alpha must be on the other side of `threshold` from the colour (alpha at
    or above it where the colour is below it, and the reverse). The file then holds the mask twice, and
    reading the colour dark is reading the alpha opaque. A pixel where both are on one side raises at `read`
    with how many there are, where, and the first one's values.
  - `ignore`: the alpha is left out whatever it holds.
- **Images.** An image (the raw form) with an alpha sample or a transparent colour raises: whether a pixel that
  is not opaque belongs to a picture is not something this snippet decides.
- **Checks.** `open_array` reads the zip's directory and the first file (the first mask, in the mask form):
  its header gives the height, width and bit depth, and for images the colour type. Every other file is checked
  against it when its plane is read; one that differs raises there, naming the file, what it holds and the
  `skip` that leaves it out.
- **Access.** `plane`: one file is one z plane, inflated and decoded whole (`zipfile` checks its CRC). The last
  decoded plane is kept, so the patches and channels of one plane cost one decoding.
- **Requests.** The zip is read by range and never staged whole, where the server answers ranges (a server
  that does not is fetched whole, `NeedsFetch`). A file is asked for with one read over the 1 MiB blocks of the
  zip it lies in, which `io` gets in one request and keeps for the job.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

## Params and how they are chosen

Nothing here needs `harness describe`: each param answers an error of this snippet, which lists the choices.

- **`glob`** (needed): bind without it and the error lists the zip's folders with the number of files in each,
  the folder they all lie under named once. Take the images' folder, `<folders>/Images/*.png`, the whole path
  from the first folder. A glob that matches nothing gives the same list.
- **`masks`** (label): the piece of an image's member name that differs from its mask's and what replaces it,
  `['/Images/', '/Masks/']`. `old` must occur exactly once in every image name. A mask that is not in the zip
  fails at open with the image, the name looked for and the folders.
- **`threshold`** (label, needed with `masks`): 128 for masks of two values (0 and 255), or of two values with
  smoothed edges, a pixel going to the nearer side. It is compared with the stored values (1 to 255 for 8 bit
  masks, to 65535 for 16 bit), and with the alpha where `alpha` is `complement`. It is not a way to read class
  ids.
- **`foreground`** (label, needed with `masks`): `dark` or `bright`. The file does not say on which side its
  publisher drew the objects, so the snippet does not guess: bound without it, open fails with the two choices
  and what the first mask holds, e.g. (the example) `... The first mask, ...Polar bear/Masks/216690001.png, has
  768761 of its 1920000 pixels (0.400) below 128 and 1151239 (0.600) at or above it. It is a PNG with
  transparency: its alpha sample is not opaque on 1151239 of the 1920000 pixels ...`.
  Decide from the publisher's description or code (here the deposit's loader, see the example), or by
  looking at a label over its image. The numbers alone do not decide it; the larger side is not always the
  background, and the opaque side is not always the object.
- **`alpha`** (label): leave it out first. A mask whose alpha is not opaque raises at `read`, e.g. (the example)
  `...Polar bear/Masks/216690001.png: a grey with alpha PNG, and its alpha sample is not opaque on 1151239 of
  the 1920000 pixels (alpha 0..0 there). Against params.threshold 128, 768761 pixels are dark (colour below it)
  with the alpha at or above it, 1151239 bright with the alpha below it, 0 dark with the alpha below it and 0
  bright with the alpha at or above it. ... params.alpha says what the alpha of every mask must then be, one of
  ['complement', 'ignore'] ...`.
  The four numbers say what the file is. The last two at 0: colour and alpha are each other's complement, the
  file holds one mask twice, and `complement` reads it and keeps checking every plane read. A few pixels in the
  last two, on the objects' edges: `ignore`, if the publisher's reading is the colour. One colour value under
  everything (all pixels dark, or all bright) with an alpha that varies: the alpha alone draws the mask, and
  this snippet does not read that file.
- **`rgb`** (label): leave it out first; a mask with pixels whose R, G and B are on both sides of the threshold
  raises at `read` with their number, place and what each choice (`mean`, `red`, `green`, `blue`) makes of
  them.
- **`skip`**: patterns over image member names, for an image that is, or whose mask is, of another size or bit
  depth than the first, or that has no mask. Give the raw and the label the same list.
- **`count`**: the number of planes, from a first open (smoke's `shapes`) or the folders' file counts.

## Known limits

- Only the first file is looked at when the array is opened. A later file that does not fit (a size, an alpha
  that is not the complement, undecided RGB pixels) shows at `read` of its plane, so a binding is safe only
  once every plane has been read, or the files are known to be alike. `smoke` reads plane 0 only. For the
  example every mask was read (below).
- A mask drawn by its alpha alone (one colour value under an alpha that varies) is not read: with `complement`
  it raises, with `ignore` it would be one value everywhere.
- That a mask has its image's height and width is not checked file by file: each mask is checked against the
  first mask, each image against the first image, and the harness compares the two arrays' shapes.
- An array has one height and width; files of other sizes are left out with `skip`, not padded or cropped.
- Palette PNGs and 1, 2 and 4 bit PNGs raise; so does an image (not a mask) with an alpha sample or a
  transparent colour.
- A mask is taken to have two sides. The snippet does not look for masks that are something else (ids, a
  greyscale picture): thresholding gives a binary mask from any of them.
- The whole directory of the zip is read at open, once per job.
- On real data: 8-bit RGB images and 8-bit grey+alpha masks with `foreground: dark` and `alpha: complement`
  (all 127) and `alpha: ignore` (patches of 16), deflated members of one zip, read by range. Grey and RGB masks
  without alpha, RGB with alpha, a transparent colour (`tRNS`), a fully opaque alpha, 16-bit files,
  `foreground: bright`, `rgb`, `skip`, a complement that does not hold, and the other error paths were
  exercised on synthetic files only; several zips and a server that ignores Range on none (that code is
  i1114's, unchanged).

## Example

`examples/zenodo-22658479-testis-epithelium-histology.yaml`: the 127 testis sections (PAS-stained mink, 109
train and 8 test; H&E-stained polar bear, 10) and their epithelium masks, in the Zenodo zip (395,869,260 bytes,
302 directory entries, folders included, stored and deflated; read by range). One raw and one label array per folder:
raw `zcyx` [109, 3, 1200, 1600], [8, 3, 1200, 1600], [10, 3, 1200, 1600], label `zyx` [109, 1200, 1600],
[8, 1200, 1600], [10, 1200, 1600], all `uint8`. Every image has its mask in the directory;
`Mink/Train Data/Masks/` also holds a `Thumbs.db`, which no image names.

Measured on all 127 masks, each inflated and decoded independently of the snippet (`zipfile` over `io.open`,
`imagecodecs.png_decode`):

- every mask is an 8-bit grey+alpha PNG of 1200x1600;
- grey and alpha are 0 or 255 on every pixel (no other value in 243,840,000 pixels), and the alpha is 255
  exactly where the grey is 0: no pixel has both on one side of 128. The epithelium is opaque black, the rest
  transparent white;
- the dark (opaque) side is 0.266 to 0.709 of a plane in `Mink/Train Data` (median 0.584), 0.279 to 0.684 in
  `Mink/Test data` (median 0.520) and 0.325 to 0.505 in `Polar bear` (median 0.406).

Which side is the epithelium is the publisher's statement, not the file's. The deposit's loader,
`Codes/data_loader_class.py`, opens a mask with `Image.open(mask_path).convert("L")` (the grey sample; the alpha
is dropped) and, for its dataset type `RAI_dataset` (its other type is the public `Glas_dataset`), passes it
through `RAI_data_semantic_mask_binary`: `binary_mask[segmentation_mask == 0] = 1`, under the comment `the 0 and
1 in this data are reversed ... background should be -> black, objects should be -> white`. Looked at as well:
plane 0 of `Polar bear` (`216690001.png`) with the label as bound drawn over the image covers the cellular wall
of each seminiferous tubule and leaves out the lumina and the tissue between the tubules (0.400 of the plane).

Read through the snippet and compared with that extraction: all 127 label planes as bound are equal to
`grey < 128` and to `alpha >= 128`, each times 255; a 256x256 patch of 16 of them read with `alpha: ignore` is
equal to the same patch; the first and the last raw plane of each folder are equal to their members. Without
`alpha`, `read` raises the error quoted above; without `foreground`, open raises the error quoted above.

`harness describe --binding` (the central 1024x1024 of five planes per label; one id, 255, on each): `Mink/Train
Data` planes 10/32/54/76/98: `fraction_nonzero` 0.552/0.662/0.635/0.399/0.703 with 6/7/5/5/6 components;
`Mink/Test data` planes 0/2/4/5/7: `fraction_nonzero` 0.534/0.688/0.371/0.692/0.646 with 9/8/4/7/7 components;
`Polar bear` planes 1/3/5/7/9: `fraction_nonzero` 0.485/0.507/0.396/0.421/0.457 with 8/11/13/12/9 components.
The grey sample read as stored (`png-zip-grey-glob-krokicki-92` with `alpha: ignore`) is the other side: the
issue reports 0.33 to 0.64 for it on 9 planes. A few large components per plane is what the walls of the tubules in a
field look like.

Cost: opening the arrays reads the directory once; an image is about 3 MB compressed, a mask about 30 KB.
`smoke` fetched 13,139,020 bytes. Zenodo answers most requests of a job with 429 and a wait, which `io` waits
out: `smoke` took several minutes for its 13 MB.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
