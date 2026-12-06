"""Signs new wheel versions of configured PyPI packages and uploads the detached signature to
Forgejo's generic package registry under <package>-sig/<version>/<wheel filename>.sig.

Runs on a schedule (package-signing-reconciler-cronjob.yaml), same reconciler-over-webhook
reasoning as reconcile_ci_integrations.py - no GitHub Actions call-in needed, avoids any new
publicly-reachable endpoint, and the signing key never leaves this namespace.

Deliberately NOT Sigstore/keyless: these are internal-only releases, meant to be verifiable
only by someone who already trusts ITlusions' own CA - a public, independently-auditable
transparency log (Rekor) is the wrong fit for that, even self-hosted. Signs with cosign's
sign-blob against a plain PEM private key (cert-manager's own Certificate output), not
Sigstore's keyless OIDC flow.
"""

import base64
import json
import os
import subprocess
import urllib.error
import urllib.request


def read_secret_file(path):
    with open(path) as f:
        return f.read().strip()


FORGEJO_NAMESPACE = os.environ["FORGEJO_NAMESPACE"]
FORGEJO_RELEASE_NAME = os.environ["FORGEJO_RELEASE_NAME"]
FORGEJO_ORG = os.environ["FORGEJO_ORG"]
PACKAGE_NAMES = [p.strip() for p in os.environ["PACKAGE_NAMES"].split(",") if p.strip()]
SIGNING_KEY_PATH = os.environ.get("SIGNING_KEY_PATH", "/var/run/secrets/package-signing/tls.key")
FORGEJO_ADMIN_USER = read_secret_file("/var/run/secrets/creds/username")
FORGEJO_ADMIN_PASS = read_secret_file("/var/run/secrets/creds/password")
FORGEJO_BASE = f"http://{FORGEJO_RELEASE_NAME}-http.{FORGEJO_NAMESPACE}.svc.cluster.local:3000"


def basic_auth_header():
    token = base64.b64encode(f"{FORGEJO_ADMIN_USER}:{FORGEJO_ADMIN_PASS}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def http(method, path, data=None, headers=None):
    req = urllib.request.Request(
        f"{FORGEJO_BASE}{path}", data=data, method=method,
        headers={**basic_auth_header(), **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_multipart_upload(path, filename, file_bytes):
    # Something in front of Forgejo (confirmed not Forgejo's own generic.go/UploadStream,
    # which accepts a raw body fine - this rejects it with "request Content-Type isn't
    # multipart/form-data" before Forgejo ever sees it, most likely an ingress/WAF rule) only
    # lets package uploads through as real multipart/form-data, not a raw PUT body.
    boundary = "----itlpackagesigningboundary"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + file_bytes + f"\r\n--{boundary}--\r\n".encode()
    return http(
        "PUT", path, data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )


def list_wheel_files(package):
    # Without this Accept header Forgejo defaults to HTML (confirmed live) - PEP 691's own
    # JSON media type, not plain "application/json".
    status, body = http(
        "GET", f"/api/packages/{FORGEJO_ORG}/pypi/simple/{package}/",
        headers={"Accept": "application/vnd.pypi.simple.v1+json"},
    )
    if status != 200:
        print(f"[{package}] could not list versions (HTTP {status}): {body!r}")
        return []
    data = json.loads(body)
    return [f for f in data.get("files", []) if f["filename"].endswith(".whl")]


def signature_exists(package, version, wheel_filename):
    sig_name = f"{wheel_filename}.sig"
    status, _ = http("GET", f"/api/packages/{FORGEJO_ORG}/generic/{package}-sig/{version}/{sig_name}")
    return status == 200


COSIGN_KEY_PREFIX = "/tmp/cosign-import"
COSIGN_KEY_PATH = f"{COSIGN_KEY_PREFIX}.key"


def import_signing_key():
    # cosign's sign-blob --key does NOT accept a plain x509 key at all (confirmed live, and
    # against cosign's own keys.go source: LoadPrivateKey hard-rejects any PEM type other than
    # its own "ENCRYPTED COSIGN PRIVATE KEY"/"ENCRYPTED SIGSTORE PRIVATE KEY", even unencrypted
    # PKCS8 - "unsupported pem type"). cosign's own import-key-pair wraps cert-manager's SEC1
    # EC key into that format once per run; COSIGN_PASSWORD="" keeps it non-interactive, same
    # reason sign_blob below needs it.
    env = {**os.environ, "COSIGN_PASSWORD": ""}
    result = subprocess.run(
        [
            "cosign", "import-key-pair",
            "--key", SIGNING_KEY_PATH,
            "--output-key-prefix", COSIGN_KEY_PREFIX,
        ],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"cosign import-key-pair failed: {result.stderr}")


def sign_blob(local_path):
    env = {**os.environ, "COSIGN_PASSWORD": ""}
    result = subprocess.run(
        [
            "cosign", "sign-blob",
            "--key", COSIGN_KEY_PATH,
            "--output-signature", "/tmp/out.sig",
            "--yes",
            local_path,
        ],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"cosign sign-blob failed: {result.stderr}")
    with open("/tmp/out.sig", "rb") as f:
        return f.read()


def sign_and_upload(package, version, file_entry):
    wheel_filename = file_entry["filename"]
    sig_name = f"{wheel_filename}.sig"

    # file_entry["url"] is built from Forgejo's own public AppURL (pypi.go), not reachable as
    # the public hostname from in-cluster the same way - rebuild the path against FORGEJO_BASE
    # instead, same shape pypi.go itself uses (.../pypi/files/<lowercase-name>/<version>/<file>).
    status, wheel_bytes = http(
        "GET", f"/api/packages/{FORGEJO_ORG}/pypi/files/{package.lower()}/{version}/{wheel_filename}"
    )
    if status != 200:
        raise RuntimeError(f"Downloading {wheel_filename} failed: HTTP {status}")

    local_path = f"/tmp/{wheel_filename}"
    with open(local_path, "wb") as f:
        f.write(wheel_bytes)

    signature = sign_blob(local_path)
    os.remove(local_path)

    status, body = http_multipart_upload(
        f"/api/packages/{FORGEJO_ORG}/generic/{package}-sig/{version}/{sig_name}",
        sig_name, signature,
    )
    if status not in (200, 201):
        raise RuntimeError(f"Uploading {sig_name} failed: HTTP {status}: {body!r}")
    print(f"[{package}] signed and uploaded {sig_name}")


def main():
    import_signing_key()
    for package in PACKAGE_NAMES:
        for file_entry in list_wheel_files(package):
            wheel_filename = file_entry["filename"]
            version = wheel_filename.split("-")[1]
            if signature_exists(package, version, wheel_filename):
                continue
            try:
                sign_and_upload(package, version, file_entry)
            except Exception as e:  # noqa: BLE001 - one bad version must not stop the rest
                print(f"[{package}] FAILED to sign {wheel_filename}: {e}")


if __name__ == "__main__":
    main()
