# nrrd-detached-header-i1244

One 3D NRRD volume whose header is **detached**: a small text file (`.nhdr`) that describes the volume and names
another file, its `data file`, which holds the voxels. Returned as `zyx` in the values the data file stores
(machine byte order). One volume per array; a binding pairs each label with its raw by `pairs_with`.

Written for `s-biad4310-salicornia-stem-microct-central-cylinder` (issue #1244): four microCT volumes kept as `<s>.nhdr` + `<s>.vol` (NRRD0004, `unsigned short`, little endian, raw; the `.vol` is a
headerless block of 1.06 to 4.04 GB) on `ftp.ebi.ac.uk`. `nrrd-zip-member-i717` reads NRRD files whose data follow the header (the `*_cc_mask.nrrd` labels
of the same dataset) and refuses a detached header.

## URLs

- **One URL, the header**: `<...>/C-0.nhdr`, or `<zip url>::<folder>/C-0.nhdr`. The data file is looked for where
  the header says, relative to the header's own folder: `data file: C-0.vol` beside `.../images/C-0/C-0.nhdr` is
  `.../images/C-0/C-0.vol`; in a zip it is the member of that name in the header's folder. A name with spaces or
  other characters is escaped for the URL.
- **Two URLs, the header and its data file**, in either order. The data are then read from the URL the binding
  gives, and the header's `data file` name is not used. Use it
  - so that the data file's validators (ETag, Last-Modified, size) are in the crops' provenance: the harness
    records them for the URLs of the binding, and the header alone is a file of 160 bytes;
  - where the data file is not beside the header, or the header's URL has no folder to look in (a URL with a
    query, a download id), or its `data file` is an absolute or `..` path, which the snippet does not follow.

  Which of the two is the header: the one named `.nhdr`; under other names, the one whose file starts `NRRD000`.

No globs. A raw data file must hold at least the bytes the header's `sizes` and `type` need, and the array is
refused at open with both numbers when it does not (the wrong file, or a truncated one).

## What it reads

- **The header**, parsed by the snippet: `dimension: 3`, `sizes: nx ny nz`, `type` (integers of 8 to 64 bits,
  `float`, `double`), `endian`, `encoding: raw` or `gzip`, `data file` (or `datafile`), `byte skip`. The header
  ends at a blank line or with the file (these four have no blank line); LF or CRLF line ends; comments and
  `key:=value` lines are skipped.
- **Axes.** `zyx` on the stored index grid: NRRD's first axis varies fastest, so `sizes: 660 803 1002` is shape
  `(1002, 803, 660)`. No axis is flipped or exchanged; `space`, `space origin` and the orientation of
  `space directions` are not applied. This is the grid `nrrd-zip-member-i717` presents, so a mask written on the
  volume's grid pairs with it.
- **Voxel size** from `space directions` (the length of each axis's vector) or `spacings`, in the unit the header
  names for all three axes (`space units` / `units`: nm, microns or mm), or in the unit `spacing_unit` states where
  it names none. Without either, `None`.
- **`byte skip: n`** skips n bytes at the start of the data file (n inflated bytes of a gzip stream);
  `byte skip: -1` takes the end of a raw file.
- **Transport**, chosen per file and reported as `access`:

  | data file | encoding | access | what it costs |
  |---|---|---|---|
  | plain URL or stored zip member | raw | `chunk` | the header and the data file's size at open; a read takes the rows it asks for of each plane, one range a plane, the planes of a box asked for together (`io.read_many`, 64 MiB at a time) |
  | deflated zip member, or a file whose server states no length | raw | `file` | the file, fetched whole at open; reads seek in the staged file |
  | any | gzip | `file` | the file, fetched whole at open and inflated once at the first read, then held |

  A server that turns out to ignore Range at the first read has its file fetched whole then, and `access`
  becomes `file`.

## Params

- `spacing_unit` (optional: `nm`, `um` or `mm`). The unit of the header's `spacings` or `space directions` when
  the header names none. NRRD defines no default unit, so such a header gives `voxel_size_nm: None` without the
  param; ITK and 3D Slicer mean millimetres.

  How to choose it: it is the binding's claim, from evidence outside the header. Compare the header's steps with
  the record's `imaging.voxel_size_nm` or the deposit's description: here `spacings: 0.00250000064 ...` against
  the record's 2500 nm is `mm`. The header's steps and units are in the error that any other value raises
  (`spacing_unit: '?'` shows them), so no other tool is needed to look. Leave it out when nothing states the
  voxel size.

  Refused when the header states no three positive steps (a unit of nothing), and when the header names a unit
  other than the param's: the param fills a gap and does not overrule the file.

## Errors that say what the file offers

- `spacing_unit` not one of the three, or not fitting: `ValueError` with the choices and the header's
  `spacings` / `space directions` and units.
- The data file is not where the header says (one URL): `OSError` with the URL that was tried and the transport's
  answer; in a zip, `KeyError` with the other members of the header's folder. Either is cured by the right second
  URL.
- A header member that is not in the zip: `KeyError` with the zip's `.nhdr` members.
- A URL that is not an NRRD header, or two of which neither is: `ValueError` with the first bytes of each.
- An NRRD with its data attached (no `data file`), another dimension, a non-spatial axis, another type or
  encoding, `line skip`, or a `data file` that is a list or a numbered pattern of files: `ValueError` with what
  the header says.
- A raw data file shorter than the header needs, or a gzip stream that inflates to less: `ValueError` with both
  sizes.

## What it does not tell you

- **Whether a label lies on its raw.** Each array is the stored index grid, and `harness smoke` compares shapes
  only. Look at a preview, as under *Tested on*.
- **Orientation in space.** `space directions` give the voxel size and nothing else.

## Limits

- One 3D volume per header. 2D and 4D NRRD, `kinds` other than `domain`/`space`, data spread over several files
  (`data file: LIST`, `data file: slice%03d.raw 1 100 1`), `line skip` and the encodings `bzip2`, `ascii` and
  `hex` raise.
- A gzip volume is held in memory once read; one too large for the job is a `MemoryError`.
- A read takes whole rows: a box narrow in x and tall in y costs the rows' full width.
- A header that names no unit and no `spacing_unit` gives no voxel size.
- Real data read here: `unsigned short`, little endian, raw encoding, plain HTTPS URLs, no blank line ending the
  header, one or two URLs. gzip, the other types, big endian, `byte skip`, CRLF, zip members (stored and
  deflated), a server that ignores Range and every error above were tested on synthetic files over the harness's
  range server (50 cases).

## Tested on

`s-biad4310-salicornia-stem-microct-central-cylinder`: the example binds the four volumes with their central
cylinder masks. `harness smoke` passes; every raw has its mask's shape, C-0 (1002, 803, 660), C-1000
(985, 1079, 884), I-0 (1000, 900, 900), I-1000 (800, 1590, 1590), and each `.vol` is exactly as long as its
header's sizes need (1,062,079,920 to 4,044,960,000 bytes). Opening the four raws and reading a 256 x 256 patch
of each, with the four masks fetched whole, took 15 MB.

That the values and the grid are right was measured against the deposit's 8-bit TIFF copies of the same
volumes: plane 501 of C-0 correlates with page 501 of `C-0_GRID-8bit.tif` at 0.9998
as stored, 0.005 with y flipped, 0.007 with x flipped and 0.39 and 0.37 with the pages before and after; plane
500 of I-0 with its page at 0.9997, 0.005 and 0.006 flipped, 0.009 with y and x exchanged. (The C-0 TIFF has 802 rows against the volume's 803: it holds
the volume's rows 0 to 801, 0.9998, and not 1 to 802, 0.43.)

That the masks lie on these volumes: the stems are off centre in their planes, and the mask's disc drawn on the
plane lies on the stem's central cylinder in C-0 (plane 501, rows 239 to 404, columns 226 to 391 of 803 x 660)
and in I-0 (plane 500, rows 480 to 555, columns 556 to 631 of 900 x 900). Of four crops of the example made by
`harness crop` and drawn by `harness preview`, the two placed on an annotation (I-1000 plane 45, C-0 plane 226)
show the mask's outline around the middle of the stem.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
