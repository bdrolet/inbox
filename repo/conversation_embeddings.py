from typing import Any

from repo.vectors import to_text


def delete(conn: Any, message_id: str) -> None:
    conn.execute(
        "DELETE FROM conversation_message_embeddings WHERE message_id = %s::uuid",
        (message_id,),
    )


def store(conn: Any, message_id: str, vec: list[float]) -> None:
    conn.execute(
        """
        INSERT INTO conversation_message_embeddings (message_id, embedding)
        VALUES (%s::uuid, %s::vector)
        ON CONFLICT (message_id) DO UPDATE SET embedding = EXCLUDED.embedding, updated_at = now()
        """,
        (message_id, to_text(vec)),
    )
