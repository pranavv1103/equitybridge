import json

from app.main import DATABASE_PATH, ledger_service
from app.settlement import SettlementService


def main() -> None:
    service = SettlementService(DATABASE_PATH, ledger_service)
    results = service.process_pending()
    summary = {
        "processed": len(results),
        "settled": sum(job["state"] == "settled" for job in results),
        "retry": sum(job["state"] == "retry" for job in results),
        "dead_letter": sum(job["state"] == "dead_letter" for job in results),
    }
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()