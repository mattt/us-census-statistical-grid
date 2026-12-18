"""Corrupt single tiles of a small archive, and check that `verify_tiles` fails."""

import gzip
import shutil
from collections.abc import Callable

import pytest
from conftest import GRID_YEAR, RELEASE, region_file
from mapbox_vector_tile.Mapbox import vector_tile_pb2
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import zxy_to_tileid
from pmtiles.writer import write

from census_grid import verify
from census_grid.db import connect
from census_grid.tiles import TileSettings, build_tiles
from census_grid.verify import Place, verify_tiles

pytestmark = pytest.mark.skipif(
    shutil.which("tippecanoe") is None or shutil.which("pmtiles") is None,
    reason="tippecanoe and pmtiles are not installed",
)

SETTINGS = TileSettings(RELEASE.label, GRID_YEAR, ["PRUSVI"])
# The place checks look at the fixture's 16 cells, in San Juan. At zoom 8, the center tile
# holds their four blocks of 2 by 2 cells.
PLACE = Place("the fixture cells", 18.42, -66.06)
CENTER = (8, 81, 114)
EAST = (8, 82, 114)

Tile = vector_tile_pb2.tile  # ty: ignore[missing-attribute]  # generated protobuf module
Edit = Callable[[dict[tuple[int, int, int], Tile]], None]


@pytest.fixture(autouse=True)
def place(monkeypatch):
    monkeypatch.setitem(verify.PLACES, "PRUSVI", PLACE)


@pytest.fixture(scope="module")
def archive(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("archive")
    con = connect()
    source = region_file(con, tmp_path)
    path = tmp_path / "grid.pmtiles"
    build_tiles(con, [source], RELEASE, GRID_YEAR, path, tmp_path / "work")
    return con, source, path


def _rewrite(source_path, target_path, edit: Edit, **header_changes) -> None:
    """Copy an archive, letting `edit` change the decoded tiles, keyed by (z, x, y),
    and setting the header fields in `header_changes`."""
    with source_path.open("rb") as f:
        reader = Reader(MmapSource(f))
        header, metadata = {**reader.header(), **header_changes}, reader.metadata()
        tiles = {}
        for zxy, data in all_tiles(reader.get_bytes):
            tile = Tile()
            tile.ParseFromString(gzip.decompress(data))
            tiles[zxy] = tile
    edit(tiles)
    with write(target_path) as writer:
        for zxy in sorted(tiles, key=lambda t: zxy_to_tileid(*t)):
            data = gzip.compress(tiles[zxy].SerializeToString(), mtime=0)
            writer.write_tile(zxy_to_tileid(*zxy), data)
        writer.finalize(header, metadata)


def _set(layer, feature, key: str, **value) -> None:
    """Point a feature's property `key` to a new value, such as `double_value=1.5`."""
    layer.values.add(**value)
    index = list(layer.keys).index(key)
    tags = feature.tags
    for i in range(0, len(tags), 2):
        if tags[i] == index:
            tags[i + 1] = len(layer.values) - 1


def _failed(con, source, path) -> list[str]:
    report = verify_tiles(con, path, [source], SETTINGS)
    return [message for ok, message in report.checks if not ok]


def test_unchanged_copy_passes(archive, tmp_path):
    con, source, path = archive
    copy = tmp_path / "copy.pmtiles"
    _rewrite(path, copy, lambda tiles: None)
    assert _failed(con, source, copy) == []


def _fractional(tiles):
    layer = tiles[(0, 0, 0)].layers[0]
    _set(layer, layer.features[0], "housing_unit_addresses", double_value=35748.5)


def _add_feature(grid_id: str) -> Edit:
    def edit(tiles):
        layer = tiles[CENTER].layers[0]
        feature = layer.features.add()
        feature.CopyFrom(layer.features[0])
        _set(layer, feature, "grid_id", string_value=grid_id)
        _set(layer, feature, "housing_unit_addresses", int_value=0)
        _set(layer, feature, "group_quarters_addresses", int_value=0)

    return edit


def _move_to_the_east(tiles):
    """Move one of the four features of the center tile to the tile east of it."""
    center = tiles[CENTER].layers[0]
    assert len(center.features) == 4
    east = tiles.setdefault(EAST, Tile())
    if not east.layers:
        east.layers.add().CopyFrom(center)
        del east.layers[0].features[:]
    # Copy the keys and values with the feature, so that its tags keep their meaning.
    layer = east.layers[0]
    layer.ClearField("keys")
    layer.ClearField("values")
    layer.keys.extend(center.keys)
    layer.values.extend(center.values)
    del layer.features[:]
    layer.features.add().CopyFrom(center.features[0])
    del center.features[0]


def _extent(tiles):
    tiles[CENTER].layers[0].extent = 8192


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (_fractional, "not an integer"),
        (_add_feature("PV_0001_0001"), "not expected"),
        (_add_feature("ZZ_0033_0221"), "another prefix"),
        (_move_to_the_east, "absent"),
        (_extent, "layer extents"),
    ],
    ids=["fractional", "unexpected-id", "other-prefix", "moved", "extent"],
)
def test_corrupted_tiles_fail(archive, tmp_path, edit, message):
    con, source, path = archive
    corrupt = tmp_path / "corrupt.pmtiles"
    _rewrite(path, corrupt, edit)
    failed = _failed(con, source, corrupt)
    assert any(message in m for m in failed), failed


def test_changed_header_fails(archive, tmp_path):
    con, source, path = archive
    with path.open("rb") as f:
        east = Reader(MmapSource(f)).header()["max_lon_e7"]
    corrupt = tmp_path / "corrupt.pmtiles"
    # Move the east bound 0.01 degrees; the tiles stay the same.
    _rewrite(path, corrupt, lambda tiles: None, max_lon_e7=east + 100_000)
    failed = _failed(con, source, corrupt)
    assert [m.split(" ")[0] for m in failed] == ["bounds"], failed
