import os

# Tests import src.config (which opens the SQLite store under DATA_DIR)
# before any test body runs; default it to a scratch dir unless the
# caller already chose one via the environment.
os.environ.setdefault("COVER_DIR", "/tmp/null-store-bridge-tests")
