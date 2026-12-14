"""Deterministic friction mining behind ``kepos retro``: git history, gate logs, and agent transcripts.

Nothing here calls a model or the network. Transcript and log text is untrusted input: it is
only pattern-matched, and every string that leaves this package is passed through
:mod:`kepos.friction.redact`.
"""
