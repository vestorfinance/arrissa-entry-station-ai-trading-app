"""Load backend/.env into the environment and expose config."""
import os
from pathlib import Path

_envfile = Path(__file__).parent / ".env"
if _envfile.exists():
    for line in _envfile.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://davidrichchild@localhost:5432/arrissa"
)
JWT_SECRET = os.environ.get("JWT_SECRET", "dev-secret-change-me")
JWT_ALG = "HS256"
JWT_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days

FERNET_KEY = os.environ.get("FERNET_KEY", "")

# ── Arrissa Pay ───────────────────────────────────────────────────────────────
# The central payment service. These are the only payment credentials this app
# needs: no provider keys belong here any more, so a compromise of Entry Station
# cannot move money except as a signed request for a named amount.
ARRISSA_PAY_URL = os.environ.get("ARRISSA_PAY_URL", "")
ARRISSA_PAY_APP_KEY = os.environ.get("ARRISSA_PAY_APP_KEY", "")
ARRISSA_PAY_SIGNING_SECRET = os.environ.get("ARRISSA_PAY_SIGNING_SECRET", "")
ARRISSA_PAY_CALLBACK_SECRET = os.environ.get("ARRISSA_PAY_CALLBACK_SECRET", "")
# "atp" routes payments through Arrissa Pay; "legacy" keeps the old in-page
# provider pop-up. Set per environment, so a cut-over is a restart not a deploy.
BILLING_PROVIDER = os.environ.get("BILLING_PROVIDER", "legacy")
# Where the customer is returned to after paying.
PUBLIC_SITE_URL = os.environ.get("PUBLIC_SITE_URL", "https://entrystation.com")

# TradeLocker app-level developer/partner API key. Seeded once into admin_settings
# on startup if that row has none yet (see tradelocker.seed_dev_key_from_env).
TRADELOCKER_DEV_KEY = os.environ.get("TRADELOCKER_DEV_KEY", "")
