import argparse
import asyncio

from app.database import SessionLocal
from app.services.gtfs import download_and_import


def main():
    parser = argparse.ArgumentParser(description="Import official GTFS ZIP into the local database")
    parser.add_argument("url", help="Official BKK GTFS ZIP URL (or set GTFS_URL in .env)")
    args = parser.parse_args()
    with SessionLocal() as db:
        result = asyncio.run(download_and_import(args.url, db))
    print({key: value for key, value in result.items() if key != "sha256"})
    print(f"Feed SHA-256: {result['sha256']}")


if __name__ == "__main__":
    main()
