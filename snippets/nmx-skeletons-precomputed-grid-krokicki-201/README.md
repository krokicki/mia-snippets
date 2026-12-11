# nmx-skeletons-precomputed-grid-krokicki-201

A label only. Draws **PyKNOSSOS tracings** (`.nmx`) onto the voxel grid of the **Neuroglancer precomputed layer**
they were traced in, as a `zyx` instance label. Written for the skeletons of Wanner et al. 2016 (Zenodo 58985),
whose image is the BossDB layer `wanner16/AA201605/SBEM1`:

```
WannerAA201605_SkeletonsGlomeruli.zip            101 MB, every member deflated
  WannerAA201605_SkeletonsGlomeruli/
    Neuron_id0001.nmx ... Neuron_id1285.nmx      1022 neurons; each .nmx is itself a zip:
      Neuron_id0001/E085L01_neuron_id1.0_skeleton__201607230656.nml    the traced neurites
      Neuron_id0001/E085L01_neuron_id1.0_soma__201607230656.nml        points on the soma's outline
    Glomeruli.nmx                                17 documents ..._neuron_id100NN.0_region__....nml
    WannerAA201605.csv                           not read
```

An NML document is XML:

```xml
<things>
  <parameters><experiment name="E085L01"/><scale x="1.0" y="1.0" z="1.0"/> ... </parameters>
  <thing color.r="1.0" ... comment="" id="1.0">
    <nodes><node id="1" x="70352.0" y="67207.0" z="29850.0"/> ... </nodes>
    <edges><edge source="1" target="2"/> ... </edges>
  </thing>
</things>
```

A tracing is a line through points, not a volume: the label says which voxels a traced neurite's centre line
passes through, not how wide the neurite is.

## Urls

Told apart by what they hold, so in any order. Globs are expanded (`io.expand`).

- **exactly one precomputed `info`** (JSON with `scales`): the image layer the tracings were made in, normally
  the url the raw is bound with. It is read for the grid only (`size`, `resolution`, `voxel_offset` of one
  scale); no chunk of the layer is read.
- **one or more tracings**, each one of
  - **a zip of `.nmx` files, as one plain url** (a zip with members named `*.nmx`). It is fetched whole, once,
    and `nmx` chooses the `.nmx` files in it. This is how many neurons are read: see "Zenodo" below;
  - **one `.nmx`**: a plain url, a zip member `<zip>::<member>` or a member glob `<zip>::<glob>` (each match is
    one request to the zip's host: right for a few neurons);
  - **one `.nml`** (XML), plain or a zip member.

The error of a wrong set says how each url was read.

## The mapping

```
position in nm     = (x, y, z) of the node * the document's <scale x y z>
column, row, plane = floor(position / the scale's resolution) - the scale's voxel_offset
```

`<scale>` is the size of a coordinate unit in nm; PyKNOSSOS writes coordinates in nm and `<scale 1 1 1>`. A
precomputed voxel `i` spans `[i, i + 1) * resolution` nm from the layer's origin, so the voxel is the `floor`. x is
the column, y the row and z the plane of the layer, as its `info` orders them. No param changes any of this.
The files do not say that their nm are measured in the frame of this layer: it was measured on the tested
record (below), and every open checks the one thing it can: **a node outside the grid refuses the file**, with
the node, the grid and the range of the thing's nodes in nm.

## The array

- **Axes** `zyx`, shape the scale's `size` reversed. `uint16` (`uint32` when an id is above 65,535). Access
  `plane`: the tracings are read at open, and a plane costs no bytes, so the harness can search a plane for a mark.
- **Values.** 0 for background, otherwise the `id` of the `<thing>` the node belongs to (`"12.0"` is 12): in the
  tested record a neuron's number, the one in its file name and in the `ID` column of `WannerAA201605.csv`.
  Documents that hold the same id (a neuron's skeleton and soma documents) are one instance. Where two ids
  meet in a voxel the lower keeps it. Background means "no traced centre line here", not "no neuron".
- **Voxel size**: the scale's `resolution`.
- **`read`** paints the region it is asked for. Nodes are kept sorted by plane and edges by their lowest plane,
  so a region is painted from the nodes and edges that can reach it; edge voxels are computed per read, never
  for the whole volume (the tested record's edges pass through about 72 million voxels).

## Params, and how each is chosen

None needs `harness describe`. A value that does not fit raises an error that lists what the file offers.

- `scale` (default 0): the index of the grid's scale in the info's `scales`. Give the label the scale its raw
  is read at (`precomputed-http-brotli-krokicki-71` takes the same index). An index that names no scale lists
  every scale's index, key, resolution and size.
- `nmx` (default `*.nmx`): for a zip of `.nmx` files, a glob over its member names (`*` crosses `/`) choosing
  the `.nmx` read. `*/Neuron_id*.nmx` leaves `Glomeruli.nmx` out. A glob that matches nothing, or that matches
  a member that is not a zip, lists the zip's members.
- `members` (default `*.nml`): a glob over the member names inside each `.nmx`, choosing its NML documents.
  PyKNOSSOS names a document `<experiment>_neuron_id<id>_<kind>__<time>.nml` and the kind is stated nowhere
  inside it: `*_skeleton__*.nml` is the traced neurites (nodes joined by edges), `*_soma__*.nml` unconnected
  points on the soma's outline, `*_region__*.nml` unconnected points on a region's outline. An `.nmx` with no
  match lists its members; open once with a glob that cannot match (`members: "?"`) to see them.
- `edges` (default `false`). `false`: a node marks its voxel. `true`: every voxel that the straight line
  between the two nodes of an `<edge>` passes through is marked too, so a tracing is a line connected face to
  face. Choose `true` when the label should be the traced path and the nodes lie more than a voxel apart;
  `false` for exactly the annotated points. Documents without edges are not changed by it.

**What is a separate label array.** One array holds whatever `nmx` and `members` choose, by id. In the tested
record the three kinds are different things: skeletons are neurite tracings; soma documents are 54 to 229
points on a soma's outline, glomerulus documents 81 to 2435 points on a glomerulus's outline (ids 10001 to
10017). Neither outline is a mask or a line, so a label of them is separate dots. They can be bound as further
labels (`members: "*_soma__*.nml"`; `nmx: "*/Glomeruli.nmx"`), each with its own label key; the example binds
the skeletons only.

## Refused, at open

Each error names the document.

- **A node outside the grid.**
- Urls that are not one info and at least one tracing; a url that is neither a zip, XML nor JSON; JSON without
  `scales`; a scale whose size, resolution or voxel_offset is not three numbers.
- A zip that cannot be read; an NML that is not XML, whose root is not `<things>`, or that has a DOCTYPE or
  entity declaration; no `<scale>` with three numbers above 0.
- A `<thing>` whose id is not a whole number from 1 to 4,294,967,295; a node without an id or finite x, y, z; a
  node id used twice in a thing; an edge that names a node the thing does not have; no node at all.
- **The same thing id in two tracings** (two `.nmx`, or two `.nml` urls): they would be drawn as one instance.

## Zenodo: why the whole zip is one url

`io` reads a zip member with one range request, and every `.nmx` here is a deflated member. Zenodo answered
those requests with HTTP 429 after the first few: about 10 succeeded per minute while `io` waited as the server
asked (in two minutes of member requests 23 were answered and 32 refused and retried). The 1022 neurons would
take over an hour and a half. The zip whole is one file of 101 MB that `io.fetch` took in 14 requests, none
refused (35 s for the whole smoke run), and it is a url of the binding, so its validators are recorded and a job that works from
the cache finds it. Member urls and globs remain for a few neurons.

## Known limits

- The mapping is fixed and measured on one record. A tracing whose coordinates are voxels (classic KNOSSOS
  writes 1-based voxel coordinates with `<scale>` the voxel size) is multiplied by its `<scale>` like any
  other; the one-voxel difference of that convention is not corrected, and no such file was read.
- Measured on the tested record, the image is brightest about 2 voxels (20 nm) lower in x and in y than the
  nodes are drawn. The files give no reason for it and the snippet does not correct it; a neurite is wider.
- One voxel wide lines at 9.25 nm a voxel: a 256 x 256 crop that holds a traced neurite has some tens of label
  pixels. Straight edges are the tracer's approximation of the neurite between two nodes.
- All tracings are parsed and kept at open: the 5.3 million nodes and 5.4 million edges of the tested record,
  from about 550 MB of XML, take 24 s of CPU, and the smoke job's resident memory peaks at 1.8 GB. `comment` elements, colours and the `.csv` (neuron classes) are not read.
- A whole-plane read of the tested grid is 201 megapixels (0.4 GB as uint16).

## Tested on

`examples/zenodo-58985-zebrafish-olfactory-bulb-sbem-skeletons.yaml`: the raw (`precomputed-http-brotli-krokicki-71`,
zyx 5505 x 14976 x 13440 uint8) and the skeletons of all 1022 neurons from the whole zip, `nmx: "*/Neuron_id*.nmx"`,
`members: "*_skeleton__*.nml"`, `edges: true`.

- **The files.** 1023 `.nmx`, 2061 NML documents (1022 skeleton, 1022 soma, 17 region), each with one
  `<thing>`, `<scale 1.0 1.0 1.0>`, saved by `PyKNOSSOS1.220160713`; `Neuron_id0981.nmx` also holds a 34-byte
  `.job` file. Every neuron's thing id equals the number in its file name. Skeletons: 5,319,959 nodes and
  5,352,568 edges, 910 to 31,697 nodes each; an edge is a median 99 nm long (8 voxels), at most 3.0 um (252
  voxels, 102 planes). Of the nodes of all documents, 94% of x and of y values are whole nm and 70% of z values
  multiples of 25 nm.
- **Inside.** Every skeleton node falls in the grid: x 2734 to 12728 of 13440, y 477 to 12261 of 14976, z 663
  to 5387 of 5505. Ids 1 to 1285, 1022 of them.
- **On the image, fine.** 24 chunks (512 x 512 x 16) drawn at random from the 10,654 that hold at least 150
  nodes were read at full resolution; one is all 0 in the layer and left out. 3 x 3 mean of the image at the
  6,381 nodes at least 24 voxels inside the other 23, and the same with every node shifted:

  | shift (voxels) | -12 | -8 | -4 | -2 | 0 | 2 | 4 | 6 |
  |---|---|---|---|---|---|---|---|---|
  | in x | 99.3 | 108.1 | 115.0 | **116.0** | 114.8 | 111.5 | 107.0 | 102.0 |
  | in y | 101.9 | 110.5 | 115.9 | **116.0** | 114.8 | 112.2 | 108.2 | 103.8 |
  | control: nodes of another chunk, in x | 104.0 | 104.0 | 104.2 | 104.1 | 103.9 | 104.0 | 104.1 | 104.2 |

  The nodes sit on a hill of the image (the cytoplasm of the traced neurite; membranes are dark) that a wrong
  axis order, mirror or unit would not find. Its top is at -2.1 voxels in x and -2.7 in y (parabola through
  the 7 values around the peak; 116.5 at (-2, -2)). In z (5 x 5 mean, the nodes at least 4 planes inside their
  chunk): 109.9 one plane below, 112.3 at the node, 111.1 one plane above, 97.9 four planes either way.
- **On the image, coarse.** On the 1184 nm scale, 16 planes from z 713 to 5337 (62% of their pixels are 0,
  outside the tissue): 3.8% of the 17,242 nodes of those planes lie on a 0 pixel as mapped, 57% with x mirrored,
  15% with x and y swapped. (y or z mirrored: 4.8% and 7.5%; the tissue is nearly symmetric there, and the fine
  measurement is what excludes them.)
- **Edges.** In the 24 chunks the label holds 96,605 voxels for 7,921 nodes, of 11 to 52 neurons a chunk.
- **Harness.** `smoke` ok from an empty cache in 35 s, 101,190,435 bytes fetched (the zip, 101,187,739, and the
  info; the raw's chunk at the origin is not in the store and reads as 0); the one warning is the label dtype, which the record gives as `unknown`. `crop --n 4
  --seed 1` made 4 crops in 27 s (28 MB of raw chunks), no errors, 1 candidate rejected as unlabelled: the two
  crops placed on an annotation hold 94 pixels of 6 neurons (ids 544, 595, 652, 660, 820, 1034; z 3116) and 11
  pixels of 2 (z 4116), drawn along neurites on the preview; the two placed at random hold none. `verify`
  reports only `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (14 tests, not part of this directory since a
  snippet PR adds nothing outside it): nodes on `floor` of the mapping, with a `<scale>` other than 1 and with a
  `voxel_offset`; the urls in any order; edges against a dense sampling of every segment and a segment-box test
  of each further voxel; any region (ints, negative ints, slices, steps, reversed, empty, out of range) against
  the same part of the whole array; the lower id in a shared voxel and `uint32` ids; `members` and one id over
  two documents; a zip of `.nmx` as one url, with `nmx`, against the same by member glob, and no second request
  for a cached zip; deflated and stored members; a server without Range; `scale`; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
