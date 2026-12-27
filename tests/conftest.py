import os

os.environ.setdefault("JWT_SECRET", "short-test-secret")
os.environ.setdefault("MEDIA_SIGNING_SECRET", "test-signing-secret")
os.environ.setdefault("DATA_DIR", "/tmp/platform-training-server-tests")
