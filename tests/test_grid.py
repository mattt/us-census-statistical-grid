import pytest

from census_grid.grid import (
    Block,
    GridId,
    GridOrigin,
    block_first_sql,
    block_for_cell,
    block_index_sql,
    block_size_for_zoom,
    format_grid_id,
    grid_id_valid_sql,
    parse_grid_id,
)
from census_grid.regions import region_for_alias, region_for_prefix


def test_parse_grid_id():
    gid = parse_grid_id("CN_2934_4648")
    assert gid == GridId("CN", 2934, 4648)
    assert gid.region.alias == "CONUS"
    assert str(gid) == "CN_2934_4648"


@pytest.mark.parametrize(
    "value",
    [
        "CN_2934_464",
        "cn_2934_4648",
        "CN-2934-4648",
        "CN_2934_46480",
        "XX_0001_0001",
        "CN_0000_0001",
        "",
    ],
)
def test_parse_grid_id_rejects_malformed(value):
    with pytest.raises(ValueError):
        parse_grid_id(value)


def test_format_grid_id_pads_with_zeros():
    assert format_grid_id("PV", 33, 221) == "PV_0033_0221"
    assert format_grid_id("AK", 1, 9999) == "AK_0001_9999"


@pytest.mark.parametrize("row, col", [(0, 1), (1, 0), (10000, 1)])
def test_format_grid_id_rejects_out_of_range(row, col):
    with pytest.raises(ValueError):
        format_grid_id("CN", row, col)


def test_round_trip():
    for value in ["AK_1947_3673", "AS_0434_0366", "GC_0855_0201", "HM_1106_2437", "PV_0138_0404"]:
        gid = parse_grid_id(value)
        assert format_grid_id(gid.prefix, gid.row, gid.col) == value


def test_regions():
    assert region_for_alias("conus").prefix == "CN"
    assert region_for_prefix("PV").alias == "PRUSVI"
    with pytest.raises(ValueError):
        region_for_alias("XX")


def test_block_for_cell():
    # The northwest cell starts block (0, 0) at every size.
    assert block_for_cell(1, 1, 4) == Block(4, 0, 0)
    assert block_for_cell(4, 4, 4) == Block(4, 0, 0)
    assert block_for_cell(5, 4, 4) == Block(4, 1, 0)
    # The San Juan fixture: rows 33-36, columns 221-224 form one 4 by 4 block.
    blocks = {block_for_cell(r, c, 4) for r in range(33, 37) for c in range(221, 225)}
    assert blocks == {Block(4, 8, 55)}
    block = Block(4, 8, 55)
    assert (block.first_row, block.first_col) == (33, 221)
    assert block.contains(36, 224)
    assert not block.contains(37, 224)
    assert block_for_cell(36, 224, 1) == Block(1, 35, 223)


def test_block_for_cell_rejects_bad_input():
    with pytest.raises(ValueError):
        block_for_cell(0, 1, 2)
    with pytest.raises(ValueError):
        block_for_cell(1, 1, 0)


def test_block_size_for_zoom():
    assert [block_size_for_zoom(z, 9) for z in range(11)] == [
        512,
        256,
        128,
        64,
        32,
        16,
        8,
        4,
        2,
        1,
        1,
    ]


def test_blocks_nest():
    # Each block of 2n cells holds exactly four blocks of n cells.
    for size in (1, 2, 4, 8):
        for row in range(1, 40):
            for col in range(1, 40):
                inner = block_for_cell(row, col, size)
                outer = block_for_cell(row, col, size * 2)
                assert (inner.block_row // 2, inner.block_col // 2) == (
                    outer.block_row,
                    outer.block_col,
                )


def test_grid_origin():
    # PV_0033_0221 spans x 18380..19380, y 88880..89880 in the PRUSVI projection.
    origin = GridOrigin.from_cell(33, 221, 18380, 89880)
    assert origin == GridOrigin(-201620, 121880)
    assert origin.cell_bounds(33, 221) == (18380, 88880, 19380, 89880)
    assert origin.cell_bounds(33, 221, size=4) == (18380, 85880, 22380, 89880)


@pytest.mark.parametrize("size", [1, 2, 4, 512])
def test_block_sql_matches_block_for_cell(con, size):
    values = [1, 2, 3, 4, 5, 511, 512, 513, 1024, 1025]
    rows = con.execute(
        f"""
        SELECT v, {block_first_sql(block_index_sql("v", size), size)}
        FROM unnest({values}) AS t(v)
        """
    ).fetchall()
    assert rows == [(v, block_for_cell(v, v, size).first_row) for v in values]


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("PV_0033_0221", True),
        ("PV_0000_0221", False),
        ("PV_0033_0000", False),
        ("PV_033_0221", False),
        ("pv_0033_0221", False),
        ("", False),
        (None, False),
    ],
)
def test_grid_id_valid_sql(con, value, valid):
    result = con.execute(f"SELECT {grid_id_valid_sql('v')} FROM (SELECT ?::VARCHAR AS v)", [value])
    assert result.fetchone()[0] is valid
