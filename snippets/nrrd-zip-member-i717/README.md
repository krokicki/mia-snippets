# nrrd-zip-member-i717

One 3D NRRD volume that is a member of a zip, or a plain URL, returned as `zyx` in the values the file stores
(machine byte order). Exactly one URL per array, `<zip url>::<member>` or a file's own URL. No globs: each file
is its own array, and a binding pairs each label with its raw by `pairs_with`.

Written for `zenodo-7671626-zebrafish-embryo-nuclei-nisnet3d` (issue #717): ITK-SNAP label volumes
(`labelled_<y>_<x>.nrrd`, NRRD0004, `unsigned short`, raw encoding) that are deflated members of
`Embryo<k>.zip`, beside the TIFF crops they annotate. `slicer-seg-nrrd-glob` reads one plane per file and
`nrrd-rar5-member-krokicki-143` reads RAR archives.

## What it reads

- **The NRRD header**, parsed by the snippet: `dimension: 3`, `sizes: nx ny nz`, `type` (integers of 8 to 64
  bits, `float`, `double`), `endian`, `encoding: raw` or `gzip`, data attached after the header's blank line
  (LF or CRLF line ends).
- **Axes.** `zyx` on the stored index grid: NRRD's first axis varies fastest, so `sizes: 256 256 122` is shape
  `(122, 256, 256)`. No axis is flipped or exchanged; `space`, `space origin` and the orientation of
  `space directions` are not applied. This is the grid on which ITK-SNAP wrote the labels of a TIFF it had loaded:
  measured on the 16 pairs of `Embryo3.zip`, the labelled voxels correlate with the raw's intensity at 0.75 to
  0.79 as stored and at under 0.35 with y flipped or y and x exchanged.
- **Voxel size** from `space directions` (the length of each axis's vector) or `spacings`, only where the header
  also names nm, microns or mm for all three axes (`space units` / `units`); otherwise `None`. ITK-SNAP writes
  unit directions `(1,0,0) (0,1,0) (0,0,1)` and no unit for an uncalibrated image, which is no size.
- **Transport**, chosen per file and reported as `access`:

  | file | NRRD encoding | access | what it costs |
  |---|---|---|---|
  | stored member or plain URL | raw | `chunk` | the header at open; a read takes the rows it asks for of each plane, by range |
  | deflated member (or a server that ignores Range) | raw | `file` | the member, fetched whole at open (its compressed size, once per cache); reads seek in the staged file |
  | any | gzip | `file` | the file, fetched whole at open and inflated once at the first read, then held |
  | any, with `components: true` | raw or gzip | `file` | the file, fetched whole at open; the volume is read and its components found at the first read, then held |

  The harness checks a fetched member against the zip's CRC32. A raw file shorter than its header says is refused
  at open; a gzip stream that inflates to another length than `sizes` and `type` give is refused at the first read.

## Params

- `components` (optional, `true` or `false`; absent is `false`). With `true` the array is not the stored values
  but an instance id per **connected component of one stored nonzero value**: voxels are joined through their
  faces (6 neighbours in z, y, x; diagonal contact does not join), over the whole volume, so an object keeps one
  id through its planes. Ids are 1..n in the order of each component's first voxel (z, then y, then x), `uint32`;
  0 stays 0.

  What it is for: a label volume in which a few ids each cover many separate objects, because the annotator used
  the labels as colours that keep touching objects apart. ITK-SNAP starts with six labels, and the volumes of the
  dataset above hold exactly the ids 1..6 (fewer in a nearly empty tile) over hundreds of nuclei. In
  `Embryo3/labelled_0128_0128.nrrd` the six ids have 861 components of a median 435 voxels (25th to 75th
  percentile 325 to 567), where the labelled voxels taken as one mask have 470, the largest of 12,349 voxels:
  the ids separate nuclei that touch, and a component of one id is a nucleus.

  How to choose it: bind the label without the param and run `harness describe --binding`. A handful of ids
  with many components each on a plane (here 6 ids, a median of 29 components per id at z = 20) and objects of
  one size is this case; set `components: true` and run it again, and nearly every id is then one component per
  plane. Leave it out when each id already is one object (one component per id), and for class ids (semantic
  labels, where an id's many components are many objects of one class and the class is what the label says):
  the param would cut a class into pieces and lose which class each was.

  It reads nothing but the file: two objects painted with one id that share a voxel face come out as one
  instance, and an object painted in two ids as two. A sliver of an object, or a stray voxel of paint, is an
  instance of its own: in the volume above 33 of the 861 components are under 50 voxels (0.2 % of the labelled
  voxels), 30 of them at the volume's border, where the tile cuts a nucleus. Nothing is filtered: a reader does
  not clean.

  Refused on a `float` or `double` file. Any value other than `true` or `false` is refused.

## Errors that list the choices

- A member that is not in the zip (a misspelt name, a glob): `KeyError` with every member of the zip that ends
  in `.nrrd`, each quoted exactly, the first 200 and their count. Names must match to the character: this
  dataset has `'Embryo1/ labelled_0512_0640.nrrd'` (a space after the slash), `labeled_`, `Labelled_`, `_gt`
  suffixes, unpadded numbers (`labelled_128_640.nrrd`) and a folder `'Embryo4/Labeled Embryo4/'`.
- A member under `__MACOSX/` or named `._*` (the resource forks macOS adds to a zip beside each file, not NRRD
  data): `ValueError` with the same list, which leaves them out.
- A file that is not NRRD, or an NRRD this snippet does not read (another dimension, a non-spatial axis, another
  type or encoding, a detached data file, `byte skip` / `line skip`): `ValueError` with what the header says.
- More than one URL: `ValueError`; each file is its own array.

## What it does not tell you

- **Names.** These NRRD files carry values only: no label names (the `.itksnap` files beside them are ITK-SNAP
  workspaces that point at the image and label files; this snippet does not read them).
- **Whether a label lies on its raw.** Each array is the stored index grid. `harness smoke` compares the shapes;
  two files of equal y and x size cannot be told apart by shape, so check a preview, as above.

## Limits

- One 3D volume per file. 2D NRRD, 4D NRRD (channels, 3D Slicer segmentations with layers), `kinds` other than
  `domain`/`space`, detached headers (`.nhdr`), `byte skip`, `line skip` and the encodings `bzip2`, `ascii` and
  `hex` raise.
- A gzip volume and a `components` volume are held in memory once read. Finding the components of
  `Embryo1/ labelled_0512_0640.nrrd` (348 x 256 x 256, 4.5 % of it labelled) took 0.4 s and 350 MB, 16 bytes per
  voxel; it takes more the more of a volume is labelled. A volume too large for that is a `MemoryError`.
- A header without a unit gives no voxel size, though ITK and 3D Slicer mean millimetres by it: there is no
  param to state a unit.
- Real data read here: `unsigned short`, little-endian, raw encoding, deflated members. Stored members, plain
  URLs, gzip encoding, the other types, big-endian files and CRLF headers were tested on synthetic files.

## Tested on

`zenodo-7671626-zebrafish-embryo-nuclei-nisnet3d`: the example binds four Embryo3 tiles with their labels,
`components: true`. Beyond the binding, all 16 labels of `Embryo3.zip` and 11 of the other three zips were read
(the irregular names above among them): every one is `unsigned short`, raw, of its TIFF's shape (122, 348, 188
and 282 planes of 256 x 256 in Embryo3, 1, 2 and 4) and holds ids within 0..6. In the other zips the labelled
voxels correlate with the raw's intensity at 0.59 to 0.84 as stored, 0.3 in three tiles that hold 3 to 7
components. `Embryo4/Labeled Embryo4/labeled_0128_0128.nrrd` and `labeled_embryo4_0128_0128.nrrd` hold the same
values. A crop of the example made by `harness crop` and drawn by `harness preview` shows each outline on a
nucleus.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
