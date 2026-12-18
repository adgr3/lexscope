"""Download official DU lists to a new snapshot without touching source data."""

import argparse
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen


def refresh(output, year):
    output.mkdir(parents=True, exist_ok=True)
    for y in range(year, 1917, -1):
        path = output / f"{y}.json"
        if path.exists():
            continue
        time.sleep(0.65)
        with urlopen(
            Request(
                f"https://eli.gov.pl/api/acts/DU/{y}",
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Lexscope research snapshot",
                },
            ),
            timeout=45,
        ) as res:
            data = res.read()
        rows = json.loads(data)
        if rows["count"] != len(rows["items"]) or any(
            r["year"] != y for r in rows["items"]
        ):
            raise ValueError(f"Incomplete year {y}")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        print(y, len(rows["items"]), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("year", type=int)
    args = parser.parse_args()
    refresh(args.output, args.year)
