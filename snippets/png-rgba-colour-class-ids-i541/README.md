# png-rgba-colour-class-ids-i541

Reads colour-coded mask PNGs, 8-bit RGB or RGB with alpha files in which each class is painted in one colour,
and presents them as one `uint8` array of **class ids**: one integer `yx` plane per file, one file per z plane,
or no z axis for a single file. The id of a pixel is the position of its colour in the binding's `colours`
table.

It is `png-rgb-colour-class-ids` with one addition, and supersedes it: a file with an **alpha sample** (PNG
colour type 6, or an RGB file with a `tRNS` chunk) is read too, where every pixel is opaque. Programs that
always write four samples (matplotlib's `imsave`, image editors exporting "RGBA") leave such masks behind: the
class is in the three colour samples and the alpha is 255 throughout. An 8-bit RGB file gives the same ids with
the same `colours` as before.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name as strings;
  several URLs are concatenated in binding order, and a file named twice raises. A zip glob that matches
  nothing raises with the zip's folders and their file counts. A label array bound with a glob over one folder
  pairs plane for plane with a raw array bound over a sibling folder when the two sorted name lists pair. The
  snippet cannot check that across arrays, so the binding's `reasons` must say why the names pair.
- **Files.** PNG colour type 2 (RGB) or 6 (RGB with alpha) at bit depth 8, interlaced or not; the files of one
  array may be of both kinds, each read by its own header. Anything else raises at `open_array` (first file) or
  `read` (the others), and the error names the readers for palette and grey masks. Every file of one array must
  have the first file's height and width; one that differs raises at `read`. Files of different sizes are
  separate arrays (one `labels` entry each).
- **Alpha.** A fourth sample is never part of a colour and never an id. It is left out when it is 255 on every
  pixel of its file. **A file with a pixel that is not opaque raises** at `read`: the error gives the number of
  such pixels, their alpha range and the colours stored under them with pixel counts. No param reads them,
  because what a transparent pixel means (unannotated, erased, a soft brush edge) is not something the file
  says, and the colour stored under it is not a class. An RGB file that names a transparent colour in a `tRNS`
  chunk is treated the same way: the pixels of that colour are the ones that are not opaque, so it reads only
  when no pixel has that colour.
- **Axes.** `zyx`, or `yx` with one file. **dtype** `uint8` always. **Voxel size:** `None`; a PNG's pHYs chunk
  describes print size.
- **Values.** `uint8` ids `0 .. len(colours) - 1`. What each id means is the binding author's to state in
  `reasons`: the snippet knows colours, not class names.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. `open_array` reads
  the first file's header only (the first 33 bytes: over HTTP that is the file's first 1 MiB block for a plain
  URL or a stored member, and the member itself, staged, for a deflated one) and no pixels; `read` fetches and
  decodes the file it needs and keeps the last file's ids, so the crops of one plane decode it once. A stored
  member or a Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range)
  raises `NeedsFetch` and is staged whole with `io.fetch`, one request per member.
- **Memory.** A file is decoded whole (3 or 4 bytes per pixel) and mapped through a 2^24-entry lookup table
  (32 MB) in strips of about 4 million pixels; the ids kept are 1 byte per pixel.

## `colours`, the only param, and how it is chosen

The colour table: a list of `[r, g, b]` colours, integers 0..255, at most 256, none twice. A colour has three
samples also where the files have four. A pixel of `colours[k]` is read as id `k`. The first colour is id 0,
which the harness treats as unlabelled, so put the background (or "not annotated") colour first. The table is
given by the binding and not collected from each file, so a colour has the same id in every file and every
array bound with the same table, whichever colours one file happens to hold.

Nothing but the snippet's own errors is needed to choose it; `harness describe` is not.

1. **Bind without `colours`.** `open_array` then decodes the first file and raises with every colour it holds
   and its pixel count, the most frequent first, e.g. `[255, 255, 255] (2359397 px), [0, 178, 79] (161273 px),
   ...`. (A first file of more than 256 colours is reported as not being a mask.) The param is declared
   optional only so that this answer comes from the snippet and not from the loader; an array never opens
   without it.
2. **Order them.** Which colour is the background, and which class each other colour is, comes from the
   dataset's documentation (a legend, a README, the paper), not from the files. Say in `reasons` where the
   order and the meanings come from.
3. **Read, and append what is missing.** A pixel whose colour the table does not list raises at `read`, and the
   error lists each such colour with its pixel count (up to 16 colours; a file with more is reported as not
   being a one-colour-per-class mask, e.g. a photograph or a mask with anti-aliased edges). Nothing is mapped to
   a nearest colour or to a catch-all id. Appending keeps the ids already given. `smoke` reads one plane, so a
   table is known to be complete only once every plane has been read (`harness describe --binding ...
   --planes N` reads N planes of each label array; a crop round reads the planes it draws).

## Known limits

- 8-bit RGB and RGB with alpha only. A 16-bit mask and colour-coded JPEG or TIFF masks raise. A palette PNG's
  ids are its stored indices: bind it with `png-palette-index-glob`. A grey mask's ids are its values: bind it
  with `png-zip-grey-glob-krokicki-92` or `image-tiles-glob`.
- A file with any pixel that is not opaque is not read, and no param makes it read. A mask whose classes are in
  its transparency needs another reader.
- Exact colours only. A mask with anti-aliased or JPEG-blurred class borders has many in-between colours and
  raises; there is no tolerance and no "other" id.
- One colour per id: two colours cannot share an id, and at most 256 colours.
- The table has to be complete for every file bound, and the snippet finds a missing colour, a pixel that is
  not opaque or a file of another size only when it reads the file that holds it. A binding over files nobody
  has read can therefore fail at `read`, on that plane.
- Ids are positions in the binding's table, so two bindings with differently ordered tables give different ids
  for the same class. Keep one table per dataset.
- One file gives `yx`, also when a glob matched it; a raw reader that always gives `zyx` does not pair with
  that.
- Each file is read and decoded whole into memory. No pyramid levels.

## Example

`examples/zenodo-18135376-fast-actin-structures.yaml`: FAST (Zenodo 18135376), phalloidin images of fixed
adherent cells with a colour-coded mask of four actin structures each, in one 4.2 GB zip. Four raws
(`train_data` 267 planes, `test_data` 30, `alternate_cells/3t3` 30, `alternate_cells/llcpk1` 30; the 8-bit grey
PNGs by `png-zip-grey-glob-krokicki-92`) and their four label arrays by this snippet, all `zyx`
(N, 1600, 1600) `uint8`, ids 0..4.

Every one of the 357 masks was read while the snippet was written. Each is an 8-bit RGB with alpha PNG of
1600x1600 whose alpha is 255 on every pixel, and together they hold exactly the five colours of the binding's
table and no other (no in-between colours at class borders): white `[255, 255, 255]` on 95.20% of the
913,920,000 pixels, `[0, 178, 79]` 2.96%, `[255, 163, 0]` 1.47%, `[255, 84, 255]` 0.33%, `[48, 119, 178]`
0.04%. The first four are in every mask; `[48, 119, 178]` is absent from 19 (13 of `llcpk1`, 6 of
`train_data`). The sample mask of the record, test cell 016, reads as ids 0..4 with 2,359,397, 161,273, 16,721,
18,752 and 3,857 pixels, the counts the record gives for its colours. Every plane of the four arrays was read through the
snippet (from a copy of the 357 members in a zip on a local range server) and equals the file decoded on its
own and mapped through the table; `harness smoke` and `harness describe --binding --planes 5` read the first
plane and five planes of each array from Zenodo.

Which structure each colour is comes from the record, which read it from the colour names of the figure legend
and not from a stated RGB table; the binding's `reasons` say so.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
