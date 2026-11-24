-- One database per network mode (D-59). Runs only when the Postgres volume is first created;
-- for an existing volume use `make db-create MODE=<mode>`.
-- POSTGRES_DB creates agentic_bay_local; these are the others.
CREATE DATABASE agentic_bay_demo;
CREATE DATABASE agentic_bay_testnet;
CREATE DATABASE agentic_bay_test;
