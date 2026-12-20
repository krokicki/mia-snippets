# blend-neuromorph-layer-meshes-tiff-grid-i1584

A label only. Fills the **mesh objects of one Blender layer of a NeuroMorph `.blend` file** as one `zyx` label
of **instance ids** on the grid of the **image stack the meshes were drawn on** (one single-page grey TIFF per z
slice). Written for the aging mouse neuropil FIB-SEM deposit (Zenodo 4977350), where a mouse is one zip:

```
Mouse%201.zip
  Mouse 1/mouse1_dryad.blend          Blender 2.77, uncompressed, 395 MB (187 MB deflated): 726 meshes
  Mouse 1/Mouse1_stack/000.tif ...    280 slices of 831 x 831, uint8, ImageJ unit um
  Mouse 1/Readme_Mouse_1.rtf          which Blender layer holds which class
```

## Urls

Told apart by name, in any order; a url named twice counts once.

- **one `.blend`**, a plain url or a zip member. It is fetched whole: a deflated zip member cannot be read in
  part, and the blocks of a mesh lie all through the file.
- **the stack's `.tif` / `.tiff` files**: plain urls, zip members or a glob
  (`<zip>::Mouse 1/Mouse1_stack/*.tif`). Bind the raw's own urls. They are counted, and the first is opened for
  its rows, columns and resolution; no pixel is decoded.

## The .blend is read as data

Nothing in the file is run, and Blender is not needed. The snippet reads the 12-byte header (pointer size, byte
order, version), walks the table of file blocks, and takes the layout of every struct from the file's own `DNA1`
block, so no offset is assumed for a version. From that:

- `Object` blocks: name, type, the layer bits `lay`, the world matrix `obmat`, the mesh they point to;
- `Mesh` blocks: `MVert.co`, `MLoop.v`, `MPoly.loopstart / totloop`; a face of n corners is a fan of n - 2
  triangles (these files mix triangles and quads);
- the `Scene` block's custom properties (`IDProperty`), where NeuroMorph keeps the stack's geometry.

The file embeds a Python text (`Image_Mesh_Superposition.py`, the NeuroMorph tool). The snippet never reads
text blocks. A gzip or zstd compressed `.blend`, one of Blender 2.8 or later (collections, no layers), and a
mesh that keeps its faces the old way (`MFace`, before 2.63) are refused with an error that says so.

## The array

- **Axes** `zyx`, shape (number of slices, rows, columns), `uint16` (`uint32` from 65,536 objects), access
  `plane`.
- **Values**: 0 background, otherwise the id of one object: **id n is the n-th mesh object of the layer, by
  name**. `array.objects[n - 1]` is its name (`Axons00_E`, `d01s00a134b2_I`, `A010`).
- **Fill**: exact for voxel centres. The plane of slice k cuts every triangle into a segment, an object's
  segments close into outlines, and a pixel is inside when an odd number of outline crossings lie left of its
  centre on its row (even-odd). A row that an outline crosses an odd number of times is not closed there (a
  surface with a hole) and stays empty for that object; none was met on the middle slice of any of the 36
  layers of the deposit.
- **Checked against the surfaces**: filled through the whole stack, the voxels of each object that lies wholly
  inside the grid number 0.998 to 1.011 times the volume its surface encloses (13 objects of Mouse 1's layer
  12; 0.977 to 1.022 for 77 of Mouse 4's layer 11, median 1.000 in both).
- **Several objects at one voxel**: the one that encloses the least volume keeps it (the volume inside its
  surface, which takes the faces of a surface as wound one way, as the check above shows they are).
- **Cost**: `open_array` fetches the `.blend` and reads its tables (0.3 to 2 s once the file is staged; the fetch is the cost, 188 to 394 MB a file, deflated). The
  first `read` reads the layer's vertices and faces (up to 13.5 million triangles, 3 s); after that a plane
  costs no bytes, and `read` fills only the planes and the window asked for (a 256 x 256 box on 4 slices of the
  axons: 0.15 s).

## Where a mesh lies on the grid: from the file

Nothing outside the file documents the mapping, but the file states it. NeuroMorph keeps the stack's size in
the scene, in the unit of the mesh coordinates (micrometres), and the tool's code, which the same file embeds,
places the images from it:

```
scene properties   x_side, y_side, z_side      5.0, 5.0, 5.0 in all six files (the readme's "5x5x5 micrometers")
                   number_of_images            280, 468, 449, 304, 464, 268: the slice count of each stack
image k of N       on the plane z = k * z_side / (N - 1); x from 0 to x_side across the columns; an image
                   empty at (0, y_side, z) turned 180 degrees about x, so y runs down the rows and the last
                   row ends at y_side

column = x / (x_side / columns)
row    = rows + (y - y_side) / (x_side / columns)        = y / (y_side / rows) for these square images
slice  = z / (z_side / (N - 1))
voxel (slice k, row j, column i) = the id of the object enclosing (column i + 0.5, row j + 0.5) on the plane
                                   of slice k
```

Mesh coordinates are taken through each object's world matrix (`obmat`; 6 of Mouse 1's 729 objects have one
that is not the identity, and the mitochondria are children of an empty per class).

A scene without `x_side`, `y_side`, `z_side` is refused: the file then does not say where its meshes lie. A
stack whose slice count differs from the scene's `number_of_images` is refused too, with both numbers.

**Measured against the images**, since the record had the alignment as unknown. Mitochondria are dark, so the
mean grey inside a mitochondria label is compared with that of a ring of 6 pixels around it, on three or four
slices spread through z, for the mapping above and for the 15 other ways to flip z, y, x and swap y with x
(the slice read from the image flipped accordingly):

| mouse, layer | slices | inside - ring, mapping above | best other |
|---|---|---|---|
| 1, 11 axonal mito. | 40, 100, 139, 200 | -10.7 | -3.0 (y and x swapped) |
| 2, 11 | 50, 233, 400 | -11.8 | -6.9 |
| 3, 12 dendritic mito. | 60, 150, 224, 330 | -40.6 | -11.2 (z flipped) |
| 4, 12 | 20, 151, 250 | -8.1 | -4.4 |
| 5, 12 | 60, 231, 400 | -48.9 | -4.8 |
| 6, 11 | 30, 90, 133, 200 | -15.8 | -5.5 |

The file's mapping is the best in every mouse. Drawn on slice 139 of Mouse 1, the outlines of all three
mitochondria layers lie on the dark mitochondria. Shifting the image against the label of Mouse 1's layer 11
on that slice changes the grey inside by a few levels only (107.6 one slice before, 109.7 at the slice itself,
113.6 two after; 106.2 to 112.1 from 3 pixels left to 3 right), against the 8 to 49 levels that tell the mapping
from a flip: hand-drawn outlines may sit a slice or a membrane's width off the image, and the snippet applies
the file's own mapping without a correction.

## Voxel size

- **z**: `z_side / (N - 1)` in nm: 17.92, 10.71, 11.16, 16.50, 10.80, 18.73 nm for Mouse 1 to 6. It is the
  depth the authors entered for the stack (5 micrometres) over its slices, and the only z spacing any file of
  the deposit states; the TIFFs have none.
- **y, x**: the first slice's `XResolution` where its ImageJ metadata gives the unit as micrometres (6 nm for
  Mouse 1 and 2, 5 nm for Mouse 3 to 6); otherwise `x_side / columns`. The two differ by up to 0.3% (831 x 6 nm
  is 4.986 of the 5 micrometres); the fill uses `x_side / columns`, as the tool does.

## Param

`layer` (required): the Blender layer, 1 to 20, whose mesh objects are the label. **How it is chosen**, without
`harness describe`:

1. Bind the urls without `layer`. The error lists every layer the file has, with its number of mesh objects,
   the first of their names and the layer's empties:

   ```
   mouse1_dryad.blend has: layer 1: 279 mesh objects (Axons00_E, Axons01_E, ...); layer 2: 66 mesh objects
   (Dendrite02, ...); layer 3: 194 mesh objects (d01s00a134b2_I, ...); layer 11: 130 mesh objects (A010, ...);
   empties: mitochondria_axons; layer 12: 43 mesh objects (D001, ...); empties: mitochondria_dendrites;
   layer 13: 14 mesh objects (U008, ...); empties: mitochondria_other
   ```

2. Match them with the deposit's readme (`Readme_Mouse_<n>.rtf`, text: `harness describe --text`), which
   describes Blender's layer grid of two rows of ten squares: the first row is layers 1 to 10, the second 11
   to 20. Here "only the first three columns are populated": Axons, Dendrites, PSD (1, 2, 3) and Axonal,
   Dendritic, Other Mitochondria (11, 12, 13).

One label array per layer and per file; the binding's `label_key` carries the class.

## Limits

- The layers are filled as the file has them. Mouse 2's layer 1 holds an object named `Dendrite61` among its
  385, Mouse 5's layer 2 one named `axon052_E`; the readme says the reconstructions "might contain minor
  mistakes".
- Ids number the objects of one layer of one file. They are not shared between layers (a synapse's name
  `d01s00a134b2_I` names its dendrite, spine, axon and bouton, which the label does not carry) nor between
  mice.
- A layer with few objects is empty on most slices (Mouse 5's layer 13 has 5 objects).
- An outline that folds over itself, or a shell inside a shell, is filled by the even-odd rule.
- Meshes reach a little outside the stack (Mouse 1: x from -0.23, z to 5.04 of 5); what lies outside is cut.
- Modifiers are not applied: the stored mesh is filled (none of Mouse 1's objects has one).
- Memory: a layer's corners and triangles are held as 12 bytes each plus 8 a triangle (13.5 million triangles
  for Mouse 2's axons: about 0.4 GB), and the staged `.blend` is read from disk, not held.
