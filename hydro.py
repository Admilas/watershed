"""Terrain hydrology on a DEM grid: our own catchment engine.

Rows run north to south and columns west to east, as in a GeoTIFF. Every
step is a small numba kernel, so a 2000 x 2000 DEM takes a few seconds.

    filled = fill_depressions(dem, valid)     # Priority-Flood + epsilon
    fdir = flow_directions(filled, valid, dx_m, dy_m)
    acc = accumulation(fdir)
    mask = upstream_mask(fdir, row, col)

Method
------
Depressions and flats are removed in one pass with Priority-Flood + epsilon
(Barnes, Lehman & Mulla 2014): cells are flooded inward from the DEM edge
(and from any nodata holes) in order of elevation, and a cell that is not
higher than the cell that reached it is raised to the next representable
float above it. Every cell then has a strictly lower path to an edge, so
flats drain toward their spill point and no separate flat-resolution step
is needed.

Flow direction is D8 steepest descent on the filled surface, with the real
east-west cell width (it shrinks with cos(latitude) on a degree grid), so a
diagonal is not treated as the same length at 47 N as at the equator.
"""
from __future__ import annotations

import numba
import numpy as np

# Neighbour k, clockwise from east. The cell that drains into us from
# neighbour k points in direction OPPOSITE[k].
DR = np.array([0, 1, 1, 1, 0, -1, -1, -1], dtype=np.int64)
DC = np.array([1, 1, 0, -1, -1, -1, 0, 1], dtype=np.int64)
OUTLET = -1  # flows off the grid (or into nodata)
NODATA = -2


@numba.njit(cache=True)
def _heap_push(keys, vals, size, key, val):
    i = size
    keys[i] = key
    vals[i] = val
    while i > 0:
        parent = (i - 1) >> 1
        if keys[parent] <= keys[i]:
            break
        keys[parent], keys[i] = keys[i], keys[parent]
        vals[parent], vals[i] = vals[i], vals[parent]
        i = parent
    return size + 1


@numba.njit(cache=True)
def _heap_pop(keys, vals, size):
    key, val = keys[0], vals[0]
    size -= 1
    keys[0] = keys[size]
    vals[0] = vals[size]
    i = 0
    while True:
        left = 2 * i + 1
        if left >= size:
            break
        child = left
        if left + 1 < size and keys[left + 1] < keys[left]:
            child = left + 1
        if keys[i] <= keys[child]:
            break
        keys[child], keys[i] = keys[i], keys[child]
        vals[child], vals[i] = vals[i], vals[child]
        i = child
    return key, val, size


@numba.njit(cache=True)
def _fill(dem, valid):
    nrows, ncols = dem.shape
    filled = dem.astype(np.float64)
    seen = ~valid
    keys = np.empty(nrows * ncols, dtype=np.float64)
    vals = np.empty(nrows * ncols, dtype=np.int64)
    size = 0
    # Seed with every valid cell on the grid edge or next to nodata.
    for r in range(nrows):
        for c in range(ncols):
            if not valid[r, c]:
                continue
            edge = r == 0 or c == 0 or r == nrows - 1 or c == ncols - 1
            if not edge:
                for k in range(8):
                    if not valid[r + DR[k], c + DC[k]]:
                        edge = True
                        break
            if edge:
                seen[r, c] = True
                size = _heap_push(keys, vals, size, filled[r, c], r * ncols + c)
    while size > 0:
        z, idx, size = _heap_pop(keys, vals, size)
        r, c = idx // ncols, idx % ncols
        for k in range(8):
            rr, cc = r + DR[k], c + DC[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols or seen[rr, cc]:
                continue
            seen[rr, cc] = True
            if filled[rr, cc] <= z:
                filled[rr, cc] = np.nextafter(z, np.inf)
            size = _heap_push(keys, vals, size, filled[rr, cc], rr * ncols + cc)
    return filled


def fill_depressions(dem: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """DEM (float64) with pits, depressions and flats raised so every valid
    cell drains to the edge or to a nodata hole. Invalid cells are left as is."""
    return _fill(np.ascontiguousarray(dem, dtype=np.float64), np.ascontiguousarray(valid, dtype=np.bool_))


@numba.njit(cache=True)
def _flowdir(z, valid, dx, dy):
    nrows, ncols = z.shape
    diag = np.sqrt(dx * dx + dy * dy)
    dist = np.array([dx, diag, dy, diag, dx, diag, dy, diag])
    fdir = np.full((nrows, ncols), OUTLET, dtype=np.int8)
    for r in range(nrows):
        for c in range(ncols):
            if not valid[r, c]:
                fdir[r, c] = NODATA
                continue
            best, best_k = 0.0, -1
            for k in range(8):
                rr, cc = r + DR[k], c + DC[k]
                if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols or not valid[rr, cc]:
                    continue
                drop = z[r, c] - z[rr, cc]
                if drop > 0:
                    s = drop / dist[k]
                    if s > best:
                        best, best_k = s, k
            if best_k >= 0:
                fdir[r, c] = best_k
    return fdir


def flow_directions(filled: np.ndarray, valid: np.ndarray, dx_m: float, dy_m: float) -> np.ndarray:
    """D8 steepest-descent direction (0..7 clockwise from east) per cell;
    OUTLET where nothing is lower (edge cells), NODATA where invalid."""
    return _flowdir(np.ascontiguousarray(filled, dtype=np.float64),
                    np.ascontiguousarray(valid, dtype=np.bool_), float(dx_m), float(dy_m))


@numba.njit(cache=True)
def _accumulate(fdir):
    nrows, ncols = fdir.shape
    n = nrows * ncols
    indeg = np.zeros(n, dtype=np.int32)
    acc = np.zeros(n, dtype=np.int64)
    flat = fdir.ravel()
    for i in range(n):
        k = flat[i]
        if k >= 0:
            indeg[(i // ncols + DR[k]) * ncols + i % ncols + DC[k]] += 1
    stack = np.empty(n, dtype=np.int64)
    top = 0
    for i in range(n):
        if flat[i] != NODATA:
            acc[i] = 1
            if indeg[i] == 0:
                stack[top] = i
                top += 1
    while top > 0:
        top -= 1
        i = stack[top]
        k = flat[i]
        if k < 0:
            continue
        j = (i // ncols + DR[k]) * ncols + i % ncols + DC[k]
        acc[j] += acc[i]
        indeg[j] -= 1
        if indeg[j] == 0:
            stack[top] = j
            top += 1
    return acc.reshape(nrows, ncols)


def accumulation(fdir: np.ndarray) -> np.ndarray:
    """Number of cells (itself included) that drain through each cell."""
    return _accumulate(np.ascontiguousarray(fdir, dtype=np.int8))


@numba.njit(cache=True)
def _upstream(fdir, row, col):
    nrows, ncols = fdir.shape
    mask = np.zeros((nrows, ncols), dtype=np.bool_)
    stack = np.empty(nrows * ncols, dtype=np.int64)
    mask[row, col] = True
    stack[0] = row * ncols + col
    top = 1
    while top > 0:
        top -= 1
        r, c = stack[top] // ncols, stack[top] % ncols
        for k in range(8):
            rr, cc = r + DR[k], c + DC[k]
            if rr < 0 or cc < 0 or rr >= nrows or cc >= ncols or mask[rr, cc]:
                continue
            if fdir[rr, cc] == (k + 4) % 8:  # neighbour points back at us
                mask[rr, cc] = True
                stack[top] = rr * ncols + cc
                top += 1
    return mask


def upstream_mask(fdir: np.ndarray, row: int, col: int) -> np.ndarray:
    """Boolean mask of the cell (row, col) and every cell that drains to it."""
    return _upstream(np.ascontiguousarray(fdir, dtype=np.int8), int(row), int(col))


def nearest_cell(candidates: np.ndarray, row: float, col: float, dx_m: float, dy_m: float) -> tuple[int, int]:
    """The True cell of `candidates` nearest (in metres) to fractional (row, col)."""
    rs, cs = np.nonzero(candidates)
    if rs.size == 0:
        return int(row), int(col)
    d2 = ((rs + 0.5 - row) * dy_m) ** 2 + ((cs + 0.5 - col) * dx_m) ** 2
    i = int(np.argmin(d2))
    return int(rs[i]), int(cs[i])
