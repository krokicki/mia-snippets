# tiff-zip-page-size-groups-class-masks-i1040

Reads grey 8-bit TIFF images kept in zips, formed into arrays of files of one kind, and the coarser class masks
of those images, kept in another zip, on the grid of their images. Written for
`zenodo-13285467-amap-podocyte-sted` (issue #1040): 209 STED images of podocytes in `training.zip` and
`validation.zip`, of one or two pages and of 2048x2048 or 1024x1024 pixels, and 209 masks of 1024x1024 in
`labels.zip`.

## What it reads

**Images** (no `masks`): zcyx uint8, one file per z plane, the pages of a file as its channels, the stored samples
unchanged.

- Each url names a zip. `glob` chooses the images among the members of all of them; planes are ordered by member
  name.
- A file is a classic TIFF whose pages hold one unsigned 8-bit sample a pixel, photometric MINISBLACK or PALETTE.
  ImageJ writes an image shown through a lookup table as PALETTE: the stored indices are the intensities and are
  returned as they are; the colour map is not applied. Any other file raises and says what it is.
- At open the first IFD of every chosen file is read (the first 64 KiB of the member inflated; the whole member
  only where its tags lie later): page count, height, width, pixel size. The page count is ImageJ's `images=` where
  the file has an ImageJ description (and must equal its `channels=`: a stack of slices or frames raises), else 1
  where no second IFD follows, else the number of IFDs in the whole file. When a file is read, its decoded pages
  are checked against that.
- The pixel size is what ImageJ's description (`unit=micron`, `um`, `nm`, `mm`) and the TIFF XResolution and
  YResolution state, and is the array's `voxel_size_nm` (y and x; a file per plane has no z spacing). A resolution
  without ImageJ's unit is no pixel size: Photoshop writes 72 per inch into files that never had one.
- **An array holds the files of one kind**: one page count, one height and width, one pixel size (compared to
  0.001 nm). Where the files the glob chooses are of several kinds and `pages`, `size` and `pixel_nm` do not settle
  one, open raises and lists every kind with its number of files and an example. A binding takes one array for
  each kind listed, so no file is left out unseen.

**Masks** (`masks` given): zyx uint8, the class ids of the same images in the same order.

- The label takes the same `glob`, `pages`, `size` and `pixel_nm` as its raw array, and urls that name the images'
  zips and the masks' zip. `masks` says how the mask of an image is named: `labels/{name}_bin.tif` is the mask of
  `<folder>/<name>.<ext>`. A member named so is never an image, so `glob: '*.tif'` chooses the images of every
  folder.
- Pairing is by name and checked at open, before any header is read: a chosen image without a mask, two chosen
  images of one name, and a mask whose name is that of no other member of the zips each raise, naming the files.
  The last means the urls name every zip whose images the masks belong to (for one that the glob chooses nothing
  from, only the directory is read).
- A mask is a TIFF of one page of one unsigned 8-bit sample (photometric MINISBLACK) or a grey 8-bit PNG, told
  apart by its first bytes: seven of this dataset's `_bin.tif` files are PNGs.
- A mask is of its image's size, or a whole number of times smaller with the same factor for height and width;
  anything else raises at open, from the two headers. Image pixel (y, x) takes the class of mask pixel
  (y // factor, x // factor): each mask pixel is repeated factor x factor times (nearest neighbour), nothing is
  interpolated. This is the one place the snippet changes a grid, and it does so because the masks were drawn on
  a 1024x1024 rendering of the 2048x2048 images; the mask's own resolution tag (72 per inch) is not used.
- `classes` maps stored values to class ids by ranges `[low, high, id]`. A mask that stores a value in no range
  raises when it is read, with the values and their pixel counts, so no value becomes a class unseen. `classes: []`
  makes open decode the masks of the chosen kind and raise with the values they store, the files and the pixels
  holding each.

`read` inflates and decodes the files of the planes it is asked for (a member is deflated, so `access` is `plane`)
and returns the region it is asked for.

## Choosing the params

Nothing here needs `harness describe`: every choice is listed by the snippet's own errors.

1. `glob`: without it open lists each zip's file counts by folder and extension.
2. `pages`, `size`, `pixel_nm`: open with `glob` alone. If the files are of one kind it opens; otherwise the error
   lists the kinds. Bind one raw array for each, with the params as listed.
3. `masks`: the naming rule of the record (`labels/<name>_bin.tif`). The label's urls are the images' zips and
   the masks' zip.
4. `classes`: open the label with `classes: []` and read the listing. Choose ranges that cover every listed value.
   For one array per class, give the other classes id 0.

## What this dataset holds (measured on all 209 pairs)

Kinds, with `glob: '*.tif'` over `training.zip` and `validation.zip`:

| pages | size | pixel_nm | files | notes |
|---|---|---|---|---|
| 2 | [2048, 2048] | 11.358 | 126 | ImageJ composite, PALETTE |
| 1 | [2048, 2048] | 11.358 | 35 | ImageJ, PALETTE |
| 1 | [2048, 2048] | 11.364 | 5 | ImageJ, PALETTE (`08w_special_BDP …`) |
| 1 | [2048, 2048] | 11.353 | 1 | ImageJ, PALETTE (`02w_ctrl_BDP 65_img4`) |
| 1 | [1024, 1024] | 22.727 | 28 | ImageJ, PALETTE |
| 1 | [1024, 1024] | none | 14 | MINISBLACK, not ImageJ (`*_20201003_Nephrin635_good/bad`; 5 state 72 per inch) |

Every mask is 1024x1024 (factor 2 for the 2048 images, 1 for the 1024 ones); every image has a mask and every
mask an image. The three pixel sizes of the one-page 2048 images differ by 0.05 %; `pixel_nm: any` reads them as
one array that states no voxel size.

Stored mask values, all 209 masks (219,152,384 pixels): 0 in 209 files (182,750,846 px), 127 in 209 (20,691,121),
255 in 209 (12,823,864), 3 in 33 (2,748,749), 126 in 9 (69,915), 128 in 4 (63,863), 239 in 8 (1,291), 123 in 6
(580), 145 in 4 (73), and 238 other values in at most 11 files and 206 pixels each (edge greys). The masks of the
one-page 2048 images and of the 22.727 nm images store only 0, 3, 127 and 255; the greys are in the masks of the
two-page images (247 values) and of the 14 files without a pixel size (0, 3, 123, 127, 145, 255).

No document states which value is which class. The issue's reading: 0 and 3 background (3 is a near-black
background in some files), 127 foot process, 255 slit diaphragm, inferred from the shapes. Ranges that take each
grey to the nearest of 0, 127 and 255 are `[[0, 63, 0], [64, 191, 1], [192, 255, 2]]`; an edge grey between
background and a 255 line then falls in the 127 class for the few pixels concerned (about 4,000 in all besides
126 and 128), which is the binding's choice to state.

## Limits

- uint8 only, one sample a pixel; classic TIFF, not BigTIFF. RGB, 16-bit and MINISWHITE files raise.
- Pages are channels. A file whose pages are z slices or time points (ImageJ `slices=`, `frames=`) raises.
- Square pixels only: a file whose XResolution and YResolution differ raises.
- The header of every image the glob chooses is read at open. `io` keeps what it reads in 1 MiB blocks, and each
  read of zipfile that meets a block not yet held is a request, on a host (Zenodo) that limits requests. So the
  snippet reads ahead: the bytes that hold the headers, in runs of blocks less than 8 MiB apart, 8 MiB a read,
  and a member's whole span before zipfile inflates it. A zip whose members are all chosen is therefore read
  nearly whole at the first open (training.zip, 336 MB, in 41 reads of 8 MiB, where each of its 190 headers was a
  request before); the arrays opened after it in the same process take the headers from memory and the bytes
  from `io`'s cache. A binding of all 209 pairs (6 raw arrays, 12 labels) opened and passed smoke in 13 minutes
  (252 MB fetched, a quarter of training.zip being cached from an earlier run), nearly all of it waiting on
  Zenodo's 429 answers.
- Masks of at most 256 values (8 bits), class ids 0 to 255.
- tifffile logs `invalid value offset` for tags 34665 and 37724 of the Photoshop masks; those tags are not used.
