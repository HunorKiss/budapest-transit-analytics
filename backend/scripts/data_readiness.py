from app.core.config import get_settings
from app.database import SessionLocal
from app.services.readiness import compute_readiness, format_report


def main() -> None:
    with SessionLocal() as db:
        print(format_report(compute_readiness(db, get_settings())))


if __name__ == "__main__":
    main()
