-- Defense in depth: the reader role can only SELECT, only in schema public, and never sees customers.email.
\connect demo
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO askdb_reader;
GRANT SELECT ON categories, suppliers, products, orders, order_items, returns, payments, reviews,
                warehouses, inventory, marketing_campaigns TO askdb_reader;
GRANT SELECT (id, first_name, last_name, country, city, segment, signup_date) ON customers TO askdb_reader;
ALTER ROLE askdb_reader SET default_transaction_read_only = on;
ALTER ROLE askdb_reader SET statement_timeout = '5s';
