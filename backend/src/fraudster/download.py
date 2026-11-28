"""Download the free ledger + records zip for a dataset and unpack them.

    mise run download            # practice
    DATASET=final mise run download
"""

import gzip
import os
import shutil
import sys
import threading
import time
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
                    f.writelines(r.iter_bytes())

    with gzip.open(files["ledger"], "rb") as src, open(out / "ledger.csv", "wb") as dst:
        shutil.copyfileobj(src, dst)
    records = out / "records"
    if records.exists():
        shutil.rmtree(records)
    with zipfile.ZipFile(files["records"]) as z:
        z.extractall(records)
    print(f"Ready in {out}")


def download_records(dataset: str) -> None:
    """Only the records zip (policies, registry, disclosures...): unpacked to a temp folder, then moved into place."""
    s = settings()
    out = s.data_dir / dataset
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    target = raw / "records.zip"
    with httpx.Client(timeout=600, follow_redirects=True) as client, \
            client.stream("GET", f"{s.audit_clue_base}/api/{dataset}/downloads/records") as r:
        r.raise_for_status()
        with open(target, "wb") as f:
            f.writelines(r.iter_bytes())
    tmp = out / "records.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(target) as z:
        z.extractall(tmp)
    if (out / "records").exists():
        shutil.rmtree(out / "records")
    tmp.rename(out / "records")


_lock = threading.Lock()
_jobs: dict[str, threading.Thread] = {}
_failed_at: dict[str, float] = {}
RETRY_AFTER_S = 60


def ensure_records(dataset: str, wait: float = 0) -> bool:
    """Records for this dataset are on disk, or a background download is started (never raises: the Final's files
    may not be released yet; a failed download is retried on a later call, at most once a minute).
    wait: seconds to wait for a running download. Returns whether the records are there."""
    root = settings().data_dir / dataset / "records"
    if root.exists():
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    with _lock:
        job = _jobs.get(dataset)
        if not (job and job.is_alive()) and time.time() - _failed_at.get(dataset, 0) > RETRY_AFTER_S:
            def run() -> None:
                try:
                    download_records(dataset)
                except Exception as e:  # noqa: BLE001 - not released yet, network: try again later
                    _failed_at[dataset] = time.time()
                    print(f"records for {dataset} not available yet: {e}")
            job = _jobs[dataset] = threading.Thread(target=run, name=f"records-{dataset}", daemon=True)
            job.start()
    if wait and job:
        job.join(timeout=wait)
    return root.exists()


if __name__ == "__main__":
    download(sys.argv[1] if len(sys.argv) > 1 else settings().dataset)
