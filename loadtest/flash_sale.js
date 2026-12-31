// Flash sale: many buyers, few tickets. Each winner holds a ticket, then pays.
import http from 'k6/http';
import { Counter } from 'k6/metrics';

const BASE = __ENV.BASE_URL || 'https://flash-sale-engine-bqq3.onrender.com';
const TICKETS = 50;
const JSON_HEADERS = { headers: { 'Content-Type': 'application/json' }, timeout: '90s' };

const held = new Counter('tickets_held');
const paid = new Counter('tickets_paid');
const soldOut = new Counter('sold_out');
const errors = new Counter('unexpected_errors');

// 409 (sold out) is a correct answer, so k6 should not count it as a failure.
http.setResponseCallback(http.expectedStatuses(200, 409));

export const options = {
  scenarios: {
    sale: { executor: 'shared-iterations', vus: 50, iterations: 200, maxDuration: '3m' },
  },
  thresholds: {
    tickets_held: [`count==${TICKETS}`], // never oversell, never undersell
    tickets_paid: [`count==${TICKETS}`],
    unexpected_errors: ['count==0'],
  },
};

export function setup() {
  const res = http.post(
    `${BASE}/events`,
    JSON.stringify({ name: 'k6 load test', total_tickets: TICKETS }),
    JSON_HEADERS,
  );
  if (res.status !== 200) throw new Error(`Could not create event: ${res.status}`);
  return { eventId: res.json('id') };
}

export default function (data) {
  const buyer = `buyer-${__VU}-${__ITER}`;
  const hold = http.post(
    `${BASE}/events/${data.eventId}/hold?hold_seconds=600`,
    JSON.stringify({ buyer_id: buyer, quantity: 1, idempotency_key: `${data.eventId}-${buyer}` }),
    JSON_HEADERS,
  );
  if (hold.status === 409) return soldOut.add(1);
  if (hold.status !== 200) return errors.add(1);
  held.add(1);

  const pay = http.post(
    `${BASE}/orders/${hold.json('order_id')}/pay`,
    JSON.stringify({ buyer_id: buyer }),
    JSON_HEADERS,
  );
  if (pay.status === 200) paid.add(1);
  else errors.add(1);
}

export function teardown(data) {
  const left = http.get(`${BASE}/events/${data.eventId}`, { timeout: '90s' }).json('available_tickets');
  console.log(`Tickets left after the sale: ${left} of ${TICKETS}`);
}
