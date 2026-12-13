# mrc-level-mask-krokicki-276

Reads one or more **MRC density maps** of one grid and returns the voxels **at or above a contour level** as a
`zyx` mask; without a level it returns one map as stored, which is how the tomogram under the masks is bound as
their raw. The maps are named by url, or as **files of an EMPIAR entry whose page is the url**. Written for
EMPIAR-11709, a cryo-electron tomogram of a neutrophil whose segmentation is deposited as eleven float32 maps on
the tomogram's grid, one per structure,

```
Segmentation/Neutro_tomo087/
  tomo_087_dose-filt_deconv.mrc   the tomogram, 1024 x 1440 x 450 float32 (the raw: this snippet, no levels)
  087_NE_erased.mrc  087_NPC_erased.mrc  087_ribo.mrc  053_IF1.mrc  053_IF2.mrc  087_glycogen.mrc
  087_vesicles_flt.mrc  087_granuale_flt.mrc  ER1_flt.mrc  ER2_flt.mrc  chromatin_flt2.mrc     the maps, same grid
  3drender.cxs                    the ChimeraX session that draws each map as a surface
```

Such a map is not a mask: `087_ribo` runs from 0 to 1.01, `ER1_flt` from -245 to 972, and most voxels of
`087_NE_erased` hold noise around 1e-16. The structure is what the depositors drew: the surface of the map at one
level. This snippet returns the voxels that surface encloses.

## Urls

Either of two forms.

- **The maps themselves**: one or more MRC files, plain URLs or zip members; no globs. No `files`.
- **The page of an EMPIAR entry**, `https://www.ebi.ac.uk/empiar/EMPIAR-<number>/`, as the only url, with the maps
  in `files`. This is what a record of an EMPIAR dataset gives as its `download_url`, and a binding's urls are on
  the record's hosts; the page's host serves no file (the same path under `www.ebi.ac.uk` answers 404). The page
  is a shell that a script fills, and one element of it states where the files are:

  ```
  <div id="root-empiar-entry" empiar-id="EMPIAR-11709"
       public-archive-ftp-url="https://ftp.ebi.ac.uk/empiar/world_availability" ...>
  ```

  The entry's directory is `<public-archive-ftp-url>/<number>/`, and a path of `files` is followed down from it
  through the archive's directory indexes (`io.list`), one index per directory and process, so a path that is not
  there is refused with the names of the directory where it stops. Nothing of the address is written into the
  snippet: a page without the element is not an entry's page, and one without either attribute is refused. The
  page answers no Range, so its 32 kB are staged whole. **The job needs both hosts**, the page's and the
  archive's (`www.ebi.ac.uk`, `ftp.ebi.ac.uk`); an archive host that is not granted is `io`'s `HostNotAllowed`,
  which names it.

Either way the maps have one `nx, ny, nz`. Modes 1, 2, 6 and 12 (int16, float32, uint16, float16), either byte
order, an extended header skipped, axis order 1 2 3: what `mrc-http-3` reads, without mode 0. `open_array` reads
each map's 1024-byte header and no voxel. A server without Range or a deflated zip member has the file staged
whole.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)`, the shape `mrc-http-3` gives the same file.
- **Values with `levels`** (a label), `uint8`: 0 where no map reaches its level; `k` where map `k` (1-based, in
  the order of the urls or of `files`) has `value >= levels[k-1]`. A voxel that several maps claim takes the
  first. NaN is background. One map gives a 0/1 mask. Several maps are for one structure stored in several files:
  bound as `binary` the harness writes their union, bound as `semantic` the ids say which file.
- **Values without `levels`** (a raw): the one map as stored, in its own dtype and native byte order, the values
  `mrc-http-3` returns for the file. Several maps without `levels` are refused.
- **Access** `chunk`: `read` fetches, per map and section, one range holding the rows it is asked for (every
  column of them), compares and returns. A 256 x 256 box of a 1024-column float32 map is 1 MiB a map. Nothing is
  kept between reads.
- **Voxel size**: the first map's header (cell / m, Å to nm), as `mrc-http-3` reports it; `None` when the cell is
  0. The tested maps state cell = n, i.e. 1 Å, the value of a header nobody set.

## Params, and how each is chosen

Neither needs `harness describe`.

`files` (with an entry's page, and only then): the maps as their paths within the entry's directory,
`data/<folder>/<name>.mrc`, without a leading slash and written as the directory indexes name them. They are the
record's `layout.tree` or `path_pattern`; or ask the snippet: a page bound without `files` (or with `files: []`)
is refused with the names in the entry's directory, a path that is not there with the names of the directory
where it stops, and `harness list <directory url>/` shows any directory the same way.

`levels` (for a label): one finite number per map, in the maps' order. Absent, the one map is returned as stored.

**The MRC does not state a level, and a level is not to be guessed from the histogram**: on the tested maps half
the level or twice the level still gives a plausible mask of another size (table below). Take it from what the
depositor drew or wrote:

- a **ChimeraX session** (`.cxs`) beside the maps. The file is an LZ4 frame; inflated it starts
  `# ChimeraX Session version 3` and continues as a msgpack stream of object states. Each map has a state with
  `model state.name` = the file name and, after it, a state named `surface` whose `level` is the contour level
  (extension type 12 wraps numpy values and tuples). The session is read outside the harness: neither `lz4` nor
  `msgpack` is on the allowlist, and a level is copied into the binding with its source in `reasons`;
- a level given in the paper's methods or the deposit's notes.

What the files themselves offer comes from the snippet: a `levels` of the wrong length (`levels: []`) is refused
with every map's shape, dtype and header minimum, maximum and mean, so the match sees the range a level must lie
in. A level outside the range a map's header states (`min < level <= max`) is refused the same way: it would
label no voxel or every voxel, which is what two levels in the wrong order do when the maps differ in scale.

## Refused, at open

- `levels` that is not a list of one finite number per map; a level outside a map's stated range; several maps
  without `levels`. Each lists the maps.
- An entry's page without `files`, or with `files` that is not a list of relative paths (the error lists the
  entry's directory); a path that is not in the entry (it lists the directory where the path stops); `files`
  with urls that are not one entry's page; a page that lacks `empiar-id` or `public-archive-ftp-url`.
- Maps of different grids (the error lists each grid); no map, or more than 255.
- A file that is not an MRC of mode 1, 2, 6 or 12 with axis order 1 2 3, or is shorter than its header says.
  Mode 0 is refused by name: its bytes are signed or unsigned by the writer (`mrc-http-3`'s `mode0`), which a
  level cannot be compared across.

## Binding it

One label per structure, `pairs_with` the tomogram's raw, `segmentation_type: binary`. Two files of one structure
are one label with two maps: two labels with one `label_key` are refused by the binding. `reasons` names the
source of every level. The raw is the tomogram through `mrc-http-3` where the record's hosts serve the file, and
through this snippet (the page, `files` with the one path, no `levels`) where the record gives only the entry's
page, as EMPIAR-11709's does.

## Known limits

- **The level is the depositor's display choice**, not a measured boundary, and the mask moves with it. A
  filtered-density map cut at a level is also not smooth: `chromatin_flt2` at its level is 45,933 pixels in 1,753
  pieces on section 225, the dense grains of the chromatin, not an outline of the nucleus. `087_granuale_flt`
  fills its granules with grains the same way.
- The header's minimum and maximum are trusted for the range check when the header gives them (max > min); a
  writer that left stale values there makes a good level refused, and there is no param to pass it.
- Structures are separate labels and may overlap: on section 225, 161 pixels are both nuclear envelope and pore
  complex. Within one label the first map wins.
- No instances: touching objects of a map are one foreground. No smoothing, no size filter, no hole filling.
- `read` takes whole rows, so a narrow box of a very wide map fetches more than it returns.
- Only MRC, axis order 1 2 3, no mode 0 (for the raw as well: a mode 0 tomogram is `mrc-http-3`'s). A level per
  map for the whole volume.
- An entry's page: the files are looked for in the archive of released entries that the page states
  (`public-archive-ftp-url`), not in the obsolete one, and only through directory indexes as Apache writes them
  (what `io.list` reads). A name is compared as the index writes it, so a name with a space is given
  percent-encoded. `harness fetch` of such a binding stages the page alone: the maps are read by range from the
  archive, and a job without the archive's host cannot read them.
- Absent `levels` is a raw, so a label bound without them is returned as float densities; `smoke` then warns
  about nothing but the dtype. The param's doc and this page say that a label states its levels.
- A crop of a page binding names the page as its source (`crop.json`: the page's url and size; the page has no
  ETag), not the files it was cut from: the path is in the binding's `files`, and a file replaced in the archive
  does not show in the crop's validators.
- Not a reader of the deposit's STAR tables (`fiber_coord/*.star`, `ribo_coord/run_data.star`); see below for
  what was measured about them.

## Tested on

`examples/empiar-11709-neutrophil-nuclear-concave-tomogram.yaml`: the tomogram and nine labels from the eleven
maps (`053_IF1` + `053_IF2` as filament, `ER1_flt` + `ER2_flt` as endoplasmic reticulum). Every array's url is the
entry's page, `https://www.ebi.ac.uk/empiar/EMPIAR-11709/`, the record's `download_url` and its only host; the
files are under `https://ftp.ebi.ac.uk/empiar/world_availability/11709/`, which the snippet finds from the page.
A first binding gave the files' own urls and the test crops refused it: `host 'ftp.ebi.ac.uk' is not one of the
record's hosts ['www.ebi.ac.uk']`.

**Levels.** `3drender.cxs` (21,770 B, 208,326 B inflated, written by ChimeraX 1.4 on Windows) holds 13 volumes:
the eleven maps, each displayed with one surface; the tomogram, hidden and set to the single section 340; and
`chromatin_flt.mrc`, hidden and not in the deposit. `087_granuale_flt` is drawn at step 4, every other map at
step 1. The surface levels, and what they give on section 225 (1440 x 1024, fetched by range; the lamella does not
reach section 340, where every map is empty):

| map | header min .. max | level | pixels >= level | at level / 2 | at 2 x level | pieces | raw under the mask |
|---|---|---|---|---|---|---|---|
| `087_NE_erased` | -0.143 .. 2.16 | 0.11659740259810247 | 1.903 % | 2.123 % | 1.610 % | 5 | -0.87 |
| `087_NPC_erased` | 0 .. 2.45 | 0.9969259108143103 | 0.101 % | 0.176 % | 0.003 % | 8 | -0.63 |
| `087_ribo` | 0 .. 1.01 | 0.4038296598569692 | 0.210 % | 0.381 % | 0.020 % | 45 | -1.10 |
| `053_IF1` | 0 .. 0.187 | 0.10101802874712063 | 0.157 % | 0.199 % | 0 | 39 | -1.03 |
| `053_IF2` | 0 .. 0.183 | 0.09817885709508249 | 0.146 % | 0.181 % | 0 | 20 | -0.76 |
| `087_glycogen` | 0 .. 0.601 | 0.3602962827866889 | 0.072 % | 0.125 % | 0 | 6 | -0.64 |
| `087_vesicles_flt` | -1e-12 .. 1059 | 53.9341519668316 | 0.332 % | 0.400 % | 0.237 % | 4 | -1.09 |
| `087_granuale_flt` | -564 .. 838 | 127.48573381457211 | 2.234 % | 2.658 % | 0.980 % | 17 | -0.89 |
| `ER1_flt` | -245 .. 972 | 37.92833076668049 | 0 (empty section) | 0 | 0 | 0 | |
| `ER2_flt` | -367 .. 1029 | 19.26267070529252 | 0.024 % | 0.029 % | 0.020 % | 3 | -0.82 |
| `chromatin_flt2` | -791 .. 765 | 260.5735696827127 | 3.115 % | 12.770 % | 0.036 % | 1753 | -1.60 |

"Pieces" are 4-connected components. "Raw under the mask" is the tomogram's mean there minus the section's mean,
in standard deviations of the section (311): density is dark in this tomogram and every mask sits on it.

**Grid: no mirror.** The same figure with the mask mirrored, on section 225:

| map | as stored | y mirrored | x mirrored | both |
|---|---|---|---|---|
| `087_NE_erased` | -0.87 | -0.02 | +0.03 | +0.03 |
| `087_NPC_erased` | -0.63 | -0.21 | -0.04 | +0.15 |
| `087_ribo` | -1.10 | +0.03 | +0.05 | +0.19 |
| `053_IF1` | -1.03 | +0.05 | +0.08 | +0.01 |
| `053_IF2` | -0.76 | -0.06 | +0.05 | -0.01 |
| `087_glycogen` | -0.64 | -0.04 | +0.23 | -0.11 |
| `087_vesicles_flt` | -1.09 | -0.14 | +0.21 | +0.14 |
| `087_granuale_flt` | -0.89 | -0.14 | +0.25 | +0.24 |
| `ER2_flt` (350 pixels) | -0.82 | -0.46 | -0.42 | -0.11 |
| `chromatin_flt2` | -1.60 | +0.03 | +0.06 | +0.01 |

Only two sections were looked at (225 and 340), so nothing here says how the masks behave towards the lamella's
faces, and `ER1_flt` was seen only where it is empty.

**The STAR tables are the same structures.** Not read by this snippet, but measured against the masks on section
225, for whoever binds them later:

- `fiber_coord/087_interpo1.star` (1701 rows, 39 `_rlnHelicalTubeID`) is `053_IF1`: all 29 of its points within
  one section lie within 2 pixels of the `053_IF1` mask and none of them near `053_IF2`.
  `087_interpo2.star` (1332 rows, 22 tubes) is `053_IF2` the same way: 27 of 27, and none near `053_IF1`. Their
  coordinates are voxels of the tomogram, y from the first stored row.
- `ribo_coord/run_data.star` (159 rows, X 1500..4044, Y 1362..5304, Z 612..1182, steps of 6) is in unbinned
  pixels: at coordinate / 4 all 7 ribosomes within 3 sections lie in the `087_ribo` mask (mean map value 0.85),
  and none with y mirrored. Subtracting `_rlnOriginX/Y/Z` first gives the same 7 of 7 (0.83): the section does not
  decide whether the origins apply. Section 225 is the middle one (449 - 225 = 224), so it does not decide the
  direction of z either.

The example binding leaves the tables out: they would label the same filaments and ribosomes a second time.

**Harness**, the job granted `www.ebi.ac.uk` and `ftp.ebi.ac.uk`. `smoke` on the example binding: ok, the raw and
nine labels of 450 x 1440 x 1024 on one grid, 25,206,927 bytes fetched: two 1 MiB blocks of each of the twelve
files (the header, and the first 256 rows of section 0) and 41,103 bytes for the page and the five directory
indexes on the way to the files, each asked once. The warnings are the label dtype, which the record gives as
float32 (the stored densities) or unknown. `crop --n 4` (seed 1) made 4 crops and fetched 285,253,775 bytes, 7
candidates skipped for holding no label. The two crops
placed on an annotation hold labels (section 257: chromatin; section 200: endoplasmic reticulum, filament,
glycogen, granule and ribosome in one box) and the two placed at random hold none (sections 94 and 72). In the
overlay of the section 200 crop the endoplasmic reticulum, glycogen and filament masks follow the dark membranes
and particles of the raw, and the granule mask is grains inside its granule, as the chromatin mask is of the
nucleus. `verify` reports only `crop.json has no licence` on each crop: the Record block of the issue has no
licence field. Section 225 of the filament label, read whole through the snippet (two maps, 16 MiB fetched),
equals the comparison made in numpy on the two planes fetched separately by range: 2,322 voxels with id 1
(`053_IF1`), 2,160 with id 2 (`053_IF2`), and a 256 x 256 box of it equals the same box of that plane. Through
the page the same section is the same array as through the two files' own urls, and the raw read through the page
equals what `mrc-http-3` returns for the tomogram's own url on a 256 x 256 box of section 225 and on 64 rows of
sections 199 to 201 (float32, 450 x 1440 x 1024, 0.1 nm from the unset header, both). On the real page: no
`files` is refused with `['11709.xml', 'data/']`, `087_rib.mrc` with the fifteen names of
`Segmentation/Neutro_tomo087/`, `data/Neutro_87/...` with `['Neutro_087/']`, and `3drender.cxs` as not an MRC.
`smoke` of the same binding in a job granted `www.ebi.ac.uk` alone fails with `host_not_allowed` naming
`ftp.ebi.ac.uk`.

**Synthetic files** over the harness's local range server (23 tests, not part of this directory since a snippet PR
adds nothing outside it): the mask and the stored values, whole and by region (ints, slices, steps, reversed,
empty, negative), against numpy for float32, int16, uint16 and float16 in both byte orders with and without an
extended header; three maps with shared voxels (the first wins, ids follow the maps' order, nonzero is the union);
a level that equals a value, the float32 values on either side of it and NaN; a 2048 x 1024 map of which a
256-row box fetches under 3 MiB; a server without Range; stored and deflated zip members; **an entry's page** on a
server that answers no Range with its directory on another (the raw and a two-map label read through the page
equal the files; each directory index is asked once and no file that was not named; an archive address with a
trailing slash), a page bound without `files` or with a path that is absent, that passes through a file, or that
ends at a directory, a page without `empiar-id` or without `public-archive-ftp-url`, a page among several urls,
and an archive on a host the job is not granted (`HostNotAllowed` names it); and every other error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
