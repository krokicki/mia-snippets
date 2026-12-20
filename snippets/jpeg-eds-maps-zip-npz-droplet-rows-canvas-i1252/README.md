# jpeg-eds-maps-zip-npz-droplet-rows-canvas-i1252

Reads the EDS element maps of dried droplets, one JPEG per droplet in zips, as planes on a canvas, and the rows
of `.npz` label stacks that belong to the same droplets, each row put on the pixel grid of its droplet's map.

Why it exists: in `figshare-34516434-coffee-ring-sem-eds-droplet-masks` the labels (`masks_eds.npz`,
`phase_maps.npz`) are stacks with one 379 x 505 row per droplet, while the maps they describe are JPEGs of about
757 x 1010 in other zips. `jpeg-zip-glob` reads a map and `npz-image-zip-member-krokicki-120` a row, but smoke
then fails with `label 0 yx [379, 505] does not match raw 0 cyx [3, 757, 1010] outside c`, and no catalog snippet
matches a row to a file by id or shifts stored ids.

## What the urls name

Two kinds of zip, told apart by what they hold, in any order:

- **Raw zips**, plain urls. Members `<any folders>/Table_<t>/Sample_<s>/<r>_rep/<file>`: one folder per droplet.
  The three numbers are the droplet, and its id is `T<t>_S<s>_R<r>` (`raw/Table_1/Sample_10/2_rep/` is
  `T1_S10_R2`). The maps are the files `<element>.jpeg`. Other members, and macOS sidecars, are ignored.
- **`.npz` archives** (a zip whose members are all `.npy`), as `<zip url>::<member>.npz` or a plain url. Each
  must hold `droplet_id`, a 1-D text array of ids, and may hold stacks (n, y, x) of a bool or integer type with
  one row per id.

A glob url (`<zip url>::derived/*.npz`) is expanded. The planes of every array are droplets of the raw zips, so a
label needs the raw zips in its urls too.

## The arrays

- **Without `key`: the maps**, `zcyx` uint8. Plane k is the map `element` of the k-th droplet, the droplets in
  the order of (table, sample, replicate) as numbers (`T1_S2_R1` before `T1_S10_R1`). c is the JPEG's red, green
  and blue: the maps are pseudo-colour pictures, not counts. A one-component JPEG is given as R = G = B.
- **With `key`: a label**, `zyx` in the stack's dtype (bool stays bool, int8 stays int8). Plane k is, for the
  same k-th droplet, the row of stack `key` whose `droplet_id` entry is the droplet's id. Rows are found by id,
  never by number: here the two files have 625 and 619 rows, sorted by id as text, so one droplet has different
  row numbers in each.

The planes are independent droplets, not a depth: z has no spacing and `voxel_size_nm` is `None` (the files state
no EDS pixel size; `sem_px_um` of `metadata/samples.csv` is the SEM image's).

**Canvas.** The maps come in several pixel sizes (`metadata/samples.csv` lists 1010x757, 1010x758, 1048x786,
1010x751 and 909x682, width x height), and an array has one shape. Every plane is `canvas` (height, width); a map
sits unchanged in its centre, at row `(height - h) // 2` and column `(width - w) // 2`, with 0 around it. Nothing
is cropped or resampled.

**A label row on its map's grid.** Every row has one grid (gh, gw), whatever the pixel size of the droplet's map,
and is taken to cover the whole field of view of the map:

```
label[k, top + y, left + x] = stored[row of droplet k, floor((y + 0.5) * gh / h), floor((x + 0.5) * gw / w)] + add
```

for every pixel (y, x) of the droplet's h x w map, and 0 on the canvas outside the map. This makes no value: each
pixel is one stored value of the row, repeated over the map pixels whose centres fall in its cell (2 x 2 of them
for a 757 x 1010 map on the 379 x 505 grid), and no two values are mixed. The harness needs a label with its
raw's shape, and the other choice, thinning the maps to the rows' grid, would drop three of four raw pixels.

What says the rows cover the whole field: the deposit's README ("droplet masks on the 379 x 505 EDS grid"), its
registration table ("on the 758 x 1010 EDS grid", of which 379 x 505 is half), and all 625 rows having one shape
although the maps come in five pixel sizes of one 4:3 field. Checked on pixels for this snippet: the outline of
`masks` drawn over the Ca map follows the droplet's calcium ring for T1_S3_R2 and encloses it for T1_S1_R1, and
the phase grains lie inside it. How the authors resampled their maps to 379 x 505 is not documented, so the
half-pixel convention (cell of the pixel's centre) is this snippet's, exact to within one map pixel.

## Params, and how each is chosen

No param needs `harness describe`: each error below comes from `harness smoke` on a binding that leaves the param
out.

- **`element`** (needed). The map read, file `<element>.jpeg`. Missing or unknown, open fails with what the
  droplet folders hold: `the 25 droplet folders hold the maps (params.element): C (25), Ca (25), Cl (25), Mg (25),
  Na (25), O (25), S (25), which are the files <element>.jpeg; their other files are image.jpg (25), sem.jpg (25),
  sem.txt (25), which this snippet does not read`. A label takes the element of the raw it pairs with: the row is
  put on that map's grid, and a droplet's maps can differ in size (`eds_mixed_sizes` in
  `metadata/quality_flags.csv`). `sem.jpg` and `image.jpg` are not offered, because the labels are not on their
  grids.
- **`canvas`** (needed). Bind without it once: open reads the chosen maps' frame headers and fails with
  `the 21 maps are (height x width) 21 of 757x1010; the smallest canvas that holds them all is canvas: [757,
  1010], of which 0.0% would be fill`. A map larger than the canvas fails with the same statement.
- **`key`**. Makes the array a label. The stack's name (`masks`), or `<file>/<array>` (`phase_maps/labels`) where
  two files have the name. A wrong name fails with every array of each `.npz`, with dtype, shape and the values
  of short 1-D arrays, which is where the class names are read from: `derived/phase_maps.npz holds the arrays
  (dtype, shape): droplet_id (<U9 [619]), labels (int8 [619, 379, 505]), names (<U15 [6] = ['halite', 'gypsum',
  'Mg sulfate', 'Ca carbonate', 'Na/Mg carbonate', 'chloride brine']), element_scale (float32 [7] = [...])`.
- **`add`**. A whole number added to every stored value of a label, 0 by default. A stack of class indices keeps
  "no class" as -1 and class i as i, and a label needs 0 for the background: `add: 1`. Without it the first read
  fails with the stored range and the add that fits: `array 'labels' holds the values -1 to 5 in the rows read;
  ... (add: 1 for these rows)`. The result stays in the stack's dtype. Refused for a bool stack.
- **`exclude`**. Droplet ids left out, e.g. those a quality table flags. An id that is not a droplet of the urls'
  zips fails with the droplets they hold.
- **`skip_without_row`**. A droplet of the zips that has no row in one of the urls' `.npz` files fails at open by
  default, with the ids and the file: `4 of the 25 droplets have no row in derived/phase_maps.npz (its droplet_id
  names 619 droplets): T1_S1_R4, T1_S1_R5, T1_S3_R5, T1_S4_R1`. `true` leaves such droplets out instead.

**One pairing, one set of planes.** `exclude` and `skip_without_row` act on every array alike, the maps included:
give the raw and each of its labels the same urls (every raw zip and every `.npz` of the pairing), the same
`element`, `canvas`, `exclude` and `skip_without_row`. They then hold the same droplets in the same order, and
differ only in `key` and `add`. The harness checks the shapes, not the droplets.

## How bytes are read

- **Open** reads each zip's directory, each `.npz`'s `.npy` headers and `droplet_id` arrays, and the frame
  header (SOF) of each chosen map: the first 4 KiB of the member, asked for together through `io.read_many`
  where the harness has it. `io` reads in 1 MiB blocks, so that is one block per droplet: 25 MiB for the example
  (smoke: 25,493,974 bytes in all), about 600 MiB if all 625 droplets are bound. The arrays of one job share
  what was read. A frame header behind a long EXIF or profile block costs the member whole.
- **A map** is decoded with `imagecodecs` when a region that meets it is read, from the member's bytes checked
  against the zip's CRC; the last map decoded is kept. `access: plane` (`file` when a raw zip had to be staged
  whole, on a server without Range). Stored and deflated members are read.
- **A label stack** is inflated once, at the first read, from its start to the last row a chosen droplet needs
  (a deflate stream has no other way to a row), and only the chosen droplets' rows are kept, as stored: at most
  n x gh x gw values, 120 MB for all 625 rows here. `access: file`. An `.npz` that is a deflated zip member is
  staged with `io.fetch` (the example's two are 0.6 and 2.1 MB). `.npy` versions 1.0 and 2.0, any byte order;
  nothing is unpickled.

## Known limits

- The layout is this deposit's: droplet folders `Table_<t>/Sample_<s>/<r>_rep/`, maps named `<element>.jpeg`, ids
  `T<t>_S<s>_R<r>`, and the id array named `droplet_id`. Another layout is another snippet.
- The whole-field rule and its half-pixel convention are inferred as said above; they are not stated by the
  deposit, and the labels of a droplet whose maps were exported at another size (1048 x 786, 909 x 682) were not
  looked at on pixels, since the record gives the url of one raw zip only (25 droplets, all 757 x 1010).
- 8 bit JPEGs with three components or one. A map is decoded whole for any region of it.
- A stack stored in Fortran order, or of a float or object dtype, is refused as a label.
- A stack in a stored (uncompressed) `.npz` is read through in the same single pass, not by range.
- The labels are not on the grid of `sem.jpg` or `image.jpg` (the origin of the scale in
  `derived/registration.csv` is not documented), so those files are not read here.
- An `.npz` member on a server that ignores Range cannot be read: `io` fetches no zip member there.
