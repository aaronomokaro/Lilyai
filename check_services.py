"""
Ping each external service and report PASS / FAIL.
Run from the repo root: python check_services.py
"""
import os, sys
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

results = {}

# ── Postgres ──────────────────────────────────────────────────────────────────
def check_postgres():
    import psycopg2
    url = os.environ["DATABASE_URL"]
    conn = psycopg2.connect(url)
    conn.close()

# ── Redis ─────────────────────────────────────────────────────────────────────
def check_redis():
    import redis
    r = redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=5)
    r.ping()

# ── Qdrant ────────────────────────────────────────────────────────────────────
def check_qdrant():
    from qdrant_client import QdrantClient
    client = QdrantClient(
        url=os.environ["QDRANT_URL"],
        api_key=os.environ["QDRANT_API_KEY"],
        timeout=10,
    )
    client.get_collections()

# ── Anthropic ─────────────────────────────────────────────────────────────────
def check_anthropic():
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    client.models.list()

# ── Voyage ────────────────────────────────────────────────────────────────────
def check_voyage():
    import voyageai
    client = voyageai.Client(api_key=os.environ["VOYAGE_API_KEY"])
    client.embed(["ping"], model="voyage-3-lite")

# ── AWS S3 ────────────────────────────────────────────────────────────────────
def check_s3():
    import boto3
    from botocore.exceptions import ClientError
    s3 = boto3.client(
        "s3",
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        region_name=os.environ.get("AWS_REGION", "eu-west-1"),
    )
    bucket = os.environ.get("AWS_S3_BUCKET", "lilyai-documents")
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code == "403":
            raise RuntimeError(f"Bucket '{bucket}' exists but credentials rejected (403)")
        elif code == "404":
            raise RuntimeError(f"Bucket '{bucket}' not found (404)")
        raise

checks = {
    "Postgres": check_postgres,
    "Redis":    check_redis,
    "Qdrant":   check_qdrant,
    "Anthropic":check_anthropic,
    "Voyage":   check_voyage,
    "S3":       check_s3,
}

WIDTH = max(len(k) for k in checks) + 2
for name, fn in checks.items():
    try:
        fn()
        results[name] = ("PASS", "")
    except Exception as e:
        results[name] = ("FAIL", str(e))

print("\n── Service Connectivity ─────────────────────────────")
for name, (status, msg) in results.items():
    icon = "✓" if status == "PASS" else "✗"
    line = f"  {icon}  {name:<{WIDTH}}{status}"
    if msg:
        line += f"  —  {msg}"
    print(line)
print()

if any(s == "FAIL" for s, _ in results.values()):
    sys.exit(1)
