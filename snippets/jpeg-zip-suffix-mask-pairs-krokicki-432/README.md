# jpeg-zip-suffix-mask-pairs-krokicki-432

Reads **colour JPEG pictures and their binary masks from one zip, where a mask lies beside its picture under the
picture's name plus a suffix**: `<folder>/7.jpg` and `<folder>/7-mascara.jpg` or `<folder>/7-mascara.png`. One
array is the pictures, one the masks as 0/1, and both hold the same pairs as z planes in the same order.

It was written for a deposit whose masks are of three kinds in the same folders, which no reader of one kind
gets through: grey JPEGs, JPEGs of three components and 1-bit PNGs. A JPEG mask is lossy. Drawn as 0 and 255,
it comes back with greys between them along its edges (up to 256 distinct values in a file here), and one
saved with three components with a little colour as well (channels up to 36 apart). Read as stored, those are
dozens of label ids; this snippet returns the two values the mask was drawn with.

- **URL.** One url, the zip. The patterns for its members are params, not a `::` part.
- **Pictures** (`read: image`). 8-bit JPEGs of three components, as `imagecodecs.jpeg_decode` returns them:
  `zcyx`, `uint8`, c = red, green, blue. Nothing is converted or scaled.
- **Masks** (`read: mask`). `zyx`, `uint8`, 0 and 1. A mask file is
  - a JPEG of one component: 1 where its grey is 128 or more;
  - a JPEG of three components: 1 where its luminance is 128 or more. The luminance is what libjpeg gives when
    asked for a grey picture (`outcolorspace="GRAYSCALE"`): the Y component of a YCbCr file as it is stored,
    which is the grey a mask saved in colour was drawn with;
  - a grey PNG of 1 bit: 1 where the bit is set;
  - a grey PNG of 8 bits: 1 where its grey is 128 or more.

  A mask with no pixel at 128 or above is a plane of 0 and is not an error.
- **Pairs.** A mask belongs to the picture whose member name without extension is the mask's without extension
  less `mask_suffix` at its end: `POLLENdataset/alfalfa/7-mascara.png` less `-mascara` is
  `POLLENdataset/alfalfa/7`, the picture `POLLENdataset/alfalfa/7.jpg`. The folder is part of the name, so a
  mask pairs within its folder; the two extensions are free.
- **Planes.** The pairs whose picture and mask both have `size`, less those in `leave_out`, in the order of the
  pictures' member names as strings (`a/1.jpg`, `a/10.jpg`, `a/2.jpg`; upper case before lower). z is a stack
  of independent pictures, not depth. Both arrays are built from the same list, so plane k of the masks is the
  mask of plane k of the pictures.
- **Access.** `plane`: a JPEG or PNG is decoded whole whatever the region. The last plane decoded is kept, so
  the crops and channels of one plane cost one decode.
- **Open** reads the zip's directory and the first bytes of every paired file, of which it parses the JPEG
  frame header or the PNG IHDR (kind and size). It decodes nothing. The zip is read by range where `io.open`
  can, in the harness's 1 MiB blocks; since every paired member's header is read, open ends up with most of a
  zip that holds little else. A server without Range has the zip staged whole with `io.fetch`.
- **Voxel size.** `None`: a JPEG's JFIF density and a PNG's pHYs are print sizes.

## Params and how each is chosen

Every array takes the same `images`, `masks`, `mask_suffix`, `size`, `unpaired` and `leave_out`; only `read`
differs. No param needs `harness describe`: run `harness smoke` and the snippet's own errors list what the zip
offers, one param at a time.

- **`read`**: `image` or `mask`. Bind the zip twice, and pair the mask array with the image array.
- **`images`**: the `fnmatch` pattern of the pictures' member names (`*` also crosses `/`, so
  `POLLENdataset/*/*.jpg` takes every folder). Without it open fails with the zip's folders, the number of
  files of each extension in them and their first four names, e.g.
  `'POLLENdataset/alfalfa/' (89 .jpg; e.g. '1-mascara.jpg', '1-mascara2.jpg', '1-mascara3.jpg', '1-mascara4.jpg')`.
  A member that `masks` matches too is a mask and not a picture, so `*.jpg` may cover both. Other files that
  the pattern takes are pictures without a mask (below). Where a folder holds further files named after a
  picture (`7-mascara2.jpg`), a bracket keeps them out: `POLLENdataset/*[/0-9][0-9].jpg` asks for a `/` or a
  digit before the last digit, which `7.jpg` and `17.jpg` have and `7-mascara2.jpg` has not.
- **`masks`**: the pattern of the masks' member names, e.g. `POLLENdataset/*-mascara.*`; leaving the extension
  free takes JPEG and PNG masks alike. Every match must end with `mask_suffix` before its extension. One that
  does not (`7-mascara2.jpg` under `*-mascara*`) raises, naming it.
- **`mask_suffix`**: the text a mask's name has after its picture's name, before the extension. Without it open
  fails with the first twelve pictures and masks matched, where it can be read off: `.../1.jpg` and
  `.../1-mascara.jpg` give `-mascara`.
- **`size`**: `[height, width]` of a plane. Without it open fails with every combination of picture and mask
  size among the pairs and how many pairs have it, e.g. `361 with picture 1040x1388 and mask 1040x1388 (e.g.
  ...); 21 with picture 416x555 and mask 1040x1388 (e.g. ...)`. Choose the size that a picture and its mask
  share. Every other pair is left out of both arrays: the snippet does not resample a picture to its mask.
- **`unpaired`**: unset, a picture without a mask or a mask without a picture raises, naming up to twelve of
  each. Where those are files of another kind, narrow the patterns; where the deposit lacks the partner, set
  `leave_out` here and they are left out of both arrays. The reason in the binding says how many.
- **`leave_out`**: pairs to leave out of both arrays, each named by its picture's member name, for pairs that
  a person found unusable (a mask that does not lie on its picture). A name that no pair has raises with the
  pairs' names.

## What raises instead of being guessed

- **A picture bound as a mask.** A JPEG or 8-bit PNG mask in which more than 1% of the pixels are greys from 64
  to 191 raises at `read` with the share and the stored range. In the 373 JPEG masks this was written for the
  share is at most 0.14%; in the 392 pictures of the same zip (by luminance) it is at least 2.2%, with a
  median of 16%. Thresholding such a file would give a label that means nothing.
- A picture that is not an 8-bit JPEG of three components (a grey JPEG, a PNG); a mask that is none of the four
  kinds above (an RGB or 16-bit PNG, a palette); a file that is neither JPEG nor PNG, by its first bytes
  whatever its extension. All at open, naming the file and what it is.
- Two masks of one picture (`7-mascara.jpg` and `7-mascara.png`), two pictures of one name (`7.jpg` and
  `7.jpeg`); patterns of which nothing pairs; more than one url, or a url with `::`.

## Known limits

- The threshold is 128 and bright is 1. Masks drawn dark on white, or with a class per grey level, are not
  read; the mid-grey check refuses the second kind when the classes lie between 64 and 191 and cannot tell the
  first.
- A mask in saturated colour is read by its luminance like any other, so pure red (luminance 76) is 0. The
  three-component masks this was written for are grey to within JPEG's error.
- Pixels within a pixel or two of an edge may differ from the mask as it was drawn before JPEG. For the masks
  of three components, the luminance and any one of red, green and blue disagree about the threshold at no
  more than 69 pixels of a 1040x1388 file.
- Grey pictures and PNG pictures are not read; a grey PNG mask of 2 or 4 bits is not either (none was at hand).
- One zip per array, and a mask in the folder of its picture. Masks in a folder of their own are
  `png-rgba-jpeg-mask-pairs-zip-krokicki-210`'s layout, or `jpeg-zip-binary-masks-glob-krokicki-416` beside
  `jpeg-zip-glob`.
- The order is that of the names as strings, so `10.jpg` comes before `2.jpg`.
- The 8-bit grey PNG mask and the JPEG stored as RGB (no YCbCr) were tested on files made for the test, not on
  a deposit.

## Example

`examples/zenodo-20149533-pollen-12-species-overlap.yaml`: the Microscopic Pollen Species Image Database, one
62 MB zip at zenodo.org with 1163 deflated members in 12 species folders under `POLLENdataset/`: 392 pictures
`N.jpg` (bright field, methyl green), 389 primary masks `N-mascara.jpg|png`, and 382 further files
(`N-mascara2..8.jpg`, `22-mascara (incomp).jpg`) that are not bound. What the zip holds, measured on every
member:

- primary masks: 316 JPEGs of one component, 57 JPEGs of three components (21 of them with channels that
  differ, by up to 36), 16 PNGs of 1 bit; all 1040x1388;
- pictures: 366 of 1040x1388 and 26 of 416x555 (prosopis glandulosa 30 to 52, sorghum halepense 30 to 32);
- 382 pairs, 10 pictures without a primary mask and 7 primary masks without a picture;
- 361 pairs with picture and mask at 1040x1388; the 21 pairs of prosopis glandulosa 30 to 50 have a 416x555
  picture under a 1040x1388 mask and are left out by `size`;
- 2 pairs left out by name (prosopis glandulosa 22 and 24): their masks do not lie on a grain of the picture.

That leaves 359 planes: raw `zcyx` (359, 3, 1040, 1388), labels `zyx` (359, 1040, 1388), 0/1, where 1 is a
pollen grain (the white of the mask lies on the stained grains). Every plane of the 361 was read through the
snippet: 0 and 1 only, 1.9% to 77% of a plane at 1 (median 13%), none empty. The further masks are parts of
the primary one in 126 of the 136 pairs that have them; in 4 pairs they cover more than 1% of the picture
outside it (17% in olivo/1), so there a grain outside the label is not background.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
