"""Profile-driven synthetic data generation engine.

Generates synthetic data directly from profiled statistics (quantile
sketches, category frequencies, FK fan-out distributions) with
deterministic seeded samplers — no ML training, linear scaling,
embarrassingly parallel batches.
"""
