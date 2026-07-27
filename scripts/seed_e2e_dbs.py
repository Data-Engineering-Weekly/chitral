#!/usr/bin/env python3
"""Seed Postgres + MySQL + MongoDB test databases for E2E verification."""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

USERS_ORDERS_PG = """
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS users;
CREATE TABLE users (
    user_id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    country TEXT
);
CREATE TABLE orders (
    order_id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    amount NUMERIC(10, 2) NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
);
INSERT INTO users (email, country) VALUES
    ('a@x.com', 'US'), ('b@x.com', 'DE'), ('c@x.com', 'US');
INSERT INTO orders (user_id, amount, status) VALUES
    (1, 10.00, 'open'), (1, 20.00, 'shipped'), (1, 30.00, 'shipped'), (2, 5.00, 'open');
"""

USERS_ORDERS_MY = """
SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS users;
SET FOREIGN_KEY_CHECKS = 1;
CREATE TABLE users (
    user_id INT AUTO_INCREMENT PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    country VARCHAR(50)
);
CREATE TABLE orders (
    order_id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    amount DECIMAL(10, 2) NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'open',
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);
INSERT INTO users (email, country) VALUES
    ('a@x.com', 'US'), ('b@x.com', 'DE'), ('c@x.com', 'US');
INSERT INTO orders (user_id, amount, status) VALUES
    (1, 10.00, 'open'), (1, 20.00, 'shipped'), (1, 30.00, 'shipped'), (2, 5.00, 'open');
"""


def seed_postgres(url: str) -> None:
    from urllib.parse import urlparse
    import psycopg2

    p = urlparse(url)
    conn = psycopg2.connect(
        host=p.hostname,
        port=p.port or 5432,
        user=p.username,
        password=p.password,
        dbname=p.path.lstrip("/"),
    )
    conn.autocommit = True
    with conn.cursor() as cur:
        for stmt in USERS_ORDERS_PG.strip().split(";"):
            s = stmt.strip()
            if s:
                cur.execute(s)
    conn.close()
    print("Postgres seeded:", url)


def seed_mysql(url: str) -> None:
    from urllib.parse import urlparse
    import pymysql

    p = urlparse(url)
    conn = pymysql.connect(
        host=p.hostname or "localhost",
        port=p.port or 3306,
        user=p.username,
        password=p.password,
        database=p.path.lstrip("/"),
    )
    try:
        with conn.cursor() as cur:
            for stmt in USERS_ORDERS_MY.strip().split(";"):
                s = stmt.strip()
                if s:
                    cur.execute(s)
        conn.commit()
    finally:
        conn.close()
    print("MySQL seeded:", url)


def seed_mongodb(url: str) -> None:
    from pymongo import MongoClient

    client = MongoClient(url, serverSelectionTimeoutMS=10_000)
    try:
        db = client["synthlayer_test"]
        db.drop_collection("users")
        db.drop_collection("orders")
        db["users"].insert_many([
            {"_id": 1, "email": "a@x.com", "country": "US", "is_active": True},
            {"_id": 2, "email": "b@x.com", "country": "DE", "is_active": False},
            {"_id": 3, "email": "c@x.com", "country": "US", "is_active": True},
        ])
        db["orders"].insert_many([
            {"_id": 1, "user_id": 1, "amount": 10.0, "status": "open"},
            {"_id": 2, "user_id": 1, "amount": 20.0, "status": "shipped"},
            {"_id": 3, "user_id": 1, "amount": 30.0, "status": "shipped"},
            {"_id": 4, "user_id": 2, "amount": 5.0, "status": "open"},
        ])
    finally:
        client.close()
    print("MongoDB seeded:", url)


if __name__ == "__main__":
    pg = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql://synthlayer:synthlayer@localhost:5433/synthlayer_test",
    )
    my = os.environ.get(
        "TEST_MYSQL_URL",
        "mysql://synthlayer:synthlayer@localhost:3307/synthlayer_test",
    )
    mongo = os.environ.get(
        "TEST_MONGODB_URL",
        "mongodb://synthlayer:synthlayer@localhost:27018/?authSource=admin",
    )
    seed_postgres(pg)
    seed_mysql(my)
    seed_mongodb(mongo)
