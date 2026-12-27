"""Check the publication candidate and existing Git commits without printing secrets."""
import os
import re
import subprocess
from pathlib import Path
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "provider token": re.compile(rb"(?:gsk_[A-Za-z0-9]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,})"),
    "GitHub token": re.compile(rb"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    "private key": re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "credential URL": re.compile(rb"(?:postgres(?:ql)?|rediss?)://[^\s/:@]+:[^\s/@]+@[^\s]+"),
}
SECRET_NAMES = ("DJANGO_SECRET_KEY", "JWT_SIGNING_KEY", "POSTGRES_PASSWORD",
                "OPENAI_API_KEY", "GROQ_API_KEY", "PAYMENT_WEBHOOK_SECRET", "DATABASE_URL",
                "REDIS_URL", "GH_TOKEN", "GITHUB_TOKEN", "RENDER_API_KEY")
PUBLIC_EXAMPLES = {"local-development-only-not-for-production", "local-development-only-password",
                   "whsec_aiopen_r2_test", "redis://localhost:6379/0", "redis://127.0.0.1:6379/0"}
# A clearly dummy connection URL used only by the parser test.
URL_EXAMPLE = b"postgresql://sample_user:sample_password@db.example.invalid:5432/sample_db"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    dotenv = dotenv_values(ROOT / ".env")
    values = {value.encode() for name in SECRET_NAMES for value in (dotenv.get(name), os.getenv(name))
              if value and len(value) >= 12 and value not in PUBLIC_EXAMPLES
              and not (name == "REDIS_URL" and "@" not in value)}
    candidates = set(git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")) - {""}
    findings = []

    def scan(path, body, source):
        if path == ".env" or (Path(path).name.startswith(".env.") and Path(path).name != ".env.example"):
            findings.append((source, path, "private environment file"))
        for value in values:
            if value in body:
                findings.append((source, path, "matches configured secret"))
        for name, pattern in PATTERNS.items():
            for match in pattern.finditer(body):
                if name == "credential URL" and match.group().rstrip(b'\"\')') == URL_EXAMPLE:
                    continue
                findings.append((source, path, name))

    for path in sorted(candidates):
        file = ROOT / path
        if file.is_file():
            scan(path, file.read_bytes(), "candidate")
    commits = git("rev-list", "--all").decode().splitlines()
    seen = set()
    for commit in commits:
        for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
            if not entry:
                continue
            meta, path = entry.split(b"\t", 1)
            sha = meta.split()[-1].decode()
            path = path.decode()
            if (sha, path) not in seen:
                seen.add((sha, path))
                scan(path, git("cat-file", "blob", sha), "history")
    for source, path, reason in sorted(set(findings)):
        print(f"{source}: {path}: {reason} (value redacted)")
    print(f"Scanned {len(candidates)} candidate files and {len(commits)} reachable commits; {len(set(findings))} findings.")
    return bool(findings)


if __name__ == "__main__":
    raise SystemExit(main())
