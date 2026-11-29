import sys
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app import db  # noqa: E402
from app.rag import ingest_history  # noqa: E402


def main() -> None:
    db.init_db()
    result = ingest_history()
    print(
        "mode={mode} count={count} message={message}".format(**result)
    )


if __name__ == "__main__":
    main()

