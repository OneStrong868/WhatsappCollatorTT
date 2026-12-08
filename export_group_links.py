"""Export WhatsApp group invite URLs (one per line) to a plain text file."""

from __future__ import annotations

import argparse
import logging
import os
import threading
from pathlib import Path
from typing import Any

from neonize.client import NewClient
from neonize.events import ConnectedEv
from neonize.exc import GetGroupInviteLinkError

from config import load_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("export_group_links")


def collect_and_write_group_links(client: Any, output_path: Path) -> tuple[int, int]:
    """Fetch invite URLs for all joined groups and write them one per line.

    Returns (exported_count, skipped_count).
    """
    groups = client.get_joined_groups()
    urls: list[str] = []
    skipped = 0

    for grp in groups:
        gname = grp.GroupName.Name or str(grp.JID.User)
        try:
            url = client.get_group_invite_link(grp.JID, revoke=False)
            if url and url.startswith("https://"):
                urls.append(url.strip())
                logger.info("Exported: %s", gname)
            else:
                skipped += 1
        except GetGroupInviteLinkError as exc:
            skipped += 1
            logger.warning("Skipped '%s' (likely not an admin): %s", gname, exc)
        except Exception as exc:
            skipped += 1
            logger.warning("Skipped '%s': %s", gname, exc)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(urls) + ("\n" if urls else "")
    output_path.write_text(content, encoding="utf-8")
    return len(urls), skipped


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Back up WhatsApp group invite URLs to a .txt file (one URL per line)."
    )
    parser.add_argument(
        "-o",
        "--output",
        default="group_links.txt",
        help="Output .txt file path (default: group_links.txt)",
    )
    args = parser.parse_args()

    load_settings()
    db_path = Path(os.getenv("LOCAL_WA_DB_PATH", "whatsapp_local.sqlite3"))
    client = NewClient(str(db_path))
    connected = threading.Event()

    @client.event(ConnectedEv)
    def on_connected(_client: NewClient, _event: ConnectedEv) -> None:
        connected.set()

    conn_thread = threading.Thread(target=client.connect, daemon=True)
    conn_thread.start()

    logger.info("Connecting to WhatsApp (scan QR code if not already linked)...")
    connected.wait()

    out_path = Path(args.output)
    exported, skipped = collect_and_write_group_links(client, out_path)
    logger.info(
        "Done! Saved %d group URL(s) to %s (%d skipped).",
        exported,
        out_path,
        skipped,
    )


if __name__ == "__main__":
    main()
