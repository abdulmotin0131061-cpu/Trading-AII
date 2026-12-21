"""Initialize only the Guardian-owned PostgreSQL database."""
from .audit_store import initialize_database
from .config import validate_settings


def main() -> None:
    validate_settings(require_database=True)
    initialize_database()
    print("Guardian audit schema initialized.")


if __name__ == "__main__":
    main()
