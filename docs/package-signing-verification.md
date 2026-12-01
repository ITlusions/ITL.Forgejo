# Verifying a signed itlc package

Every released `itlc` wheel is signed in-cluster (see `charts/itl-forgejo/files/sign_packages.py`)
with a dedicated code-signing certificate, chained to ITlusions' own root CA
(`ITL.CertManager.CA`). This is deliberately **not** Sigstore/keyless - there is no public
transparency log, and verification only means something to someone who already trusts
ITlusions' own CA. Nothing here is publicly verifiable by design.

## What you need

- `cosign` (v2.x - `--key`/`--signature` against a plain public key works the same across v2
  releases; v3 changed `--output-signature` semantics, irrelevant here since you're only
  verifying)
- The signing CA's public cert (bundled with `itlc`'s own installer the same way the Keycloak
  and kubeconfig trust roots are)
- The `.whl` file and its `<filename>.sig`, both from Forgejo

## Steps

```sh
# 1. Extract a plain public key from the CA-issued cert (cosign's --key wants a public key,
#    not a certificate)
openssl x509 -pubkey -noout -in itl-package-signing-ca.crt > package-signing-pub.pem

# 2. Fetch the wheel and its signature from Forgejo's generic package registry
curl -u <user>:<token> -O \
  https://git.itlusions.com/api/packages/ITlusions/pypi/files/itlc/<version>/itlc-<version>-py3-none-any.whl
curl -u <user>:<token> -O \
  https://git.itlusions.com/api/packages/ITlusions/generic/itlc-sig/<version>/itlc-<version>-py3-none-any.whl.sig

# 3. Verify
cosign verify-blob \
  --key package-signing-pub.pem \
  --signature itlc-<version>-py3-none-any.whl.sig \
  itlc-<version>-py3-none-any.whl
```

`Verified OK` means the wheel was signed by ITlusions' package-signing key and is byte-for-byte
unmodified since. Any tampering with the wheel, or a signature produced by any other key, fails
verification - confirmed live during this feature's build, including both cases.
