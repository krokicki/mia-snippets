# arivis-objects-masks-tiff-plane-files-i890

A label only. Draws the **manually drawn segments of an arivis Vision4D objects file** (`<name>.objects`) as a
class label on the grid of the **single-page TIFF files, one per plane, that the arivis document was imported
from**: `zyx`, uint8, 0 background and under each named object's segments the 1-based position of its name in
`objects`.

Written for BioStudies S-BIAD2844 (brain and ventricle volume of cleared mouse brains). Each brain is a zip:

```
Hydro 3.zip
  Hydro 3/max/planes/zproj_max_c0{0,1}_z00NN.tif   64 planes x 2 channels, 2541 x 2143 uint16, one page each
  Hydro 3/Arivis file/P8hydro3.objects             770 KB   the annotation (read here)
  Hydro 3/Arivis file/P8hydro3.sis, .metadata, .cache, -features.xlsx        not read
```

The planes are read as raw by `tiff-zip-channel-files-krokicki-104` (`zcyx`). There are no mask images: the
ventricles (and, for some adult brains, the brain outline) exist only in the objects files.

## The objects file

An SQLite 3 database (`__arivis__`: Version 2.3, arivis Vision4D 4.1.2). Three of its tables are read:

```
Objects(Id, Name, Bounds_X1..Bounds_T2, Color, Scope_Id, Type_Id, IsDeleted)
Geometries(Id, Bounds_X1, Bounds_X2, Bounds_Y1, Bounds_Y2, Bounds_Z1, Bounds_Z2, Data BLOB, Object_Id, Type_Id)
Parent2Children(Parent_Id, Child_Id)
```

- **Objects.** `Type_Id` 30 is a *segment* (`Drawn segment #001`: what the annotator drew on one plane), 60 a
  *group* the annotator named (`Latright`, `Latleft`, `3rd`, `4th`, `Brain`) and 20 a *region* (`Region #001`).
  These are the words of Vision4D's own feature table (`-features.xlsx`, column Type). `Parent2Children` puts
  each segment in its group. Objects with `IsDeleted` other than 0 are not drawn and not offered.
- **Geometries.** One row per segment, all of `Type_Id` 7 and on one plane (`Bounds_Z1 = Bounds_Z2`). `Data` is
  little-endian int32: `1, X1, X2, Y1, Y2` (the row's bounds again), then for each row `y = Y1 .. Y2` a count `n`
  and `n` pairs `(first x, last x)`, both inclusive. So a drawn outline is stored **filled**, as runs of pixels,
  and nothing has to be closed or filled here. A region has no geometry row (its feature table gives it the
  pixel count of its bounding box); it is not drawn.
- **Names, not tags.** The `Tags` table repeats the group names with typing errors (`Latrightt`, `4thh`, none
  at all on some groups), so objects are chosen by `Objects.Name`.

What this rests on, measured on 20 objects files of the dataset (12 ventricle files from P8 and adult brains, 8
brain-outline files): every geometry is `Type_Id` 7 on one plane and starts with `1` and its bounds, its rows
fill `Data` exactly, and **the number of pixels decoded for each segment equals Vision4D's own
`VoxelCount, Volume` in the `-features.xlsx` beside it, for every one of the 2,237 segments**. Another geometry
type, a geometry over several planes, a blob that does not parse this way or an object at a time point other than
0 raises and says what it found.

## The grid

The objects file states no image size, so the grid is the picture array's: `images` are that array's urls and
`key` its key, copied from its binding (`tiff-zip-channel-files-krokicki-104`). The planes are the distinct
`(?P<z>...)` keys in order, digits compared as numbers (that array's z axis), and the height and width are read
from the TIFF tags of the first plane's file (one small range read; a deflated member is staged whole).

- **z** is `Bounds_Z1`, counted from 0: the position of the plane in that order. Vision4D shows planes from 1:
  the feature table gives `First, Plane` 7 for the segment whose `Bounds_Z1` (and `Z1, Bounding Box (Pixel)`)
  is 6. Across the 20 files the planes used run from 0 to one less than the document's plane count (63 of 64,
  62 of 63), never further.
- **y, x** are pixel rows and columns from 0 (`X1, Bounding Box (Pixel)` equals `Bounds_X1`; bounds are
  inclusive, `SizeX = X2 - X1 + 1`). An outline drawn past the picture's edge is cut at the edge (the brain
  outlines reach y = -11); a segment wholly outside the pictures, or on a plane they do not have, raises, because
  the pictures are then not the ones the document was made of.
- For Hydro 3 the document's own header (in `P8hydro3.metadata`, not read by the snippet) says 64 planes of
  2143 x 2541 pixels, 2 channels, 16 bit, "Import from file": the 128 TIFFs. Overlaid on channel 1, the mask of
  plane 44 follows the dark lumen of the ventricles on TIFF plane 44, and the mask of plane 19 (what a reversed
  order would put there) does not.

The header that states the document's size is missing from some `.metadata` files of the dataset and named
otherwise in others, which is why the grid is not taken from there. **The snippet cannot check that the pictures
are the document's** beyond the two refusals above: give it the planes the document was imported from, all of them.

## Params

| param | how it is chosen |
|---|---|
| `objects` | The names to draw, in the order of their ids. Leave it out once: the error lists the file's objects that lie in no other, each with its kind, its number of segments and their planes, e.g. `'Latright' (group, 46 segments on planes 6..51)`. A group stands for every segment under it (groups inside groups included); a single segment can be named too. An entry that is a list (`[[Latright, Latleft]]`) draws its names as one id. Where two entries cover a pixel the later one is kept. Give the same list for every file of a dataset, so that an id means one structure throughout. |
| `absent` | The names of `objects` that this file lacks; they keep their ids and mark nothing. A name the file lacks raises unless it is listed here, and a name listed here that the file holds raises, so a misspelt name is never silently empty. |
| `images` | The urls of the paired picture array, copied from its binding. |
| `key` | The key of the paired picture array, copied; it needs a `(?P<z>...)` group. Without it the error lists how the files are called. |

None of these needs `harness describe`: every choice is listed by the snippet's own errors.

## Reading

`open_array` stages the objects file whole (0.15 to 1.9 MB among the 21 looked at; an SQLite file cannot be queried by
range), decodes the segments of the named objects, lists the zip for `images` and reads one plane's TIFF tags.
`read` paints the runs under the region it is asked for and fetches nothing; `access` is `plane`.
`voxel_size_nm` is None: the file gives no pixel size (the document's header says 1 x 1 x 1, uncalibrated).

## Limits

- Segments only (`Geometries.Type_Id` 7, one plane each). Regions, meshes, tracks and traces are not drawn.
- One time point; no channel: a segment belongs to the plane, not to a channel.
- Ids are the positions in `objects` (at most 255), not arivis object Ids; segments of one name are one class,
  not instances.
- A structure the annotator did not draw is background: the label says where an object was drawn, not that
  nothing else is there.
