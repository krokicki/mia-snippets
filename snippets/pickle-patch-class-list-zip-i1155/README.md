# pickle-patch-class-list-zip-i1155

Reads **one class per image patch from a Python pickle** and presents it as a semantic label on the grid of
the patches: plane `k` of the label is filled with the id of the class the pickle gives patch `k`. Pickle and
patches are members of one zip. One URL per array, the pickle: `<zip url>::<member>.pickle`.

It is for a set of image patches that an annotator scored as wholes, the scores kept as a list:

| member | what it is | read by |
|---|---|---|
| `glomeruli/glomeruli-patches/slide_NN/*.png` (3,928 RGB PNG of 512 × 512) | the patches | `jpeg-png-zip-rgb-glob`, `glob: glomeruli/glomeruli-patches/slide_*/*.png` |
| `glomeruli/expert1.pickle` (a list of 3,928 dicts, one per patch) | one expert's class for every patch | this snippet |

The pickle is a list of dicts, one per patch:

```
{'slide': 'slide_01', 'index': 0, 'image': 'glomeruli-patches/slide_01/slide_01-0-5005_15905_5517_16417.png',
 'label': 'Moderate'}
```

`image` is the patch's file, a path from the pickle's own folder (`glomeruli/` + `image` is the zip member);
`label` is its class, a string or a whole number. Other keys (`slide`, `index`) are passed over.

## What it reads

- **The pickle is never unpickled.** Its opcodes are walked and only dicts, lists, tuples, strings, ints,
  floats, `None` and bools are built (protocols 2 to 5). Any other opcode raises with its byte offset: `GLOBAL`,
  `STACK_GLOBAL`, `REDUCE`, `BUILD`, `NEWOBJ`, everything that names or calls something, and also bytes, sets
  and long ints. So a pickle of a pandas table, a NumPy array or a class instance is refused, not run.
- **Planes.** `params.images` is a glob over the zip's members, the one the paired raw is bound with. Its
  matches, sorted by member name as strings, are the z planes: the order `jpeg-png-zip-rgb-glob` gives the same
  glob. An entry belongs to the member named `<the pickle's folder>/<image>`. The entries and the matches must
  name exactly the same members: an entry without a matched member, a matched member without an entry and an
  image named by two entries all raise, with the counts and the first names of each. The order of the entries
  in the pickle does not matter.
- **Ids.** `params.classes` lists the file's class values in id order: the first is id 1, the second 2. The
  file gives names, not numbers, so the binding says which name gets which number. 0 is never painted.
- **Shape and dtype.** `zyx` `[patches, height, width]`; height and width are read from the PNG header (IHDR)
  of the first patch, no pixel decoded. `uint8` up to 255 classes named, `uint16` above.
- **Access.** `open_array` reads the zip's directory, the pickle (whole; `io.open`, or `io.fetch` when the
  member is deflated) and the first patch's first 33 bytes (the whole member when it is deflated). `read`
  touches no file: it indexes the held ids with the region's z and repeats each over the y and x asked for,
  so `access` is `chunk`. Any int, slice, step and direction is read; an index outside the array raises
  `IndexError`.
- **Voxel size.** `None`: neither the pickle nor a PNG header states one.

## Params

Both are needed, and each is chosen from this snippet's own error, with no other tool. Neither is marked
`required` in `snippet.yaml`, so that leaving one out reaches the snippet and gets the list.

- `images`: the glob the paired raw is bound with (`fnmatch` syntax over member names, `*` also crosses `/`).
  Left out, the error lists the folders of the images the pickle names, with the number of images in each:

  ```
  params.images is needed: the glob over the member names of <zip url> that the paired raw is bound with (every
  match one z plane, sorted by name), such as '<folder>/*.png', got None. The 3928 entries of the pickle name
  images in these folders of the zip (the pickle's folder glomeruli/ before each 'image' path):
  'glomeruli/glomeruli-patches/slide_01/' (116), 'glomeruli/glomeruli-patches/slide_02/' (130), ... (30 in all)
  ```

  A glob that does not stand for exactly the pickle's images:

  ```
  <pickle url> and params.images 'glomeruli/glomeruli-patches/slide_0*/*.png' do not name the same patches: the
  pickle has 3928 entries and the glob matches 1172 members; 2756 entries name no matched member:
  'glomeruli/glomeruli-patches/slide_10/slide_10-0-29921_15622_30433_16134.png', ... (2756 in all); 0 matched
  members have no entry. ...
  ```

- `classes`: the class values the entries hold under `label`, as the file spells them, each once, in id order.
  Left out:

  ```
  params.classes is needed: the class values that the entries of <pickle url> hold under 'label', each once, in
  semantic id order (id = position from 1; 0 stays 'no class'), got None. The pickle holds 5 distinct values,
  each with the patches that have it: 'Moderate' (x1148), 'Severe' (x570), 'Excluded' (x666), 'Mild' (x990),
  'Normal' (x554). Name every one of them, as the file spells it, in the order of the record's class list, and
  say in the binding's reasons which value got which id
  ```

  The values are listed in the order the file first has them, which is not an id order: the order is the
  binding's choice, from the record's class list. A value of the file that is not named raises with the same
  counts (`not named: 'Excluded'`). A value that is named and that this file does not hold is allowed, so that
  several pickles over the same patches, one per annotator, are bound with one list and an id means the same
  class in each. A string and a number are different values (`'1'` is not `1`); quote a string that YAML would
  read as something else (`'1'`, `'No'`).

## KidneyAI-Dataset.zip (Zenodo 17456927)

One zip, 1,770,094,951 bytes: 3,928 PNG in 30 folders `glomeruli/glomeruli-patches/slide_01/` to `slide_30/`
and three pickles, `glomeruli/expert1.pickle` (412,597 bytes), `expert2.pickle` (376,545) and `expert3.pickle`
(379,041), every member deflated. The pickles are protocol 5 and use 14 opcodes: `PROTO`, `FRAME`,
`EMPTY_LIST`, `EMPTY_DICT`, `MARK`, `MEMOIZE`, `SHORT_BINUNICODE`, `BININT1`, `BININT2`, `BINGET`,
`LONG_BINGET`, `SETITEMS`, `APPENDS`, `STOP`. The Zenodo description calls the annotations JSON; the zip
holds only these pickles.

Each pickle is a list of 3,928 dicts with the keys `slide`, `index`, `image`, `label` (str, int, str, str) and
nothing else. In all three, the 3,928 `image` paths are distinct and, with `glomeruli/` before them, are
exactly the 3,928 PNG members; `slide` and `index` repeat what the file name says. The patch names carry the
patch's box in its slide, `slide_NN-<index>-<x0>_<y0>_<x1>_<y1>.png`, and all 3,928 boxes are 512 × 512.

**What `label` holds** (every entry counted): five strings and nothing else.

| value | id in the example binding | expert1 | expert2 | expert3 |
|---|---|---|---|---|
| `Normal` | 1 | 554 | 1428 | 68 |
| `Mild` | 2 | 990 | 1111 | 923 |
| `Moderate` | 3 | 1148 | 656 | 1345 |
| `Severe` | 4 | 570 | 188 | 676 |
| `Excluded` | 5 | 666 | 545 | 916 |

The record numbers the grades 0 Normal, 1 Mild, 2 Moderate, 3 Severe and gives Excluded no id (names from the
Zenodo description; the files hold names only). 0 is "no class" to the harness, so the example binding gives
each grade the record's id plus 1 and Excluded 5: an excluded patch is something the expert said about it, as
the grades are, not a patch nobody scored. A consumer that wants graded glomeruli only leaves out id 5.

The three experts disagree often: they give the same value on 716 of the 3,928 patches (260 of those are
`Excluded`). The most frequent triple (expert1, expert2, expert3) is Moderate, Mild, Moderate (360 patches).

## Known limits

- The label says what class a patch is, not where the glomerulus is in it: every pixel of a plane has the
  same id. `harness describe --binding` therefore measures `fraction_nonzero` 1.0 and one id in one component
  on every plane, and the `labelled` filter of a stage passes every patch.
- One pickle per array. Several annotators are several arrays, and a binding gives each its own `label_key`
  (the harness refuses one key twice for a raw); nothing is merged or voted on here.
- Height and width come from the first patch only. `read` opens no patch, so a later patch of another size is
  not noticed by this snippet; `jpeg-png-zip-rgb-glob` raises for it when it decodes that patch. With deflated
  members the first patch is fetched whole for its header (437 kB here; the raw's own open fetches the same
  member).
- The patches must be PNG: the first one's header is read as a PNG's, told by its first bytes. Another format
  raises with those bytes.
- The keys are `image` and `label`, and `image` is a path from the pickle's folder. A list with other keys, a
  dict keyed by file name or a class that is a float, a bool or `None` raises with the entry it met first and
  its keys.
- `classes` checks spellings, not meanings: a binding that lists the values in another order than the record's
  passes, with other ids.
- The pickle is read whole at open and held as Python values (0.4 MB here).

## Example

`examples/zenodo-17456927-kidneyai-glomeruli-pas.yaml`: the 3,928 patches as raw 0 through
`jpeg-png-zip-rgb-glob`, and the three expert files as three semantic labels paired with it,
`manual_gt-glomerulus_expert1-semantic` to `-expert3-`. With `MIA_HARNESS_JOB_BYTES=5000000000
MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[3928, 3, 512, 512]`, labels `[3928, 512, 512]` three times; three warnings,
  `label N: dtype uint8 is not the record's ['unknown']` (the record had not opened the pickles); 3,844,072
  bytes fetched from an empty cache.
- All planes: each label array, opened through the harness loader, equals on all 3,928 planes the class of
  the plane's member as a second reading gives it (Python's `pickletools.genops` over the same bytes, the
  member list sorted separately). Ids 1 to 5 occur 554, 990, 1148, 570, 666 times (expert1), 1428, 1111, 656,
  188, 545 (expert2) and 68, 923, 1345, 676, 916 (expert3), the table above.
- `harness describe --binding`, 5 planes (z 392, 1178, 1964, 2749, 3535): `fraction_nonzero` 1.0 and one id on
  each; label `uint8`, `access: chunk`, `voxel_size_nm` null.
- `harness crop --n 4 --seed 1`: 4 crops (planes 181, 181, 2074, 2026), 5 draws rejected for overlap, no other
  rejection. Each label PNG holds one value: 4, 3, 4 for the three experts on plane 181
  (`slide_02-4-5343_10007_5855_10519.png`: Severe, Moderate, Severe), 3, 3, 4 on plane 2074 and 3, 2, 2 on
  plane 2026, as the pickles say of those members. Each `raw.png` is the box of that member's PNG (correlation
  1.0 with the channel the crop drew). `harness verify` found one fault per crop, `crop.json has no licence`:
  the record block of the issue, all this test had of the record, carries no `license`.
- On synthetic zips (pickles of protocols 2 to 5, members stored and deflated, entries out of name order):
  891 regions (ints, slices, steps, backward slices, numpy ints) equal to the reference array; whole-number
  classes; uint16 from 256 classes; a pickle at the top of the zip; every refusal above, and pickles of a
  callable (`REDUCE`), a NumPy array, a set, bytes and a long int refused without anything being run.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
