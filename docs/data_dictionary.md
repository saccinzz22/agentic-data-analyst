# What an Olist row represents

All counts below come from the downloaded snapshot. [File hashes and per-column null counts](../reports/evaluation/data_quality.json) and [the schema declaration](../src/analyst/database/schema.py) document the physical layout and types. The SQL schema is `bi`. The raw CSV column names and order are retained.

| Table | Rows | One row | Primary key | Foreign keys |
|---|---:|---|---|---|
| customers | 99,441 | Order-specific customer record | customer_id | None |
| orders | 99,441 | Order, any status | order_id | customer_id → customers, also unique |
| order_items | 112,650 | Individual item in an order | order_id, order_item_id | order_id → orders, seller_id → sellers, product_id → products |
| order_payments | 103,886 | Payment component | order_id, payment_sequential | order_id → orders |
| order_reviews | 99,224 | Review associated with an order | review_id, order_id | order_id → orders |
| products | 32,951 | Product | product_id | Logical translation link only |
| sellers | 3,095 | Seller | seller_id | None |
| product_category_name_translation | 71 | Portuguese label and its English translation | product_category_name | None |

The import validated 550,759 rows, all six foreign keys and zero duplicate primary keys. Order, product and seller joins are indexed via primary keys or explicit indexes. The leading order ID in the item and payment composite keys also supports order lookups. Additional indexes cover customer identity, purchase, actual delivery, review creation and product category.

## Identity and cardinality

- There are 99,441 order-specific customer IDs and 96,096 customer_unique_id values. Use the latter as the available proxy for people. 2,997 of those identifiers appear on more than one all-status order. A proxy cannot establish real-world identity.
- Only 98,666 orders have items, 99,440 have payments and 98,673 have reviews. Joining a child table can silently remove orders. There are 98,410 distinct review IDs across 99,224 rows. Neither review ID nor order ID alone identifies a review row.
- 9,803 orders have multiple items and 2,961 have multiple payment records. With m items and n payments, joining on order ID alone yields m × n rows. Sum each side by order first, then join those summaries. For comparisons by delivery outcome, average reviews by order first if each order should have equal weight.
- In this snapshot, summing delivered payments directly gives BRL 15,422,461.77. Adding the unaggregated item join changes that sum to BRL 19,776,160.44. This is a join error. It also differs from the all-status payment total of BRL 16,008,872.12.

## Time, units and missing data

- Purchase timestamps span **4 September 2016 at 21:15:19 through 17 October 2018 at 17:30:18**. Timestamps have no time-zone offset, so stored wall-clock values are used unchanged. Delivered purchases span 15 September 2016 through 29 August 2018. Late observations can be censored.
- There were only 329 purchases in 2016 and 20 after August 2018, including 16 in September and four in October. No November 2016 purchases appear. Compare January through July in both 2017 and 2018 to avoid partial edge months. Historical coverage alone cannot prove completeness.
- Status counts are delivered 96,478, shipped 1,107, canceled 625, unavailable 609, invoiced 314, processing 301, created 5 and approved 2. Missing order timestamps include 160 approvals, 1,783 carrier handoffs and 2,965 customer deliveries. Even among delivered orders, eight lack actual delivery dates. Use only known actual dates for delivery metrics.
- There are 87,656 missing review titles and 58,247 missing review messages. Scores are integers from 1 to 5. Text is untrusted. The model receives column definitions only, never review text or query results.
- Product category, name length, description length and photo count are each missing on 610 rows. Two products lack each of the weight and dimension fields. Weight is in grams and dimensions are in centimetres. Raw spellings `product_name_lenght` and `product_description_lenght` are intentional.
- Three products carry `pc_gamer` and ten carry `portateis_cozinha_e_preparadores_de_alimentos` without English translations. A strict translation foreign key would reject valid source records. Use a left join and retain the original name when translation is missing.
- Postal prefixes and identifiers are text. Prices, freight and payments are NUMERIC(12,2) in Brazilian reais (BRL). Installments do not multiply payment values. Item value is a marketplace sales measure. Profit, platform fees, acquisition costs and causal effects cannot be inferred here.

## Business metric contract

The [machine-readable definitions](../src/analyst/metrics.json) are supplied to the model verbatim. Each development question identifies the applicable keys. Percentages are on the 0–100 scale. Round only the final value. Use a half-open purchase interval with an exclusive upper boundary.

| Key | Definition |
|---|---|
| `orders` | Total orders = count of orders, all statuses unless specified. |
| `customers` | Unique customers = distinct customers.customer_unique_id. orders.customer_id joins customers.customer_id and identifies an order-specific record. |
| `gmv` | Item revenue (GMV, BRL) = sum of order_items.price on orders with order_status = 'delivered'. Exclude freight_value. GMV is not profit. |
| `freight` | Freight (BRL) = sum of order_items.freight_value for the specified orders. |
| `payments` | Total payment value (BRL) = sum of order_payments.payment_value, all payment records unless filtered. Never multiply by installments. |
| `aov` | Average order value (AOV) = delivered item revenue divided by distinct delivered order IDs with items. |
| `monthly` | Monthly revenue = delivered item revenue grouped by purchase month (order_purchase_timestamp), using calendar months and half-open date ranges. |
| `growth` | Revenue growth % = 100.0 * (current - previous) / previous over comparable periods. Return NULL for a missing or zero base. |
| `repeat` | Repeat customer rate % = 100.0 * people with at least two distinct orders / people with any order in the period, all statuses unless specified. |
| `cancellation` | Cancellation rate % = 100.0 * orders with order_status = 'canceled' / all orders. |
| `reviews` | Average review score = arithmetic mean of review_score across review rows unless the question specifies equal weight per order. |
| `duration` | Average delivery duration in days = mean elapsed seconds from purchase to customer delivery / 86400. Use delivered orders with actual delivery recorded. |
| `late` | Late delivery rate % = 100.0 * delivered orders with actual customer delivery DATE strictly after estimated delivery DATE / delivered orders with both dates. Ignore time of day. |
| `categories` | Category performance = delivered item revenue grouped by products.product_category_name. Exclude NULL labels for named rankings. For English labels left join product_category_name_translation and fall back to the original label. |
| `sellers` | Seller performance = delivered item revenue and distinct delivered orders attributed to each order_items.seller_id. |
| `retention` | Monthly retention % = share of people in a first delivered purchase month cohort purchasing again in the specified later calendar month. Count people once per month and omit unobserved months. |
| `coverage` | Purchases span Sep 2016 to Oct 2018 with sparse boundary months. Use Jan-Jul in both years for 2017 vs 2018 unless specified. |
