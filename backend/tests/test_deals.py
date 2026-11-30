"""Deals (ADR-0018): proposals, acceptance, the legs, remainders and payment details.
Refusals first (kickoff rule 6): outside a deal, nobody sees or moves it."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from swap.deals import expire_due
from swap.models import Deal, DealLeg, Notification, Order, User
from tests.test_links import ALEX, GIO, NINO, WRITTEN, Headers, linked, person
from tests.test_orders import fixed, publish, want

Sessions = async_sessionmaker[AsyncSession]
TODAY = datetime.now(UTC).date()


class World:
    """Alex's order of up to 150 000 RUB for GEL or USD, open to Nino; Gio is a stranger."""

    def __init__(self, client: AsyncClient, sessions: Sessions) -> None:
        self.client = client
        self.sessions = sessions

    async def build(self, **order: Any) -> "World":
        self.alex = await person(self.client, ALEX)
        self.nino = await person(self.client, NINO)
        self.gio = await person(self.client, GIO)
        self.link = await linked(self.client, self.sessions, self.alex, NINO)
        self.order = await publish(self.client, self.alex, payout_methods=["bank", "cash"], **order)
        return self

    def proposal(self, **changes: Any) -> dict[str, Any]:
        return {
            "amount": "50000.00",
            "want_currency": "GEL",
            "give_method": "bank",
            "counter_method": "cash",
            **changes,
        }

    async def propose(
        self, headers: Headers | None = None, order_id: str | None = None, **changes: Any
    ) -> dict[str, Any]:
        response = await self.client.post(
            f"/api/v1/orders/{order_id or self.order['id']}/deals",
            json=self.proposal(**changes),
            headers=headers or self.nino,
        )
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    async def act(
        self, headers: Headers, deal: dict[str, Any] | str, path: str, **body: Any
    ) -> Any:
        deal_id = deal if isinstance(deal, str) else deal["id"]
        return await self.client.post(
            f"/api/v1/deals/{deal_id}/{path}", json=body or None, headers=headers
        )

    async def ok(self, headers: Headers, deal: dict[str, Any] | str, path: str, **body: Any) -> Any:
        response = await self.act(headers, deal, path, **body)
        assert response.status_code == 200, (path, response.text)
        return response.json()

    async def remaining(self) -> str:
        async with self.sessions() as db:
            order = await db.get(Order, uuid.UUID(self.order["id"]))
        assert order is not None
        return f"{order.amount_remaining}:{order.status}"

    async def told(self, kind: str) -> list[tuple[str, dict[str, str], str | None]]:
        async with self.sessions() as db:
            rows = await db.execute(
                select(User.first_name, Notification.params, Notification.target)
                .join(User, User.id == Notification.recipient_id)
                .where(Notification.type == kind)
                .order_by(Notification.created_at, WRITTEN)
            )
            return [(name, params, card) for name, params, card in rows]


@pytest.fixture
async def world(client: AsyncClient, sessionmaker: Sessions) -> World:
    return await World(client, sessionmaker).build()


# --- refused: outside a deal -----------------------------------------------------------


async def test_every_deal_endpoint_needs_a_session(client: AsyncClient) -> None:
    some = uuid.uuid4()
    paths = [
        ("POST", f"/api/v1/orders/{some}/deals"),
        ("GET", "/api/v1/deals"),
        ("GET", f"/api/v1/deals/{some}"),
        *(
            ("POST", f"/api/v1/deals/{some}/{action}")
            for action in (
                "accept",
                "decline",
                "withdraw",
                "cancel",
                "legs/1/sent",
                "legs/1/received",
                "cancel-request",
                "cancel-request/approve",
                "cancel-request/reject",
                "dispute",
                "resolve",
            )
        ),
    ]
    for method, path in paths:
        assert (await client.request(method, path)).status_code == 401, path


async def test_a_stranger_can_neither_see_nor_move_a_deal(world: World) -> None:
    deal = await world.propose()
    response = await world.client.get(f"/api/v1/deals/{deal['id']}", headers=world.gio)
    assert response.status_code == 404
    assert response.json()["code"] == "deal.not_found"
    for path, body in [
        ("accept", {}),
        ("decline", {}),
        ("withdraw", {}),
        ("cancel", {}),
        ("legs/1/sent", {}),
        ("legs/1/received", {}),
        ("cancel-request", {}),
        ("cancel-request/approve", {}),
        ("dispute", {"note": "?"}),
        ("resolve", {"outcome": "settled"}),
    ]:
        refused = await world.act(world.gio, deal, path, **body)
        assert refused.status_code == 404, path
        assert refused.json()["code"] == "deal.not_found"
    listed = await world.client.get("/api/v1/deals", headers=world.gio)
    assert listed.json() == []
    async with world.sessions() as db:
        stored = await db.get(Deal, uuid.UUID(deal["id"]))
    assert stored is not None
    assert stored.status == "proposed"


async def test_nobody_proposes_on_an_order_they_cant_see(world: World) -> None:
    response = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/deals", json=world.proposal(), headers=world.gio
    )
    assert response.status_code == 404
    assert response.json()["code"] == "order.not_found"


async def test_nobody_proposes_on_their_own_order(world: World) -> None:
    response = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/deals",
        json=world.proposal(give_method="cash"),
        headers=world.alex,
    )
    assert response.status_code == 409
    assert response.json()["code"] == "deal.own_order"


async def test_a_closed_order_takes_no_proposals(world: World) -> None:
    await world.client.post(f"/api/v1/orders/{world.order['id']}/close", headers=world.alex)
    response = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/deals", json=world.proposal(), headers=world.nino
    )
    assert response.status_code == 404


# --- refused: what a proposal may say --------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"amount": "9999.99"}, "deal.amount_range"),
        ({"amount": "150000.01"}, "deal.amount_range"),
        ({"want_currency": "EUR"}, "deal.unknown_want"),
        ({"give_method": "crypto"}, "deal.method_not_offered"),
        # Alex takes GEL in cash or by bank, not in crypto (QUESTIONS F2)...
        ({"counter_method": "crypto"}, "deal.method_not_accepted"),
        # ...and USD by bank alone (QUESTIONS L1).
        ({"want_currency": "USD", "counter_method": "cash"}, "deal.method_not_accepted"),
        # A card is a bank account now (QUESTIONS G3).
        ({"counter_method": "card"}, "validation_error"),
        ({"amount": 50000}, "validation_error"),
        ({"amount": "50000.001"}, "validation_error"),
        # No order between the transfers and no dates any more (QUESTIONS H1).
        ({"first": "proposer"}, "validation_error"),
        ({"my_due": str(TODAY)}, "validation_error"),
        ({"note": "x" * 501}, "validation_error"),
        # Payment details are no part of a deal any more (QUESTIONS G1).
        ({"receive_with": str(uuid.uuid4())}, "validation_error"),
        ({"extra": 1}, "validation_error"),
    ],
)
async def test_a_malformed_proposal_is_refused(
    world: World, changes: dict[str, Any], code: str
) -> None:
    response = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/deals",
        json=world.proposal(**changes),
        headers=world.nino,
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    async with world.sessions() as db:
        assert list(await db.scalars(select(Deal))) == []


# --- allowed: a whole deal --------------------------------------------------------------


async def test_a_deal_from_proposal_to_settled(world: World) -> None:
    deal = await world.propose()
    assert deal["status"] == "proposed"
    assert deal["role"] == "proposer"
    assert deal["rate"] == {
        "base": "GEL",
        "quote": "RUB",
        "value": "29.20",
        "source": None,
        "fetched_at": None,
    }
    first, second = deal["legs"]
    # Leg 1 is the proposer's own transfer, GEL cash to Alex; leg 2 the author's RUB. They
    # have no order and no dates (QUESTIONS H1).
    assert (first["payer"]["first_name"], first["currency"], first["amount"]) == (
        "Nino",
        "GEL",
        "1712.33",
    )
    assert first["method"] == "cash"
    assert (second["payer"]["first_name"], second["currency"], second["amount"]) == (
        "Alex",
        "RUB",
        "50000.00",
    )
    assert [leg["due_date"] for leg in deal["legs"]] == [None, None]
    assert await world.told("deal.proposed") == [
        (
            "Alex",
            {
                "name": "Nino B (@nino)",
                "number": str(world.order["number"]),
                "amount": "50000.00",
                "currency": "RUB",
                "counter_amount": "1712.33",
                "counter_currency": "GEL",
            },
            f"deal_{deal['id']}",
        )
    ]
    assert await world.remaining() == "150000.00:open"

    accepted = await world.ok(world.alex, deal, "accept")
    assert accepted["status"] == "accepted"
    assert accepted["accepted_at"] is not None
    assert await world.remaining() == "100000.00:open"  # FR-2.3
    assert [name for name, _, _ in await world.told("deal.accepted")] == ["Nino"]

    # The deal runs as accepted while the legs move (QUESTIONS H2).
    assert (await world.ok(world.nino, deal, "legs/1/sent"))["status"] == "accepted"
    assert [name for name, _, _ in await world.told("deal.sent")] == ["Alex"]
    assert (await world.ok(world.alex, deal, "legs/1/received"))["status"] == "accepted"
    assert (await world.ok(world.alex, deal, "legs/2/sent"))["status"] == "accepted"
    settled = await world.ok(world.nino, deal, "legs/2/received")
    assert settled["status"] == "settled"
    assert settled["closed_at"] is not None
    assert all(leg["sent_at"] and leg["received_at"] for leg in settled["legs"])
    assert [name for name, _, _ in await world.told("deal.settled")] == ["Alex"]
    assert [event["type"] for event in settled["events"]] == [
        "proposed",
        "accepted",
        "sent",
        "received",
        "sent",
        "received",
    ]
    assert await world.remaining() == "100000.00:open"


async def test_the_counter_amount_may_be_rounded_to_whole_units(world: World) -> None:
    deal = await world.propose(whole=True)
    first, second = deal["legs"]
    assert (first["payer"]["first_name"], first["currency"], first["amount"]) == (
        "Nino",
        "GEL",
        "1712.00",
    )
    assert (second["currency"], second["amount"]) == ("RUB", "50000.00")
    assert deal["whole"] is True


async def test_a_deal_in_one_currency_is_the_same_amount_both_ways(
    client: AsyncClient, sessionmaker: Sessions
) -> None:
    # RUB in cash for RUB by bank (QUESTIONS R1): no rate, and rounding changes nothing.
    world = await World(client, sessionmaker).build(
        amount_min="0", wants=[want("RUB", "RU", fixed("RUB", "RUB", "1"), ways=("bank",))]
    )
    deal = await world.propose(
        amount="1000.50", want_currency="RUB", give_method="cash", counter_method="bank", whole=True
    )
    first, second = deal["legs"]
    assert (first["payer"]["first_name"], first["currency"], first["amount"], first["method"]) == (
        "Nino",
        "RUB",
        "1000.50",
        "bank",
    )
    assert (second["payer"]["first_name"], second["currency"], second["amount"]) == (
        "Alex",
        "RUB",
        "1000.50",
    )
    assert second["method"] == "cash"
    assert {k: deal["rate"][k] for k in ("base", "quote", "value", "source")} == {
        "base": "RUB",
        "quote": "RUB",
        "value": "1",
        "source": None,
    }
    # Each side marks its own transfer, as in any deal.
    await world.ok(world.alex, deal, "accept")
    for headers, seq in ((world.nino, 1), (world.alex, 2)):
        await world.ok(headers, deal, f"legs/{seq}/sent")
    await world.ok(world.alex, deal, "legs/1/received")
    settled = await world.ok(world.nino, deal, "legs/2/received")
    assert settled["status"] == "settled"


async def test_a_deal_asks_no_payment_details_and_keeps_the_proposers_note(
    world: World,
) -> None:
    deal = await world.propose(counter_method="bank", note="  Т-Банк, по номеру телефона  ")
    assert deal["note"] == "Т-Банк, по номеру телефона"
    assert all("recipient" not in leg for leg in deal["legs"])
    # Accepting is one tap, whatever the ways are (QUESTIONS G1).
    accepted = await world.ok(world.alex, deal, "accept")
    assert (accepted["status"], accepted["note"]) == ("accepted", "Т-Банк, по номеру телефона")
    blank = await world.propose(amount="20000.00", note="   ")
    assert blank["note"] is None


# --- remainders (FR-2.3, Q-B5, Q-E2, Q-B9) ----------------------------------------------


async def test_accepting_until_too_little_is_left_fulfils_the_order(world: World) -> None:
    big = await world.propose(amount="145000.00")
    other = await world.propose(amount="10000.00")
    await world.ok(world.alex, big, "accept")
    # 5 000 RUB left, below the 10 000 minimum: the order is used up (Q-B5)...
    assert await world.remaining() == "5000.00:fulfilled"
    # ...and a proposal it can no longer cover is cancelled, and its proposer told (Q-E2).
    shown = await world.client.get(f"/api/v1/deals/{other['id']}", headers=world.nino)
    assert shown.json()["status"] == "cancelled"
    assert shown.json()["events"][-1]["reason"] == "order_short"
    assert [name for name, _, _ in await world.told("deal.proposal_closed")] == ["Nino"]


async def test_cancelling_an_accepted_deal_gives_its_amount_back(world: World) -> None:
    deal = await world.propose(amount="145000.00")
    await world.ok(world.alex, deal, "accept")
    assert await world.remaining() == "5000.00:fulfilled"
    await world.ok(world.nino, deal, "cancel")
    # Back to open, since 150 000 is above the minimum again (FR-2.3).
    assert await world.remaining() == "150000.00:open"
    assert [name for name, _, _ in await world.told("deal.cancelled")] == ["Alex"]


async def test_an_order_without_a_minimum_is_used_up_only_when_nothing_is_left(
    client: AsyncClient, sessionmaker: Sessions
) -> None:
    world = await World(client, sessionmaker).build(amount_min="0")
    # Any amount is a deal, a single rouble included (QUESTIONS F4).
    small = await world.propose(amount="1.00")
    await world.ok(world.alex, small, "accept")
    assert await world.remaining() == "149999.00:open"
    rest = await world.propose(amount="149999.00")
    await world.ok(world.alex, rest, "accept")
    assert await world.remaining() == "0.00:fulfilled"
    await world.ok(world.nino, rest, "cancel")
    assert await world.remaining() == "149999.00:open"


async def test_a_used_up_order_is_deleted_only_once_its_deal_is_over(world: World) -> None:
    deal = await world.propose(amount="145000.00")
    await world.ok(world.alex, deal, "accept")
    assert await world.remaining() == "5000.00:fulfilled"
    order = f"/api/v1/orders/{world.order['id']}"
    # Only what is finished can be deleted (QUESTIONS J3).
    refused = await world.client.delete(order, headers=world.alex)
    assert refused.status_code == 409
    assert refused.json()["code"] == "order.deals_running"
    await world.ok(world.nino, deal, "cancel")
    assert await world.remaining() == "150000.00:open"
    await world.client.post(f"{order}/close", headers=world.alex)
    assert (await world.client.delete(order, headers=world.alex)).status_code == 204


async def test_a_proposal_locks_the_market_rate_of_its_moment(
    client: AsyncClient, sessionmaker: Sessions
) -> None:
    world = await World(client, sessionmaker).build(wants=[want("GEL", "GE")])
    deal = await world.propose()
    # Coinbase's 1 GEL = 31,39 RUB, with its source and time (QUESTIONS G2, FR-3.5).
    assert {k: deal["rate"][k] for k in ("base", "quote", "value", "source")} == {
        "base": "GEL",
        "quote": "RUB",
        "value": "31.39",
        "source": "coinbase",
    }
    assert deal["rate"]["fetched_at"] is not None
    assert [leg["amount"] for leg in deal["legs"]] == ["1592.86", "50000.00"]
    # The deal keeps its own copy as a fixed rate: the market moving changes nothing.
    async with sessionmaker() as db:
        stored = await db.get(Deal, uuid.UUID(deal["id"]))
    assert stored is not None
    assert stored.rate_spec == {
        "v": 1,
        "type": "fixed",
        "quotes": [{"base": "GEL", "quote": "RUB", "value": "31.39"}],
    }


async def test_a_proposal_locks_its_own_currencys_rate(
    client: AsyncClient, sessionmaker: Sessions
) -> None:
    # GEL at the author's 29,20, USD at the market's (QUESTIONS J1).
    world = await World(client, sessionmaker).build(
        wants=[want("GEL", "GE", fixed("GEL", "RUB", "29.20")), want("USD", "GE")]
    )
    gel = await world.propose()
    assert gel["rate"]["value"] == "29.20"
    assert gel["rate"]["source"] is None
    usd = await world.propose(want_currency="USD")
    assert {k: usd["rate"][k] for k in ("base", "quote", "value", "source")} == {
        "base": "USD",
        "quote": "RUB",
        "value": "81.39",
        "source": "coinbase",
    }


async def test_without_a_market_rate_there_is_no_proposal(
    client: AsyncClient, sessionmaker: Sessions
) -> None:
    # KZT isn't in the recorded table, as when Coinbase has been away for a day.
    world = await World(client, sessionmaker).build(wants=[want("KZT", "KZ")])
    response = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/deals",
        json=world.proposal(want_currency="KZT"),
        headers=world.nino,
    )
    assert response.status_code == 503
    assert response.json()["code"] == "rate.unavailable"


async def orders_in(world: World, headers: Headers, scope: str) -> list[str]:
    listed = await world.client.get("/api/v1/orders", params={"scope": scope}, headers=headers)
    assert listed.status_code == 200
    return [order["id"] for order in listed.json()]


async def settle(world: World, deal: dict[str, Any], proposer: Headers | None = None) -> None:
    """Both transfers sent and received: the proposer's first, then Alex's."""
    proposer = proposer or world.nino
    for headers, path in (
        (proposer, "legs/1/sent"),
        (world.alex, "legs/1/received"),
        (world.alex, "legs/2/sent"),
        (proposer, "legs/2/received"),
    ):
        await world.ok(headers, deal, path)


async def test_an_order_whose_deal_runs_is_in_progress_for_its_sides_alone(
    world: World,
) -> None:
    deal = await world.propose(amount="145000.00")
    await world.ok(world.alex, deal, "accept")
    assert await world.remaining() == "5000.00:fulfilled"
    order_id = world.order["id"]
    # Gio, who had no part in it, has it nowhere (QUESTIONS P1).
    for scope in ("running", "history"):
        assert await orders_in(world, world.gio, scope) == []
    # Used up, but its deal runs: in progress for both sides, not finished.
    for headers in (world.alex, world.nino):
        assert await orders_in(world, headers, "running") == [order_id]
        assert await orders_in(world, headers, "history") == []
        card = (await world.client.get(f"/api/v1/orders/{order_id}", headers=headers)).json()
        assert (card["status"], card["running"]) == ("fulfilled", True)
    # «Мои» holds the open ones only.
    assert await orders_in(world, world.alex, "mine") == []


async def test_an_order_stays_in_the_history_of_both_sides_once_it_is_over(
    world: World,
) -> None:
    deal = await world.propose(amount="145000.00")
    await world.ok(world.alex, deal, "accept")
    await settle(world, deal)
    order_id = world.order["id"]
    # Nino can still open the order she dealt on, though it is no longer open to anyone
    # (QUESTIONS H4); Gio, who had no part in it, can't.
    seen = await world.client.get(f"/api/v1/orders/{order_id}", headers=world.nino)
    assert (seen.status_code, seen.json()["status"], seen.json()["running"]) == (
        200,
        "fulfilled",
        False,
    )
    hidden = await world.client.get(f"/api/v1/orders/{order_id}", headers=world.gio)
    assert hidden.status_code == 404
    for headers in (world.alex, world.nino):
        assert await orders_in(world, headers, "history") == [order_id]
        assert await orders_in(world, headers, "running") == []
    # «Мои» holds the open ones only; the finished one went to the history.
    assert await orders_in(world, world.alex, "mine") == []
    # Its card lists the deals on it, the finished ones as well.
    listed = await world.client.get(
        "/api/v1/deals", params={"scope": "all", "order_id": order_id}, headers=world.alex
    )
    assert [(d["id"], d["status"]) for d in listed.json()] == [(deal["id"], "settled")]


async def test_only_ones_own_running_deal_keeps_an_order_in_progress(
    client: AsyncClient, sessionmaker: Sessions
) -> None:
    world = await World(client, sessionmaker).build()
    await linked(world.client, world.sessions, world.alex, GIO)
    # Gio's deal ends; then Nino's takes the rest, and runs.
    first = await world.propose(world.gio, amount="50000.00")
    await world.ok(world.alex, first, "accept")
    await settle(world, first, world.gio)
    second = await world.propose(amount="100000.00")
    await world.ok(world.alex, second, "accept")
    assert await world.remaining() == "0.00:fulfilled"
    order_id = world.order["id"]
    # For Gio the order is over; for Alex and Nino it is in progress.
    assert await orders_in(world, world.gio, "running") == []
    assert await orders_in(world, world.gio, "history") == [order_id]
    card = (await world.client.get(f"/api/v1/orders/{order_id}", headers=world.gio)).json()
    assert card["running"] is False
    for headers in (world.alex, world.nino):
        assert await orders_in(world, headers, "running") == [order_id]
        assert await orders_in(world, headers, "history") == []


async def test_a_closed_order_is_in_progress_while_an_accepted_deal_runs(world: World) -> None:
    deal = await world.propose()
    await world.ok(world.alex, deal, "accept")
    closed = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/close", headers=world.alex
    )
    assert (closed.json()["status"], closed.json()["running"]) == ("closed", True)
    assert await orders_in(world, world.alex, "running") == [world.order["id"]]
    # Cancelled before anything was sent, the deal ends, and the closed order is over.
    await world.ok(world.nino, deal, "cancel")
    assert await orders_in(world, world.alex, "running") == []
    assert await orders_in(world, world.alex, "history") == [world.order["id"]]


async def test_a_proposal_alone_keeps_a_closed_order_in_sight_for_its_proposer(
    world: World,
) -> None:
    deal = await world.propose()
    await world.client.post(f"/api/v1/orders/{world.order['id']}/close", headers=world.alex)
    # Back from the cancelled proposal lands on the order, not on «не найдена».
    seen = await world.client.get(f"/api/v1/orders/{world.order['id']}", headers=world.nino)
    assert seen.json()["status"] == "closed"
    shown = await world.client.get(f"/api/v1/deals/{deal['id']}", headers=world.nino)
    assert shown.json()["status"] == "cancelled"


async def test_closing_an_order_cancels_its_proposals_but_not_its_deals(world: World) -> None:
    proposed = await world.propose()
    accepted = await world.propose(amount="20000.00")
    await world.ok(world.alex, accepted, "accept")
    await world.client.post(f"/api/v1/orders/{world.order['id']}/close", headers=world.alex)
    deals = {
        d["id"]: d["status"]
        for d in (
            await world.client.get("/api/v1/deals", params={"scope": "history"}, headers=world.nino)
        ).json()
    }
    assert deals == {proposed["id"]: "cancelled"}
    still = await world.client.get(f"/api/v1/deals/{accepted['id']}", headers=world.nino)
    assert still.json()["status"] == "accepted"


async def test_breaking_the_link_cancels_its_proposals_quietly(world: World) -> None:
    proposed = await world.propose()
    accepted = await world.propose(amount="20000.00")
    await world.ok(world.alex, accepted, "accept")
    await world.client.delete(f"/api/v1/links/{world.link}", headers=world.alex)
    # Both still see their deal, but nobody can propose again (Q-B9).
    gone = await world.client.get(f"/api/v1/deals/{proposed['id']}", headers=world.nino)
    assert gone.json()["status"] == "cancelled"
    assert gone.json()["events"][-1]["reason"] == "link_removed"
    kept = await world.client.get(f"/api/v1/deals/{accepted['id']}", headers=world.nino)
    assert kept.json()["status"] == "accepted"
    assert await world.told("deal.proposal_closed") == []  # a break tells nobody (ADR-0012)
    refused = await world.client.post(
        f"/api/v1/orders/{world.order['id']}/deals", json=world.proposal(), headers=world.nino
    )
    assert refused.status_code == 404


async def test_a_proposal_lapses_after_48_hours(world: World) -> None:
    deal = await world.propose()
    async with world.sessions() as db:
        await db.execute(update(Deal).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await db.commit()
    late = await world.act(world.alex, deal, "accept")
    assert late.status_code == 409
    assert late.json()["code"] == "deal.expired"
    async with world.sessions() as db:
        assert await expire_due(db) == 1
        await db.commit()
    shown = await world.client.get(f"/api/v1/deals/{deal['id']}", headers=world.alex)
    assert shown.json()["status"] == "expired"
    assert shown.json()["events"][-1]["actor_id"] is None  # the system did it
    assert [name for name, _, _ in await world.told("deal.expired")] == ["Nino"]


async def test_lists_show_ones_own_deals(world: World) -> None:
    active = await world.propose()
    done = await world.propose(amount="20000.00")
    await world.ok(world.alex, done, "decline")
    for headers in (world.alex, world.nino):
        open_ = await world.client.get("/api/v1/deals", headers=headers)
        assert [d["id"] for d in open_.json()] == [active["id"]]
        history = await world.client.get(
            "/api/v1/deals", params={"scope": "history"}, headers=headers
        )
        assert [d["id"] for d in history.json()] == [done["id"]]
    by_order = await world.client.get(
        "/api/v1/deals", params={"order_id": world.order["id"]}, headers=world.alex
    )
    assert [d["id"] for d in by_order.json()] == [active["id"]]


async def test_legs_are_stored_as_the_proposal_said(world: World) -> None:
    deal = await world.propose()
    async with world.sessions() as db:
        legs = list(
            await db.scalars(
                select(DealLeg)
                .where(DealLeg.deal_id == uuid.UUID(deal["id"]))
                .order_by(DealLeg.seq)
            )
        )
    assert [(leg.seq, leg.currency, str(leg.amount), leg.method) for leg in legs] == [
        (1, "GEL", "1712.33", "cash"),
        (2, "RUB", "50000.00", "bank"),
    ]
    assert [leg.due_date for leg in legs] == [None, None]
