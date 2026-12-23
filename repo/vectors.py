def to_text(vec: list[float]) -> str:
    """A vector as pgvector's text form, e.g. "[0.5,1.0]", for a `%s::vector` parameter."""
    return "[" + ",".join(str(x) for x in vec) + "]"
