CREATE TABLE IF NOT EXISTS regions(id INT PRIMARY KEY, name VARCHAR(40) UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS products(id INT PRIMARY KEY, sku VARCHAR(32) UNIQUE, name VARCHAR(80), category VARCHAR(32));
CREATE TABLE IF NOT EXISTS orders(
 id BIGINT PRIMARY KEY, region_id INT NOT NULL, paid_at DATETIME, payment_status VARCHAR(20),
 FOREIGN KEY(region_id) REFERENCES regions(id), INDEX(payment_status,paid_at), INDEX(region_id,paid_at)
);
CREATE TABLE IF NOT EXISTS order_items(
 id BIGINT PRIMARY KEY, order_id BIGINT NOT NULL, product_id INT NOT NULL, quantity INT NOT NULL CHECK(quantity>0),
 line_paid_amount DECIMAL(18,2) NOT NULL CHECK(line_paid_amount>=0), unit_cost_at_sale DECIMAL(18,2) NOT NULL CHECK(unit_cost_at_sale>=0),
 FOREIGN KEY(order_id) REFERENCES orders(id), FOREIGN KEY(product_id) REFERENCES products(id)
);
CREATE TABLE IF NOT EXISTS batches(id VARCHAR(30) PRIMARY KEY, start_date DATE, through_date DATE, missing JSON);
CREATE OR REPLACE DEFINER='da_view'@'localhost' SQL SECURITY DEFINER VIEW v_sales_lines AS
 SELECT o.id AS order_id,o.paid_at,r.name AS region,p.id AS product_id,p.name AS product,p.category,
 i.quantity,i.line_paid_amount AS sales,i.line_paid_amount-i.quantity*i.unit_cost_at_sale AS profit
 FROM orders o JOIN regions r ON o.region_id=r.id
 JOIN order_items i ON i.order_id=o.id JOIN products p ON p.id=i.product_id
 WHERE o.payment_status='paid' AND o.paid_at IS NOT NULL;
CREATE OR REPLACE DEFINER='da_view'@'localhost' SQL SECURITY DEFINER VIEW v_coverage AS SELECT id,start_date,through_date,missing FROM batches;
