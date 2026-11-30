import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Me } from '../api/client'
import type { Order } from '../api/orders'
import { confirmAction, useMainButton, type MainAction } from '../telegram'
import { ALEX, deal, DEAL_ID, NINO } from '../test/deals'
import { fakeApi, json, problem } from '../test/api'
import { renderScreen } from '../test/render'
import { DealCard } from './DealCard'
import { ProposeDeal } from './ProposeDeal'

vi.mock('../telegram', () => ({
  useMainButton: vi.fn(),
  confirmAction: vi.fn(() => Promise.resolve(true)),
  copyText: vi.fn(() => Promise.resolve(true)),
  hapticNotify: vi.fn(),
  hapticSelect: vi.fn(),
}))

function mainButton(): MainAction | null {
  return vi.mocked(useMainButton).mock.lastCall?.[0] ?? null
}

function press() {
  act(() => {
    mainButton()?.onClick()
  })
}

function meOf(
  person: Pick<Me, 'id' | 'first_name' | 'last_name' | 'username' | 'photo_url' | 'score'>,
): Me {
  return {
    ...person,
    locale: 'ru',
    locale_chosen: false,
    telegram_locale: 'ru',
    tz: 'Asia/Tbilisi',
    notifications_off: false,
    muted_kinds: [],
    terms_accepted: true,
  }
}

const route = `/deals/${DEAL_ID}`
const path = '/deals/:id'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('the deal card', () => {
  it('says what to do next and shows both legs', async () => {
    fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () =>
        json(200, deal({ status: 'accepted', role: 'proposer' })),
    })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    expect(await screen.findByText(/Ваш ход: отправьте/)).toHaveTextContent(
      'Ваш ход: отправьте 1 712,33₾GEL',
    )
    expect(screen.getByText('Nino B → Alex')).toBeInTheDocument()
    expect(screen.getByText('Alex → Nino B')).toBeInTheDocument()
    expect(screen.getByText('Наличными при встрече')).toBeInTheDocument()
    expect(screen.getByText(/Курс зафиксирован при предложении/)).toHaveTextContent(
      '1 ₾GEL = 29,20 ₽RUB',
    )
    // Both marks at once, each on its own transfer (QUESTIONS H2); no dates (H1).
    expect(screen.getByRole('button', { name: 'Деньги отправлены' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Деньги получены' })).toBeInTheDocument()
    expect(mainButton()).toBeNull()
    expect(screen.queryByText(/^до /)).toBeNull()
    expect(screen.getByRole('button', { name: 'Отменить сделку' })).toBeInTheDocument()
  })

  it('says where a market rate came from, and when', async () => {
    const at = new Date()
    at.setHours(12, 0, 0, 0)
    const rate = {
      base: 'GEL',
      quote: 'RUB',
      value: '31.39',
      source: 'coinbase' as const,
      fetched_at: at.toISOString(),
    }
    fakeApi({ [`GET /api/v1/deals/${DEAL_ID}`]: () => json(200, deal({ rate })) })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    expect(await screen.findByText(/Курс зафиксирован при предложении/)).toHaveTextContent(
      '1 ₾GEL = 31,39 ₽RUB· по рынку Coinbase, 12:00',
    )
  })

  it('shows no rate when one currency goes both ways (R1)', async () => {
    const same = deal({
      status: 'accepted',
      rate: { base: 'RUB', quote: 'RUB', value: '1' },
      legs: deal().legs.map((leg) => ({ ...leg, currency: 'RUB', amount: '50000.00' })),
    })
    fakeApi({ [`GET /api/v1/deals/${DEAL_ID}`]: () => json(200, same) })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    expect(await screen.findByText(/Ваш ход: отправьте/)).toHaveTextContent(
      'Ваш ход: отправьте 50 000₽RUB',
    )
    expect(screen.queryByText(/Курс/)).toBeNull()
  })

  it('marks a transfer sent only once that is confirmed', async () => {
    const { served } = fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () => json(200, deal({ status: 'accepted' })),
      [`POST /api/v1/deals/${DEAL_ID}/legs/1/sent`]: () => json(200, deal({ status: 'accepted' })),
    })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    await screen.findByText(/Ваш ход/)
    vi.mocked(confirmAction).mockResolvedValueOnce(false)
    fireEvent.click(screen.getByRole('button', { name: 'Деньги отправлены' }))
    await waitFor(() => {
      expect(confirmAction).toHaveBeenCalledTimes(1)
    })
    expect(served).not.toContain(`POST /api/v1/deals/${DEAL_ID}/legs/1/sent`)
    expect(vi.mocked(confirmAction).mock.calls[0]?.[0]).toBe(
      'Отметить, что вы отправили 1\u00a0712,33 GEL? Отменить отметку нельзя.',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Деньги отправлены' }))
    await waitFor(() => {
      expect(served).toContain(`POST /api/v1/deals/${DEAL_ID}/legs/1/sent`)
    })
  })

  it('confirms a receipt before anything was marked sent, and says so in the journal', async () => {
    const received = deal({
      status: 'accepted',
      legs: deal().legs.map((leg) =>
        leg.seq === 2
          ? { ...leg, sent_at: '2026-10-22T11:00:00Z', received_at: '2026-10-22T11:00:00Z' }
          : leg,
      ),
      events: [
        ...deal().events,
        { type: 'accepted', actor_id: ALEX.id, at: '2026-10-22T10:30:00Z', to: 'accepted' },
        { type: 'received', actor_id: NINO.id, at: '2026-10-22T11:00:00Z', to: 'accepted', seq: 2 },
      ],
    })
    let current = deal({ status: 'accepted' })
    const { served } = fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () => json(200, current),
      [`POST /api/v1/deals/${DEAL_ID}/legs/2/received`]: () => {
        current = received
        return json(200, received)
      },
    })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    fireEvent.click(await screen.findByRole('button', { name: 'Деньги получены' }))
    await waitFor(() => {
      expect(served).toContain(`POST /api/v1/deals/${DEAL_ID}/legs/2/received`)
    })
    // What moved, in what and where, from the deal itself (QUESTIONS H3).
    expect(await screen.findByText(/Получено: 50/)).toHaveTextContent(
      'Получено: 50 000 RUB · Россия · Nino B',
    )
  })

  it('lets the author accept in one tap, with no payment details', async () => {
    let body: unknown = 'none'
    const { served } = fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () =>
        json(200, { ...deal({ role: 'acceptor' }), note: 'Переведу с Т-Банка' }),
      [`POST /api/v1/deals/${DEAL_ID}/accept`]: async (request) => {
        body = await request.text()
        return json(200, deal({ status: 'accepted', role: 'acceptor' }))
      },
    })
    renderScreen(<DealCard me={meOf(ALEX)} />, { route, path })
    expect(
      await screen.findByText('Новое предложение: примите его или отклоните'),
    ).toBeInTheDocument()
    // The proposer's word on the rest, such as which bank (QUESTIONS G3).
    expect(screen.getByText('Переведу с Т-Банка')).toBeInTheDocument()
    expect(mainButton()?.text).toBe('Принять')
    press()
    await waitFor(() => {
      expect(served).toContain(`POST /api/v1/deals/${DEAL_ID}/accept`)
    })
    expect(body).toBe('')
    expect(served).not.toContain('GET /api/v1/payment-methods')
  })

  it('keeps a refusal in sight above the main button', async () => {
    fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () => json(200, deal({ role: 'acceptor' })),
      [`POST /api/v1/deals/${DEAL_ID}/accept`]: () => problem(409, 'deal.expired'),
    })
    renderScreen(<DealCard me={meOf(ALEX)} />, { route, path })
    await screen.findByText('Новое предложение: примите его или отклоните')
    press()
    expect(await screen.findByRole('alert')).toHaveTextContent(/истекло/)
  })

  it.each<[string, Partial<Parameters<typeof deal>[0]>, boolean]>([
    ['its proposer, once it is over', { status: 'settled', role: 'proposer' }, true],
    ['nobody while it runs', { status: 'accepted', role: 'proposer' }, false],
    ['not its author, who deletes the order', { status: 'settled', role: 'acceptor' }, false],
  ])('offers deleting it for oneself to %s (J3)', async (_, changes, offered) => {
    const me = meOf(changes?.role === 'acceptor' ? ALEX : NINO)
    let deleted = false
    const { served } = fakeApi({
      // As the api does: gone once deleted.
      [`GET /api/v1/deals/${DEAL_ID}`]: () =>
        deleted ? problem(404, 'deal.not_found') : json(200, deal(changes)),
      [`DELETE /api/v1/deals/${DEAL_ID}`]: () => {
        deleted = true
        return new Response(null, { status: 204 })
      },
    })
    renderScreen(<DealCard me={me} />, { route, path })
    await screen.findByText(/История/)
    const button = screen.queryByRole('button', { name: 'Удалить у себя' })
    expect(Boolean(button)).toBe(offered)
    if (!button) return
    fireEvent.click(button)
    await waitFor(() => {
      expect(served).toContain(`DELETE /api/v1/deals/${DEAL_ID}`)
    })
    expect(confirmAction).toHaveBeenCalledWith(
      'Удалить сделку у себя? У второй стороны она останется. Вернуть её нельзя.',
      'Удалить у себя',
    )
    // Home, and never «Сделка не найдена» on the way (QUESTIONS M1).
    expect(await screen.findByTestId('elsewhere')).toHaveTextContent(/^\/$/)
    expect(screen.queryByText('Сделка не найдена.')).toBeNull()
  })

  it('lets the payee say where to pay, and the payer copy it (Q1)', async () => {
    const card = 'TBC 4276 1234 5678 9012, Alex'
    const legs = (details: string | null) =>
      deal().legs.map((one) => ({ ...one, details: one.seq === 1 ? card : details }))
    let sent: unknown = null
    const { served } = fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () =>
        json(200, deal({ status: 'accepted', legs: legs(sent ? 'Сбер 2202 2003' : null) })),
      [`PUT /api/v1/deals/${DEAL_ID}/legs/2/details`]: async (request) => {
        sent = await request.json()
        return json(200, deal({ status: 'accepted', legs: legs('Сбер 2202 2003') }))
      },
    })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    // Alex's card, on the leg Nino pays: hers to copy, not to change.
    expect(await screen.findByText(card)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Изменить' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Скопировать' }))
    expect(await screen.findByRole('button', { name: 'Скопировано' })).toBeInTheDocument()
    const { copyText } = await import('../telegram')
    expect(copyText).toHaveBeenCalledWith(card)
    // On the leg that pays her, she says where.
    fireEvent.click(screen.getByRole('button', { name: 'Указать реквизиты' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Реквизиты' }), {
      target: { value: ' Сбер 2202 2003 ' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Сохранить' }))
    await waitFor(() => {
      expect(served).toContain(`PUT /api/v1/deals/${DEAL_ID}/legs/2/details`)
    })
    expect(sent).toEqual({ details: 'Сбер 2202 2003' })
    expect(await screen.findByText('Сбер 2202 2003')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Изменить' })).toBeInTheDocument()
  })

  it('fixes the details once the transfer is sent (Q1)', async () => {
    const legs = deal().legs.map((one) =>
      one.seq === 2 ? { ...one, sent_at: '2026-10-22T11:00:00Z', details: 'Сбер 2202' } : one,
    )
    fakeApi({
      [`GET /api/v1/deals/${DEAL_ID}`]: () => json(200, deal({ status: 'accepted', legs })),
    })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    expect(await screen.findByText('Сбер 2202')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Изменить' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Указать реквизиты' })).toBeNull()
  })

  it('tells a stranger only that there is no such deal', async () => {
    fakeApi({ [`GET /api/v1/deals/${DEAL_ID}`]: () => problem(404, 'deal.not_found') })
    renderScreen(<DealCard me={meOf(NINO)} />, { route, path })
    expect(await screen.findByText('Сделка не найдена.')).toBeInTheDocument()
  })
})

describe('the proposal', () => {
  const ORDER: Order = {
    id: 'd0000000-0000-4000-8000-000000000001',
    number: 17,
    author: ALEX,
    mine: false,
    give_currency: 'RUB',
    give_country: 'RU',
    amount_min: '10000.00',
    amount_max: '150000.00',
    amount_remaining: '150000.00',
    available_from: '2026-10-22',
    available_until: '2099-11-05',
    payout_methods: ['bank', 'cash'],
    wants: [
      {
        currency: 'GEL',
        country: 'GE',
        rate_spec: {
          v: 1,
          type: 'fixed',
          quotes: [{ base: 'GEL', quote: 'RUB', value: '29.20' }],
        },
        receive_methods: ['cash', 'crypto'],
      },
    ],
    note: null,
    status: 'open',
    running: false,
    repeat_day: null,
    created_at: '2026-10-22T10:00:00Z',
    visibility: null,
  }

  it('starts at all that remains, and sends exactly what was chosen', async () => {
    let sent: unknown
    const { served } = fakeApi({
      [`GET /api/v1/orders/${ORDER.id}`]: () => json(200, ORDER),
      'POST /api/v1/quote': () =>
        json(200, {
          amount: '1712.33',
          rate: { base: 'GEL', quote: 'RUB', value: '29.20', source: null, fetched_at: null },
        }),
      [`POST /api/v1/orders/${ORDER.id}/deals`]: async (request) => {
        sent = await request.json()
        return json(201, deal())
      },
    })
    renderScreen(<ProposeDeal />, {
      route: `/orders/${ORDER.id}/propose`,
      path: '/orders/:id/propose',
    })
    const amount = await screen.findByRole('textbox', { name: 'Сколько вы хотите получить' })
    // All that remains, unless the proposer wants less (QUESTIONS G4).
    expect(amount).toHaveValue('150\u00a0000')
    fireEvent.change(amount, { target: { value: '50 000' } })
    await waitFor(() => {
      expect(document.body).toHaveTextContent('Взамен вы отдаёте 1 712,33₾GEL')
    })
    fireEvent.click(screen.getAllByRole('button', { name: 'Банк' })[0] as HTMLElement)
    // Card or not, no payment details are asked for (QUESTIONS G1).
    expect(screen.queryByRole('radio', { name: /•••/ })).toBeNull()
    fireEvent.click(screen.getAllByRole('button', { name: 'Наличные' })[1] as HTMLElement)
    fireEvent.change(screen.getByRole('textbox', { name: 'Комментарий, по желанию' }), {
      target: { value: 'Переведу с Т-Банка' },
    })
    // Only the ways Alex is paid are offered for the other currency (F2).
    expect(screen.getAllByRole('button', { name: 'Банк' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: 'Крипто' })).toHaveLength(1)
    expect(mainButton()?.text).toBe('Отправить предложение')
    press()
    expect(await screen.findByTestId('elsewhere')).toHaveTextContent(`/deals/${DEAL_ID}`)
    expect(sent).toMatchObject({
      amount: '50000',
      want_currency: 'GEL',
      whole: false,
      give_method: 'bank',
      counter_method: 'cash',
      note: 'Переведу с Т-Банка',
    })
    expect(sent).not.toHaveProperty('receive_with')
    expect(served).not.toContain('GET /api/v1/payment-methods')
  })

  it('offers no rounding and names no rate for the given currency back (R1)', async () => {
    const same: Order = {
      ...ORDER,
      wants: [
        {
          currency: 'RUB',
          country: 'GE',
          rate_spec: { v: 1, type: 'fixed', quotes: [{ base: 'RUB', quote: 'RUB', value: '1' }] },
          receive_methods: ['cash'],
        },
      ],
    }
    fakeApi({
      [`GET /api/v1/orders/${ORDER.id}`]: () => json(200, same),
      'POST /api/v1/quote': () =>
        json(200, {
          amount: '150000.00',
          rate: { base: 'RUB', quote: 'RUB', value: '1', source: null, fetched_at: null },
        }),
    })
    renderScreen(<ProposeDeal />, {
      route: `/orders/${ORDER.id}/propose`,
      path: '/orders/:id/propose',
    })
    await waitFor(() => {
      expect(document.body).toHaveTextContent('Взамен вы отдаёте 150 000₽RUB')
    })
    expect(screen.queryByRole('switch', { name: 'Округлить до целых' })).toBeNull()
    expect(screen.getByText(/^Предложение действует 48 часов/)).toHaveTextContent(
      /^Предложение действует 48 часов\.$/,
    )
  })

  it('says what is missing in sight, instead of sending', async () => {
    const { served } = fakeApi({
      [`GET /api/v1/orders/${ORDER.id}`]: () => json(200, ORDER),
    })
    renderScreen(<ProposeDeal />, {
      route: `/orders/${ORDER.id}/propose`,
      path: '/orders/:id/propose',
    })
    fireEvent.change(await screen.findByRole('textbox', { name: 'Сколько вы хотите получить' }), {
      target: { value: '5000' },
    })
    press()
    // Above the main button, not below the fold where it went unseen (QUESTIONS G5).
    expect(await screen.findByRole('alert')).toHaveTextContent(/не меньше минимума заявки/)
    expect(served).not.toContain(`POST /api/v1/orders/${ORDER.id}/deals`)
  })
})
