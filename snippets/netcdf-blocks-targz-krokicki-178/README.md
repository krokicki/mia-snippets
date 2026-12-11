# netcdf-blocks-targz-krokicki-178

Reads one 3-D netCDF variable of a volume written by ANU's Mango (the tomography software behind many Digital
Rocks Portal datasets), as `zyx`. Exactly one URL per array, a plain URL or a zip member (`<zip>::<member>`),
which is either

- a **tar.gz of z blocks**: `<name>/block00000000.nc`, `block00000001.nc`, ..., each holding some planes of the
  volume. The blocks are stacked along z by what each says about itself: the global attributes `zdim_range`
  (first and last plane it holds) and `zdim_total` (planes of the volume); or
- **one `.nc` file** that holds the whole volume.

The file's first bytes say which it is (gzip, netCDF classic, HDF5); the name is not looked at. A block is

- **netCDF classic** (`CDF\x01`, 64-bit offset `CDF\x02`, `CDF\x05`): the header is parsed by the snippet (no
  netCDF package is on the allowlist, and none is needed: the variable lies in the file as one run of big-endian
  values), and of each plane only the rows a read asks for are read;
- **netCDF-4** (an HDF5 file): read with h5py, chunk by chunk.

Why it exists: `drp-425-bentheimer-sandstone-microct-minerals` is one zip whose tomograms are
`<S>_tomo.tar.gz` members holding netCDF classic blocks, and whose segmentations are `<S>_seg.tar.gz` members
holding netCDF-4 blocks, or for one sample a single `BHG0_seg.nc`. No snippet read a tar.gz inside a zip, netCDF
classic, or blocks to stack.

## How the bytes are reached

- `io.open(url)` where the file can be read by range (a plain URL, a *stored* zip member); `io.fetch(url)`, the
  file staged whole, for a *deflated* zip member or a server without Range. The example's zip deflates every
  member, so there the tar.gz is fetched whole at open (2.3 GB), and the snippet reads the staged file.
- A tar.gz has no index. The gzip stream is inflated from its first byte, **once**, and only **as far as a read
  has reached**. Every 8 MiB of inflated bytes the inflater's state is kept (a copy of the zlib object, with
  its 32 kB window), so a byte met before is reached again by inflating at most 8 MiB from the nearest state. Nothing
  inflated is written to disk; the last four 8 MiB pieces are held in memory. Several gzip members one after
  another are read as one stream, and bytes behind the last member that are not gzip are ignored.
- The tar is walked one member header at a time through the same stream. Opening reads the first block only
  (its header, or for netCDF-4 what h5py reads to open it). A later block is looked for when a read asks for a
  plane no block found so far holds, which inflates the archive up to that block.
- Read by range, the compressed bytes are asked of `io` in reads that double from 1 MiB to 32 MiB while they
  follow one another, so a look at the first block costs one cache block and a pass over the archive is several
  range requests at once.

Measured on the example's `BHG0_tomo.tar.gz` (2.32 GB, 3.0 GB inflated, six blocks): open 2.6 s; plane 0 at
once; the first read of the last plane 17 s (the one pass over the stream); any plane after that 45 ms; 200 MB
peak memory for the process.

## What the array is

- **Axes** `zyx`. The variable must have its dimensions in the order `<name>_zdim`, `<name>_ydim`,
  `<name>_xdim`, as Mango writes them (netCDF-4: the names of the HDF5 dimension scales); anything else is refused.
- **Shape** `(zdim_total, ydim, xdim)`, from the first block. Every block met later must have the same y and x,
  dtype and `zdim_total`, and planes no other block holds; else the read fails naming both.
- **Dtype**: the stored type in native byte order, **except** signed integers that hold unsigned values. netCDF
  classic has no unsigned 16-bit type, so Mango stores a tomogram's unsigned short values as `NC_SHORT` and names
  the type at the end of the file's `data_description` (`Raw reconstructed tomogram data <ushort>`). A signed
  variable is returned as the unsigned type of its width (the same bits) when the description ends in an
  unsigned C type of that width (`<ushort>` for int16, `<ubyte>`/`<uchar>` for int8, `<uint>` for int32), or
  when the variable has the netCDF attribute `_Unsigned = "true"`. A description of another width says nothing:
  the `segmented` (int8) blocks of the example kept their tomogram's `<ushort>` description and stay int8.
  In the example's BHG0 tomogram 11,081 voxels are negative when read as int16 (down to -32767): the brightest
  grains, which as uint16 are just above 32767.
- **Voxel size** from the global attributes `voxel_size_xyz` (x, y, z) and `voxel_unit` (`mm`, `um`, `nm`, ...),
  as nm; `None` when they are missing, the unit is not known or a value is not positive.
- **Access**: `chunk` for a chunked netCDF-4 variable, `plane` otherwise (a region costs about its plane).
- `valid_range` and `missing_value` attributes are not applied: values are returned as stored.

## Params

Neither param needs `harness describe`; an error at open lists the choices.

- `variable` (optional): the netCDF variable to read. Default: the file's only variable with three dimensions
  and a number type. Mango names it after the data: `tomo`, `segmented`, `phase`, ... A name that is not in the
  file, or no name where the file has several such variables, fails at open with the variables the first block
  has (name, dtype, dimensions with their lengths). Bind it by name when you know it, so the binding says what
  is read.
- `unsigned` (optional): `true` returns a variable stored as signed integers as the unsigned type of the same
  width, `false` returns it as stored. Leave it out: the default follows the file as described under *Dtype*.
  Set it only where the file's `data_description` is missing or wrong, on evidence (for example, a tomogram
  whose brightest voxels come out negative), and give the reason in the binding.

How to choose the URL: the tar.gz (or `.nc`) itself, as `harness list <zip>` names it. One sample per array:
the blocks of one tar.gz are one volume. A label is paired with the raw of the same sample; both must give the
same `zdim_total` and y/x.

## Known limits

- One tar.gz or one `.nc` per array. A glob of block files, a plain `.tar`, other compressions (`.tar.bz2`,
  `.tar.xz`) and a bare `.nc.gz` are not read. A single block file given alone is refused (its `zdim_range` is
  not the whole `zdim_total`).
- Blocks without `zdim_range`/`zdim_total` (not written by Mango) are not stacked: the open fails saying so.
  One `.nc` without them is read as the whole volume.
- A variable is one array of three dimensions in z, y, x order. Record variables (an unlimited z dimension) of
  a netCDF classic file, other dimension orders, and variables in HDF5 sub-groups are refused or not listed.
- Whether every plane up to `zdim_total` is held by some block is found out by reading: a plane no block of
  the archive holds fails at read with the blocks found.
- Cost of a tar.gz: every compressed byte up to the block that holds the plane (all of it when the member is
  deflated in its zip and has to be fetched), and one pass of inflating, about 180 MB of inflated data a
  second. The kept states stay in memory as long as the array lives (the process peaked at 200 MB after a pass
  over the example's 3 GB tomogram).
- A netCDF-4 block inside a tar.gz is read by h5py through the inflated stream, 8 MiB at a time; fine for the
  example's blocks of 1.4 to 5.4 MB, slow for a multi-GB block whose chunks lie scattered.
- A member of the tar that is sparse is refused; hard links and symlinks to blocks are not followed.

## Example

`examples/drp-425-bentheimer-sandstone-microct-minerals.yaml`: micro-CT of Bentheimer sandstone (Digital Rocks
Portal project 425), five samples in one 14.3 GB zip, every member deflated.

- raw `BHG0_tomo.tar.gz` (2,319,125,430 bytes): six netCDF classic blocks, `tomo` 200x1120x1120 `NC_SHORT`
  each (120 planes in the last), stacked to zyx 1120x1120x1120, uint16, voxel 2887.805 nm
  (`voxel_size_xyz` 0.0028878 mm).
- label `BHG0_seg.nc` (51,971,120 bytes): one netCDF-4 file, `phase` 1120x1120x1120 int8 in chunks of 160^3,
  values 1 (macro-pore), 2 (clay region) and 3 (quartz), `voxel_size_xyz` 2.887805 um. Same shape and the same
  `coordinate_origin_xyz` [419, 510, 454] as the tomogram; in the overlay of a crop the phase boundaries follow
  the grain edges.

`harness smoke`: ok, shapes 1120^3 for both, 2,372,134,070 bytes fetched, one warning (`raw 0: dtype uint16 is
not the record's ['int16']`, see *Dtype*). `harness crop --n 4` made 4 crops on plane 1119 (the last block) with
no rejection.

Checked against independent readers: 8 planes of the tomogram (0, 1, 199, 200, 650, 999, 1000, 1119) equal
Python's `tarfile` + `gzip` stream with the values cut out by a second header parser; regions of `BHG0_seg.nc`
equal h5py on the fetched file. Also read, though not bound: `BHG1_seg.tar.gz` (four netCDF-4 blocks of 360, 360,
360 and 160 planes, `segmented` int8 with the values 0 and 1, zyx 1240x1240x1240), 7 planes at the block
borders equal to h5py on the extracted blocks. Bound to its tomogram `BHG1_tomo.tar.gz` (four netCDF classic
blocks of 1.1 GB, zyx 1240x1240x1240 uint16) in a binding of its own, `harness smoke` is ok with 2,986,974,433
bytes fetched and `harness crop --n 4` made 4 crops on plane 1195 (the fourth block of both archives); in the
overlay the `segmented` outline follows the edge of a bright grain.

The four other samples are not in the example binding: each tomogram is a 2.97 to 2.98 GB fetch, and their
`*_seg.tar.gz` hold a 0/1 `segmented` variable, not the mineral phases the record describes for BHG0. The
example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
