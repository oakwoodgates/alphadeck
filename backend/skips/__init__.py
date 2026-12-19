"""Silent skips made visible: the registry of skip kinds and the tally a handler reports to.

A handler reports a skip to a ``SkipTally`` by kind and writes nothing; the caller at the edge decides
where each kind shows (``kinds.SkipKind.shows``). Pure and dependency-free (stdlib only), and outside
every editions ``ENGINE_SOURCES`` path, so any layer, the call assembler included, can import it without
moving the editions fingerprint.
"""
