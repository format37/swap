# 0044. An order may want back the currency it gives, as the same amount

Status: Accepted · Date: 2026-11-30 · Spec: §2, FR-2.1, FR-3.1; QUESTIONS R1; amends ADR-0016 and ADR-0004

## Context

An order gave one currency and took others, and ADR-0016's check refused one that wanted
its own back (`order.wants_own_currency`, «Взамен нельзя хотеть ту же валюту»). Nothing
else depended on it: the database has no such constraint, a deal's two transfers are told
apart by their number, and a wanted currency is looked up among the wanted ones only.

One currency changes hands in two forms as well: cash for a bank transfer, rubles in
Russia for rubles in Georgia. A link of the owner's joked that Swap lacks «одолжи
рубалёк», and the owner asked for «рубли за рубли», and the same for any currency (R1).

§2 keeps «проценты, кредиты, отсрочки как продукт» out. Two transfers of one currency
at a rate other than 1 would be interest by another name.

## Decision

**An order may want the currency it gives,** once, like any wanted currency (ADR-0026),
in any country and in any of the ways. The same country and the same way are allowed.

**The same currency is the same amount:**
- `_check` in `swap/orders.py` takes one rate for it: fixed, «1 X = 1 X». Anything else,
  the market's rate included, is 422 `rate.same_currency`.
- `convert` in `swap/rates.py` returns the amount as it is when both currencies are one,
  whatever the spec says, and rounds nothing, so «Округлить до целых» can't make the two
  transfers differ.
- A deal on it stores the rate like any other, 1, with no source.

**The app shows no rate for it.** The wizard has a line, «Та же валюта: курса нет, сумма
та же», where the rate, «Зафиксировать курс» and «Получите» would be, and asks the api
for neither a market rate nor a sum. The order's card, the deal's card, the shared text
and the proposal leave the rate out, and the proposal offers no rounding.

**Nothing is named a loan.** The deal is the usual one: two transfers, each marked sent
and received by its own side, in any order and with no dates (H1, H2).

## Consequences

- Swap still records what two people agreed and moves nothing. An order can't state
  interest, and the app has no terms, no schedule and no reminder for a debt.
- In a list such an order reads as a mirror, «1 000 ₽ RUB → 1 000 ₽ RUB»: a row has
  amounts and currencies only. Its card says the countries and the ways, and its note
  can say the rest.
- The CSV export writes such a deal's rate as «1 RUB = 1 RUB».
- `order.wants_own_currency` is gone, and so is its string.

## Alternatives considered

- **A loan as its own kind of deal,** with one transfer now, one later, and a due date.
  It is what §2 leaves out, and a second state machine for what the first already does.
- **Any rate for the same currency.** A premium for cash over a transfer is real, but
  the same field would hold interest, and the app couldn't tell the two apart.
- **Requiring the country or the way to differ.** It would refuse the case the owner
  asked for, and a rule about ways breaks when both sides offer several.
- **No stored rate for such a deal.** `deals.rate_*` are not null and every reader
  expects them; a rate of 1 costs nothing.
