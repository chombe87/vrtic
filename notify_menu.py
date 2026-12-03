"""Send a menu refresh notification after a successful commit and push."""

import argparse
import json
import os
from pathlib import Path
import smtplib
import ssl
from email.message import EmailMessage


RECIPIENTS = ["marjanovic87@gmail.com", "rodic.jovana.jovana@gmail.com"]


def send_notification(metadata_path: Path) -> bool:
    username = os.environ.get("SMTP_USERNAME")
    password = os.environ.get("SMTP_PASSWORD")
    if not username or not password:
        print("[mail] Slanje preskočeno: podesite SMTP_USERNAME i SMTP_PASSWORD.")
        return False

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    message = EmailMessage()
    message["Subject"] = f"Vrtić: ažuriran jelovnik za {metadata['month']:02d}.{metadata['year']}."
    message["From"] = username
    message["To"] = ", ".join(RECIPIENTS)
    message.set_content(
        "Podaci o jelovniku su ažurirani i uspešno sačuvani na GitHubu.\n\n"
        f"Vreme izmene izvorne stranice: {metadata.get('source_updated_at') or 'nije navedeno'}\n"
        f"Izvor: {metadata['sources']['page']}\n"
    )
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(username, password)
        refused = server.send_message(message)
        if refused:
            raise RuntimeError("Mejl nije prihvaćen za sve primaoce.")
    print("[mail] Obaveštenje poslato na obe adrese.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--metadata", type=Path, default=Path("data/metadata.json"))
    args = parser.parse_args()
    send_notification(args.metadata)
