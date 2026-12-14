# png-targz-panels-glob-krokicki-459

Reads grey PNG montages out of a gzip-compressed tar archive (`.tar.gz`) and presents the panels of each as
channels. A montage is one picture that holds several equally wide panels side by side along x: the channels of
one field of view, flattened into one grey image. The members are chosen by a glob over their names; each is
one z plane, and its panels are the `c` axis:

```
zcyx   (images, panels, height, width / panels)   uint8 or uint16
```

Panel k of an image is its columns `k * width / panels` to `(k + 1) * width / panels - 1`, and it is index k of
`c`. So plane (z, c) is one channel of one image, x runs inside one panel, and no crop straddles the seam
between two channels. Nothing is resampled, reordered or normalised: the values are the file's.

Why it exists: every member `CHAMMI/HPA/crops/*.png` of `zenodo-10694058-chammi-channel-adaptive-benchmark` is
an 8-bit grey PNG of 512 rows by 2048 columns, four 512x512 channels side by side. `image-targz-glob` reads the
same members as stored, `zyx` (N, 512, 2048), so a crop can lie across two stains; the snippets that split
panels (`png-zip-stitched-panel-krokicki-378`) read zips and RGB files and present one panel per array.

- **URL.** Exactly one per array: the archive's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Files.** PNG colour type 0 (grey) at bit depth 8 or 16, all of one height, width and bit depth. Anything
  else raises at `open_array`, naming the member and what it is: the headers of all matched members are read
  during the pass over the archive, before any pixel. A member that then decodes to something else than its
  header said (a grey PNG with a transparent colour decodes with an alpha sample) raises at `read`.
- **Axes.** Always `zcyx`, also for one member (a stack of one plane) and for `panels: 1` (one channel).
- **Plane order.** The matched members sorted by full name, whatever order the archive stores them in. A name
  that the archive holds twice raises.
- **Access.** `plane`. A PNG is one deflate stream, so any region of any panel costs inflating and decoding its
  member whole; `read` then returns the region asked for. The last member decoded is kept, so the panels and
  patches of one image cost one decoding.
- **dtype.** The file's (`uint8` or `uint16`). **Voxel size:** `None`; a PNG's `pHYs` is a print size.

## Reaching the members

A tar.gz has no index and cannot be read by range. `open_array` opens the archive with `io.open` and inflates
the gzip stream from its first byte, once: that costs every compressed byte up to the last member wanted, and
nothing behind it. The pass asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time, so the bytes are rounded
up to the end of the read the last member's header fell in. The archive is never fetched whole, unless the
server has no Range or Content-Length (`NeedsFetch`), where `io.fetch` stages it.

The pass keeps no pixels. For each matched member it keeps what its PNG header says and a copy of the
inflater's state at the 1 MiB step of the archive the member starts in (about 39 kB per copy, shared by the
members of one step). `read` re-enters the gzip stream there, so a plane costs its own member and at most 1 MiB
of compressed bytes before it, served from `io`'s block cache: no network after the pass, except for the tail of
the last member.

## Params and how they are chosen

Nothing here needs `harness describe`: what the archive and its files offer is in the snippet's own errors.
`members` and `panels` are both needed; they are declared optional in `snippet.yaml` only so that an array
bound without one gets the error below and not the loader's refusal.

- **`members`**: a glob over the full member names in the tar (`fnmatch` syntax, case-sensitive: `*`, `?`,
  `[...]`; `*` also crosses `/`), e.g. `CHAMMI/HPA/crops/*.png`. A name without glob characters is one member,
  and the pass stops at it. Only regular files match. Bound without it, `open_array` inflates the archive's first
  16 MiB (which fetches up to 20 MiB: `io` is asked for 1, 2, 4, 4, ... MiB at a time) and raises with the
  folders found there, in archive order, as on the example's archive:

  ```
  params.members is required: a glob over the member names of the images, such as '<folder>/*.png';
  https://zenodo.org/records/10694058/files/CHAMMI.tar.gz: the first 16777216 compressed bytes of the archive
  (the pass stopped there) have CHAMMI/ (1 file, the first combined_metadata.csv), CHAMMI/HPA/ (1 file, the
  first enriched_meta.csv), CHAMMI/HPA/crops/ (46 files, the first 30693_323_E2_3_7.png)
  ```

  A glob that matches nothing, or fewer members than `count`, raises with every folder of the archive, which
  costs reading the archive to its end. Where the job's byte cap ends the pass first, the `BudgetExceeded`
  says how many matches and what folders the bytes spent have shown.
- **`panels`**: the number of equally wide panels in an image. It comes from the dataset's description of its
  files: a channel count or a channel width (the example's `combined_metadata.csv` has `num_channels` 4 and
  `channel_width` 512). Bound without it, `open_array` stops at the first match (whatever `count` says) and
  raises with what that file offers; a width that does not divide by `panels` raises with the same:

  ```
  params.panels is required: the number of equally wide panels each image holds side by side along x. What the
  first image that params.members matches offers: CHAMMI/HPA/crops/30693_323_E2_3_7.png is 512 rows by 2048
  columns (height x width), 8 bit grey; its width divides evenly into 1, 2, 4, 8, 16, 32, 64 panels, and panels
  as wide as they are high would be 4 (panels: 4). Which number it is, and what each panel shows, comes from the
  dataset's description of its files
  ```

  The snippet cannot tell from the pixels how many panels there are or what each shows; the binding's `reasons`
  name the channels in `c` order and where that order comes from.
- **`count`** (optional): how many members the glob is to match. The pass stops at the `count`-th match in
  archive order; fewer matches raise. Without it the archive is inflated to its end, which for a multi-GB
  archive is all of its bytes. Matches further in than the `count`-th are not part of the array: give a folder's
  full number of files (tar stores a folder's files together), or a smaller number to take the first files of a
  folder that is too large or lies too deep for one job, and say which in the binding's `reasons`. The
  `count` members are the first in archive order, which need not be the first by name; they are then sorted
  by name.

Images of differing size cannot be one array: the error gives each size with its number of images and one
member's name, so the glob can be narrowed to one size.

## Known limits

- Bytes and time: the pass costs the archive's compressed bytes up to the last member wanted, on every job (the
  block cache is per job). Members deep in a multi-GB archive can pass the job's byte cap (`BudgetExceeded`) or
  its time; bind members near the archive's start, with `count`.
- A glob that matches nothing is only found out at the archive's end. For a large archive, bind without
  `members` first: the folder listing fetches at most 20 MiB (19,922,944 bytes on the example).
- The folder listing without `members` covers the archive's first 16 MiB only, so folders further in are not
  named there, and the number of files it gives for the last folder is of the files seen so far.
- Each array passes over the archive itself. Two arrays on one archive share the bytes through `io`'s cache but
  each inflates the stream again.
- Grey PNGs of 8 or 16 bit only. RGB, palette, alpha and 1/2/4-bit PNGs raise; JPEG and TIFF members are not
  read (the example's `*.ome.tiff` members are not).
- Panels are equal shares of the width, side by side along x. Panels stacked along y, panels of differing
  width, gaps or borders between panels are not handled.
- Every panel is a channel: there is no param to pick or drop one. Channels have no names in the array; the
  binding's `reasons` carry them.
- Each member is read whole into memory, so this is for tiles, not for large images.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` raises or fails to inflate. One archive
  per array. Trailing bytes behind the last gzip stream that are not another gzip stream raise.

## Example

`examples/zenodo-10694058-chammi-channel-adaptive-benchmark.yaml`: CHAMMI, single-cell fluorescence crops from
three sources in one 28 GB `CHAMMI.tar.gz` on Zenodo. The binding reads the first 100 members of
`CHAMMI/HPA/crops/*.png` (Human Protein Atlas crops, 512x2048 `uint8`, four channels side by side: microtubules,
target protein, DAPI, ER) as `zcyx` (100, 4, 512, 512). Smoke fetched 32,505,856 bytes, the first 31 MiB of the
archive, in 4 to 14 minutes (Zenodo's rate for this file; the pass itself takes seconds). `count` 100 is a part
of the 66,936-file folder: the whole folder is about 20 GB, which no job inflates. The Allen `*.ome.tiff` and
Cell Painting `*.png` members lie behind it and are not bound. Checked on the data: each of the 100 planes' four
panels equals the columns k * 512 to k * 512 + 511 of the same member as `image-targz-glob` reads it, and the
panels look like the record's channel order (filaments in panel 0, one compact nucleus in panel 2). The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
