"""
Creates a temp Edge profile with session cookies copied from live profile.
Run this while Edge is open — it reads the cookie DB and injects it into
a fresh Playwright profile.
"""
import os
import shutil
import sqlite3
import json
from pathlib import Path

SRC_PROFILE = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Edge" / "User Data" / "Default"
TEMP_PROFILE = Path(r"C:\Users\ema03\littlecat_automation\edge_profile")

def copy_profile_files():
    """Copy key profile files that don't need exclusive lock."""
    TEMP_PROFILE.mkdir(parents=True, exist_ok=True)
    default_dir = TEMP_PROFILE / "Default"
    default_dir.mkdir(exist_ok=True)

    # Files to copy (none require exclusive lock while Edge runs)
    files_to_try = [
        "Preferences",
        "Secure Preferences",
        "Web Data",
        "Bookmarks",
        "History",
        "Shortcuts",
        "Top Sites",
    ]

    copied = []
    for fname in files_to_try:
        src = SRC_PROFILE / fname
        dst = default_dir / fname
        try:
            shutil.copy2(src, dst)
            copied.append(fname)
        except Exception as e:
            print(f"  Skip {fname}: {e}")

    print(f"Copied {len(copied)} profile files: {copied}")

    # Try to copy cookies (usually locked — use WAL mode trick)
    cookie_src = SRC_PROFILE / "Network" / "Cookies"
    cookie_dst_dir = default_dir / "Network"
    cookie_dst_dir.mkdir(exist_ok=True)

    try:
        shutil.copy2(cookie_src, cookie_dst_dir / "Cookies")
        print("Copied Network/Cookies directly")
    except Exception:
        # Try reading via sqlite WAL
        try:
            # Connect in read-only mode
            conn = sqlite3.connect(f"file:{cookie_src}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row

            # Create new cookie DB at destination
            dst_conn = sqlite3.connect(str(cookie_dst_dir / "Cookies"))

            # Read schema from source
            schema_rows = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"
            ).fetchall()
            for row in schema_rows:
                try:
                    dst_conn.execute(row[0])
                except:
                    pass

            # Copy rows
            rows = conn.execute("SELECT * FROM cookies").fetchall()
            for row in rows:
                try:
                    placeholders = ",".join(["?" for _ in row])
                    dst_conn.execute(f"INSERT OR REPLACE INTO cookies VALUES ({placeholders})", tuple(row))
                except:
                    pass

            dst_conn.commit()
            dst_conn.close()
            conn.close()
            print(f"Copied {len(rows)} cookies via SQLite")
        except Exception as e:
            print(f"Cookie copy failed: {e}")
            print("Will launch fresh profile — may need to log in manually")

    return TEMP_PROFILE


if __name__ == "__main__":
    print(f"Source profile: {SRC_PROFILE}")
    print(f"Temp profile: {TEMP_PROFILE}")
    profile_path = copy_profile_files()
    print(f"\nProfile ready at: {profile_path}")
