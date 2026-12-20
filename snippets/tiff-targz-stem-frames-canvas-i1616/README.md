# tiff-targz-stem-frames-canvas-i1616

Time series kept as multi-page TIFF members of **one gzip-compressed tar archive**, each member a scene of its own
height, width and number of pages, with the masks as a second member per scene (`<stem>_im.tif`,
`<stem>_mask.tif`). Written for the YeaZ training set (Zenodo 5765648): 43 phase contrast scenes of 1 to 75 pages
and 256 x 256 to 2000 x 1988 pixels in one archive, 306 one-page bright field scenes in another.

## The array

`tzyx`, the file's dtype (native byte order), `access: plane`.

- **t: the pages of a member, in page order.** A member is one series, and frame i is page i of the file: the
  order of the frames is the page index inside the TIFF, nothing is taken from names. Frame i of
  `<stem>_mask.tif` is page i of that file, so it is frame i of `<stem>_im.tif`. A one-page member is a series of
  one frame.
- **z: the members**, one scene per index, in the order of their stems (runs of digits compared as numbers, so
  `FOV9` lies before `FOV10`). z only counts scenes: neighbours along z are unrelated fields, not planes of a
  volume. The order is that of the *stems*, not of the member names, because names sorted as text order two
  endings differently (`a_im.tif` < `a_k_im.tif`, but `a_k_mask.tif` < `a_mask.tif`).
- **y, x: a canvas** of the largest height H and the largest width W among the array's members. A member of
  height h and width w is unchanged in the centre of its plane, its first pixel at row `(H - h) // 2` and column
  `(W - w) // 2`, and 0 around it (the rule of `jpeg-png-zip-sizes-glob-i565`). Nothing is resampled. An image
  and its mask have the same size, so they lie at the same place.
- **Nothing is added along t.** An array holds the members of one number of pages (`frames`); the members of
  another number are a further array of the same binding. So every frame of the array is a frame of a file, and a
  crop of several frames lies within one scene.
- `voxel_size_nm` is what the members' tags state (ImageJ's unit, or centimetres with `ResolutionUnit` 3) when
  all state the same, else None. The YeaZ files state none.

A read inflates the archive from the saved inflate state before the member (at most a few MiB, 32 MiB inside a
long member) and takes only the rows of the page that the box spans, when the page is uncompressed and stored in
one run; a compressed page is decoded whole. A box that lies beside a member is 0 and reads nothing.

## Params, and how each is chosen

No param needs `harness describe` or `harness list` (which does not read a tar.gz): the snippet's errors list
what the archive holds.

- `members`: a pattern over the full member names with exactly one `*`, which stands for the stem and also
  crosses `/`; every other character is literal. Bind without it first: the error gives the archive's files by
  folder (first and last name, count) and how their names end with the number of files of each ending
  (`'_im.tif' (43), '_mask.tif' (43)`). The pattern is folder + `/*` + ending.
- `pair`: the `members` pattern of the array this one pairs with: the mask pattern on the raw, the image pattern
  on its label. Both arrays then hold the stems that have a member of each pattern, in the same order; a member
  without its partner is left out, and open raises where the two members of a stem differ in pages, height or
  width, naming them. Without it the array holds every member that `members` matches.
- `frames`: needed where the members differ in their number of pages. The error for a missing or unknown
  `frames` lists each number of frames with how many members have it, the canvas that holds them and their first
  and last name, e.g. `frames 5: 9 members, canvas [1000, 950], ...`. One raw and one label per number, with the
  same `frames`.
- `count`: a check on the number of members (z planes) of the array, from the same list.

## Costs

Open walks the archive once, to its end, and reads the directories of every member that `members` or `pair`
matches: the whole compressed archive is fetched once per job by range reads (144 MB and 178 MB for the two YeaZ
archives) and kept in `io`'s block cache. Every array of the same archive in a job shares that pass: the raw and
the label of every number of frames open from it without another byte. Nothing is fetched whole unless the
server cannot serve ranges, and the inflated stream is never held in memory.

## Limits

- One archive per array (one url). Members of several archives are several arrays.
- Grey pages only (`YX`), all pages of a member of one height, width and dtype, all members of an array of one
  dtype; anything else raises with what the member holds.
- Pages are frames only where the file does not say otherwise: a multi-page member that tifffile reads as z
  planes or channels (ImageJ or OME metadata that says `ZYX`, `CYX`, several series) raises. Accepted are a plain
  run of pages (`IYX`), tifffile's own unnamed shape (`QYX`, the YeaZ files) and `TYX`.
- The canvas is filled where members are smaller than the largest of their array, so a random crop can hold fill.
  The fill is 0 in the raw and in the label alike.
- Members that match neither pattern (the bright field archive's `Thumbs.db`) are never opened. A name that
  matches both patterns, or a member name that occurs twice in the archive, raises.
- A label array must be stored as integers; no value is converted.

## Tested on

`zenodo-5765648-yeaz-yeast-segmentation`: ten raws and ten labels, one pair per number of frames. Phase contrast:
43 scenes with 401 frames, of 1 (22 scenes), 2 (2), 4, 5 (9), 18, 30 (5), 41, 42 and 75 frames; bright field:
306 scenes of one frame. Every frame of every phase contrast member, images and masks, was compared with the
file as tifffile decodes it. The masks are as the archive holds them: `a_reexport3_crop_2_mask.tif` is 0 in both
of its frames, a scene without annotation.

It does not supersede `tiff-targz-members` (one member, with channels and z) or
`tiff-targz-page-glob-krokicki-128` (one page of each member, e.g. an OME channel): it reads neither of their
cases, and they do not read this one.
