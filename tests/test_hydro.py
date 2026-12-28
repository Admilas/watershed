import numpy as np

import hydro


def bowl_with_pit():
    """A cone falling to the south-east corner, with a closed pit and a flat."""
    rows, cols = np.mgrid[0:40, 0:40]
    z = 100.0 + (39 - rows) + (39 - cols)
    z[10, 10] = 0.0                      # a single-cell pit
    z[20:26, 5:15] = z[20:26, 5:15].min()  # a flat plateau
    return z


def drains_off_grid(fdir):
    """Every cell's flow path ends at an OUTLET cell (no loops, no sinks)."""
    nrows, ncols = fdir.shape
    for r0 in range(nrows):
        for c0 in range(ncols):
            r, c = r0, c0
            for _ in range(nrows * ncols):
                k = fdir[r, c]
                if k == hydro.OUTLET:
                    break
                assert k >= 0
                r, c = r + hydro.DR[k], c + hydro.DC[k]
            else:
                raise AssertionError(f"loop from {r0},{c0}")


def test_fill_removes_pits_and_flats():
    z = bowl_with_pit()
    valid = np.ones(z.shape, bool)
    filled = hydro.fill_depressions(z, valid)
    assert filled[10, 10] > z[10, 10]
    assert (filled >= z).all()
    fdir = hydro.flow_directions(filled, valid, 30.0, 30.0)
    drains_off_grid(fdir)


def test_accumulation_counts_everything_once():
    z = bowl_with_pit()
    valid = np.ones(z.shape, bool)
    fdir = hydro.flow_directions(hydro.fill_depressions(z, valid), valid, 30.0, 30.0)
    acc = hydro.accumulation(fdir)
    outlets = fdir == hydro.OUTLET
    assert acc[outlets].sum() == z.size
    assert acc.max() == acc[39, 39] or acc.max() == acc[outlets].max()


def test_upstream_of_corner_is_most_of_grid():
    z = bowl_with_pit()
    valid = np.ones(z.shape, bool)
    fdir = hydro.flow_directions(hydro.fill_depressions(z, valid), valid, 30.0, 30.0)
    acc = hydro.accumulation(fdir)
    mask = hydro.upstream_mask(fdir, 38, 38)
    assert mask.sum() == acc[38, 38]


def test_nodata_hole_acts_as_outlet():
    z = bowl_with_pit()
    valid = np.ones(z.shape, bool)
    valid[0:3, 0:3] = False
    fdir = hydro.flow_directions(hydro.fill_depressions(z, valid), valid, 30.0, 30.0)
    assert (fdir[~valid] == hydro.NODATA).all()
    assert hydro.accumulation(fdir)[~valid].sum() == 0


def test_east_west_cell_width_changes_direction():
    # A plane rising north and east by the same height per cell: with
    # square cells in metres the drop is steepest along the diagonal, but
    # when east-west cells are half as wide the eastward slope is twice as
    # steep and wins.
    rows, cols = np.mgrid[0:5, 0:5]
    z = 10.0 + cols - rows * 1.0  # rises east, rises north (row 0 is north)
    valid = np.ones(z.shape, bool)
    square = hydro.flow_directions(z, valid, 30.0, 30.0)[2, 2]
    narrow = hydro.flow_directions(z, valid, 15.0, 30.0)[2, 2]
    assert square == 3   # south-west
    assert narrow == 4   # west


def test_nearest_cell_uses_metres():
    cand = np.zeros((10, 10), bool)
    cand[5, 8] = True   # 3 columns east
    cand[8, 5] = True   # 3 rows south
    assert hydro.nearest_cell(cand, 5.5, 5.5, dx_m=10.0, dy_m=30.0) == (5, 8)
    assert hydro.nearest_cell(cand, 5.5, 5.5, dx_m=30.0, dy_m=10.0) == (8, 5)
