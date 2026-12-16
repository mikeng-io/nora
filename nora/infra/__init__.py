"""Keep adapters with different failure contracts in separate packages because a failed audit
append drops a message. Inject metrics because infrastructure cannot import observability.
"""
