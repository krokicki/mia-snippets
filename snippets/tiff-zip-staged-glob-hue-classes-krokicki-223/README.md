# tiff-zip-staged-glob-hue-classes-krokicki-223

Reads a set of single-page TIFF files that are members of zips on a server whose zips can only be taken
whole, and presents it as one array: one member per z plane, in the order of a key taken from each member's
name, or no z axis for a single member.

- Grey pages are returned as stored (`zyx`): the raw slices.
- RGB pages that are a **rendered overlay of classes** are returned as class ids (`zyx`, `uint8`). In such an
  overlay every pixel is black or a shade of one pure hue: the renderer gave each class a colour and lit each
  object, so one class is `(181, 181, 0)` here and `(93, 93, 0)` there. The snippet reads the hue and drops
  the shade.

It exists because of the transport and because of the colours. OPARA (opara.zih.tu-dresden.de, DSpace)
answers HEAD for a bitstream without `Content-Length`, so the harness knows no size and `io.open`, `io.list`,
`io.expand` and `io.fetch` of `<zip>::<member>` raise `NeedsFetch: ... has no Content-Length; use io.fetch`.
`io.fetch(<zip url>)` of the zip itself works. This snippet stages each zip whole that way, once per job, and
does the rest on the local file: it lists the members, expands the globs and reads the members it is asked
for. `tiff-zip-staged-glob-krokicki-53` does the same and returns an RGB page's stored samples, which for an
overlay are lighting, not ids; `tiff-zip-glob-rgb` (`onehot`) reads by range and wants one non-zero sample per
pixel; `png-rgb-colour-class-ids` wants PNG and an exact colour table, which shades do not have.

## Hues

A pixel's hue is which of its samples are not 0, and the pixel is a shade of that hue when those samples are
equal:

| hue | pixel | hue | pixel |
|---|---|---|---|
| `red` | `(v, 0, 0)` | `yellow` | `(v, v, 0)` |
| `green` | `(0, v, 0)` | `cyan` | `(0, v, v)` |
| `blue` | `(0, 0, v)` | `magenta` | `(v, 0, v)` |
| `white` | `(v, v, v)` (any grey) | black | `(0, 0, 0)`, always id 0 |

A pixel whose non-zero samples differ, `(200, 10, 0)` or `(90, 90, 91)`, is a blend of hues (an antialiased
edge, a transparent overlay, a photograph). Its class is not guessed: the read raises, giving the count and
the first six such pixels with their positions. An overlay drawn over the grey image is therefore not read.

## Params

- **URLs.** Each URL is `<zip url>::<member or glob>`: a member's full name, or a glob over the member names
  (`fnmatch` syntax: `*`, `?`, `[...]`, case-sensitive; `*` also crosses `/`), e.g.
  `https://.../content::First Volume/Rotated/*_C01.tif`. The harness does not expand these globs (it cannot
  list the zip); the snippet does, against the staged zip. Several URLs may name several globs of one zip, or
  several zips. A glob leaves out macOS sidecars (`__MACOSX/...`, `._name`). **How to choose them:** bind any
  glob. When a URL matches nothing, the error lists the zip's file members by folder (count and first six
  names of each), so the folders and the naming are read from it; `harness list` does not work on such a
  server.
- **Order.** The members of one zip are ordered by key, runs of digits compared as numbers (`Z999` before
  `Z1000`), ties by the key's text; the zips are concatenated in the order the URLs first name them. The zip's
  own order is not used.
- **`key`** (optional): a regular expression (Python `re`, searched in the whole member name). A member's key
  is what the expression's one group matches, or the whole match without a group. Default: the member's file
  name without its folders. A chosen member that the expression gives no key raises, and so does a key that
  two members of one zip share. **How to choose it:** leave it out when a raw and its label have the same file
  name in different folders. When the names differ, write an expression that captures the part they share:
  `_(Z\d+)(?:_C01)?\.tif$` gives `Z0800` for both `a_Z0800_C01.tif` and `a_Z0800.tif`.
- **`pair_urls`, `pair_key`** (optional, on a label): the `urls` and `key` of the array it pairs with.
  `open_array` then takes that array's keys from those zips, as that array takes them itself (no TIFF is
  opened), and raises unless they equal this array's keys plane for plane, naming the keys found on one side
  only and the first plane that differs. Without them the pairing rests on the binding's `reasons`, since the
  harness compares shapes only. Cost: no bytes when the paired array's zips are the same or already staged.
- **`classes`** (needed for RGB members, refused for grey ones): a list whose k-th entry is the hue of class
  id k, the first being id 1: `[yellow, cyan, red, green]` reads yellow as 1 and green as 4. An entry may be a
  list of hues that are one class: `[[yellow, red], [cyan, green]]`. **How to choose it:** bind the label
  without `classes`. The error at open then counts the hues of five planes spread through the stack (`plane
  813 ('..._Z814.tif'): yellow (v, v, 0) in 45617 pixels with v 81..211, cyan ...`). Give every hue found a
  class; what each class is called comes from the record or the deposit, and the binding's `reasons` say
  which, or say that it is not stated. A plane that holds a hue no entry lists raises when it is read, naming
  the hues of that plane with their counts, so a hue that the five planes missed is added from that error. A
  hue is never dropped silently or folded into a neighbour.

## What the array is

- **Files.** Every chosen member must be a TIFF of exactly one page, and all members of an array must have one
  shape, dtype and photometric interpretation. This is checked at open on every member's TIFF header, so a
  member that differs is found before any read; the error lists each layout with its count and an example
  member. Pages with samples must be RGB with 3 unsigned samples (contiguous or as separate planes); RGBA,
  float and palette pages are refused at open. Compression is whatever tifffile and imagecodecs decode.
- **Axes.** `zyx`; with one member `yx`. z is the order of the keys.
- **Values.** Grey pages: the stored samples, unchanged, in the file's dtype (native byte order). RGB pages:
  `uint8` class ids, 0 for black.
- **Access.** `plane`: a member is one plane. A read takes that member from the local zip (zipfile checks its
  CRC-32), decodes its page, and for an overlay classifies the whole plane; the plane decoded last is kept, so
  the crops of one plane cost one decode. The region asked for is cut from it.
- **Voxel size:** `None`, always. The example's files have no resolution tags; their ImageDescription gives
  `X=-172 Y=-202 Z=799 T=0` without a unit. OME or ImageJ calibration, if a file had it, is not read.

## Known limits

- Bytes: every zip an array names is fetched whole, even for one member, so the job's byte cap must admit the
  zip: 31,125,577,684 bytes for the example, more than the 5,000,000,000 of the test command in `CLAUDE.md`.
  The runs below had `MIA_HARNESS_JOB_BYTES=31200000000`. Because the server names no size, the harness cannot
  refuse the fetch beforehand: under a smaller cap the download runs up to the cap and then fails with
  `BudgetExceeded`.
- The zip comes in one request (no size, so no pieces): 26 minutes here, and a dropped connection starts it
  again. OPARA does answer Range (206 with the total in Content-Range), but the harness asks for ranges only
  of a file whose size a HEAD gave.
- Harness commands that resolve member urls themselves meet `NeedsFetch` on such a server (`harness list`,
  `harness describe <zip>::<member>`); `smoke`, `crop` and `describe --binding` go through the snippet.
- Time: open reads every chosen member's TIFF header: 1.0 s for 1627 stored members on the local zip. A
  deflated member is inflated up to its tag directory, which arivis writes at the end of the file.
- Memory: one decoded member and its ids, the zips' directories, and one open file handle per zip for the
  array's lifetime. A page is decoded whole.
- The hues of a plane are checked when it is read, not at open: a blend or an unlisted hue in a plane no crop
  touches is not found.
- Seven hues at most, so seven classes; an overlay that tells classes apart by brightness, or by colours that
  are not pure hues (orange), needs another snippet.
- Refused at open, naming the member: a member that is not a TIFF, a TIFF of several pages or series, a
  palette TIFF, members of several layouts. Zips only, not nested; no password.

## Example

`examples/opara-186-talc-saxolite-nano-ct-phase-segmentation.yaml`: nano-CT of a talc and saxolite particle
mixture (OPARA-186). The binding reads `First_Volume.zip` (31,125,577,684 bytes, 3255 stored file members):
`First Volume/Rotated/..._T001_Z<n>_C01.tif` (1627 grey `uint16` slices of 1420 x 1360, uncompressed),
`First Volume/Rotated and segmented/..._T001_Z<n>.tif` (1627 RGB `uint8` slices on the same grid, written by
arivis Vision4D) and `first_particlewise.mha`, which is not bound. n is `001` ... `999`, then `1000` ...
`1627`.

- Raw: `zyx` (1627, 1420, 1360) `uint16`, values 0 ... 65419, 0 outside the rotated field of view.
- Label: `zyx` (1627, 1420, 1360) `uint8`, ids 0 ... 4 with `classes: [yellow, cyan, red, green]`.

**The overlay has four hues, not the two the issue expected.** All 1627 label members were decoded and their
colours counted from each plane's own colour table, apart from the snippet's code. Of 3,142,062,400 pixels:

| id | hue | pixels | share of labelled | shades v | planes |
|---|---|---|---|---|---|
| 1 | yellow `(v, v, 0)` | 36,347,514 | 41.6% | 74 ... 243 | Z222 ... Z1506 |
| 2 | cyan `(0, v, v)` | 29,317,844 | 33.5% | 69 ... 173 | Z214 ... Z1484 |
| 3 | red `(v, 0, 0)` | 15,808,218 | 18.1% | 89 ... 255 | Z225 ... Z1410 |
| 4 | green `(0, v, 0)` | 5,931,859 | 6.8% | 74 ... 125 | Z282 ... Z1468 |

No pixel has any other colour and none is a blend; a plane has up to 451 distinct colours, all of them shades
of these four. The match agent had looked at the red and blue samples only (red 81 ... 255, blue 72 ... 165),
which shows red and yellow as one family and does not show green; its rule "red > 0 and blue == 0" would have
read the red objects as yellow, and its "raise on green alone" would have failed most planes. At Z800 the
red objects are separate particles, the brightest grains of the raw slice, and the yellow, cyan and green
ones are others.

**What the four classes are is not stated.** The record and the deposit name two phases, talc and saxolite,
and describe the folder as "correlated information of nano-CT and EDXS" and "particle-discrete phase
information". Neither maps a colour to a phase or says why there are four. The ids are colour classes until a
person finds out; the binding's `reasons` say so.

Tested on the staged zip, through the loader:

- every label plane (1627), whole and as a random 256 x 256 crop, equals the ids computed from that plane's
  colour table; every raw plane, whole and as a crop, equals `tifffile.imread` of the member;
- the label is black in Z001 ... Z213 and Z1507 ... Z1627 (334 planes) and covers at most 7.1% of a plane
  (Z905), 2.8% of the volume;
- `harness smoke`: `ok`, raw and label (1627, 1420, 1360), no warnings. The zip had been staged by a smoke of
  the issue's draft binding in the same workspace (31,125,577,684 bytes fetched, 26 minutes), so this smoke
  fetched 0 bytes and took 5 s;
- `harness crop --n 4` made four crops at z 1132; in `harness preview` the class outlines lie on the grains
  of the raw. `harness verify` reported only `crop.json has no licence` for each, the issue's record block
  having no licence;
- `harness describe --binding`: no id at z 162, 4 ids at z 488, 813 and 1138 and 2 at z 1464, each id with
  many components (median 22, 35.5, 34.5 and 4.5), as semantic ids look.

Not from real data, on zips written for the purpose: members in shuffled order with 3- and 4-digit keys; one
member (`yx`); merged and reordered `classes`; deflated members and separate sample planes; a 16-bit overlay;
a blend; an unlisted hue at read; RGB members without `classes`; `classes` on grey members; wrong `classes`;
keys that do not pair, a key without a match, a shared key, a glob that matches nothing, mixed layouts, a
member that is not a TIFF, RGBA, float and two-page members, a file that is not a zip.

`Second_Volume.zip` (34,817,384,800 bytes) and `Third_Volume.zip` (34,748,402,198 bytes) were not opened: the
three together pass the per-job limit. The record says they have the same folders under other names
(`rotated/`, `rotated segmented/`); whether their overlays use the same four hues is not known, and a read
would say.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
