-- Demo incident: from 14:00 UTC the checkout API starts writing orders with no
-- currency, and their payments fail. Run as a superuser. The mcp_reader role must
-- exist. Fails without changing anything if the tables already exist.
--   psql "$ADMIN_DATABASE_URL" -v ON_ERROR_STOP=1 -f demo/seed.sql
BEGIN;
SET LOCAL timezone = 'UTC';

CREATE TABLE orders (
    id          integer PRIMARY KEY,
    customer_id integer NOT NULL,
    total_cents integer NOT NULL,
    currency    text,
    status      text NOT NULL,
    created_at  timestamptz NOT NULL
);
CREATE TABLE payments (
    id         integer PRIMARY KEY,
    order_id   integer NOT NULL REFERENCES orders (id),
    status     text NOT NULL,
    error_code text,
    created_at timestamptz NOT NULL
);
CREATE TABLE error_events (
    id          serial PRIMARY KEY,
    service     text NOT NULL,
    http_status integer NOT NULL,
    message     text NOT NULL,
    occurred_at timestamptz NOT NULL
);

-- The incident starts at the latest 14:00 UTC that is at least an hour old.
CREATE TEMP TABLE incident ON COMMIT DROP AS
SELECT date_trunc('day', now() - interval '15 hours') + interval '14 hours' AS started_at;

-- One order a minute from two hours before the incident to one hour after.
-- After the start, three in four orders are missing the currency.
INSERT INTO orders
SELECT n,
       1000 + n % 37,
       1500 + (n * 733) % 9000,
       CASE WHEN n >= 120 AND n % 4 <> 0 THEN NULL ELSE 'EUR' END,
       CASE WHEN n >= 120 AND n % 4 <> 0 THEN 'payment_failed' ELSE 'paid' END,
       started_at + (n - 120) * interval '1 minute'
FROM incident, generate_series(0, 179) AS n;

-- Includes an unrelated background rate of declined cards.
INSERT INTO payments
SELECT id,
       id,
       CASE WHEN currency IS NULL OR id % 41 = 0 THEN 'failed' ELSE 'succeeded' END,
       CASE WHEN currency IS NULL THEN 'missing_currency'
            WHEN id % 41 = 0 THEN 'card_declined' END,
       created_at + interval '2 seconds'
FROM orders;

INSERT INTO error_events (service, http_status, message, occurred_at)
SELECT 'checkout-api', 500,
       format('POST /checkout failed for order %s: payment provider rejected request: currency is required', id),
       created_at + interval '3 seconds'
FROM orders WHERE currency IS NULL ORDER BY id;

INSERT INTO error_events (service, http_status, message, occurred_at)
SELECT 'search-api', 504, 'upstream timeout',
       started_at + (n - 100) * interval '1 minute'
FROM incident, generate_series(0, 150, 50) AS n;

GRANT USAGE ON SCHEMA public TO mcp_reader;
GRANT SELECT ON orders, payments, error_events TO mcp_reader;
ANALYZE orders, payments, error_events;
COMMIT;
