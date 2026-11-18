"""Contract adapters: each class implements one plugin-API port by calling the existing code it wraps.

They change the shape the engine sees, not the behavior. The current adapters keep running the app; these are
what a plugin will be written against.
"""
