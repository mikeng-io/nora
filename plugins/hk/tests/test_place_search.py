"""The government's map search: one place of a name in a town, or none."""

import pytest
from aiohttp import web
from nora_hk.grid import from_grid
from nora_hk.places import HKGovPlaceSearch


def _row(name, district, x=840894.9, y=836668.9, address="", english=""):
    return {"nameZH": name, "nameEN": english, "addressZH": address, "districtZH": district,
            "districtEN": "", "x": x, "y": y}


HALL = _row("自動心臟除顫器 - 柏樹燒烤場 CEDARBBQ", "大埔區", address="大埔汀角路1號")
ELSEWHERE = _row("柏樹燒烤場 CEDARBBQ", "屯門區", x=815000.0, y=830000.0)
GATE = _row("柏樹燒烤場 CEDARBBQ", "大埔區", x=840950.0)
SECOND = _row("Wi-Fi.HK 熱點位置: 柏樹燒烤場 CEDARBBQ", "大埔區", x=841200.0)
FACTORY = _row("柏樹燒烤場中央產製1廠", "大埔區", english="Cedar BBQ Central Processing Plant 1")
ON_THE_ROAD = _row("Cedar BBQ", "深水埗區", address="深水埗大埔道132號", english="Cedar BBQ")
OTHER_SHA = _row("Cedar BBQ", "油尖旺區", address="1 Austin Road, Tsim Sha Tsui, Tin Hall")


@pytest.mark.parametrize(("rows", "name", "town", "found"), [
    ([HALL], "Cedar BBQ", "大埔", True),
    ([HALL], "柏樹燒烤場", "大埔", True),
    ([HALL], "Cedar BBQ", "大埔, 香港", True),
    ([HALL], "Cedar BBQ", "新界大埔", True),
    ([HALL], "Cedar BBQ（大埔）", "大埔", True),
    ([_row("", "沙田區", address="Sha Tin", english="Cedar Hotel Sha Tin")],
     "Cedar Hotel Sha Tin", "Sha Tin", True),
    ([_row("Cedar BBQ", "九龍城區")], "Cedar BBQ", "九龍城, 九龍", True),
    ([HALL, GATE], "Cedar BBQ", "大埔", True),
    ([HALL, ELSEWHERE], "Cedar BBQ", "大埔", True),
    ([_row("香港柏樹公園", "南區"), _row("自動心臟除顫器 - 香港柏樹公園", "南區", x=836000.0)],
     "柏樹公園", "南區", True),
    ([_row("沙田大會堂", "沙田區")], "沙田大會堂", "沙田", True),
    ([_row("", "", address="1 Yuen Wo Road, Sha Tin", english="Town Hall")], "Town Hall",
     "Shatin", True),
    ([HALL, SECOND], "Cedar BBQ", "大埔", False),
    ([FACTORY], "Cedar BBQ", "大埔", False),
    ([FACTORY], "柏樹燒烤場", "大埔", False),
    ([ON_THE_ROAD], "Cedar BBQ", "大埔", False),
    ([OTHER_SHA], "Cedar BBQ", "Sha Tin", False),
    ([ELSEWHERE], "Cedar BBQ", "大埔", False),
    ([_row("大埔", "大埔區")], "Cedar BBQ", "大埔", False),
    ([], "Cedar BBQ", "大埔", False),
], ids=["by its latin half", "by its chinese half", "with the country",
        "with the region", "the town in the name too",
        "a name that has its town in it", "a town named like its region",
        "its gate and its counter",
        "the town decides", "the place itself before what hangs in it", "named after its town",
        "a town in one word", "two of them apart", "its factory", "its factory in chinese",
        "a road named after the town", "another town with the same words", "only in another town",
        "only the town", "nothing"])
async def test_a_place_is_found_only_when_one_fits(aiohttp_server, rows, name, town, found):
    asked = []

    async def answer(request):
        asked.append(dict(request.query))
        return web.json_response(rows)

    app = web.Application()
    app.router.add_get("/find", answer)
    server = await aiohttp_server(app)
    look = HKGovPlaceSearch(url=str(server.make_url("/find")), timeout_seconds=5)
    assert (await look(name, town) is not None) is found
    assert all(set(one) == {"q"} for one in asked)


@pytest.mark.parametrize(("name", "town", "asked"), [
    ("%Cedar [BBQ]", "大埔", ["Cedar BBQ 大埔", "CedarBBQ 大埔"]),
    ("Cedar", "Hong Kong", []), ("Cedar", " ", []), ("?!", "大埔", []),
], ids=["signs it cannot take", "only the country", "no town", "no name"])
async def test_only_a_name_and_a_town_are_asked_for(aiohttp_server, name, town, asked):
    said = []

    async def answer(request):
        said.append(request.query["q"])
        return web.json_response([])

    app = web.Application()
    app.router.add_get("/find", answer)
    server = await aiohttp_server(app)
    look = HKGovPlaceSearch(url=str(server.make_url("/find")), timeout_seconds=5)
    assert await look(name, town) is None
    assert said == asked


async def test_a_search_that_does_not_answer_is_not_nothing_found(aiohttp_server):
    server = await aiohttp_server(web.Application())
    look = HKGovPlaceSearch(url=str(server.make_url("/find")), timeout_seconds=5)
    with pytest.raises(OSError, match="did not answer"):
        await look("Cedar BBQ", "大埔")


@pytest.mark.parametrize(("grid", "world"), [
    # Three street addresses, as the government's address lookup gives them both ways.
    ((840669.0, 836839.0), (22.47106, 114.21964)),
    ((834752.0, 815898.0), (22.28196, 114.16216)),
    ((834140.0, 822136.0), (22.33829, 114.15622)),
])
def test_a_point_of_the_grid_is_where_the_government_says(grid, world):
    assert from_grid(*grid) == pytest.approx(world, abs=2e-5)
