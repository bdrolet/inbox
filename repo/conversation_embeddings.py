from typing import Any


def delete(conn: Any, message_id: str) -> None:
    conn.execute(
        "DELETE FROM conversation_message_embeddings WHERE message_id = %s::uuid",
        (message_id,),
    )
