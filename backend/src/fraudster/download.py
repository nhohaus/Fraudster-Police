"""Download the free ledger + records zip for a dataset and unpack them.

    mise run download            # practice
    DATASET=final mise run download
"""

import gzip
import shutil
import sys
import zipfile

import httpx

from .config import settings


def download(dataset: str) -> None:
    s = settings()
    out = s.data_dir / dataset
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    files = {"ledger": raw / "ledger.csv.gz", "records": raw / "records.zip"}
    with httpx.Client(timeout=600, follow_redirects=True) as client:
        for file_id, target in files.items():
            url = f"{s.audit_clue_base}/api/{dataset}/downloads/{file_id}"
            print(f"GET {url}")
            with client.stream("GET", url) as r:
                r.raise_for_status()
                with open(target, "wb") as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)

    with gzip.open(files["ledger"], "rb") as src, open(out / "ledger.csv", "wb") as dst:
        shutil.copyfileobj(src, dst)
    records = out / "records"
    if records.exists():
        shutil.rmtree(records)
    with zipfile.ZipFile(files["records"]) as z:
        z.extractall(records)
    print(f"Ready in {out}")


if __name__ == "__main__":
    download(sys.argv[1] if len(sys.argv) > 1 else settings().dataset)
