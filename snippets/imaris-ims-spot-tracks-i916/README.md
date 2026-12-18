# imaris-ims-spot-tracks-i916

A label only. Reads the spots of one Imaris **Spots object** at one time point as a `zyx` points label on the grid
of the image of the same Imaris file (`.ims`, or `.h5` as Zenodo 14551288 names its movies: the HDF5 layout Imaris
has written since version 5.5), from a plain URL (https, public `s3://`) or a zip member (`<zip url>::<member>`).
Exactly one URL per array. A marked voxel holds one value per track, the same at every time point of the track;
every other voxel is 0.

Written for `zenodo-14551288-leukocyte-death-intravital-2p`: 34 two-photon movies in which the annotators tracked
dying cells by hand in Imaris. The tracks are in each movie as Spots objects of the Surpass scene, which no snippet
read: `imaris-ims-channel-krokicki-169` reads the image channels (it is the raw of the binding here),
`imaris-ims-scene-polygons-krokicki-146` draws Measurement Points and `imaris-ims-cell-objects-krokicki-335` reads
Cells objects, and this file has neither.

## What it reads

`Neu18.h5` (158 MB, the smallest movie; 3 channels, 40 time points):

```
DataSet/ResolutionLevel 0/TimePoint 0..39/
  Channel 0..2/                     ImageSizeZ/Y/X = 8, 300, 361; Data uint16 stored (8, 384, 384)     the image
DataSetInfo/Image                   X, Y, Z = 361, 300, 8; ExtMin0..2 = 0, 0, 0; ExtMax0..2 = 772.54, 642, 24; Unit um
Scene8/Content/
  Points0/                          Name = "apo ch1", Unit = um                          a Spots object
    Spot                            table: ID, PositionX, PositionY, PositionZ, Radius    one row per spot
    SpotTimeOffset                  table: ID, IndexBegin, IndexEnd     ID = time index; its rows of Spot
    MainTrackTable                  table: TrackName "Track0", TrackObjectName "TrackObject0", ...
    Track0                          table: ID, IndexTrackObjectBegin, IndexTrackObjectEnd, ...   one row per track
    TrackObject0                    table: ID_Object                    the spot IDs of the tracks, track after track
    TrackEdge0, TrackSegment0, StatisticsValue, Time, ...                                  not read
  Points1 .. Points5/               "running ch1", "arrested ch1", "deformed ch1", "background ch1", "blebs ch1"
  Surfaces0/                        "apo ch1": triangle meshes (Vertex, Triangle, Surface)   listed, not read
Scene/Content/Points0..5            the same spots as Imaris wrote them before version 8      not read
```

How the tables make the label, each step checked on this file:

1. **Time.** `SpotTimeOffset` has one row per time point that has spots: `ID` is the time index, and the rows
   `IndexBegin .. IndexEnd - 1` of `Spot` are that time point's spots. The time index is the T of the image's
   `TimePoint T` group, counted from 0 (the `Time` column of Imaris's CSV export is T + 1).
2. **Voxel.** A spot lies in voxel `floor((position - ExtMin) / voxel size)`, voxel size = `(ExtMax - ExtMin) /
   (X, Y, Z)` of `DataSetInfo/Image` (2.14, 2.14 and 3 um here): x the column, y the row, z the plane. Positions are
   in the image's `Unit`; an object that states another unit is refused.
3. **Value.** With tracks: `Track0.ID` is the TrackID Imaris shows and exports; Imaris counts tracks from
   1000000000, and in the 7 tracks of this file's Spots objects a TrackID is 1000000000 + the ID of the track's
   first spot. The
   rows `IndexTrackObjectBegin .. IndexTrackObjectEnd - 1` of `TrackObject0` are the IDs of the track's spots. A
   spot's voxel holds **`1 + (TrackID - 1000000000)`**: TrackID 1000000000 is 1, TrackID 1000000012 is 13. A spot
   that is in no track (an object whose spots were never joined has no `MainTrackTable` at all: `Points2`) holds
   **`1 + its spot ID`**. An object in which a spot of no track would get the value of a track is refused, and so
   is a TrackID below 1000000000 or a spot named by two tracks.

The check. The dataset also publishes each object as Imaris's statistics export,
`Annotations_CSV.zip::Annotations_CSV/Cell deaths/Neu18_ch1/`. Its `Position.csv` is `Points0` row for row: the
same 19 positions, `Time` = time index + 1, `TrackID` 1000000000 (12 spots) and 1000000012 (7 spots), `ID` = the
spot ID. Its `Intensity Center Ch=1/2/3 Img=1.csv` give, for every spot, the image's value at the spot's centre in
each channel as Imaris computed it. Read through steps 1 and 2, the file's `Channel 0/1/2` hold exactly those
values at all 19 spots in all 3 channels (57 of 57; e.g. spot 0 at time point 0, voxel z 4, y 225, x 70: 10939,
1980, 3360). With the voxel rounded to the nearest instead of floored 2 of 19 agree, with the CSV's `Time` taken as
the time point 0 of 19, with y mirrored 0 of 19.

On the crops: `harness crop --n 4` of the example binding placed one crop on an annotation, plane z 0 of time point
26, where the label's one voxel (value 13, y 98, x 164) is on the brightest cell of the crop (the raw there is at
the top of the crop's stretch, 63535 of 65535, and the crop's mean is 1389). The other three crops were placed at
random and hold no spot: an object marks one voxel per cell and time point, on one of the 8 planes.

- **Output.** `uint16`, or `uint32` when the object's largest value passes 65535; the dtype is the object's, the
  same for every time point. One voxel per spot: these are points, the centres the annotators set. Where two spots
  of a time point share a voxel, the lower value keeps it. A spot whose position is outside the image (below
  `ExtMin`, or at or above `ExtMax`) has no voxel and marks nothing.
- **Grid.** `shape` is `Z, Y, X` of `DataSetInfo/Image`; `ImageSizeZ/Y/X` of the first channel of the time point
  must agree with it when stated (a file that states two sizes is refused), so the label has the shape
  `imaris-ims-channel-krokicki-169` gives the raw, and the same `voxel_size_nm`: `(ExtMax - ExtMin) / size` by
  `Unit` (`nm`, `um`, `mm`, `cm`, `m`), rounded to 9 significant digits, `None` for another unit.
- **Access.** `plane`: the tables are read at open and a read costs no bytes, so the harness may search a plane for
  its spots. Opening `Points0` of `Neu18.h5` from an empty cache fetched 11,334,835 bytes (11 blocks of 1 MiB:
  the file's metadata lies in several places of it); the scene's tables are a few kB. A deflated zip member is
  fetched whole. The file is closed again before `open_array` returns.

## Params

Neither needs `harness describe`: bind the file with no params and `harness smoke` reports the list.

- `spots` (int): the K of `Scene8/Content/Points<K>`. Default: the file's only Spots object. Missing or naming none,
  the error lists every object with its name, its spots and tracks, and the time points that have spots. For
  `Neu18.h5`:

  ```
  params.spots must be the number K of a Spots object of the file (Scene8/Content/Points<K>), got None;
  https://zenodo.org/records/14551288/files/Neu18.h5 offers Spots objects (`spots`: the K of
  Scene8/Content/Points<K>; each with its name, its spots and tracks and the time points that have spots):
  0 'apo ch1' (19 spots in 2 tracks, at time points 0..11, 26..32); 1 'running ch1' (7 spots in 1 track, at time
  points 2..8); 2 'arrested ch1' (4 spots in no track, at time points 8, 14, 18, 26); 3 'deformed ch1' (17 spots in
  2 tracks, at time points 6..13, 17..25); 4 'background ch1' (6 spots in 1 track, at time points 34..39);
  5 'blebs ch1' (10 spots in 1 track, at time points 24..33). Surfaces objects (triangle meshes, which this snippet
  does not read): Surfaces0 'apo ch1' (19 surfaces, at time points 0..11, 26..32). And the image has time points
  0..39 (`timepoint`: the T of 'TimePoint T') and is [8, 300, 361] voxels (z, y, x) from [0.0, 0.0, 0.0] to
  [772.54, 642.0, 24.0] um (x, y, z)
  ```

  How to choose. The name is the one the annotators gave the object in Imaris's scene tree, and it is all the file
  says about what the object is: here `<class> ch<k>`. The death events of this dataset are the object `apo ch<k>`:
  it is the one the dataset exports as `Cell deaths/<movie>_ch<k>` (see the check above), and its two tracks
  (frames 1..12 and 27..33, counted from 1) are the two death events `Phase annotation.csv` lists for Neu18
  (disruption at frames 1..12 and 28..33). The other objects are further cells the annotators marked, named by
  what the cell does. Each object is its own array; a binding that wants several classes binds several labels.
- `timepoint` (int): the T of the image's `TimePoint T` and of the spots' time index. Default: the image's only
  time point; a movie needs it. Pair the label with the raw of the same T. A T the image does not have, or one at
  which the object has no spot inside the image, is refused with the list above, which gives per object the time
  points that have spots: a label is bound at those, the other time points of a movie have nothing of the object
  to mark.

## `<movie>_ch<k>` and `Channel C`

The folders of `Annotations_CSV.zip` are named `<movie>_ch<k>` and the objects `<class> ch<k>`, k from 1 to 4 over
the dataset: k counts channels from 1, as Imaris does everywhere it shows a channel, and **`ch<k>` is `Channel
<k - 1>` of the file**. Measured on `Neu18.h5`: the export's `Ch=1`, `Ch=2`, `Ch=3` columns are the values of
`Channel 0`, `Channel 1`, `Channel 2` (57 of 57 above), and the 19 spots of `apo ch1` lie on the bright cells of
`Channel 0`: 5708 to 15656 there, 9 to 25 times the channel's mean at time point 0 (626), where the same voxels
hold 1385 to 3175 in `Channel 1` and 2620 to 4131 in `Channel 2`, 1.2 to 2.7 and 1.1 to 1.8 times those channels'
means (1173, 2336). So the raw to pair with `apo ch1` is `channel: 0`. Only k = 1 could be measured here: Neu18 has
no other folder. The file does not name its channels (`DataSetInfo/Channel C` has Name '(name not specified)'), and
the object's `CreationParameters` say `mSourceChannelIndex="0"` for every object, whatever its name.

## Limits

- **One time point per array.** An `Array` has axes from `czyx` (SPEC §2), so a movie is one array per time point
  and a label is bound at each time point that has spots; a list or range of time points could only be one array by
  calling time z or c. One smoke error per movie gives every (object, time point) there is to bind.
- Points, not extents: `Radius` (10.56 um on 11 of the 12 spots of the first track of `apo ch1`, 7.93 on the
  second track: the size the annotator gave the sphere, not a measured cell) is not drawn.
- Surfaces objects are listed and not read. `Surfaces0 'apo ch1'` holds a triangle mesh of the same cells at the
  same 19 time points; filling meshes is another snippet's work.
- Track edges, branches and the statistics tables are not read: a track is the set of its spots, one value.
- `Scene8` only, the scene Imaris has written since version 8. A file with `Scene/Content` alone (`CoordsXYZR`,
  `Time`, `Edges`: no TrackIDs) is refused, and the error says so.
- Full resolution only: the grid is `ResolutionLevel 0`.
- The error's list reads the tables of every Spots object (the first 40); opening a named object reads its own.
- Tested on one movie. The other 33 are expected to be laid out alike (the same deposit, exported by the same
  Imaris), but their objects, names and time points are their own: bind each from its own list.
