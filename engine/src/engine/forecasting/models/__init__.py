"""One module per model or model family. Every module here is imported by the registry.

A heavy or optional library is imported inside the model, not at the top of its module, so that
listing the models stays cheap.
"""
