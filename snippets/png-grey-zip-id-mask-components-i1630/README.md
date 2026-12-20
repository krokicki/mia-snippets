# png-grey-zip-id-mask-components-i1630

Grey PNGs of one height and width in a zip, files of 8 and 16 bits mixed, one file per z plane; and id masks
among them read as one instance id per connected component.

It does for these files what `tiff-png-zip-canvas-mask-values-i721` does (plane order, `pictures`, `values`),
and adds two things: the array's type is that of the files (uint8 where all have 8 bits), and `components` turns
stored values that are not one id per object into ids that are. It does not replace i721, which also reads TIFFs,
colour pictures and files of differing sizes on a canvas; this snippet reads none of those.

## What it reads

Each url names one zip (a plain URL, or a zip nested in another: `<outer zip>::<inner zip>`, also as a glob over
inner zips). `glob` chooses its members; every match is one z plane, `zyx`. Every file must be a grey PNG (colour
type 0) of 8 or 16 bits, and all of one height and width. Open reads the 29-byte header of every file and fails
on a file that is no PNG, on one of another kind (palette, colour, alpha, 1/2/4 bits) and on files of more than
one size, naming them. No pixel is decoded at open.

| bound with | the array |
|---|---|
| `glob` alone | the stored values: uint8 where every file has 8 bits, uint16 where one has 16 |
| `values` | the same, and a file that holds a value not listed raises when it is read |
| `components: true` | one id per 4-connected component of one stored nonzero value, per plane; uint16 for planes up to 131,070 pixels, else uint32 |

**Plane order.** Planes are ordered by a key taken from each file's name: the base name without its extension,
or what the groups of `key` capture. Digit runs compare as numbers, so `roi_1_2_5` comes before `roi_16_0_6`.
Arrays bound with this snippet over folders that hold the same file names are therefore in the same order.
Do not pair an array of this snippet with one read by a snippet that orders names as text: where all files have
one size the planes would pair wrongly without an error.

**Components.** With `components: true` a plane is decoded and every 4-connected component of one stored
nonzero value gets its own id: two pixels belong together when they hold the same value and are joined through
pixels of that value that share an edge. Ids are 1..n in the order of each component's first pixel (row, then
column) and 0 stays 0. Ids are per plane, as the stored ones are per file; the stored values are not kept. The
type is chosen from the plane's size, not from the data (a plane holds at most a component on every other
pixel), so it is the same in every job.

**Checks.** `values` lists every value the files store; a file that holds another raises when it is read.
`pictures` is the glob of the pictures the masks were drawn on: open fails unless masks and pictures have the
same keys, and when a mask is read the header of its picture is read too and another height or width raises.

`voxel_size_nm` is None: the files of one array need not share a pixel size. `access` is `plane`: a PNG is one
deflate stream, so any region of a plane costs inflating and decoding its file, which `read` then cuts to the
region asked for; the last plane is kept.

## How the params are chosen

None needs `harness describe`'s format parsers; each is chosen from this snippet's own errors.

- `glob`: bind without it, and the error lists the zip's file counts by folder and extension. Anchor the pattern
  at the folder (`set/masks/*.png`), one array per folder.
- `key`: only where a picture and its mask have different names. A regular expression over the whole base name
  whose groups hold what the two share (`(.+)_(?:img|mask)\.png`). A name it does not match raises with the
  base names the glob matches; two files of one key raise.
- `values`: bind a mask array once with `values: []`. Open decodes every file and fails with the list: each
  value with the number of files and pixels that hold it. Give that list. Where the files hold more than 16
  values the error says so instead: they are ids, and `values` is left out.
- `components`: from the same `values: []` error, which ends with how the values lie in components: the most
  nonzero values and the most components a file holds, and in how many files a value lies in several
  components. Two or three values in many components each are classes (a binary mask): leave it out. Many
  values of which some lie in several components are ids used for more than one object: `components: true`.
  Ids that are each one component in every file need nothing.
- `pictures`: the raw array's `glob`, for every mask array whose pictures are in the same zips.

## Known limits

- **Objects that touch and share a stored value stay one instance.** A component is all the file tells apart.
  In the tested record this is not rare (below): the 8-bit id masks give nuclei that lie near each other the
  same value, and where two of them touch they are one component.
- An object whose pixels of one value are joined only across a corner, or not at all, becomes several
  instances.
- Files of one height and width only; no canvas. PNG only: no TIFF, no colour, no palette, no alpha, no 1/2/4-bit
  grey.
- `values` is checked for the files that are read: a file with an unlisted value raises when a crop reaches it,
  not at open. `values: []` reads them all.
- `pictures` chooses among the members of the array's own zips, and compares sizes when a mask is read.
- Open reads one header per file (29 bytes each, in the order the files lie in the zip).
- Ids are per plane: the same id on two planes is two objects.

## Tested on

`zenodo-7973724-tracerx-nuclear-imc-segmentation`: `TRACERx_NISD.zip` (5.7 MB), five folders of the same 116
file names, every file 256x256. The raw (`images/`, all 8-bit) is uint8. The three 0/255 folders are bound with
`values: [0, 255]`. `16bit/` holds 108 8-bit and 8 16-bit id masks and is bound with `components: true`.

What was measured on all 116 planes, against the files decoded independently of this snippet:

- without `components` the array equals the stored values of every file; with it, the nonzero pixels are the
  same, every component holds one stored value, and the ids of a plane are 1..n;
- `harness describe --binding` reports `one_component_ids == ids` on every plane it lists;
- the stored values make 28,171 ids, the components 37,463 instances (at most 642 on a plane); the paper counts
  41,962 nuclei;
- in 100 files a stored value lies in several components (most: 255 values in 591 components). In the 8-bit files
  the components of one value lie close together (the nearest pair 19.5 px apart at the median, against 123 px
  for a component of another value), so the values are not ids that start again after 255 at some other place
  of the tile: nuclei near each other share a value, and where they touch they are one component;
- counted with the centre-of-mass masks (`com/` bound with `components: true`: 42,062 blobs): in the 8 16-bit
  files 4 of 3,701 instances hold more than one centre, in the 108 8-bit files 4,386 of 33,762 do, holding about
  4,800 centres more than there are instances. So about one nucleus in nine is merged with a neighbour that
  shares its stored value, and no reading of `16bit/` alone separates them.
