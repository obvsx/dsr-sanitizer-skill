"""DSR-sanitizer v2: replace sensitive names in documents with case-tagged codes.

The engine is plain standard-library Python. Optional add-ons (pymorphy3,
natasha, defusedxml, mcp) are detected in `addons` and used when importable.
"""

__version__ = "2.0.0"
