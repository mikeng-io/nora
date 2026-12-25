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
GATE = _row("柏樹燒烤場入口 CEDARBBQ", "大埔區", x=840950.0)


@pytest.mark.parametrize(("rows", "search", "found"), [
    ([HALL], "CEDARBBQ 大埔", True),
    ([HALL], "大埔CEDARBBQ", True),
    ([HALL, GATE], "Cedar BBQ 大埔", True),
    ([HALL, ELSEWHERE], "CEDARBBQ 大埔", True),
    ([HALL, ELSEWHERE], "CEDARBBQ", False),
    ([ELSEWHERE], "CEDARBBQ 大埔", False),
    ([_row("大埔", "大埔區")], "CEDARBBQ 大埔", False),
    ([], "CEDARBBQ 大埔", False),
], ids=["one", "in one word", "its gate and its counter", "the town decides",
        "a name without a town",        "only in another town", "only the town", "nothing"])
async def test_a_place_is_found_only_when_one_fits(aiohttp_server, rows, search, found):
    asked = []

    async def answer(request):
        asked.append(dict(request.query))
        return web.json_response(rows)

    app = web.Application()
    app.router.add_get("/find", answer)
    server = await aiohttp_server(app)
    look = HKGovPlaceSearch(url=str(server.make_url("/find")), timeout_seconds=5)
    point = await look("Cedar BBQ", search)
    assert (point is not None) is found
    assert asked[0] == {"q": search} and all(set(one) == {"q"} for one in asked)


async def test_a_search_that_does_not_answer_is_not_nothing_found(aiohttp_server):
    server = await aiohttp_server(web.Application())
    look = HKGovPlaceSearch(url=str(server.make_url("/find")), timeout_seconds=5)
    with pytest.raises(OSError, match="did not answer"):
        await look("Cedar BBQ", "Cedar BBQ 大埔")


@pytest.mark.parametrize(("grid", "world"), [
    # Three street addresses, as the government's address lookup gives them both ways.
    ((840669.0, 836839.0), (22.47106, 114.21964)),
    ((834752.0, 815898.0), (22.28196, 114.16216)),
    ((834140.0, 822136.0), (22.33829, 114.15622)),
])
def test_a_point_of_the_grid_is_where_the_government_says(grid, world):
    assert from_grid(*grid) == pytest.approx(world, abs=2e-5)
