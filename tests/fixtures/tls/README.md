# SYNTHETIC TLS fixtures — tests only

All keys here are **synthetic, unencrypted ECDSA P-256 test keys**, not secrets.
Never trust these CAs outside the explicitly injected test context. In particular,
never install them in Keychain, system/Homebrew trust, environment trust variables
or production code. The openrouter.ai certificates cannot authenticate the real
service and must never be used against it.

Generated once with installed OpenSSL 4.1.1, using:

```sh
sh tests/fixtures/tls/generate.sh
```

The script contains every exact OpenSSL command, uses an absolute executable path,
changes directory to this fixture directory before writing, and requires no
network. It deliberately preserves its CSR and extension inputs for auditability.
Regeneration changes random keys/signatures; normal tests use only committed PEMs
and never invoke the script or OpenSSL. No dependency installation is needed.

Both roots have critical CA:TRUE, critical keyCertSign/cRLSign and SKI.
Leaves have critical CA:FALSE, critical digitalSignature, serverAuth EKU,
AKI/SKI and a single DNS SAN. The good-chain handshake exercises Python's
VERIFY_X509_STRICT and PARTIAL_CHAIN, hostname verification and CERT_REQUIRED.

| File prefix | Subject CN / SAN | Issuer | UTC validity (inclusive) |
| --- | --- | --- | --- |
| trusted-ca | SYNTHETIC model-benchmarks trusted-ca / none | self | 2020-01-01 00:00:00–2049-12-31 23:59:59 |
| untrusted-ca | SYNTHETIC model-benchmarks untrusted-ca / none | self | same |
| good | openrouter.ai / DNS:openrouter.ai | trusted-ca | same |
| wrong-host | wrong.invalid / DNS:wrong.invalid | trusted-ca | same |
| untrusted | openrouter.ai / DNS:openrouter.ai | untrusted-ca | same |
| expired | openrouter.ai / DNS:openrouter.ai | trusted-ca | 2020-01-01 00:00:00–2021-01-01 00:00:00 |

Positive certificates expire **2049-12-31 23:59:59 UTC** (UTCTime).
Serials: roots 1 (distinct issuers); good 10, wrong-host 11, untrusted 12,
expired 13. Each prefix has a `.key.pem`, `.cert.pem`, `.csr.pem` and `.ext`.
