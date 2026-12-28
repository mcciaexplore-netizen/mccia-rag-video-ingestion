
import os as _os
_os.environ["MCCIA_TESTING"] = "1"   # db.py then refuses to use the real Postgres (see db.url)
