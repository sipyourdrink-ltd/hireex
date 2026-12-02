"""End-to-end test suite for the autonomous-discovery agent (A-18).

The suite stands up a clean Postgres + Redis + respx-mocked HTTP world
and drives a complete agent run through three ticks. Every external
upstream (OpenRouter, ATS APIs, schema.org careers pages, RSS feeds,
HN, YC) is intercepted via :mod:`respx`; no real network call is
made.
"""
